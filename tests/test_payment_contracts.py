"""按月验证合同核对、未出账提示和催款拦截，全部使用内存台账。"""
from dataclasses import replace
from datetime import date

import pytest

from core import payment_contracts
from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger
from database import backend


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 16)

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(payment_contracts, "date", Today)


def contract(code="F", total=1, charged=1, **fields):
    return dict(clubName="甲球房", contractNo=code, startTime="2026-06-01",
                contractState="EFFECTIVE", equipmentNum=total, payNum=charged) | fields


def device(n=1, **fields):
    return dict(id=n, roomCode="01", roomName="甲球房", name=f"01-{n}", createTime="2026-01-01",
                status="0", feeStatus="0") | fields


def rental(n=1, **fields):
    return dict(id=n, clubName="甲球房", tableNo=f"01-{n}", contractNo="F", contractId="1",
                installTime="2026-01-01") | fields


def source(**fields):
    return dict(roster=[device()], equipments=[rental()], contracts={"1": contract()}) | fields


def history(n=1, **fields):
    row = Binding(n + 1, "甲球房", "01", f"01-{n}", "F", "小王", "月收", "生效中", "普通",
                  dict.fromkeys(HISTORY, "未付"))
    return replace(row, **fields)


DUE = Bill("1", "F", "甲球房", "", 1, "0", False, "350", "", pay_count=1)


def check(meta, bills=(DUE,), rows=None):
    view = CollectionView(Ledger(rows if rows is not None else [history()]).synced(CUTOVER, list(bills), meta))
    return view, view.contract_issues.get(CUTOVER, [])


@pytest.mark.parametrize("total, charged", [(3, 3), (3, 1), (1, 0), (1, 2)])
def test_contract_disagrees_even_when_bill_and_binding_agree(total, charged):
    view, issues = check(source(contracts={"1": contract(total=total, charged=charged)}))
    issue, = issues
    assert (issue.equipment_count, issue.pay_count, issue.bound_count) == (total, charged, 1)
    assert (issue.bill_count, issue.bill_pay_count) == (1, 1)
    assert issue.level == "严重" and issue.row_numbers == (2,) and issue.bill_ids == ("1",)
    assert view.payment(history(), CUTOVER) == "未付" and not view.groups(CUTOVER)[2]
    assert view.matches[2, CUTOVER] == DUE


@pytest.mark.parametrize("bills", [[], [replace(DUE, count=3, pay_count=3)]])
def test_single_trial_desk_two_trial_slots_three_formal_slots(bills):
    meta = source(contracts={"1": contract(total=3, charged=3)},
                  trial_contracts={"1": contract("T", 2, 0)},
                  equipments=[rental(contractNo="T")])
    view, issues = check(meta, bills, [history(code="T", mode="试用")])
    assert len(issues) == 2
    formal, trial = sorted(issues, key=lambda issue: issue.contract)
    assert (formal.kind, formal.equipment_count, formal.bound_count) == ("正式", 3, 0)
    assert (trial.kind, trial.equipment_count, trial.bound_count) == ("试用", 2, 1)
    assert "未绑定" in formal.reason and "疑似转正" in formal.reason and "在用仅 1 台" in trial.reason
    assert "ID" not in trial.reason and "5 台" not in formal.reason
    if bills:
        assert formal.tables == ("01-1",) and formal.row_numbers == (2,)
        assert "候选" in formal.reason and formal.bound_count == 0
    assert view.payment(view.current[0], CUTOVER) == "试用" and not view.groups(CUTOVER)[2]


def mirrored_trial(total=1, end="2099-12-31", trial_id="1", **changes):
    # 正式列表保留空的收费数字段，试用列表可能直接省略它。
    record = contract(total=total, charged="", endTime=end)
    trial = record.copy()
    del trial["payNum"]
    return source(contracts={"1": record}, trial_contracts={trial_id: trial | changes})


@pytest.mark.parametrize("end", ["2027-01-31", "2099-12-31"])
def test_same_trial_in_both_lists_does_not_block_or_expect_a_bill(end):
    view, issues = check(mirrored_trial(end=end), [])
    assert not issues and not view.reminder_blocks
    assert view.payment(view.current[0], CUTOVER) == "试用"


def test_mirrored_trial_preserves_capacity_check_once():
    _, issues = check(mirrored_trial(total=2), [])
    issue, = issues
    assert (issue.kind, issue.level, issue.bound_count) == ("试用", "核对", 1)
    assert "在用仅 1 台" in issue.reason and "重复" not in issue.reason


@pytest.mark.parametrize("change", [
    {"trial_id": "2"}, {"startTime": "2026-08-01"}, {"endTime": "2099-11-30"},
    {"contractState": "EXPIRED"}, {"equipmentNum": 2}, {"payNum": 1},
])
def test_different_contract_records_still_warn_about_duplicate_code(change):
    _, issues = check(mirrored_trial(**change), [])
    assert any(i.level == "严重" and "重复合同编号" in i.reason for i in issues)


def test_same_trial_with_an_actual_bill_keeps_duplicate_warning():
    view, issues = check(mirrored_trial())
    issue, = issues
    assert issue.level == "严重" and "重复合同编号" in issue.reason
    assert issue.bill_ids == (DUE.id,) and (2, CUTOVER) in view.reminder_blocks


def test_identical_formal_entries_are_not_trial_copies():
    meta = mirrored_trial()
    record = meta["contracts"]["1"]
    meta.update(contracts={"1": record, "2": record.copy()}, trial_contracts={})
    _, issues = check(meta, [])
    assert any(i.level == "严重" and "重复合同编号" in i.reason for i in issues)


def test_combined_capacity_only_warns_for_unbound_contract():
    meta = source(contracts={"1": contract(), "2": contract("G")})
    view, issues = check(meta)
    issue, = issues
    assert issue.contract == "G" and not issue.row_numbers and not issue.tables
    assert "合计 2 台" in issue.reason and "在用 1 台" in issue.reason
    assert view.groups(CUTOVER)[2] == [[history()]]


@pytest.mark.parametrize("channel", ["WX_PAY", "MANUAL"])
@pytest.mark.parametrize("code", ["F", ""])
def test_paid_unbound_contract_keeps_unique_desk_and_only_needs_review(channel, code):
    row = history(code=code)
    meta = source(equipments=[rental(contractNo="", contractId="")])
    paid = replace(DUE, state="1", channel=channel)
    view, issues = check(meta, [paid], [row])
    issue, = issues
    assert issue.level == "核对" and not issue.name_only
    assert (issue.equipment_count, issue.bill_pay_count, issue.bound_count) == (1, 1, 0)
    assert issue.reason.splitlines() == ["本期账单已付，正式合同尚未绑定球桌。",
                                         "合同设备 1 台，收费设备 1 台，实际绑定 0 台。"]
    assert issue.tables == (row.no,) and issue.row_numbers == (row.row,)
    assert view.matches == {(row.row, CUTOVER): paid} and not view.unmatched.get(CUTOVER)
    assert view.payment(row, CUTOVER) == "已付" and not view.eligible(row, CUTOVER)
    assert not view.table_fields(row)["contract_no"] and not view.ledger.manual_links


def test_paid_unbound_uses_billing_period_and_actual_trial_binding():
    meta = source(roster=[device(feeStatus="40")], equipments=[rental(contractNo="", contractId="")],
                  contracts={"1": contract(contractState="EXPIRED", endTime="2026-12-31")})
    row = history(code="", mode="试用")
    paid = replace(DUE, state="1")
    view, issues = check(meta, [paid], [row])
    assert issues[0].level == "核对" and view.payment(row, CUTOVER) == "已付"

    # 设备仍绑试用合同时，即使正式账单已付也只能提示转正候选。
    meta.update(contracts={"1": contract()}, trial_contracts={"2": contract("T", 1, 0)},
                equipments=[rental(contractId="2", contractNo="T")])
    view, issues = check(meta, [paid], [replace(row, code="T")])
    formal = next(i for i in issues if i.contract == "F")
    assert formal.level == "严重" and "疑似转正" in formal.reason
    assert not view.matches and view.trial_reviews[row.row, CUTOVER] == [paid]
    assert view.payment(view.current[0], CUTOVER) == "试用"


@pytest.mark.parametrize("changes", [
    {"state": "0"}, {"refund": True}, {"payable": "0"}, {"issue": "重复支付"},
    {"trial": True}, {"count": 2}, {"pay_count": 2}, {"pay_count": None},
])
def test_unbound_contract_requires_one_confirmed_paid_charge(changes):
    paid = replace(DUE, **({"state": "1", "no": "01-1"} | changes))
    _, issues = check(source(equipments=[]), [paid])
    issue, = issues
    assert issue.level == "严重" and "本期账单已付" not in issue.reason


@pytest.mark.parametrize("change", [
    {"roster": [device(), device(2)]}, {"roster": [device(status="2")]},
    {"roster": [device(), device(2, name="01-1")]}, {"roster_warning": True},
    {"contracts": {"1": contract(total=2)}}, {"contracts": {"1": contract(endTime="2026-11-30")}},
])
def test_paid_unbound_needs_a_unique_active_desk_and_no_other_issue(change):
    meta = source(equipments=[], **change)
    rows = [history(n, code="") for n in range(1, len(meta["roster"]) + 1)]
    view, issues = check(meta, [replace(DUE, state="1")], rows)
    assert any(i.contract == "F" and i.level == "严重" for i in issues)
    assert not view.groups(CUTOVER)[2]


def test_paid_unbound_does_not_relax_multi_desk_or_overlapping_capacity():
    meta = source(roster=[device(), device(2)], equipments=[], contracts={"1": contract(total=2, charged=2)})
    paid = replace(DUE, state="1", count=2, pay_count=2)
    view, issues = check(meta, [paid], [history(), history(2)])
    assert len(view.matches) == 2 and issues[0].level == "严重"

    # 同一桌已收到款仍要核对同店多份合同叠加后的台数。
    meta = source(equipments=[], contracts={"1": contract(), "2": contract("G")})
    view, issues = check(meta, [replace(DUE, state="1")])
    issue = next(i for i in issues if i.contract == "F")
    assert view.payment(history(), CUTOVER) == "已付"
    assert issue.level == "严重" and "合计 2 台" in issue.reason


def test_unbilled_binding_is_an_advisory_for_the_bound_desk_only():
    meta = source(roster=[device(), device(2)], equipments=[rental(), rental(2, contractNo="", contractId="")])
    rows = [history(), history(2, code="")]
    view, issues = check(meta, [], rows)
    issue, = issues
    assert issue.level == "提醒" and issue.missing_bill and issue.row_numbers == (2,)
    assert issue.bill_count is None and issue.bill_pay_count is None
    assert [view.payment(r, CUTOVER) for r in rows] == ["未出账", "无合同"]
    assert not view.reminder_blocks


def test_buyout_does_not_require_monthly_bills():
    row = history(mode="买断", history=dict.fromkeys(HISTORY, "买断"))
    meta = source(roster=[device(feeStatus="60")], contracts={"1": contract(endTime="2099-12-31")})
    view, issues = check(meta, [], [row])
    assert not issues and view.payment(row, CUTOVER) == "买断"
    assert not view.eligible(row, CUTOVER)


def test_only_monthly_desk_in_mixed_buyout_contract_gets_missing_bill_alert():
    rows = [history(mode="买断", history=dict.fromkeys(HISTORY, "买断")), history(2)]
    meta = source(roster=[device(feeStatus=60), device(2)], equipments=[rental(), rental(2)],
                  contracts={"1": contract(total=2, charged=2, endTime="2099-12-31")})
    view, issues = check(meta, [], rows)
    issue, = issues
    assert issue.missing_bill and issue.row_numbers == (rows[1].row,)
    assert [view.payment(row, CUTOVER) for row in rows] == ["买断", "未出账"]


def test_long_term_buyout_does_not_hide_a_conflicting_actual_bill():
    row = history(mode="买断", history=dict.fromkeys(HISTORY, "买断"))
    meta = source(roster=[device(feeStatus="60")],
                  contracts={"1": contract(charged=0, endTime="2099-12-31")})
    view, issues = check(meta, [DUE], [row])
    issue, = issues
    assert issue.level == "严重" and issue.bill_ids == (DUE.id,)
    assert (row.row, CUTOVER) in view.reminder_blocks


def test_buyout_mark_is_scoped_to_the_snapshot_month():
    row = history(mode="买断", history=dict.fromkeys(HISTORY, "买断"))
    earlier = Ledger([row]).synced(CUTOVER, [], source(roster=[device(feeStatus="60")]))
    view = CollectionView(earlier.synced("2027-01", [], source()))
    assert not view.contract_issues[CUTOVER] and view.payment(row, CUTOVER) == "买断"
    assert view.payment(row, "2027-01") == "未出账"


def test_future_preload_first_day_and_confirmed_start_do_not_raise_missing_bill():
    meta = source()
    upcoming = Ledger([history()]).synced("2027-02", [], meta)
    assert not CollectionView(upcoming).contract_issues.get("2027-02")
    current = source(contracts={"1": contract(startTime="2027-01-20")})
    assert not CollectionView(upcoming.synced("2027-01", [], current)).contract_issues.get("2027-01")
    early = Ledger([history()]).synced(CUTOVER, [], meta).with_billing_start(
        "甲球房", "01", "F", "2027-01", {"1": "01-1"})
    assert not CollectionView(early).contract_issues.get(CUTOVER)


@pytest.mark.parametrize("change, label", [
    ({"equipments": [rental(), rental(id=2)]}, "重复租赁"),
    ({"equipments": [rental(contractId="2")]}, "合同 ID"),
    ({"equipments": [rental(contractId="2", contractNo="G")]}, "设备绑定 G"),
    ({"equipments": [rental(), rental(id=2, contractId="2", contractNo="G")]}, "多份合同"),
    ({"equipments": [rental(installTime="2027-01-01")]}, "晚于账单"),
    ({"roster": [device(createTime="2027-01-01")]}, "晚于账单"),
    ({"roster": [device(status="2", cancelOrderDate="2026-11-01")]}, "退单"),
])
def test_contradictory_device_records_prevent_collection(change, label):
    meta = source(contracts={"1": contract(), "2": contract("G")}, **change)
    view, issues = check(meta)
    assert any(i.level == "严重" and label in i.reason and i.contract == "F" for i in issues)
    assert not view.groups(CUTOVER)[2]


def test_same_device_in_two_desk_records_blocks_both_active_contracts_only():
    meta = source(contracts={"1": contract(), "2": contract("G"), "3": contract("H")},
                  equipments=[rental(), rental(2, contractNo="G", contractId="2"),
                              rental(3, contractNo="H", contractId="3")],
                  roster=[device(duplicate_group="1"), device(2, duplicate_group="1"), device(3)])
    rows = [history(), history(2, code="G"), history(3, code="H")]
    bills = [DUE, replace(DUE, contract="G", id="2"), replace(DUE, contract="H", id="3")]
    view, issues = check(meta, bills, rows)
    assert {i.contract for i in issues} == {"F", "G"}
    assert all("设备编码重复" in i.reason and "01-1、01-2" in i.reason for i in issues)
    assert view.groups(CUTOVER)[2] == [[rows[2]]]
    assert all(view.payment(r, CUTOVER) == "未付" for r in rows)

    meta["roster"][1]["createTime"] = "2027-01-10"
    view, issues = check(meta, bills, rows)
    assert all("设备编码重复" not in i.reason for i in issues)
    assert view.eligible(rows[0], CUTOVER)


def test_overlapping_desk_blocks_both_bills_even_if_only_one_was_unmatched():
    meta = source(contracts={"1": contract(), "2": contract("G")},
                  equipments=[rental(), rental(id=2, contractNo="G", contractId="2")])
    view, issues = check(meta, [DUE, replace(DUE, contract="G", id="2")])
    assert {i.bill_ids for i in issues if i.level == "严重"} == {("1",), ("2",)}
    assert not view.groups(CUTOVER)[2]


@pytest.mark.parametrize("other", [
    contract("G", contractState="EXPIRED", endTime="2026-11-30"),
    contract("G", startTime="2027-01-01"),
    contract("G", contractState="EXPIRED"),
])
def test_renewal_is_not_a_second_concurrent_binding(other):
    meta = source(contracts={"1": contract(), "2": other},
                  equipments=[rental(), rental(id=2, contractNo="G", contractId="2")])
    _, issues = check(meta)
    assert not issues


def test_mid_month_renewal_dates_are_not_overlapping():
    meta = source(contracts={"1": contract(startTime="2026-12-15"),
                             "2": contract("G", contractState="EXPIRED", endTime="2026-12-14")},
                  equipments=[rental(), rental(id=2, contractNo="G", contractId="2")])
    _, issues = check(meta)
    assert not issues


def test_advance_bill_preserves_real_binding_count():
    _, issues = check(source(contracts={"1": contract(startTime="2027-02-01")}))
    issue, = issues
    assert issue.bound_count == 1 and "未绑定" not in issue.reason and "早于" in issue.reason


def test_deleted_contract_cannot_be_used_to_collect_an_outstanding_bill():
    view, issues = check(source(contracts={"1": contract(delFlag="2")}))
    assert any("合同已删除" in issue.reason and issue.level == "严重" for issue in issues)
    assert view.payment(history(), CUTOVER) == "未付" and not view.eligible(history(), CUTOVER)
    assert not view.eligible(history(), HISTORY[-1])


def test_rental_without_club_uses_confirmed_contract_id_and_number():
    _, issues = check(source(equipments=[rental(clubName="")]))
    assert not issues


def test_same_contract_code_in_different_rooms_mentions_both_names():
    meta = source(contracts={"1": contract(clubName="乙球房")})
    _, issues = check(meta)
    assert any("甲球房" in i.reason and "乙球房" in i.reason and "合同 ID" in i.reason for i in issues)
    assert all("合同为 F，设备绑定 F" not in i.reason for i in issues)
    _, issues = check(source(), [replace(DUE, club="乙球房", no="01-1")])
    assert any("甲球房" in i.reason and "乙球房" in i.reason and "账单球房" in i.reason for i in issues)


def test_name_difference_alone_keeps_bill_and_reminder_hold_on_all_desks():
    rows = [history(n, club="甲球馆") for n in (1, 2, 3)]
    meta = source(roster=[device(n, roomName="甲球馆") for n in (1, 2, 3)],
                  equipments=[rental(n) for n in (1, 2, 3)], contracts={"1": contract(total=3, charged=3)})
    bill = replace(DUE, count=3, pay_count=3)
    view, issues = check(meta, [bill], rows)
    issue, = issues
    assert issue.level == "核对" and issue.name_only
    assert issue.tables == ("01-1", "01-2", "01-3") and issue.reason.count("清单球房为甲球馆，合同球房为甲球房") == 3
    assert view.matches == {(r.row, CUTOVER): bill for r in rows}
    assert view.reminder_blocks == set(view.matches)
    assert all(view.payment(r, CUTOVER) == "未付" and not view.eligible(r, CUTOVER) for r in rows)


def test_mirrored_trial_name_difference_does_not_assign_a_bill():
    meta = mirrored_trial() | {"roster": [device(roomName="甲球馆", feeStatus="40")]}
    view, issues = check(meta, [], [history(club="甲球馆", mode="试用")])
    issue, = issues
    assert (issue.kind, issue.level, issue.name_only) == ("试用", "核对", True)
    assert not issue.missing_bill and not view.matches and not view.reminder_blocks
    assert not view.eligible(view.current[0], CUTOVER)


@pytest.mark.parametrize("trial_id,level", [("1", "核对"), ("2", "严重")])
def test_name_difference_checks_explicit_trial_binding(trial_id, level):
    meta = source(contracts={}, trial_contracts={"1": contract(charged=0)},
                  roster=[device(roomName="甲球馆", feeStatus="40")],
                  equipments=[rental(contractId="", contractNo="", trialContractId=trial_id, trialContractNo="F")])
    _, issues = check(meta, [], [history(club="甲球馆", mode="试用")])
    issue, = issues
    assert issue.kind == "试用" and issue.level == level


@pytest.mark.parametrize("changes", [
    {"code": ""}, {"code": "G"}, {"venue": "02"}, {"no": "01-2"}, {"previous_no": "01-9"},
])
def test_name_difference_requires_independent_desk_and_contract_evidence(changes):
    meta = source(roster=[device(roomName="甲球馆")])
    _, issues = check(meta, rows=[history(club="甲球馆", **changes)])
    issue, = issues
    assert issue.level == "严重" and not issue.name_only


@pytest.mark.parametrize("extra", [history(2, club="甲球馆"), history(2, club="甲球馆", no="01-1", code="G")])
def test_name_difference_rejects_extra_or_duplicate_historical_desks(extra):
    meta = source(roster=[device(roomName="甲球馆")])
    _, issues = check(meta, rows=[history(club="甲球馆"), extra])
    issue, = issues
    assert issue.level == "严重" and not issue.name_only


@pytest.mark.parametrize("change,bill", [
    ({"contracts": {"1": contract(total=2)}}, DUE),
    ({"equipments": [rental(contractId="2")]}, DUE),
    ({"equipments": [rental(), rental(id=2)]}, DUE),
    ({}, replace(DUE, count=2)),
    ({}, replace(DUE, pay_count=0)),
    ({}, replace(DUE, issue="订单金额待核")),
])
def test_name_difference_never_downgrades_other_discrepancies(change, bill):
    meta = source(roster=[device(roomName="甲球馆")], **change)
    _, issues = check(meta, [bill], [history(club="甲球馆")])
    issue, = issues
    assert issue.level == "严重" and not issue.name_only


def test_no_stale_unbound_trial_after_formal_conversion():
    meta = source(trial_contracts={"1": contract("T", 2, 0)})
    _, issues = check(meta)
    assert not issues


def test_effective_unbound_trial_has_separate_quantity_without_formal_debt():
    meta = source(contracts={}, trial_contracts={"1": contract("T", 2, 0)},
                  equipments=[rental(contractNo="", contractId="")])
    view, issues = check(meta, [])
    trial, = issues
    assert trial.level == "核对" and not trial.missing_bill
    assert "试用合同未绑定" in trial.reason and "在用仅 1 台" in trial.reason
    assert trial.bound_count == 0 and not view.groups(CUTOVER)[2]
    meta["trial_contracts"]["1"]["contractState"] = "EXPIRED"
    assert not check(meta, [])[1]


def test_missing_contract_record_does_not_break_legacy_snapshot():
    meta = source(contracts={"0": None, "1": contract()})
    view = CollectionView(Ledger([history()], {CUTOVER: [DUE]}, table_meta=meta))
    assert not view.contract_issues.get(CUTOVER)


def test_old_manual_table_cannot_displace_active_replacement():
    old = history(code="", mode="退单", state="退单", kind="手动")
    new = replace(history(), row=3)
    meta = source(roster=[device(status="2", tableType="2"),
                          device(id=2, tableType="1", createTime="2026-10-01")])
    view, issues = check(meta, rows=[old, new])
    assert view.roster.replaced == {2: 3}
    assert not issues and view.groups(CUTOVER)[2] == [[new]]


def test_confirmed_trial_conversion_and_other_trial_desks_not_added_to_formal_capacity():
    meta = source(trial_contracts={"1": contract("T", 2, 0)}, roster=[device(), device(2)],
                  equipments=[rental(trialContractId="1", trialContractNo="T"), rental(2, contractNo="T")])
    view, issues = check(meta, rows=[history(), history(2, code="T")])
    assert not issues
    assert [view.payment(r, CUTOVER) for r in view.current] == ["未付", "试用"]


@pytest.mark.parametrize("bill_size", [1, 2])
def test_gifts_may_be_included_or_excluded_from_billed_count(bill_size):
    meta = source(contracts={"1": contract(total=2)}, roster=[device(), device(2, feeStatus="50")],
                  equipments=[rental(), rental(2)])
    view, issues = check(meta, [replace(DUE, count=bill_size)], [history(), history(2)])
    assert not issues
    assert view.payment(history(2), CUTOVER) == "免赠" and view.groups(CUTOVER)[2] == [[history()]]


def two_charged_one_gift(charged=2):
    return source(contracts={"1": contract(total=2, charged=charged)},
                  roster=[device(), device(2), device(3, feeStatus="50")],
                  equipments=[rental(), rental(2), rental(3)])


@pytest.mark.parametrize("bill_size", [2, 3])
def test_confirmed_gift_can_be_outside_the_contract_device_count(bill_size):
    rows = [history(n) for n in (1, 2, 3)]
    view, issues = check(two_charged_one_gift(), [replace(DUE, count=bill_size, pay_count=2)], rows)
    assert not issues and not view.reminder_blocks
    assert [view.payment(r, CUTOVER) for r in rows] == ["未付", "未付", "免赠"]
    assert view.groups(CUTOVER)[2] == [rows[:2]]


@pytest.mark.parametrize("contract_pay,bill_pay", [(1, 2), (2, 1)])
def test_extra_gift_does_not_excuse_charge_disagreement(contract_pay, bill_pay):
    meta = two_charged_one_gift(charged=contract_pay)
    bill = replace(DUE, count=2, pay_count=bill_pay)
    view, issues = check(meta, [bill], [history(n) for n in (1, 2, 3)])
    issue, = issues
    assert issue.level == "严重" and "账单收费" in issue.reason
    assert not view.groups(CUTOVER)[2]


def test_extra_gift_does_not_hide_duplicate_binding():
    meta = two_charged_one_gift()
    meta["equipments"].append(rental(3, id=4))
    _, issues = check(meta, [replace(DUE, count=2, pay_count=2)], [history(n) for n in (1, 2, 3)])
    assert any(i.level == "严重" and "重复租赁" in i.reason for i in issues)


def test_retirement_explains_extra_bill_device():
    meta = source(roster=[device(), device(2, status="2", cancelOrderDate="2026-11-15")],
                  equipments=[rental(), rental(2, contractNo="", contractId="")])
    view, issues = check(meta, [replace(DUE, count=2)], [history(), history(2)])
    assert not issues and view.groups(CUTOVER)[2] == [[history()]]


def test_confirmed_multi_site_contract_does_not_exceed_single_store_capacity():
    meta = source(contracts={"1": contract(total=2, charged=2)},
                  roster=[device(), device(2, roomCode="02", roomName="甲球房（东店）")],
                  equipments=[rental(), rental(2)])
    view, issues = check(meta, [replace(DUE, count=2, pay_count=2)])
    assert view.shared_periods[CUTOVER] and not issues


def test_stale_roster_and_missing_rental_list_are_not_zero_table_evidence():
    for meta in [source(roster=[]), source(roster=[device(2)], roster_warning=True),
                 {"contracts": {"1": contract()}}]:
        _, issues = check(meta)
        assert not issues


def test_next_month_cannot_change_previous_contract_audit():
    earlier = Ledger([history()]).synced(CUTOVER, [DUE], source(contracts={"1": contract(total=3)}))
    updated = earlier.synced("2027-01", [replace(DUE, id="2")], source())
    view = CollectionView(updated)
    assert view.contract_issues[CUTOVER] == CollectionView(earlier).contract_issues[CUTOVER]
    assert not view.contract_issues.get("2027-01")
    assert not view.groups(CUTOVER)[2] and view.groups("2027-01")[2] == [[history()]]
    assert not view.contract_issues.get(HISTORY[-1])
