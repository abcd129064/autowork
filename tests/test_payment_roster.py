"""逐桌统计按账期切换数据源，清单差异不能把历史付款带到其他球房。"""
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger


def history(number, no, club="甲球房", venue="01", code=""):
    return Binding(number, club, venue, no, code, "小陈", "月收", "生效中", "普通",
                   {month: "未付" for month in HISTORY})


def desk(number, no, club="甲球房", venue="01", **extra):
    return {"id": str(number), "name": no, "roomName": club, "roomCode": venue, **extra}


def bill(number, code, state="0"):
    return Bill(str(number), code, "甲球房", "", 1, state, False, "350", "100")


def test_edit_remark_keeps_renumbering_and_new_device_notes_through_sync(tmp_path):
    from database.payment_codec import decode, encode, pack_meta

    old = history(2, "293-11", venue="293")
    devices = [desk(n, f"293-{n}", venue="293", status="0") for n in (12, 13)]
    early = CollectionView(Ledger([old])).with_remark(old, "改号前已核对")
    paired = CollectionView(early.with_roster(devices).renumbered(2, 12))
    assert paired.remark(paired.current[0]) == "改号前已核对"
    view = CollectionView(Ledger([old]).with_roster(devices).renumbered(2, 12))
    first, added = view.current
    assert view.remark(first) == "293-11 改为 293-12"
    view = CollectionView(view.with_remark(first, "原桌已改号"))
    ledger = view.with_remark(added, "新增桌台")
    refreshed = ledger.synced(CUTOVER, [], {"roster": devices}).imported([replace(old, row=20)])
    refreshed.save(tmp_path / "ledger.json")
    saved = Ledger.load(tmp_path / "ledger.json")
    view = CollectionView(decode(pack_meta(saved), encode(saved)))
    first, added = view.current
    assert first.previous_no == old.no and first.remark == "293-11 改为 293-12"
    assert view.remark(first) == "原桌已改号" and view.remark(added) == "新增桌台"
    assert not view.can_edit_history(added, HISTORY[-1])

    # 清空显示内容不删除改号依据，同号换机不带走之前设备的备注。
    ledger = view.with_remark(first, "")
    updated = CollectionView(ledger.with_roster([devices[0], dict(devices[1], id="16")]))
    assert [updated.remark(r) for r in updated.current] == ["", ""]
    assert updated.current[0].previous_no == old.no


def test_cancelled_table_overrides_cached_dues_until_confirmed_new_contract(tmp_path):
    from core.payment_year import PaymentYear
    from database.payment_codec import decode, encode, pack_meta

    # 先缓存未来月份，再从较早账期拿到退单信息。日期之前的欠款、实付和退款都保留。
    row = history(2, "62-08", venue="62", code="C")
    desk_info = desk(8, row.no, venue="62", status="0")
    ledger = Ledger([row]).with_roster([desk_info])
    for i, m in enumerate([CUTOVER, "2027-01", "2027-02", "2027-03", "2027-06"]):
        entry = replace(bill(i + 1, "C", "1" if i in (2, 3) else "0"), refund=i == 3)
        ledger = ledger.synced(m, [entry])
    cancelled = dict(desk_info, status="2", cancelOrderDate="2027-01-10 11:30:00")
    refreshed = ledger.synced_window({CUTOVER: [bill(1, "C")], "2027-01": [], "2027-02": []},
                                     {"roster": [cancelled]})
    assert refreshed.table_meta["kept_months"] == ["2027-01", "2027-02"]
    assert refreshed.snapshots["2027-06"] == ledger.snapshots["2027-06"]
    assert CollectionView(ledger).payment(row, "2027-06") == "未付"
    view = CollectionView(decode(pack_meta(refreshed), encode(refreshed)))
    assert [view.payment(row, m) for m in (CUTOVER, "2027-01", "2027-02", "2027-03", "2027-06", "2027-07")] == [
        "未付", "退单", "已付", "退款待核", "退单", "退单"]
    assert not view.groups("2027-06")[1] and not view.groups("2027-06")[2]
    assert view.matches[row.row, "2027-06"].payment == "未付"
    assert not PaymentYear(view, "2027").unpaid_months(row)
    assert not PaymentYear(view, "2027").due_months(row)

    # 清单恢复在用不等于重新起租，其他桌的正式合同也不能重启这桌。
    reactivated = refreshed.with_roster([desk_info])
    assert CollectionView(reactivated).payment(row, "2027-06") == "退单"
    other = {"roster": [desk_info], "contracts": {"2": dict(contractNo="NEW", clubName=row.club,
             startTime="2027-05-01", contractState="EFFECTIVE")},
             "equipments": [dict(tableNo="62-07", clubName=row.club, contractId=2)]}
    assert CollectionView(reactivated.synced("2027-05", [], other)).payment(row, "2027-06") == "退单"
    current = dict(other, equipments=[dict(tableNo=row.no, clubName=row.club, contractId=2)])
    resumed = reactivated.synced("2027-05", [bill(9, "NEW")], current)
    resumed.save(tmp_path / "cache.json")
    view = CollectionView(Ledger.load(tmp_path / "cache.json"))
    assert view.payment(row, "2027-04") == "退单" and view.payment(row, "2027-05") == "未付"
    assert view.payment(row, "2027-02") == "已付"
    replacement = refreshed.with_roster([dict(desk_info, id="55")])
    assert not CollectionView(replacement).cancellation_date(row, "2027-06")


def test_same_club_cancellation_only_applies_to_the_returned_device(formal_meta):
    rows = [history(i, f"62-0{i}", venue="62", code="C") for i in (7, 8)]
    devices = [desk(7, "62-07", venue="62", status="0"),
               desk(8, "62-08", venue="62", status="2", cancelOrderDate="2026-12-31")]
    old = Ledger(rows).synced("2027-01", [replace(bill(1, "C"), count=2)], formal_meta(rows[0]))
    updated = old.with_roster(devices)
    view = CollectionView(updated)
    assert [view.payment(row, "2027-01") for row in rows] == ["未付", "退单"]
    assert view.groups("2027-01")[2] == [rows[:1]]
    assert view.payment(rows[1], HISTORY[-1]) == "未付"
    assert view.payment(rows[1], CUTOVER) == "退单"


def trial_meta():
    code = "20261117002"
    return {
        "roster": [desk(i, f"31-0{i}", venue="31", status="0") for i in (5, 6)],
        "equipments": [dict(tableNo=f"31-0{i}", clubName="甲球房", contractNo=code) for i in (5, 6)],
        "trial_contracts": {"1": dict(contractNo=code, clubName="甲球房", startTime="2026-11-17",
                                      endTime="2026-12-17", contractState="EXPIRED")},
        "contracts": {},
    }


@pytest.mark.parametrize("payment, expected", [("0", "未付"), ("1", "已付")])
def test_trial_survives_expiry_until_each_device_converts_or_is_removed(tmp_path, payment, expected):
    from core.payment_year import PaymentYear
    from database.payment_codec import decode, encode, pack_meta

    # 过期后接口不再返回这笔试用合同，设备也可能暂时解绑。
    meta = trial_meta()
    rows = [replace(history(i, f"31-0{i}", venue="31", code="F" if i == 5 else ""), mode="试用",
                    history=dict.fromkeys(HISTORY, "试用")) for i in (5, 6)]
    original = Ledger(rows).synced(CUTOVER, [], meta)
    empty = dict(meta, trial_contracts={}, equipments=[dict(eq, contractNo="") for eq in meta["equipments"]])
    extended = original.synced("2027-01", [], empty)
    extended.save(tmp_path / "trial.json")
    saved = Ledger.load(tmp_path / "trial.json")
    model = CollectionView(saved)
    for row in rows:
        assert model.trial(row) and model.trial_source(row) == "试用合同"
        assert model.table_fields(row)["contract_no"] == "20261117002"
        assert model.payment(row, "2027-01") == "试用" and model.payment(row, "2027-02") == "待同步"
    assert model.groups("2027-01")[1:3] == ([], [])

    # 只将 31-05 绑定到正式合同，另一桌保留试用。转正后没出账单也不能催款。
    formal = dict(contractNo="F", clubName="甲球房", startTime="2027-02-01", contractState="EFFECTIVE")
    converted = dict(empty, contracts={"1": formal}, equipments=[
        dict(empty["equipments"][0], contractId="1", contractNo="F"), empty["equipments"][1]])
    pending = saved.synced("2027-02", [], converted)
    view = CollectionView(pending)
    assert view.payment(rows[0], "2027-02") == "待核对" and not view.groups("2027-02")[2]
    settled = pending.synced("2027-02", [bill(1, "F", payment)], converted)
    view = CollectionView(decode(pack_meta(settled), encode(settled)))
    assert view.payment(rows[0], "2027-02") == expected and not view.trial(rows[0])
    assert view.payment(rows[1], "2027-02") == "试用" and view.trial(rows[1])
    assert all(view.payment(row, m) == "试用" for row in rows for m in (HISTORY[-1], CUTOVER, "2027-01"))
    assert not PaymentYear(view, "2027").due_months(rows[1])
    assert not any(e["until"] for e in original.table_meta["trial_bindings"])

    removed = dict(converted, roster=[meta["roster"][0],
                                     dict(meta["roster"][1], status="2", cancelOrderDate="2027-03-11")])
    view = CollectionView(settled.synced("2027-03", [], removed))
    assert view.payment(rows[1], "2027-02") == "试用"
    assert view.payment(rows[1], "2027-03") == "退单" and not view.trial(rows[1])
    assert not view.groups("2027-03")[2]


def test_trial_cannot_be_assigned_by_club_or_pass_to_a_replacement_device():
    meta = trial_meta()
    other = dict(contractNo="F", clubName="甲球房", startTime="2026-11-01", contractState="EFFECTIVE")
    meta["contracts"] = {"1": other}
    ledger = Ledger([]).synced(CUTOVER, [replace(bill(1, "F"), count=2)], meta)
    model = CollectionView(ledger)
    assert not model.matches and [model.payment(r, CUTOVER) for r in model.current] == ["试用", "试用"]
    assert model.groups(CUTOVER)[1:3] == ([], [])

    # 同号换机不沿用旧设备合同，另一个球房的同号合同也不能匹配。
    changed = dict(meta, roster=[dict(meta["roster"][0], id="7"), meta["roster"][1]],
                   trial_contracts={"1": dict(meta["trial_contracts"]["1"], clubName="乙球房")})
    updated = CollectionView(ledger.synced("2027-01", [], changed))
    assert not updated.trial_contract(updated.current[0], "2027-01")
    assert updated.trial_contract(updated.current[1], "2027-01")


def test_unbound_formal_bill_only_suggests_trial_desks_for_its_period():
    meta = trial_meta()
    meta["contracts"] = {"9": dict(contractNo="F", clubName="甲球房", equipmentNum="2",
                                  contractState="EFFECTIVE", startTime="2026-12-01")}
    due = replace(bill(1, "F"), count=2, pay_count=2)
    ledger = Ledger().synced(CUTOVER, [due], meta)
    view = CollectionView(ledger)
    assert "正式合同未绑定球桌" in view.reasons[due.id] and "疑似试用转正" in view.reasons[due.id]
    assert view.trial_reviews == {(r.row, CUTOVER): [due] for r in view.current}
    assert view.unmatched[CUTOVER] == [due] and not view.conflicts and not view.matches
    assert view.groups(CUTOVER, pay_state="试用")[0] == view.current
    assert not view.groups(CUTOVER, pay_state="待核对")[0] and view.groups(CUTOVER)[1:3] == ([], [])

    # 只解绑不会删除试用历史，但不能依据历史记录继续提示当月仍有绑定。
    empty = dict(meta, equipments=[dict(tableNo="99-01", clubName="乙球房", contractNo="OTHER")])
    unlinked = CollectionView(ledger.synced("2027-01", [replace(due, id="2")], empty))
    assert unlinked.trial_reviews == view.trial_reviews
    assert all(unlinked.payment(r, "2027-01") == "试用" for r in unlinked.current)

    # 转正月和原月更正重同步后都应按实际绑定匹配。
    converted = dict(meta, contracts={"9": dict(meta["contracts"]["9"], startTime="2027-01-01")},
                     equipments=[dict(eq, contractNo="F", contractId="9") for eq in meta["equipments"]])
    later = CollectionView(ledger.synced("2027-01", [replace(due, id="2")], converted))
    assert all(later.payment(r, "2027-01") == "未付" for r in later.current)
    assert not any(m == "2027-01" for _, m in later.trial_reviews)
    corrected = CollectionView(ledger.synced(CUTOVER, [due], dict(converted, contracts=meta["contracts"])))
    assert not corrected.trial_reviews and not corrected.unmatched[CUTOVER]


@pytest.mark.parametrize("problem", ["gift", "other_club", "trial_bill", "future", "expired",
                                     "duplicate", "reserved", "no_binding_snapshot"])
def test_trial_review_needs_a_current_binding_and_an_unclaimed_desk(problem):
    meta = trial_meta()
    active = dict(contractNo="F", clubName="甲球房", contractState="EFFECTIVE", startTime="2026-12-01")
    meta["contracts"] = {"9": active}
    due = replace(bill(1, "F"), pay_count=1)
    initial = Ledger().synced(CUTOVER, [], meta)
    bills = [due]
    if problem == "gift":
        for device in meta["roster"]:
            device["feeStatus"] = 50
    elif problem == "other_club":
        active["clubName"] = "乙球房"
    elif problem == "trial_bill":
        bills = [replace(due, trial=True)]
    elif problem == "future":
        active["startTime"] = "2027-01-01"
    elif problem == "expired":
        active["contractState"] = "EXPIRED"
    elif problem == "duplicate":
        meta["contracts"]["10"] = dict(active)
    elif problem == "reserved":
        bills.append(replace(bill(2, "20261117002", "1"), count=2, pay_count=2))
    elif problem == "no_binding_snapshot":
        meta["equipments"] = []
    view = CollectionView(initial.synced(CUTOVER, bills, meta))
    assert bills[0] in view.unmatched[CUTOVER]
    assert not view.trial_reviews and "疑似试用转正" not in view.reasons[due.id]


def test_trial_unpaid_flag_and_advance_bill_do_not_start_collection():
    meta = trial_meta()
    code = meta["trial_contracts"]["1"]["contractNo"]
    rows = [history(i, f"31-0{i}", venue="31", code="F" if i == 5 else "") for i in (5, 6)]
    # 试用合同上的未付账单即使没有标记 isTrial，也不能当作正式欠款。
    ledger = Ledger(rows).synced(CUTOVER, [replace(bill(1, code), count=2)], meta)
    view = CollectionView(ledger)
    assert all(view.payment(r, CUTOVER) == "试用" for r in rows)
    assert not view.groups(CUTOVER)[1]

    formal = dict(contractNo="F", clubName="甲球房", startTime="2027-02-01", contractState="EFFECTIVE")
    advance = dict(meta, contracts={"1": formal}, equipments=[
        dict(meta["equipments"][0], contractNo="F", contractId="1"), meta["equipments"][1]])
    view = CollectionView(ledger.synced("2027-01", [bill(2, "F")], advance))
    assert view.payment(rows[0], "2027-01") == "试用" and not view.groups("2027-01")[2]


def test_paid_bill_during_trial_stays_available_for_review():
    from core.payment_year import PaymentYear

    meta = trial_meta()
    code = meta["trial_contracts"]["1"]["contractNo"]
    receipt = replace(bill(1, code, "1"), count=2, payable="700")
    view = CollectionView(Ledger([]).synced(CUTOVER, [receipt], meta))
    assert all(view.payment(r, CUTOVER) == "试用" and view.paid[r.row] == [CUTOVER] for r in view.current)
    assert view.groups(CUTOVER)[1:] == ([], [], view.current)
    assert PaymentYear(view, "2026").groups()[1:] == ([], [], view.current)
    refunded = CollectionView(Ledger([]).synced(CUTOVER, [replace(receipt, refund=True)], meta))
    assert all(refunded.payment(r, CUTOVER) == "退款待核" for r in refunded.current)
    assert not refunded.groups(CUTOVER)[3]


def test_retired_trial_does_not_resume_when_dates_are_missing():
    meta = trial_meta()
    meta["roster"][0]["status"] = "2"
    retired = replace(history(6, "31-06", venue="31"), state="拆除")
    view = CollectionView(Ledger([retired]).synced(CUTOVER, [], meta))
    assert [view.payment(r, CUTOVER) for r in view.current] == ["退单", "退单"]
    assert not any(view.trial(r) for r in view.current)


def test_missing_or_ambiguous_contract_keeps_unpaid_out_of_reminders():
    from core.payment_year import PaymentYear

    # 旧快照、仅试用合同和同号冲突都不能证明正式合同已起租。
    row = history(2, "31-05", venue="31", code="F")
    formal = dict(contractNo="F", clubName=row.club, startTime="2026-11-01", contractState="EFFECTIVE")
    for meta in ({}, {"contracts": {}}, {"trial_contracts": {"1": formal}},
                 {"contracts": {"1": formal, "2": formal}},
                 {"contracts": {"1": formal}, "trial_contracts": {"2": formal}},
                 {"contracts": {"1": dict(formal, startTime="2026-02-30")}}):
        model = CollectionView(Ledger([row], {CUTOVER: [bill(1, "F")]}, table_meta=meta))
        for month in (HISTORY[-1], CUTOVER):
            assert model.groups(month)[1:3] == ([row], [])
        year = PaymentYear(model, "2026")
        assert year.unpaid_months(row) == [*HISTORY, CUTOVER]
        assert not year.groups()[2] and not year.due_months(row)


def test_history_and_current_bill_require_their_own_formal_contract():
    from core.payment_year import PaymentYear

    # 当期换签后的合同不能为历史台账补起租日，即使两份合同属于同一家球房。
    row = history(2, "31-05", venue="31", code="OLD")
    current = dict(contractNo="NEW", clubName=row.club, startTime="2026-01-01")
    old = dict(current, contractNo="OLD", startTime="2026-11-10")
    ledger = Ledger([row], {CUTOVER: [bill(1, "NEW")]}, manual_links={"1": [row.row]})
    for contracts, expected in [({"1": current}, [CUTOVER]), ({"2": old}, ["2026-11"]),
                                ({"1": current, "2": old}, ["2026-11", CUTOVER])]:
        model = CollectionView(replace(ledger, table_meta={"contracts": contracts}))
        assert PaymentYear(model, "2026").due_months(row) == expected
        assert [m for m in (*HISTORY, CUTOVER) if model.groups(m)[2]] == expected


def test_reminder_requires_formal_start_and_unpaid_bill(monkeypatch):
    from datetime import date
    from core import payment_ledger
    from core.payment_year import PaymentYear

    class Today(date):
        @classmethod
        def today(cls):
            return cls(2027, 1, 14)

    monkeypatch.setattr(payment_ledger, "date", Today)
    row = history(2, "31-05", venue="31", code="F")
    formal = dict(contractNo="F", clubName=row.club, contractState="EFFECTIVE", startTime="2027-01-14")
    for info, due in [(formal, True), (dict(formal, startTime="2027-01-15"), False),
                      (dict(formal, startTime=""), False), (dict(formal, contractState="EXPIRED"), False),
                      (dict(formal, contractNo="OTHER"), False), (dict(formal, clubName="乙球房"), False)]:
        meta = {"contracts": {"42": info}, "trial_contracts": {}}
        ledger = Ledger([row]).synced(CUTOVER, [bill(1, "F")], meta)
        ledger = ledger.synced("2027-01", [bill(2, "F")], meta).synced("2027-02", [bill(3, "F", "1")], meta)
        view = CollectionView(ledger)
        assert not view.eligible(row, CUTOVER) and not view.eligible(row, "2027-02")
        assert view.groups("2027-01")[2] == ([[row]] if due else [])
        assert list(PaymentYear(view, "2027").due_months(row)) == (["2027-01"] if due else [])


def test_current_only_desks_stay_in_current_rows_without_becoming_differences(formal_meta):
    rows = [history(2, "A", code="A"), history(3, "B"), history(4, "C"),
            history(5, "D"), history(6, "D")]
    devices = [desk(11, "a"), desk(12, "B", "乙球房", "02"), desk(13, "D"),
               desk(14, "D", status="2"), desk(15, "E", tableType="2"), desk(16, "F")]
    original = Ledger(rows).synced(CUTOVER, [bill(1, "A")], formal_meta(rows[0]))
    view = CollectionView(original.with_roster(devices))
    assert view.groups(HISTORY[-1]) == CollectionView(original).groups(HISTORY[-1])
    assert len(view.groups(CUTOVER)[0]) == len(devices)
    assert Counter(d.kind for d in view.differences) == {
        "仅历史台账": 1, "场地不符": 1, "重复桌号": 2}
    assert not {-15, -16}.intersection(view.roster.flags)
    assert [r.no for r in view.current if r.state == "未录台账"] == ["E", "F"]
    assert {view.device(r)["id"] for r in view.groups(CUTOVER, "D")[0]} == {"13", "14"}
    assert view.payment(rows[2], CUTOVER) == "/"
    assert view.payment(view.current[1], HISTORY[-1]) == "/"
    assert view.groups(CUTOVER)[2] == [[rows[0]]]
    assert all(not view.eligible(row, CUTOVER) for row in view.current if row.row < 0)
    assert view.groups(CUTOVER, "乙球房")[0][0].venue == "02"


def test_managed_only_table_uses_bill_evidence_and_keeps_history_empty(tmp_path):
    row = history(2, "A", code="one")
    devices = [desk(10, "A"), desk(11, "B", sales="小李", code="not-a-contract")]
    meta = {"roster": devices, "equipments": [{"tableNo": "B", "contractNo": "two", "clubName": "甲球房"}]}
    paid = replace(bill(2, "two", "1"), trial=True)
    ledger = Ledger([row]).synced(CUTOVER, [bill(1, "one"), paid], meta)
    model = CollectionView(ledger)
    added = next(r for r in model.current if r.no == "B")
    assert not model.differences and not model.roster.flags
    assert not added.code and added.owner == "小李"
    assert model.paid[added.row] == [CUTOVER] and model.groups(CUTOVER)[3] == [added]
    assert model.payment(added, HISTORY[-1]) == "/"
    linked = ledger.with_manual_link(paid.id, [added.row])
    linked.save(tmp_path / "cache.json")
    loaded = Ledger.load(tmp_path / "cache.json")
    assert (added.row, CUTOVER) in CollectionView(loaded).manual_matched
    reimported = loaded.imported([row, history(9, "B")])
    assert reimported.manual_links[paid.id] == [9]
    moved = loaded.with_roster([devices[0], desk(11, "B", "另一家", "02")])
    assert moved.manual_links[paid.id] == []
    assert CollectionView(moved).unmatched[CUTOVER] == [paid]


def test_new_installations_only_report_incomplete_sites_and_duplicate_numbers():
    devices = [desk(10, "A"), desk(11, "B", venue=""), desk(12, "C"), desk(13, "c")]
    view = CollectionView(Ledger().with_roster(devices))
    assert len(view.current) == 4 and not view.rows_for(HISTORY[-1])
    assert [(d.current.row, d.kind) for d in view.differences] == [
        (-11, "场地缺失"), (-12, "重复桌号"), (-13, "重复桌号")]


def test_new_unbound_desks_show_no_contract_only_for_synced_month():
    # 同一球房的一桌已绑合同，另一桌未绑。无账单时要按各自的设备记录判断。
    devices = [desk(11, "A", status="0", createTime="2026-12-26"),
               desk(12, "B", status="0"), desk(13, "C", status="2", cancelOrderDate="2026-12-28")]
    meta = {"roster": devices, "equipments": [
        dict(tableNo="A", clubName="甲球房", contractNo="", contractId=None),
        dict(tableNo="B", clubName="甲球房", contractNo="B1", contractId=1),
        dict(tableNo="C", clubName="甲球房")],
        "contracts": {"1": dict(clubName="甲球房", contractNo="B1", contractState="EFFECTIVE")}}
    ledger = Ledger().synced(CUTOVER, [], meta)
    view = CollectionView(ledger)
    added = view.current[0]
    assert [view.payment(r, CUTOVER) for r in view.current] == ["无合同", "待核对", "退单"]
    assert view.payment(added, HISTORY[-1]) == "/" and view.payment(added, "2027-01") == "待同步"
    assert view.groups(CUTOVER, pay_state="无合同") == ([added], [], [], [])
    assert not view.eligible(added, CUTOVER) and not view.paid[added.row]
    assert not view.differences and not view.unmatched[CUTOVER]

    # 当月重新同步后，真实账单和绑定优先。
    updated = [dict(meta["equipments"][0], contractNo="A1"), *meta["equipments"][1:]]
    paid = CollectionView(ledger.synced(CUTOVER, [bill(1, "A1", "1")], dict(meta, equipments=updated)))
    assert paid.payment(added, CUTOVER) == "已付"

    # 下期才签约和付款，回看已同步的 12 月仍是无合同。
    contracts = {**meta["contracts"], "2": dict(contractNo="A1", clubName=added.club,
                                               contractState="EFFECTIVE", startTime="2027-01-01")}
    january = ledger.synced("2027-01", [bill(2, "A1", "1")], dict(meta, equipments=updated, contracts=contracts))
    later = CollectionView(january)
    assert later.payment(added, CUTOVER) == "无合同"
    assert later.payment(added, "2027-01") == "已付"


def test_new_desk_remains_pending_if_contract_or_identity_is_uncertain():
    device = desk(11, "A", status="0")
    rental = dict(tableNo="A", clubName="甲球房")
    contract = dict(clubName="甲球房", contractNo="test-code", contractState="EFFECTIVE")
    for equipments, contracts in [
            ([], {}), ([rental, rental], {}), ([dict(rental, clubName="其他球房")], {}),
            ([dict(rental, contractId=22)], {}), ([rental], {"1": contract})]:
        meta = dict(roster=[device], equipments=equipments, contracts=contracts)
        view = CollectionView(Ledger().synced(CUTOVER, [], meta))
        assert view.payment(view.current[0], CUTOVER) == "待核对"

    # 下月才起租的球房合同不能反推本月有合同。异常账单和当月绑定则仍然要核对。
    meta = dict(roster=[device], equipments=[rental], contracts={"1": dict(contract, startTime="2027-01-01")})
    ledger = Ledger().synced(CUTOVER, [], meta)
    view = CollectionView(ledger)
    assert view.payment(view.current[0], CUTOVER) == "无合同"
    for no in ("", "A"):
        issue = replace(bill(1, "B1"), issue="账单字段冲突", no=no)
        view = CollectionView(ledger.synced(CUTOVER, [issue], meta))
        assert view.payment(view.current[0], CUTOVER) == "待核对"
    earlier = replace(ledger, bridge_by_month={CUTOVER: {"B1": ["A"]}})
    assert CollectionView(earlier).payment(view.current[0], CUTOVER) == "待核对"


def test_renumbered_and_new_desks_share_unbound_checks_across_synced_months():
    from core.payment_year import PaymentYear
    from database.payment_codec import decode, encode, pack_meta

    # 旧表保留 11 号桌的未付记录，清单中已确认为 12 号。两台在用设备都未绑合同。
    club = "追球者台球俱乐部"
    old = replace(history(2, "293-11", club, "293"), mode="试用")
    devices = [desk(n, f"293-{n}", club, "293", status="0", createTime=day)
               for n, day in [(12, "2026-08-06"), (13, "2026-12-27")]]
    rentals = [dict(tableNo=d["name"], clubName=club, installTime=d["createTime"], contractId=None,
                    contractNo="") for d in devices]
    meta = dict(roster=devices, equipments=rentals)
    months = (CUTOVER, "2027-01")
    ledger = Ledger([old]).synced_window({m: [] for m in months}, meta).renumbered(2, 12)
    restored = decode(pack_meta(ledger), encode(ledger))
    for source in (restored, restored.imported([replace(old, row=9)])):
        view = CollectionView(source)
        row, added = view.current
        assert row.previous_no == "293-11" and row.no == "293-12" and added.no == "293-13"
        assert view.payment(row, HISTORY[-1]) == "未付" and view.payment(row, "2027-02") == "待同步"
        assert not view.differences and not view.unmatched and not view.conflicts
        for month in months:
            assert view.groups(month, pay_state="无合同") == ([row, added], [], [], [])
            assert not view.groups(month, pay_state="待核对")[0]
            assert PaymentYear(view, month[:4]).payment(row, month) == "无合同"

    # 本期有绑定或明确的争议账单时，不能仅凭设备档案的空合同号放行。
    row = restored.bindings[0]
    bound = replace(restored, bridge_by_month={CUTOVER: {"C": [row.no]}})
    assert CollectionView(bound).payment(row, CUTOVER) == "待核对"
    disputed = replace(bill(1, "C"), no=row.no, club=club, issue="账单字段冲突")
    view = CollectionView(restored.synced(CUTOVER, [disputed], meta))
    assert view.payment(row, CUTOVER) == "待核对" and view.unmatched[CUTOVER] == [disputed]


def test_confirmed_renumber_keeps_history_and_separates_monthly_bills(tmp_path):
    old = history(2, "T-01")
    devices = [desk(10, "02"), desk(11, "03")]
    paid = replace(bill("later", "C", "1"), no="T-01")
    ledger = Ledger([old], related_bills={HISTORY[-1]: [paid]}).with_roster(devices)
    ledger = ledger.synced(CUTOVER, []).renumbered(2, 10)
    path = tmp_path / "cache.json"
    ledger.save(path)
    restored = Ledger.load(path)
    for source in (restored, restored.imported([replace(old, row=5)])):
        view = CollectionView(source)
        row, other = view.current
        assert not view.differences and row.no == "02" and row.remark == "T-01 改为 02"
        assert row.history == old.history and view.payment(row, HISTORY[-1]) == "已付"
        assert view.payment(row, CUTOVER) == "待核对"
        assert view.groups(CUTOVER, "T-01")[0] == [row]
        assert view.groups(CUTOVER, "02")[0] == [row]
        assert other.no == "03" and not other.remark
        assert view.ledger.bindings[0].no == "02" and old.no == "T-01"
    wrong = CollectionView(restored.with_roster([desk(15, "02")]))
    assert wrong.differences and wrong.current[0].row == -15
    with pytest.raises(ValueError):
        Ledger([old]).with_roster([desk(12, "02", "其他球房", "02")]).renumbered(2, 12)


def test_move_to_existing_table_never_merges_history_or_contracts(tmp_path):
    prior = replace(history(2, "V1", code="old"), history=dict.fromkeys(HISTORY, "试用"))
    target = history(3, "V2")
    ledger = Ledger([prior, target]).with_roster([desk(22, "V2")])
    ledger = ledger.synced(CUTOVER, [bill(1, "old", "1")]).renumbered(2, 22)
    path = tmp_path / "cache.json"
    ledger.save(path)
    restored = Ledger.load(path)
    for source in (restored, restored.imported([prior, target])):
        view = CollectionView(source)
        assert len(view.current) == 1 and not view.differences and not view.matches
        assert [view.payment(r, HISTORY[-1]) for r in view.rows_for(HISTORY[-1])] == ["试用", "未付"]
        assert view.current[0].remark == "V1 改为 V2" and not view.current[0].code
        assert view.groups(CUTOVER, "V1")[0] == view.current
        assert view.unmatched[CUTOVER] == [bill(1, "old", "1")]
    assert any(d.kind == "仅历史台账" for d in restored.with_roster([desk(23, "V2")]).roster().differences)


@pytest.mark.parametrize("club,venue", [("", ""), ("甲球房", ""), ("", "01")])
def test_missing_history_site_is_filled_only_for_interface_months(club, venue, formal_meta):
    original = history(108, "A", club, venue, "C")
    other = history(109, "B", code="C")
    devices = [desk(10, "A"), desk(11, "B")]
    meta = {"roster": devices, "equipments": [
        {"tableNo": d["name"], "clubName": "甲球房", "contractNo": "C"} for d in devices]}
    unpaid = replace(bill(1, "C"), count=2, pay_count=2, payable="700")
    paid = replace(unpaid, id="2", state="1")
    meta.update(formal_meta(unpaid))
    ledger = Ledger([original, other]).synced(CUTOVER, [unpaid], meta).synced("2027-01", [paid])
    view = CollectionView(ledger)

    # 同合同的两台设备一起核对。旧账期仍按原表，补场地不会让历史欠款进入催款名单。
    assert not view.differences and not view.unmatched[CUTOVER]
    row, second = view.rows_for(CUTOVER)
    assert (row.club, row.venue, row.code) == ("甲球房", "01", "C")
    assert view.table_fields(row)["contract_no"] == "C"
    assert view.groups(CUTOVER)[2] == [[row, second]]
    assert all(view.payment(r, "2027-01") == "已付" for r in view.current)
    assert view.rows_for(HISTORY[-1])[0] is original
    assert (original.club, original.venue) == (club, venue)
    assert not view.eligible(original, HISTORY[-1])


def test_missing_current_site_or_contradictory_partial_history_still_requires_review():
    original = [history(108, "A", "", ""), history(109, "B"),
                history(110, "C", "乙球房", ""), history(111, "D", "", "02")]
    devices = [desk(10, "A", club=""), desk(11, "B", venue=""), desk(12, "C"), desk(13, "D")]
    view = CollectionView(Ledger(original).with_roster(devices))
    assert [d.kind for d in view.differences] == ["场地缺失", "场地缺失", "场地不符", "场地不符"]
    assert [d.history for d in view.differences] == original
    assert all(view.payment(row, HISTORY[-1]) == "/" for row in view.current)


def test_filled_site_needs_bill_evidence_and_respects_contract_device_counts():
    original = history(108, "A", "", "")
    original.history[HISTORY[-1]] = "免赠"
    meta = {"roster": [desk(10, "A")]}
    paid = bill(1, "C", "1")
    missing = CollectionView(Ledger([original]).synced(CUTOVER, [], meta))
    assert missing.payment(missing.current[0], CUTOVER) == "无合同"
    assert missing.payment(original, HISTORY[-1]) == "免赠"
    assert missing.payment(missing.current[0], "2027-01") == "待同步"

    # 同名球房的已付账单不能替代设备绑定，旧编号也不能把另一家球房的款项带过来。
    for row, order in [(original, paid), (replace(original, code="C"), replace(paid, club="乙球房"))]:
        view = CollectionView(Ledger([row]).synced(CUTOVER, [order], meta))
        assert view.unmatched[CUTOVER] == [order] and not view.matches
    meta["equipments"] = [{"tableNo": "A", "contractNo": "C", "clubName": "甲球房"}]
    matched = CollectionView(Ledger([original]).synced(CUTOVER, [paid], meta))
    assert matched.payment(matched.current[0], CUTOVER) == "已付"
    assert not matched.unmatched[CUTOVER]
    mismatch = replace(paid, count=2, pay_count=1)
    conflict = CollectionView(Ledger([original]).synced(CUTOVER, [mismatch], meta))
    assert conflict.unmatched[CUTOVER] == [mismatch] and not conflict.matches


def test_saved_manual_assignment_for_filled_site_keeps_same_device(tmp_path):
    row = history(108, "A", "", "")
    ledger = Ledger([row], manual_links={"1": [-10]}, snapshots={CUTOVER: [bill(1, "C")]},
                    table_meta={"roster": [desk(10, "A")]})
    path = tmp_path / "cache.json"
    ledger.save(path)
    loaded = Ledger.load(path)
    assert loaded.manual_links == {"1": [108]}
    assert (108, CUTOVER) in CollectionView(loaded).manual_matched
    assert loaded.with_roster([desk(10, "A", "乙球房", "02")]).manual_links == {"1": []}


def version_change():
    old = replace(history(2, "A"), mode="退单", state="未绑账单", history=dict.fromkeys(HISTORY, "免赠"))
    new = replace(history(3, "A", code="C"), mode="试用", history=dict.fromkeys(HISTORY, "/"))
    manual = desk(10, "A", tableType="2", status="2", createTime="2025-12-18", cancelOrderDate="")
    auto = desk(11, "a", tableType="1", status="0", createTime="2026-12-04")
    meta = {"roster": [auto, manual], "contracts": {"1": {"contractNo": "C", "startTime": "2027-01-01"}},
            "equipments": [{"tableNo": "A", "clubName": new.club, "contractId": 1, "installTime": "2026-12-04"}]}
    return [old, new], meta


def test_manual_to_auto_keeps_history_and_only_bills_the_active_version():
    rows, meta = version_change()
    old, new = rows
    ledger = Ledger(rows).synced(CUTOVER, [], meta)
    view = CollectionView(ledger)
    assert view.current == [new, old] and not view.differences
    assert [view.device(r)["id"] for r in rows] == ["10", "11"]
    assert [view.payment(r, HISTORY[-1]) for r in rows] == ["免赠", "/"]
    assert [view.payment(r, CUTOVER) for r in rows] == ["退单", "试用"]
    assert view.payment(new, "2027-01") == "待同步"
    assert view.table_fields(old) == {"install_time": "2025-12-18", "cancel_date": "",
                                      "contract_no": "", "contract_start": ""}
    assert view.table_fields(new)["contract_no"] == "C"
    assert not view.groups(CUTOVER)[1] and not view.groups(CUTOVER)[2]

    # 明确的账单覆盖试用标记。同桌号的旧手动版不分摊、不冲突，也不进催款。
    current = ledger.synced("2027-01", [bill(1, "C")]).synced("2027-02", [bill(2, "C", "1")])
    view = CollectionView(current)
    assert view.groups("2027-01")[2] == [[new]]
    assert view.paid[new.row] == ["2027-02"] and not view.paid[old.row]
    assert view.payment(old, "2027-02") == "退单"
    assert not view.unmatched
    with pytest.raises(ValueError, match="手动版已退单"):
        current.with_manual_link("1", [old.row])


@pytest.mark.parametrize("change", [{"roomCode": "02"}, {"roomName": "乙球房"}, {"status": "0"},
                                    {"tableType": "1"}, {"createTime": "2027-01-02"}])
def test_duplicate_number_requires_unambiguous_upgrade_evidence(change):
    rows, meta = version_change()
    meta["roster"][1].update(change)
    view = CollectionView(Ledger(rows).synced(CUTOVER, [bill(1, "C", "1")], meta))
    assert [d.kind for d in view.differences] == ["重复桌号"] * 2
    assert not view.matches


def test_upgrade_does_not_accept_an_unrelated_paid_contract():
    rows, meta = version_change()
    for order in (bill(1, "unbound", "1"), replace(bill(2, "C", "1"), club="乙球房"),
                  replace(bill(3, "C", "1"), count=2, pay_count=1)):
        view = CollectionView(Ledger(rows).synced(CUTOVER, [order], meta))
        assert view.unmatched[CUTOVER] == [order] and not view.matches
        assert view.payment(rows[0], CUTOVER) == "退单"
    meta["contracts"]["1"]["contractNo"] = "other"
    for order in [bill(4, "other", "1"), bill(5, "C", "1")]:
        conflict = CollectionView(Ledger(rows).synced(CUTOVER, [order], meta))
        assert conflict.unmatched[CUTOVER] == [order] and not conflict.matches


def test_upgrade_does_not_backdate_either_version():
    rows, meta = version_change()
    meta["roster"][0]["createTime"] = "2027-01-09"
    view = CollectionView(Ledger(rows).synced(CUTOVER, [], meta))
    assert [view.payment(r, CUTOVER) for r in rows] == ["免赠", "/"]
    early = bill(1, "C", "1")
    conflict = CollectionView(Ledger(rows).synced(CUTOVER, [early], meta))
    assert conflict.unmatched[CUTOVER] == [early] and not conflict.matches
    meta["roster"][0]["createTime"] = ""
    assert len(CollectionView(Ledger(rows).synced(CUTOVER, [], meta)).differences) == 2


@pytest.mark.parametrize("device_id,index", [(10, 0), (11, 1)])
def test_upgrade_restores_manual_payment_by_device_id(tmp_path, device_id, index):
    rows, meta = version_change()
    paid = replace(bill(1, "C", "1"), trial=True)
    existing = Ledger(rows, snapshots={CUTOVER: [paid]}, manual_links={"1": [-device_id]},
                      table_meta=meta)
    path = tmp_path / "ledger.json"
    existing.save(path)
    restored = Ledger.load(path)
    assert restored.manual_links == {"1": [rows[index].row]}
    view = CollectionView(restored.with_roster(list(reversed(meta["roster"]))))
    assert view.manual_matched == {(rows[index].row, CUTOVER)}
    assert view.payment(rows[index], CUTOVER) == "已付" and not view.paid[rows[1 - index].row]
    assert view.groups(CUTOVER)[3] == ([rows[1]] if index else [])


def test_confirmed_start_keeps_original_rows_and_only_charges_bound_devices_from_start(tmp_path, formal_meta):
    # 三台有旧表试用记录，另两台只在球桌管理中。以设备 ID 保存约定，重新导入后行号会变。
    numbers = {n: f"01-{n}" for n in range(10, 15)}
    devices = [desk(n, no, status="0") for n, no in numbers.items()]
    original = [replace(history(i, numbers[i]), mode="试用") for i in range(10, 13)]
    meta = {"roster": devices, "equipments": [
        {"tableNo": no, "clubName": "甲球房", "contractNo": "C"} for no in numbers.values()]}
    due = replace(bill(1, "C"), count=5, pay_count=5, payable="1750")
    meta.update(formal_meta(due))
    initial = Ledger(original).synced(CUTOVER, [due], meta)
    confirmed = initial.with_billing_start("甲球房", "01", "C", "2027-01", numbers)
    path = tmp_path / "cache.json"
    confirmed.save(path)
    ledger = Ledger.load(path).imported([replace(r, row=r.row + 20) for r in original])
    view = CollectionView(ledger.synced("2027-01", [replace(due, id="2")], meta))

    assert view.ledger.snapshots[CUTOVER] == [due] and not view.unmatched[CUTOVER]
    assert len(view.current) == 5 and len(view.rows_for(HISTORY[-1])) == 3
    assert all(r.mode == "试用" and r.history[HISTORY[-1]] == "未付" for r in view.ledger.bindings)
    assert all(view.payment(r, m) == "/" for r in view.current for m in (*HISTORY, CUTOVER))
    assert all(not view.paid[r.row] and not view.trial(r) for r in view.current)
    assert all(view.groups(m)[1:] == ([], [], []) for m in (*HISTORY, CUTOVER))
    assert view.groups("2027-01")[2] == [view.current]
    assert view.strict_matched == view.bridge_matched == {(r.row, "2027-01") for r in view.current}

    # 付款状态和试用状态均从起收月账单读取，不能倒填到前期。
    paid = replace(due, id="2", state="1", trial=True)
    settled = CollectionView(ledger.synced("2027-01", [paid], meta))
    assert all(months == ["2027-01"] for months in settled.paid.values())
    assert settled.groups("2027-01")[3] == settled.current and not settled.groups(CUTOVER)[3]


def test_confirmed_start_preserves_early_payment_without_historical_review_or_allocation():
    old = history(2, "A", code="C")
    paid = replace(bill(1, "C", "1"), pay_count=1)
    ledger = Ledger([old], related_bills={HISTORY[-1]: [paid]}).with_roster([desk(10, "A")])
    ledger = ledger.with_billing_start("甲球房", "01", "C", "2027-01", {"10": "a"})
    view = CollectionView(ledger)
    assert ledger.bills_for(HISTORY[-1]) == [paid]
    assert not view.unmatched and not view.conflicts and not view.supplements
    assert view.payment(old, HISTORY[-1]) == "/" and not view.paid[2]
    assert not view.matches and not view.trial_flags
    with pytest.raises(ValueError, match="起收月"):
        ledger.with_manual_link(paid.id, [old.row])


def test_confirmed_start_does_not_expand_to_new_desks_or_replace_monthly_evidence():
    devices = [desk(10, "A"), desk(11, "B")]
    first = {"tableNo": "A", "contractNo": "C"}
    ledger = Ledger().with_roster(devices).with_billing_start("甲球房", "01", "C", "2027-01", {10: "A"})
    entry = replace(bill(1, "C"), pay_count=1)
    month = "2027-01"
    valid = ledger.synced(month, [entry], {"roster": devices, "equipments": [first]})
    view = CollectionView(valid)
    assert view.strict_matched == {(-10, month)}
    assert view.payment(view.current[1], month) == "待核对"

    # 缺少收费数时不能催款，缺少当月绑定或出现其他合同占用时整笔待核。
    assert not CollectionView(valid.synced(month, [bill(1, "C")])).strict_matched
    for equipment in ([], [first, {"tableNo": "A", "contractNo": "other"}]):
        changed = valid.synced(month, [entry], {"roster": devices, "equipments": equipment})
        blocked = CollectionView(changed)
        assert not blocked.matches and blocked.unmatched[month] == [entry]


@pytest.mark.parametrize("replacement", [desk(11, "A"), desk(10, "B"), desk(10, "A", venue="02"),
                                         desk(10, "A", club="乙球房")])
def test_confirmed_start_does_not_follow_another_device_or_site(replacement):
    ledger = Ledger([history(2, "A")]).with_roster([desk(10, "A")])
    with pytest.raises(ValueError, match="设备 ID"):
        ledger.with_billing_start("甲球房", "01", "C", "2027-01", {11: "A"})
    ledger = ledger.with_billing_start("甲球房", "01", "C", "2027-01", {10: "A"})
    entry = replace(bill(1, "C"), pay_count=1)
    meta = {"roster": [replacement], "equipments": [{"tableNo": "A", "contractNo": "C"}]}
    view = CollectionView(ledger.synced("2027-01", [entry], meta))
    assert not view.billing_start(view.current[0])
    assert not view.matches and view.unmatched["2027-01"] == [entry]
    assert not view.groups("2027-01")[2]


def test_removed_contract_marks_only_current_desk_pending_without_allocating():
    old = [history(2, "05", code="old"), history(3, "06", code="old")]
    current = history(4, "00")
    due = replace(bill(1, "old"), count=2, pay_count=2, payable="700")
    paid = replace(due, id="2", state="1")
    past = replace(paid, id="3")
    ledger = Ledger([*old, current], related_bills={HISTORY[-1]: [past]})
    ledger = ledger.synced(CUTOVER, [due], {"roster": [desk(10, "00", status="0")]})
    view = CollectionView(ledger.synced("2027-01", [paid]))

    # 新桌只显示待核原因，旧账补缴仍落在历史合同对应的两行。
    for month, entry in [(CUTOVER, due), ("2027-01", paid)]:
        assert view.unmatched[month] == [entry]
        assert view.conflicts[current.row, month] == [entry]
        assert view.payment(current, month) == "待核对"
        assert view.reasons[entry.id] == entry.allocation_error(1)
        assert not view.eligible(current, month)
    assert not view.paid[current.row] and not view.trial_flags
    assert all(view.matches[row.row, HISTORY[-1]] == past for row in old)


def test_removed_contract_never_displaces_another_bill_or_a_closed_desk():
    old = history(2, "05", code="old")
    current = history(3, "00", code="new")
    retired = replace(current, history=dict.fromkeys(HISTORY, "买断"))
    due, paid = bill(1, "old"), bill(2, "new", "1")
    for row, bills, expected in [(current, [due, paid], "已付"), (retired, [due], "买断"),
                                 (replace(current, venue="02"), [due], "无合同")]:
        data = {"roster": [desk(10, "00", venue=row.venue, status="0")]}
        view = CollectionView(Ledger([old, row]).synced(CUTOVER, bills, data))
        assert view.unmatched[CUTOVER] == [due]
        assert (row.row, CUTOVER) not in view.conflicts
        assert view.payment(row, CUTOVER) == expected


def test_transfer_does_not_inherit_old_debt_or_contract():
    row = history(2, "01", code="A")
    device = desk(10, "01", "乙球房", "02")
    ledger = Ledger([row]).synced(CUTOVER, [bill(1, "A")], {
        "roster": [device], "equipments": [{"tableNo": "01", "clubName": row.club, "contractNo": "A"}]})
    model = CollectionView(ledger)
    current, = model.current
    assert model.payment(row, HISTORY[-1]) == "未付" and not model.groups(HISTORY[-1])[2]
    assert not model.matches and model.unmatched[CUTOVER] == [bill(1, "A")]
    assert not model.table_fields(current)["contract_no"]
    assert not model.groups(CUTOVER)[2] and model.payment(current, CUTOVER) == "待核对"


def test_expired_or_missing_roster_never_shrinks_latest_complete_list():
    row = history(2, "A", code="one")
    devices = [desk(10, "A", status="2", cancelOrderDate="2026-12-10"), desk(11, "B")]
    ledger = Ledger([row]).with_roster(devices)
    synced = ledger.synced(CUTOVER, [bill(1, "one")], {"roster": [], "warning": "获取失败"})
    view = CollectionView(synced)
    assert len(view.current) == 2 and synced.table_meta["roster_warning"]
    assert view.matches[row.row, CUTOVER].payment == "未付"
    assert view.payment(row, CUTOVER) == "退单" and not view.eligible(row, CUTOVER)
    assert view.table_fields(row)["cancel_date"] == "2026-12-10"
    assert not view.eligible(row, HISTORY[-1])
    with pytest.raises(ValueError):
        ledger.with_roster([])
    with pytest.raises(ValueError):
        CollectionView(ledger.with_roster([devices[0], devices[0]]))


def test_refresh_without_relogin_and_cancel_keep_snapshot(tmp_path, monkeypatch):
    from database import backend
    from windows.payment import session as api

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(api, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(api, "fetch_roster", lambda cancelled: [desk(10, "A"), desk(11, "B")])
    monkeypatch.setattr("windows.payment.login.authenticate", lambda *_: pytest.fail("不应重复登录"))
    session = api.PaymentSession(None, tmp_path / "cache.json", tmp_path / "absent.xlsx")
    session.sign_in("offline")
    old = Ledger([history(2, "A")]).synced(CUTOVER, [bill(1, "one")])
    assert session.apply_local(old)
    before = session.cache.read_bytes()
    session.refresh_roster()
    session.cancel()
    session.task.run()
    assert session.cache.read_bytes() == before
    session.refresh_roster()
    session.task.run()
    result = Ledger.load(session.cache)
    assert len(CollectionView(result).current) == 2
    assert result.updated == old.updated and result.snapshots == old.snapshots
    assert result.bindings == old.bindings


def test_old_snapshot_refreshes_once_and_windows_export_their_own_month(tmp_path, monkeypatch):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    from core import app_paths, utils
    from database import backend
    from windows.payment import PaymentHub, PaymentSession, page, session as api

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(utils, "show_info_bar", lambda *a, **kw: None)
    app = QApplication.instance() or QApplication([])
    session = PaymentSession(None, tmp_path / "cache.json", tmp_path / "none.xlsx")
    session.sign_in("offline")
    original = Ledger([history(2, "A", code="one")]).synced(CUTOVER, [bill(1, "one")])
    assert session.apply_local(original)
    session.auto_roster = True

    # 两窗都打开旧快照，手动执行队列里的任务，验证只请求一次且历史月不跟着切换。
    tasks, exports = [], []
    monkeypatch.setattr(api, "QThreadPool", SimpleNamespace(globalInstance=lambda: SimpleNamespace(start=tasks.append)))
    monkeypatch.setattr(api, "fetch_roster", lambda cancelled: [desk(10, "A"), desk(11, "B", tableType="2")])
    monkeypatch.setattr(page.QFileDialog, "getSaveFileName", lambda *a: (str(tmp_path / "out.xlsx"), ""))
    monkeypatch.setattr(page, "export_xlsx", lambda p, h, r, **kw: exports.append((h, r)) or len(r))
    hub = PaymentHub(session=session)
    popup = hub.create_popout(None)
    try:
        main, other = hub.tables_page, popup.tables_page
        other.month.setCurrentText(HISTORY[-1])
        app.processEvents()
        assert len(tasks) == 1
        tasks[0].run()
        assert main.cards[0].number.text() == "2" and not main.differences.isHidden()
        assert other.cards[0].number.text() == "1" and other.differences.isHidden()
        main._export()
        other._export()
        assert exports[0][0][-2:] == ["设备 ID", "设备差异"]
        assert [r[-2] for r in exports[0][1]] == ["10", "11"]
        assert main.differences.text() == "设备差异 (0)"
        assert exports[0][1][1][-1] == "—"
        assert "设备 ID" not in exports[1][0] and len(exports[1][1]) == 1
        other.month.setCurrentText(CUTOVER)
        app.processEvents()
        assert len(other.filtered_rows) == 2 and len(tasks) == 1
    finally:
        for window in (popup, hub):
            window.deleteLater()
            app.sendPostedEvents(window, QEvent.Type.DeferredDelete)
