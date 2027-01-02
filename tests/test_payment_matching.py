"""设备收款在重导、跨月和多单争用时按整笔账单核对。"""
from dataclasses import asdict, replace
import json

import pytest

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger


DESK = Binding(2, "甲", "01", "01-A", "A", "王", "月收", "生效中", "普通",
               {m: "/" for m in HISTORY})
OTHER = replace(DESK, row=3, no="01-B", code="B")
DUE = Bill("1", "A", "甲", "", 1, "0", False, "350", "11", pay_count=1)
PAID = replace(DUE, id="2", contract="B", state="1", trial=True)


def equipment(*pairs):
    return {"equipments": [{"contractNo": code, "tableNo": no} for code, no in pairs]}


@pytest.mark.parametrize("source", ["contract", "club", "bridge", "both"])
@pytest.mark.parametrize("state", ["1", "0"])
def test_one_charge_cannot_be_applied_to_two_tables(source, state, tmp_path):
    # 合同号、设备接口和同球房兜底都可能指向两桌。只收一台时不能挑第一张桌。
    code = "B" if source in ("contract", "both") else ""
    rows = [replace(r, code=code) for r in (DESK, OTHER)]
    bill = replace(PAID, state=state, trial=state == "1")
    meta = {}
    if source == "bridge":
        meta = equipment(("B", DESK.no), ("B", OTHER.no))
    if source == "both":
        meta = equipment(("B", OTHER.no))
    ledger = Ledger(rows).synced(CUTOVER, [bill], meta)
    model = CollectionView(ledger)
    assert model.unmatched[CUTOVER] == [bill]
    assert "收费 1 台，匹配 2 台" in model.reasons[bill.id]
    assert all(model.payment(r, CUTOVER) == "待核对" for r in rows)
    assert all(model.conflicts[r.row, CUTOVER] == [bill] for r in rows)
    assert model.groups(CUTOVER)[1:] == ([], [], [])
    assert model.paid == {2: [], 3: []} and not model.trial_flags

    with pytest.raises(ValueError, match="最多可人工归属 1 桌"):
        ledger.with_manual_link(bill.id, [2, 3])
    saved = ledger.with_manual_link(bill.id, [3])
    saved.save(tmp_path / "bill.json")
    manual = CollectionView(Ledger.load(tmp_path / "bill.json"))
    assert manual.matches == {(3, CUTOVER): bill} and not manual.unmatched[CUTOVER]
    assert manual.payment(rows[0], CUTOVER) == "无合同"
    assert manual.payment(rows[1], CUTOVER) == bill.payment
    assert CollectionView(saved.with_manual_link(bill.id, [])).unmatched[CUTOVER] == [bill]


@pytest.mark.parametrize("pay_count", [1, 0, -1, None])
def test_old_overallocated_manual_link_keeps_selection_pending(pay_count):
    bill = replace(PAID, pay_count=pay_count)
    ledger = Ledger([DESK, OTHER], {CUTOVER: [bill]}, manual_links={bill.id: [2, 3]})
    view = CollectionView(ledger)
    assert view.unmatched[CUTOVER] == [bill] and not view.manual_matched
    assert view.ambiguous == {(2, CUTOVER), (3, CUTOVER)}
    assert ledger.manual_links == {bill.id: [2, 3]}
    assert not view.matches and view.groups(CUTOVER)[1:] == ([], [], [])


@pytest.mark.parametrize("change", [{"refund": True}, {"state": "0"}, {"state": "deleted"}, {"payable": "0"}])
def test_reversed_settlement_restores_original_history(change, formal_meta):
    row = replace(OTHER, history=dict.fromkeys(HISTORY, "未付"))
    paid = replace(PAID, trial=False, order="O2")
    meta = {"related_bills": {HISTORY[-1]: [paid]}}
    ledger = Ledger([row]).synced(CUTOVER, [DUE], meta)
    assert CollectionView(ledger).payment(row, HISTORY[-1]) == "已付"
    reversed_meta = formal_meta(row, related_bills={HISTORY[-1]: [replace(paid, **change)]})
    view = CollectionView(ledger.synced(CUTOVER, [DUE], reversed_meta))
    assert view.payment(row, HISTORY[-1]) == "未付"
    assert view.groups(HISTORY[-1])[2] == [[row]]


def test_history_edit_keeps_source_and_verified_settlement_wins(tmp_path, formal_meta):
    from core.payment_year import PaymentYear
    from database.payment_codec import decode, encode, pack_meta

    row = replace(OTHER, history=dict.fromkeys(HISTORY, "未付"))
    sep, oct_, nov = HISTORY[-3:]
    initial = Ledger([row]).synced(CUTOVER, [replace(DUE, contract=row.code)], formal_meta(row))
    view = CollectionView(initial)
    assert view.groups(sep)[2] == [[row]]
    ledger = view.with_history_edit(row, sep, "已付")
    ledger = CollectionView(ledger).with_history_edit(row, oct_, "免赠")
    ledger = CollectionView(ledger).with_history_edit(row, nov, "买断")
    view = CollectionView(ledger)
    assert view.paid[row.row] == [sep] and not view.groups(sep)[2]
    assert view.payment(row, CUTOVER) == "未付"
    assert row.history[sep] == row.history[oct_] == row.history[nov] == "未付"
    assert view.groups(oct_, pay_state="免赠")[0] == [row]
    assert PaymentYear(view, "2026").paid_months(row) == [sep]
    for invalid in (CUTOVER, "2027-01", "2025-12"):
        with pytest.raises(ValueError):
            view.with_history_edit(row, invalid, "已付")
    with pytest.raises(ValueError):
        view.with_history_edit(row, nov, "待同步")

    # 换行号后修正仍对应同一桌。归属不清的补缴不覆盖人工记录。
    new = replace(row, row=12)
    ledger = ledger.imported([new]).synced(CUTOVER, [PAID], {
        "related_bills": {oct_: [replace(PAID, id="10", issue="订单有疑义")]}})
    ledger.save(tmp_path / "history.json")
    stored = Ledger.load(tmp_path / "history.json")
    view = CollectionView(decode(pack_meta(stored), encode(stored)))
    assert view.payment(new, oct_) == "免赠" and not view.unmatched.get(oct_)
    assert view.can_edit_history(new, oct_)
    assert CollectionView(view.with_history_edit(new, oct_, None)).payment(new, oct_) == "未付"

    # 后续整单支付九至十二月，统计、催款和年度状态均取确认结果。
    related = {m: [replace(PAID, id=m)] for m in (sep, oct_, nov)}
    paid = CollectionView(stored.synced(CUTOVER, [PAID], {"related_bills": related}))
    assert paid.paid[new.row] == [sep, oct_, nov, CUTOVER]
    assert PaymentYear(paid, "2026").paid_months(new) == paid.paid[new.row]
    for month in related:
        assert paid.payment(new, month) == "已付" and not paid.groups(month)[1]
        with pytest.raises(ValueError):
            paid.with_history_edit(new, month, "未付")
    assert paid.history_edit(new, oct_) == "免赠"


def test_history_edit_cannot_transfer_to_different_or_ambiguous_records():
    month = HISTORY[-1]
    ledger = CollectionView(Ledger([DESK])).with_history_edit(DESK, month, "已付")
    for rows in ([replace(DESK, code="新合同")], [DESK, replace(DESK, row=9)]):
        view = CollectionView(ledger.imported(rows))
        assert all(view.payment(r, month) == "/" for r in rows)
    with pytest.raises(ValueError):
        view.with_history_edit(DESK, month, "试用")


def test_historical_manual_links_follow_sheet_even_if_devices_have_moved(tmp_path):
    first = replace(DESK, code="B", history=dict.fromkeys(HISTORY, "未付"))
    old_month = HISTORY[-1]
    meta = {"related_bills": {old_month: [PAID]},
            "roster": [{"id": "9", "name": "NEW", "roomName": "乙", "roomCode": "02"}]}
    ledger = Ledger([first, OTHER]).synced(CUTOVER, [DUE], meta)
    view = CollectionView(ledger)
    assert not view.unmatched.get(old_month)
    assert view.payment(first, old_month) == "未付"
    with pytest.raises(ValueError):
        ledger.with_manual_link(PAID.id, [-9])
    resolved = ledger.with_manual_link(PAID.id, [2]).imported([replace(first, row=8), OTHER])
    resolved.save(tmp_path / "cache.json")
    saved = CollectionView(Ledger.load(tmp_path / "cache.json"))
    assert saved.manual_matched == {(8, old_month)}
    assert saved.supplements[old_month] == [PAID] and not saved.manual_records.get(old_month)
    assert saved.paid[8] == [old_month] and not saved.paid[-9]
    assert saved.payment(OTHER, old_month) == "/"


def test_paid_future_month_keeps_equipment_conflict_on_reload(tmp_path):
    meta = equipment(("B", DESK.no), ("B", OTHER.no))
    future = replace(PAID, id="3")
    meta["related_bills"] = {"2027-02": [future]}
    ledger = Ledger([DESK, OTHER]).synced(CUTOVER, [PAID], meta)
    ledger.synced("2027-01", [DUE], equipment(("B", OTHER.no))).save(tmp_path / "cache.json")
    view = CollectionView(Ledger.load(tmp_path / "cache.json"))
    assert view.unmatched["2027-02"] == [future]
    assert view.payment(OTHER, "2027-02") == "待核对"
    assert view.payment(DESK, "2027-02") == "待核对"


@pytest.mark.parametrize("change, expected", [
    ({"refund": True}, "退款待核"), ({"state": "deleted"}, "待核对"), ({"state": "0"}, "待核对")])
def test_reversed_order_cannot_fall_back_to_paid_month(change, expected):
    ledger = Ledger([OTHER]).synced(CUTOVER, [PAID])
    meta = {"related_bills": {CUTOVER: [replace(PAID, **change)]}}
    view = CollectionView(ledger.synced("2027-01", [DUE], meta))
    assert view.payment(OTHER, CUTOVER) == expected
    assert not view.paid[OTHER.row] and not view.groups(CUTOVER)[2]


def test_historical_settlement_rejects_contradictory_desk_and_contract():
    paid = replace(PAID, no=DESK.no)
    month = HISTORY[-1]
    meta = {"related_bills": {month: [paid]}}
    view = CollectionView(Ledger([DESK, OTHER]).synced(CUTOVER, [DUE], meta))
    assert not view.unmatched.get(month) and not view.supplements.get(month)
    assert view.payment(DESK, month) == view.payment(OTHER, month) == "/"


def test_uncertain_history_keeps_sheet_until_verified_and_never_enters_review(tmp_path):
    month = HISTORY[-1]
    row = replace(OTHER, history=dict.fromkeys(HISTORY, "未付"))
    issue = "跨月账单与订单支付状态不一致"
    disputed = replace(PAID, issue=issue)
    current = replace(disputed, id="12")
    ledger = Ledger([row]).synced(CUTOVER, [current], {"related_bills": {month: [disputed]}})
    ledger.save(tmp_path / "payment.json")

    # 同样的异常，十一月保留原值，十二月仍进入冲突核对。
    saved = Ledger.load(tmp_path / "payment.json")
    view = CollectionView(saved)
    assert saved.bills_for(month) == [disputed] and not view.supplements
    assert view.unmatched == {CUTOVER: [current]} and view.reasons == {current.id: issue}
    assert view.conflicts == {(row.row, CUTOVER): [current]}
    assert view.payment(row, month) == "未付" and view.payment(row, CUTOVER) == "待核对"
    assert not view.groups(month, pay_state="待核对")[0]

    # 相同 ID 的明细后来得到确认，可以修正历史结果，原表不动。
    corrected = saved.synced(CUTOVER, [current], {"related_bills": {month: [PAID]}})
    view = CollectionView(corrected)
    assert view.payment(row, month) == "已付" and view.supplements[month] == [PAID]
    assert view.unmatched == {CUTOVER: [current]} and row.history[month] == "未付"


def test_ledger_code_does_not_fill_missing_device_contract():
    rows = [DESK, replace(OTHER, code=DESK.code)]
    meta = equipment(("A", DESK.no), ("", OTHER.no))
    meta["contracts"] = {"1": {"contractNo": "A", "startTime": "2026-01-01"}}
    view = CollectionView(Ledger(rows).synced(CUTOVER, [DUE], meta))
    assert view.unmatched[CUTOVER] == [DUE]
    assert view.table_fields(DESK)["contract_no"] == "A"
    assert view.table_fields(rows[1])["contract_no"] == ""
    assert view.table_fields(rows[1])["contract_start"] == ""
    assert rows[1].code == "A"


def test_more_bound_devices_than_charges_prevents_single_row_fallback():
    pair = equipment(("B", DESK.no), ("B", OTHER.no))
    view = CollectionView(Ledger([DESK, OTHER]).synced(CUTOVER, [PAID], pair))
    assert view.unmatched[CUTOVER] == [PAID]
    assert view.ambiguous == {(2, CUTOVER), (3, CUTOVER)}
    assert not view.matches
    # 清单只剩一张空闲桌时也不能用球房名消除接口里的超额绑定。
    single = CollectionView(Ledger([replace(DESK, code="")]).synced(CUTOVER, [PAID], pair))
    assert single.unmatched[CUTOVER] == [PAID] and not single.matches


def test_reimport_follows_the_desk_instead_of_the_sheet_row(tmp_path, formal_meta):
    second = replace(OTHER, club="乙", venue="02")
    ledger = Ledger([DESK, second]).synced(CUTOVER, [DUE], formal_meta(DUE)).with_manual_link("1", [2])
    moved = replace(DESK, row=3, no=DESK.no.lower())
    path = tmp_path / "ledger.json"
    ledger.imported([replace(second, row=2), moved]).save(path)
    loaded = Ledger.load(path)
    assert ledger.manual_links == {"1": [2]}
    assert loaded.manual_links == {"1": [3]}
    assert CollectionView(loaded).groups(CUTOVER)[2] == [[moved]]


@pytest.mark.parametrize("rows", [
    [DESK], [DESK, replace(OTHER, club="乙")], [DESK, replace(OTHER, code="C")],
    [DESK, OTHER, replace(OTHER, row=4)],
])
def test_reimport_needs_a_unique_match_for_every_manual_row(rows, tmp_path):
    pair = replace(DUE, count=2, pay_count=2)
    ledger = Ledger([DESK, OTHER]).synced(CUTOVER, [pair]).with_manual_link("1", [2, 3])
    path = tmp_path / "ledger.json"
    ledger.imported(rows).save(path)
    loaded = Ledger.load(path)
    model = CollectionView(loaded)
    assert loaded.manual_links == {"1": []}
    assert model.unmatched[CUTOVER] == [pair]
    assert not model.matches and not model.groups(CUTOVER)[2]
    assert CollectionView(loaded.with_manual_link("1", [2])).manual_matched == {(2, CUTOVER)}


def test_pending_manual_link_without_verified_binding_stays_pending():
    ledger = Ledger([DESK, replace(DESK, row=3)]).synced(CUTOVER, [DUE]).with_manual_link("1", [2])
    pending = ledger.imported([DESK]).imported([DESK])
    assert pending.manual_links == {"1": []}
    assert CollectionView(pending).unmatched[CUTOVER] == [DUE]
    assert CollectionView(pending.with_manual_link("1", [])).strict_matched == {(2, CUTOVER)}


def _bound_to(target, rows=(DESK, OTHER)):
    roster = [{"name": row.no, "id": str(row.row + 100), "roomName": row.club, "roomCode": row.venue,
               "status": 0, "feeStatus": 40} for row in rows]
    return {"roster": roster, "equipments": [
        {"contractNo": DUE.contract, "tableNo": target.no, "clubName": target.club},
    ]}


def test_contract_audit_survives_storage_and_only_blocks_affected_period(tmp_path, formal_meta, monkeypatch):
    from core.payment_year import PaymentYear
    from database import backend, payment_codec

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    first = formal_meta(DUE, **_bound_to(DESK, (DESK,)))
    first["contracts"]["A"].update(equipmentNum="3", payNum="3")
    clean = formal_meta(DUE, **_bound_to(DESK, (DESK,)))
    clean["contracts"]["A"].update(equipmentNum="1", payNum="1")
    dec = Ledger([DESK]).synced(CUTOVER, [DUE], first)
    later = dec.synced("2027-01", [replace(DUE, id="3")], clean)
    path = tmp_path / "ledger.json"
    later.save(path)

    # 两种存储都要保留原账期的台数差异，年度催款和月度催款按同一范围暂停。
    meta = json.loads(json.dumps(payment_codec.pack_meta(later)))
    for saved in (Ledger.load(path), payment_codec.decode(meta, payment_codec.encode(later))):
        view = CollectionView(saved)
        assert view.payment(DESK, CUTOVER) == "未付" and not view.eligible(DESK, CUTOVER)
        assert view.contract_alerts[DESK.row, CUTOVER][0].equipment_count == 3
        assert not PaymentYear(view, "2026").due_months(DESK)
        assert PaymentYear(view, "2027").due_months(DESK) == ["2027-01"]
        fixed = saved.synced(CUTOVER, [DUE], clean)
        assert CollectionView(fixed).eligible(DESK, CUTOVER)
        assert len(fixed.table_meta["contract_sources"]) == 1


def test_legacy_monthly_roster_is_preserved_on_refresh(formal_meta):
    old = formal_meta(DUE, **_bound_to(DESK, (DESK,)))
    old["contracts"]["A"].update(equipmentNum="1", payNum="1")
    ledger = Ledger([DESK]).synced(CUTOVER, [DUE], old)
    ledger.table_meta.pop("contract_sources")
    changed = ledger.with_roster([dict(old["roster"][0], feeStatus=50)])
    assert not CollectionView(changed).contract_issues[CUTOVER]
    assert changed.contract_sources()[CUTOVER]["roster"][0]["feeStatus"] == 40

    # 旧缓存有多个月份时，最近一份资料不能代替每个月的合同快照。
    legacy = ledger.synced("2027-01", [replace(DUE, id="3")], old)
    legacy.table_meta.pop("contract_sources")
    assert not CollectionView(legacy).contract_issues
    renewed = legacy.synced("2027-01", [replace(DUE, id="3")], old)
    assert set(CollectionView(renewed).contract_issues) == {"2027-01"}


@pytest.mark.parametrize("state", ["0", "1"])
def test_verified_rebinding_overrides_current_manual_link_but_keeps_historical_payment(state, tmp_path, formal_meta):
    bill = replace(DUE, state=state)
    historical = replace(DUE, id="past", state="1")
    initial = _bound_to(DESK)
    initial["related_bills"] = {HISTORY[-1]: [historical]}
    original = Ledger([DESK, OTHER]).synced(CUTOVER, [bill], initial)
    linked = original.with_manual_link(bill.id, [DESK.row]).with_manual_link(historical.id, [DESK.row])
    corrected = linked.synced(CUTOVER, [bill], formal_meta(bill, **_bound_to(OTHER)))
    path = tmp_path / "rebound.json"
    corrected.save(path)

    # 合同由 A 桌改绑到 B 桌，历史补缴仍归 A 桌，两笔人工记录都能回查。
    for ledger in (corrected, Ledger.load(path)):
        assert ledger.bindings == [DESK, OTHER]
        assert ledger.manual_links == {bill.id: [DESK.row], historical.id: [DESK.row]}
        view = CollectionView(ledger)
        assert not view.unmatched[CUTOVER]
        assert view.matches == {(DESK.row, HISTORY[-1]): historical, (OTHER.row, CUTOVER): bill}
        assert view.manual_matched == {(DESK.row, HISTORY[-1])}
        assert view.bridge_matched == view.strict_matched == {(OTHER.row, CUTOVER)}
        assert view.payment(DESK, HISTORY[-1]) == "已付"
        assert view.payment(OTHER, CUTOVER) == bill.payment
        assert not view.eligible(DESK, CUTOVER)
        assert view.groups(CUTOVER)[2] == ([[OTHER]] if state == "0" else [])


@pytest.mark.parametrize("problem", ["no_fee", "missing_count", "different_desk", "duplicate_contract", "two_bills"])
def test_unverified_or_ambiguous_rebinding_does_not_revive_invalid_manual_link(problem):
    source = _bound_to(OTHER)
    bills = [DUE]
    if problem == "no_fee":
        source["roster"][1].pop("feeStatus")
    elif problem == "missing_count":
        bills = [replace(DUE, pay_count=None)]
    elif problem == "different_desk":
        bills = [replace(DUE, no=DESK.no)]
    elif problem == "duplicate_contract":
        source["equipments"].append({**source["equipments"][0], "contractNo": PAID.contract})
    else:
        bills.append(replace(DUE, id="next", order="12"))
    links = {bill.id: [] for bill in bills}
    ledger = Ledger([DESK, OTHER], manual_links=links).synced(CUTOVER, bills, source)
    model = CollectionView(ledger)
    assert ledger.manual_links == links and model.unmatched[CUTOVER] == bills
    assert not model.matches and not model.groups(CUTOVER)[2]


@pytest.mark.parametrize("manual", [False, True])
def test_cross_venue_rebinding_does_not_silently_transfer_a_payment(manual):
    other_site = replace(OTHER, venue="02")
    rows = [DESK, other_site]
    paid = replace(DUE, state="1")
    previous = Ledger(rows).synced(CUTOVER, [paid], _bound_to(DESK, rows))
    if manual:
        previous = previous.with_manual_link(paid.id, [DESK.row])
    changed = previous.synced(CUTOVER, [paid], _bound_to(other_site, rows))
    view = CollectionView(changed)
    assert changed.manual_links == previous.manual_links
    assert view.unmatched[CUTOVER] == [paid] and "场地不一致" in view.reasons[paid.id]
    assert view.payment(other_site, CUTOVER) != "已付"
    assert (other_site.row, CUTOVER) not in view.matches


@pytest.mark.parametrize("bills", [[DUE, PAID], [PAID, DUE]])
def test_rebinding_does_not_take_another_bills_manual_desk(bills):
    original = Ledger([DESK, OTHER]).synced(CUTOVER, bills, _bound_to(DESK))
    linked = original.with_manual_link(DUE.id, [DESK.row]).with_manual_link(PAID.id, [OTHER.row])
    changed = linked.synced(CUTOVER, bills, _bound_to(OTHER))
    view = CollectionView(changed)
    assert changed.manual_links == {DUE.id: [DESK.row], PAID.id: [OTHER.row]}
    assert view.unmatched[CUTOVER] == bills
    assert not view.matches and not view.groups(CUTOVER)[2]


def test_manual_ownership_is_exclusive_within_one_month():
    ledger = Ledger([DESK, OTHER]).synced(CUTOVER, [DUE, PAID]).with_manual_link("1", [2])
    with pytest.raises(ValueError, match="人工归属"):
        ledger.with_manual_link("2", [2, 3])
    with pytest.raises(ValueError, match="不存在"):
        ledger.with_manual_link("1", [2, 99])
    assert ledger.manual_links == {"1": [2]}
    assert ledger.with_manual_link("1", []).with_manual_link("2", [2]).manual_links == {"2": [2]}

    # 下月的账单仍能归属到这张桌。
    next_bill = replace(PAID, id="3")
    view = CollectionView(ledger.synced("2027-01", [next_bill]).with_manual_link("3", [2]))
    assert view.matches[2, CUTOVER] == DUE
    assert view.matches[2, "2027-01"] == next_bill


@pytest.mark.parametrize("bills", [[DUE, PAID], [PAID, DUE]])
def test_conflicting_manual_links_in_old_cache_do_not_overwrite_each_other(bills, tmp_path):
    ledger = Ledger([DESK, OTHER], {CUTOVER: bills}, manual_links={"1": [2, 3], "2": [3]})
    path = tmp_path / "ledger.json"
    ledger.save(path)
    view = CollectionView(Ledger.load(path))
    assert view.unmatched[CUTOVER] == bills
    assert view.ambiguous == {(2, CUTOVER), (3, CUTOVER)}
    assert not view.matches and not view.trial_flags
    assert view.groups(CUTOVER)[2:] == ([], [])


@pytest.mark.parametrize("bills", [[DUE, PAID], [PAID, DUE]])
def test_partial_contract_conflict_blocks_the_whole_bill(bills):
    rows = [DESK, replace(OTHER, code="A、B")]
    view = CollectionView(Ledger(rows).synced(CUTOVER, bills))
    assert view.unmatched[CUTOVER] == bills
    assert all(view.payment(row, CUTOVER) == "待核对" for row in rows)
    assert not view.matches and not view.strict_matched
    assert view.groups(CUTOVER)[2:] == ([], [])


def test_club_fallback_respects_the_explicit_table_number():
    bill = replace(PAID, no=OTHER.no.lower())
    view = CollectionView(Ledger([DESK]).synced(CUTOVER, [bill]))
    assert view.unmatched[CUTOVER] == [bill]
    assert not view.matches and not view.groups(CUTOVER)[3]
    target = replace(OTHER, code="")
    hit = CollectionView(Ledger([DESK, target]).synced(CUTOVER, [bill]))
    assert hit.club_matched == {(3, CUTOVER)}
    assert hit.groups(CUTOVER)[3] == [target]


@pytest.mark.parametrize("legacy", [True, False])
def test_monthly_equipment_snapshot_survives_a_new_binding_and_cache_reload(legacy, tmp_path):
    first, second = replace(DESK, code=""), replace(OTHER, code="")
    ledger = Ledger([first, second]).synced(CUTOVER, [PAID], equipment(("B", first.no)))
    path = tmp_path / "ledger.json"
    if legacy:
        data = asdict(ledger)
        data.pop("bridge_by_month", None)
        path.write_text(json.dumps(data), encoding="utf-8")
    else:
        ledger.save(path)
    changed = Ledger.load(path).synced("2027-01", [replace(PAID, id="3")], equipment(("B", second.no)))
    changed.save(path)
    view = CollectionView(Ledger.load(path))
    assert view.bridge_matched == {(2, CUTOVER), (3, "2027-01")}
    assert view.paid == {2: [CUTOVER], 3: ["2027-01"]}
    assert view.groups(CUTOVER)[3] == [first, second]


@pytest.mark.parametrize("bills", [[DUE, PAID], [PAID, DUE]])
def test_conflicting_equipment_claims_are_independent_of_api_order(bills):
    rows = [replace(DESK, code=""), replace(OTHER, code="")]
    meta = equipment(("A", DESK.no), ("B", DESK.no))
    view = CollectionView(Ledger(rows).synced(CUTOVER, bills, meta))
    assert view.unmatched[CUTOVER] == bills
    assert view.payment(rows[0], CUTOVER) == "待核对"
    assert not view.matches and not view.groups(CUTOVER)[3]


@pytest.mark.parametrize("manual", [False, True])
def test_claimed_equipment_does_not_redirect_payment_to_a_different_free_desk(manual):
    free = replace(OTHER, code="")
    ledger = Ledger([DESK, free]).synced(CUTOVER, [DUE, PAID], equipment(("B", DESK.no)))
    if manual:
        ledger = ledger.with_manual_link(DUE.id, [DESK.row])
    view = CollectionView(ledger)
    assert view.unmatched[CUTOVER] == [PAID]
    assert view.matches == {(2, CUTOVER): DUE}
    assert not view.groups(CUTOVER)[3]
