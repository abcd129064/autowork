"""按账期核对球桌管理的免赠标记、合同绑定和实际收费台数。"""

import json
from dataclasses import replace

import pytest

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger
from database import backend
from database.payment_codec import decode, encode, pack_meta


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)


def _source(*fees):
    roster = [{"id": 100 + i, "name": f"01-{i}", "roomName": "甲球房", "roomCode": "01",
               "status": 0, "feeStatus": fee} for i, fee in enumerate(fees, 1)]
    equipments = [{"contractNo": "C1", "tableNo": d["name"], "clubName": d["roomName"]} for d in roster]
    return {"roster": roster, "equipments": equipments}


def _bill(count, charged, state="1", key="D1"):
    return Bill(key, "C1", "甲球房", "", count, state, False, str(350 * charged), "O1", pay_count=charged)


def _history(size):
    # 故意把首桌的旧模式设为免赠，核对接口月只认相应账期的球桌管理记录。
    return [Binding(i + 1, "甲球房", "01", f"01-{i}", "C1", "小王", "免赠" if i == 1 else "月收",
                    "生效中", "普通", dict.fromkeys(HISTORY, "/")) for i in range(1, size + 1)]


def _assert_split(model, month, bill, gift_no):
    rows = model.rows_for(month)
    gift = next(row for row in rows if row.no == gift_no)
    charged = [row for row in rows if row != gift]
    assert len(charged) == bill.pay_count
    assert not model.unmatched[month]
    assert {k: v for k, v in model.matches.items() if k[1] == month} == {
        (row.row, month): bill for row in charged}
    assert {k: v for k, v in model.gifts.items() if k[1] == month} == {(gift.row, month): bill}
    assert model.payment(gift, month) == "免赠"
    assert not model.eligible(gift, month) and month not in model.paid[gift.row]
    assert all(model.payment(row, month) == bill.payment for row in charged)
    assert model.groups(month)[1] == (charged if bill.payment == "未付" else [])


@pytest.mark.parametrize("state", ["1", "0"])
@pytest.mark.parametrize("has_history", [False, True])
def test_five_bound_four_billed_only_charged_desks_take_payment_state(state, has_history):
    ledger = Ledger(_history(5) if has_history else [])
    bill = _bill(5, 4, state)
    data = _source(0, 40, 50, 80, 90)
    model = CollectionView(ledger.synced(CUTOVER, [bill], data))
    _assert_split(model, CUTOVER, bill, "01-3")


def test_equipment_count_can_exclude_gift_when_every_desk_is_bound():
    bill = _bill(2, 2)
    model = CollectionView(Ledger().synced(CUTOVER, [bill], _source(0, 50, 40)))
    _assert_split(model, CUTOVER, bill, "01-2")


@pytest.mark.parametrize("fees, charged", [((0, 40), 1), ((0, 50, 90), 1)])
def test_missing_gifts_cannot_be_inferred_from_historical_mode(fees, charged):
    bill = _bill(len(fees), charged)
    ledger = Ledger(_history(len(fees))).synced(CUTOVER, [bill], _source(*fees))
    model = CollectionView(ledger)
    assert model.unmatched[CUTOVER] == [bill]
    assert not model.gifts and not model.matches
    assert all(model.payment(row, CUTOVER) == "待核对" for row in model.current)


def _unbound_source():
    data = _source(0, 0, 40, 40, 40, 50, 40)
    data["contracts"] = {"1": dict(contractNo="C1", clubName="甲球房", equipmentNum="5", payNum="3")}
    # 这期能查到其他合同的绑定，甲球房只有同场地的候选桌。
    data["equipments"] = [dict(contractNo="C2", tableNo="02-1", clubName="乙球房")]
    return data


def test_unbound_contract_explains_candidates_without_assigning_the_remainder():
    rows = [replace(row, code="", mode="试用") for row in _history(7)]
    for row in rows[:2]:
        row.mode = "买断"
        row.history[HISTORY[-1]] = "买断"
    # 账单设备数、合同设备数、合同收费数和本期收费数各不相同。
    bill = _bill(6, 4, "0")
    ledger = Ledger(rows).synced(CUTOVER, [bill], _unbound_source())
    for source in (ledger, decode(pack_meta(ledger), encode(ledger))):
        view = CollectionView(source)
        assert view.reasons[bill.id].splitlines() == [
            "已查到合同，本期未绑定球桌，需核对收费归属。",
            "同球房候选 7 台，合同设备数 5 台，账单收费设备数 4 台。",
            "候选球桌中，历史买断 2 台，本期免赠 1 台。"]
        assert all(view.payment(row, CUTOVER) == "待核对" for row in rows)
        assert not view.matches and not view.gifts and not view.groups(CUTOVER)[1]


@pytest.mark.parametrize("charged, label", [(None, "未提供"), (-1, "无效"), (0, " 0 台")])
def test_unbound_counts_distinguish_missing_invalid_and_zero(charged, label):
    data = _unbound_source()
    data["contracts"]["1"].pop("equipmentNum")
    bill = replace(_bill(6, 4), pay_count=charged)
    view = CollectionView(Ledger().synced(CUTOVER, [bill], data))
    assert f"合同设备数未提供，账单收费设备数{label}。" in view.reasons[bill.id]


def test_missing_ambiguous_or_partial_bindings_do_not_claim_unbound():
    bill = _bill(6, 4)
    data = _unbound_source()
    ledger = Ledger().synced(CUTOVER, [bill], data)
    ledger.bridge_by_month[CUTOVER] = {}
    assert "本期绑定情况不明" in CollectionView(ledger).reasons[bill.id]
    data["contracts"]["2"] = dict(data["contracts"]["1"], equipmentNum="8")
    assert "已查到合同" not in CollectionView(Ledger().synced(CUTOVER, [bill], data)).reasons[bill.id]
    del data["contracts"]["2"]
    data["equipments"].append(dict(contractNo="C1", tableNo="01-6", clubName="甲球房"))
    assert "未绑定" not in CollectionView(Ledger().synced(CUTOVER, [bill], data)).reasons[bill.id]


def test_unbound_quantity_mismatch_without_gifts_uses_the_same_counts():
    data = _unbound_source()
    data["roster"][5]["feeStatus"] = 40
    bill = _bill(6, 4)
    view = CollectionView(Ledger().synced(CUTOVER, [bill], data))
    assert view.reasons[bill.id].splitlines() == [
        "已查到合同，本期未绑定球桌，需核对收费归属。",
        "同球房候选 7 台，合同设备数 5 台，账单收费设备数 4 台。"]


@pytest.mark.parametrize("problem", ["club", "rental_club", "venue", "duplicate", "rental_duplicate", "incomplete"])
def test_gift_needs_a_unique_complete_binding_in_one_venue(problem):
    data = _source(0, 50)
    roster = data["roster"]
    if problem == "club":
        roster[1]["roomName"] = "乙球房"
    elif problem == "rental_club":
        data["equipments"][1]["clubName"] = "乙球房"
    elif problem == "venue":
        roster[1]["roomCode"] = "02"
    elif problem == "duplicate":
        roster.append({**roster[1], "id": 999})
    elif problem == "rental_duplicate":
        data["equipments"].append(dict(data["equipments"][1]))
    else:
        data["equipments"].pop()
    bill = _bill(2, 1)
    model = CollectionView(Ledger().synced(CUTOVER, [bill], data))
    assert model.unmatched[CUTOVER] == [bill]
    assert not model.gifts and not model.matches


def _shared_source():
    # 合同和租赁设备都在签约球房名下，球桌管理保留第二家店自己的名称和场地号。
    data = _source(0, 50, 0, 0, 0, 0, 0)
    data["contracts"] = {"19": dict(contractNo="C1", clubName="甲球房", startTime="2026-09-01",
                                    equipmentNum="7", payNum="6", contractState="EFFECTIVE")}
    for i, (device, rental) in enumerate(zip(data["roster"], data["equipments"])):
        if i >= 5:
            device.update(name=f"02-{i}", roomName="甲球房（东店）", roomCode="02")
        rental.update(id=30 + i, contractId=19, tableNo=device["name"], installTime="2026-06-16")
    return data


@pytest.mark.parametrize("state", ["1", "0"])
def test_shared_contract_keeps_each_site_and_excludes_the_gift(state):
    bill = _bill(7, 6, state)
    ledger = Ledger(_history(5)).synced(CUTOVER, [bill], _shared_source())
    # 旧版已保存两店的当月绑定和逐桌收费标记，但分店缺少 bound。
    old = replace(ledger, table_meta={k: v for k, v in ledger.table_meta.items() if k != "shared_by_month"})
    assert "bound" not in old.table_meta["fee_by_month"][CUTOVER]["106"]
    for source in (old, ledger, decode(pack_meta(ledger), encode(ledger))):
        model = CollectionView(source)
        _assert_split(model, CUTOVER, bill, "01-2")
        assert len(model.groups(CUTOVER, keyword="c1")[0]) == 7
        branch = [r for r in model.current if r.venue == "02"]
        assert len(branch) == 2 and all(r.club == "甲球房（东店）" for r in branch)
        for row in branch:
            assert model.table_fields(row)["contract_no"] == "C1"
            assert model.table_fields(row)["contract_start"] == "2026-09-01"
            assert (row.row, CUTOVER) in model.bridge_matched
        assert not model.groups(CUTOVER)[2] and not model.manual_matched
    assert "shared_by_month" not in old.table_meta


@pytest.mark.parametrize("problem", ["count", "pay", "owner", "contract_id", "other_store", "duplicate",
                                     "other_binding", "missing_fee", "wrong_gift", "two_bills", "stale",
                                     "ambiguous_site", "future", "duplicate_contract", "wrong_bill"])
def test_shared_contract_requires_complete_monthly_evidence(problem):
    data = _shared_source()
    bills = [_bill(7, 6)]
    contract = data["contracts"]["19"]
    last = data["equipments"][-1]
    if problem == "count":
        contract["equipmentNum"] = 6
    elif problem == "pay":
        contract["payNum"] = 7
    elif problem == "owner":
        last["clubName"] = "另一球房"
    elif problem == "contract_id":
        last["contractId"] = 20
    elif problem == "other_store":
        data["roster"][-1]["roomName"] = "乙球房（东店）"
    elif problem == "ambiguous_site":
        data["roster"][-1]["roomName"] = "甲球房（西店）"
    elif problem == "future":
        contract["startTime"] = "2027-01-01"
    elif problem == "duplicate_contract":
        data["contracts"]["20"] = dict(contract)
    elif problem == "wrong_bill":
        bills = [_bill(6, 6)]
    elif problem == "duplicate":
        data["equipments"].append(dict(last))
    elif problem == "other_binding":
        data["equipments"].append(dict(last, contractNo="C2"))
    elif problem == "missing_fee":
        data["roster"][-1].pop("feeStatus")
    elif problem == "wrong_gift":
        data["roster"][1]["feeStatus"] = 0
    elif problem == "two_bills":
        bills.append(_bill(7, 6, key="D2"))
    ledger = Ledger(_history(5)).synced(CUTOVER, bills, data)
    if problem == "stale":
        ledger = ledger.synced(CUTOVER, bills, dict(data, roster=[]))
        ledger = ledger.with_roster(data["roster"])
    view = CollectionView(ledger)
    assert view.unmatched[CUTOVER] == bills and not view.matches and not view.gifts


@pytest.mark.parametrize("confirmed", [True, False])
def test_same_history_code_cannot_confirm_a_shared_contract_on_its_own(confirmed):
    data = _shared_source()
    data["roster"][1]["feeStatus"] = 0
    data["contracts"]["19"]["payNum"] = 7
    if not confirmed:
        data["equipments"][-1]["contractId"] = None
    rows = [replace(row, club=d["roomName"], venue=d["roomCode"], no=d["name"])
            for row, d in zip(_history(7), data["roster"])]
    bill = _bill(7, 7)
    view = CollectionView(Ledger(rows).synced(CUTOVER, [bill], data))
    assert view.unmatched[CUTOVER] == ([] if confirmed else [bill])
    assert len(view.matches) == (7 if confirmed else 0)


def test_next_month_rebinding_does_not_move_shared_payment_or_expose_old_contract():
    bill = _bill(7, 6)
    first = Ledger(_history(5)).synced(CUTOVER, [bill], _shared_source())
    jan = _shared_source()
    jan["equipments"][-1].update(contractId=None, contractNo="")
    next_bill = replace(bill, id="D2")
    later = first.synced("2027-01", [next_bill], jan)
    view = CollectionView(decode(pack_meta(later), encode(later)))
    _assert_split(view, CUTOVER, bill, "01-2")
    assert len(view.groups(CUTOVER, keyword="C1")[0]) == 7
    assert view.unmatched["2027-01"] == [next_bill]
    assert not view.table_fields(view.current[-1])["contract_no"]


def test_roster_refresh_and_next_month_do_not_reassign_saved_gift_after_sql_roundtrip():
    december = _bill(2, 1)
    january = _bill(2, 1, state="0", key="J1")
    first = Ledger(_history(2)).synced(CUTOVER, [december], _source(0, 50))
    changed = _source(50, 0)
    refreshed = first.with_roster(changed["roster"])
    _assert_split(CollectionView(refreshed), CUTOVER, december, "01-2")

    # 同一合同次月改送另一桌，SQL 回读后两个账期仍各自保留原始归属。
    latest = refreshed.synced("2027-01", [january], changed)
    meta = json.loads(json.dumps(pack_meta(latest), sort_keys=True))
    loaded = decode(meta, encode(latest))
    assert loaded == latest
    for ledger in (latest, loaded):
        model = CollectionView(ledger)
        _assert_split(model, CUTOVER, december, "01-2")
        _assert_split(model, "2027-01", january, "01-1")


def test_verified_backend_binding_adds_or_removes_desks_despite_outdated_history():
    first, second = _history(2)
    old = replace(second, code="OLD")
    bill = _bill(2, 2)
    source = _source(0, 40)
    model = CollectionView(Ledger([first, old]).synced(CUTOVER, [bill], source))
    assert len(model.matches) == 2 and not model.unmatched[CUTOVER]

    source["equipments"].pop()
    single = _bill(1, 1)
    changed = Ledger([first, second]).synced(CUTOVER, [single], source)
    view = CollectionView(changed)
    assert view.matches == {(first.row, CUTOVER): single} and not view.unmatched[CUTOVER]
    assert view.bridge_matched == view.strict_matched == {(first.row, CUTOVER)}
    assert view.payment(second, CUTOVER) != "已付"
    assert second.code == single.contract


def test_removed_extra_binding_without_charging_evidence_stays_pending():
    source = _source(0, 40)
    source["equipments"].pop()
    source["roster"][0].pop("feeStatus")
    single = _bill(1, 1)
    conflict = CollectionView(Ledger(_history(2)).synced(CUTOVER, [single], source))
    assert conflict.unmatched[CUTOVER] == [single] and not conflict.matches
    assert not conflict.gifts and not conflict.strict_matched


def _retired_source():
    data = _source(40, 40, 30)
    data["contracts"] = {"19": dict(contractNo="C1", clubName="甲球房", startTime="2026-11-04",
                                    equipmentNum="2", payNum="2", contractState="EFFECTIVE")}
    for rental in data["equipments"][:2]:
        rental["contractId"] = 19
    data["equipments"][-1].update(contractNo="", contractId=None)
    data["roster"][-1].update(status=2, cancelOrderDate="2026-12-17")
    return data


def test_retired_unbound_table_explains_billed_count_without_rewriting_the_bill():
    # 账单仍列三台，合同、当月绑定和实际收费均为两台。下一期欠款也只涉及在用桌。
    rows = _history(3)
    rows[-1].history[HISTORY[-1]] = "已付"
    paid, due = _bill(3, 2), _bill(3, 2, "0", "D2")
    first = Ledger(rows).synced(CUTOVER, [paid], _retired_source())
    second = first.synced("2027-01", [due], _retired_source())
    old = replace(second, table_meta={k: v for k, v in second.table_meta.items() if k != "retired_by_month"})
    for source in (old, second, decode(pack_meta(second), encode(second))):
        model = CollectionView(source)
        for month, bill in [(CUTOVER, paid), ("2027-01", due)]:
            assert not model.unmatched[month]
            assert [model.payment(r, month) for r in rows] == [bill.payment, bill.payment, "退单"]
            assert source.bridge_by_month[month]["C1"] == ["01-1", "01-2"]
            assert source.bills_for(month) == [bill] and bill.count == 3
            assert (rows[-1].row, month) not in model.conflicts
        assert model.groups("2027-01")[1:3] == (rows[:2], [rows[:2]])
        assert not model.gifts and model.paid[rows[-1].row] == [HISTORY[-1]]


@pytest.mark.parametrize("problem", ["future", "missing", "invalid", "active", "still_bound", "other_contract",
                                     "duplicate", "site", "contract_count", "contract_pay", "bill_count",
                                     "wrong_id", "incomplete", "unavailable", "charged_gift", "two_bills"])
def test_retirement_must_explain_the_entire_discrepancy(problem):
    data = _retired_source()
    device, rental = data["roster"][-1], data["equipments"][-1]
    bills = [_bill(3, 2)]
    if problem in ("future", "missing", "invalid"):
        device["cancelOrderDate"] = {"future": "2027-01-01", "missing": "", "invalid": "2026-11-31"}[problem]
    elif problem == "active":
        device["status"] = 0
    elif problem == "still_bound":
        rental.update(contractId=19, contractNo="C1")
    elif problem == "other_contract":
        rental.update(contractId=20, contractNo="C2")
    elif problem == "duplicate":
        data["roster"].append(dict(device, id=200))
    elif problem == "site":
        device["roomCode"] = "02"
    elif problem == "contract_count":
        data["contracts"]["19"]["equipmentNum"] = "3"
    elif problem == "contract_pay":
        data["contracts"]["19"]["payNum"] = "1"
    elif problem == "bill_count":
        bills = [_bill(4, 2)]
    elif problem == "wrong_id":
        data["equipments"][0]["contractId"] = 20
    elif problem == "incomplete":
        data["equipments"].pop()
    elif problem == "charged_gift":
        data["roster"][0]["feeStatus"] = 50
    elif problem == "two_bills":
        bills.append(_bill(3, 2, key="D2"))
    ledger = Ledger(_history(3)).synced(CUTOVER, bills, data)
    if problem == "unavailable":
        ledger = ledger.synced(CUTOVER, bills, dict(data, roster=[])).with_roster(data["roster"])
    view = CollectionView(ledger)
    assert view.unmatched[CUTOVER] == bills and not view.matches and not view.gifts


def test_later_unbinding_does_not_settle_a_previous_conflict_and_rebinding_keeps_paid_month():
    paid = _bill(3, 2)
    previous = _retired_source()
    previous["roster"][-1].update(status=0, cancelOrderDate="")
    pending = Ledger(_history(3)).synced(CUTOVER, [paid], previous)
    current = _retired_source()
    refreshed = pending.with_roster(current["roster"])
    assert CollectionView(refreshed).unmatched[CUTOVER] == [paid]

    # 重新同步原月后才核销，次月给退单桌换合同不能改掉原月两台的付款。
    fixed = refreshed.synced(CUTOVER, [paid], current)
    january = _retired_source()
    january["roster"][-1].update(status=0, feeStatus=40, cancelOrderDate="")
    january["equipments"][-1].update(contractId=20, contractNo="C2")
    latest = fixed.synced("2027-01", [_bill(3, 2, "0", "D2")], january)
    view = CollectionView(decode(pack_meta(latest), encode(latest)))
    assert [view.payment(r, CUTOVER) for r in view.current] == ["已付", "已付", "退单"]
    assert len(view.unmatched["2027-01"]) == 1


def test_completing_partial_history_does_not_expand_collection():
    first, second = _history(2)
    bill = _bill(2, 2, "0")
    for rows in ([], [first, replace(second, code="OLD")]):
        model = CollectionView(Ledger(rows).synced(CUTOVER, [bill], _source(0, 40)))
        assert len(model.matches) == 2 and not model.unmatched[CUTOVER]
        assert not model.strict_matched and not model.groups(CUTOVER)[2]


def test_fee_marked_free_cannot_be_used_for_manual_charges_or_collection():
    bill = _bill(2, 2, "0")
    ledger = Ledger(_history(2)).synced(CUTOVER, [bill], _source(40, 50))
    model = CollectionView(ledger)
    assert model.unmatched[CUTOVER] == [bill] and not model.matches
    assert model.is_gift(model.current[1], CUTOVER)
    with pytest.raises(ValueError, match="免赠"):
        ledger.with_manual_link(bill.id, [3])
    assert not model.groups(CUTOVER)[2]


def test_gift_replaces_trial_in_current_filters_only():
    first, second = _history(2)
    second = replace(second, mode="试用", history=dict.fromkeys(HISTORY, "已付"))
    model = CollectionView(Ledger([first, second]).synced(CUTOVER, [_bill(2, 1)], _source(0, 50)))
    assert model.charge_mode(second, HISTORY[-1]) == "试用"
    assert model.charge_mode(second, CUTOVER) == "免赠"
    assert not model.trial(second) and not model.groups(CUTOVER)[3]
    assert second in model.groups(CUTOVER, mode="免赠")[0]


@pytest.mark.parametrize("state", ["1", "0"])
def test_corrected_gift_uses_verified_charged_desk_without_changing_manual_history(state, formal_meta):
    bill = _bill(2, 1, state)
    original = Ledger(_history(2)).synced(CUTOVER, [bill], _source(0, 50)).with_manual_link(bill.id, [2])
    changed = original.synced(CUTOVER, [bill], formal_meta(bill, **_source(50, 40)))
    meta = json.loads(json.dumps(pack_meta(changed), sort_keys=True))
    for ledger in (changed, decode(meta, encode(changed))):
        model = CollectionView(ledger)
        _assert_split(model, CUTOVER, bill, "01-1")
        assert ledger.manual_links == original.manual_links == {bill.id: [2]}
        assert not model.manual_matched
        assert model.bridge_matched == model.strict_matched == {(3, CUTOVER)}
        assert model.eligible(ledger.bindings[1], CUTOVER) == (state == "0")


def test_deleted_manual_device_keeps_original_reference_after_verified_reassignment():
    ledger = Ledger(_history(2)).synced(CUTOVER, [_bill(2, 2)], _source(0, 0))
    original = ledger.with_manual_link("D1", [2, 3])
    # 仅刷新清单时原人工归属整笔失效，不能把旧的两台账单直接分给余下的一台。
    pending = original.with_roster(_source(0)["roster"])
    view = CollectionView(pending)
    assert not view.matches and pending.manual_links == {"D1": []}
    assert "01-1、01-2" in view.reasons["D1"]
    assert pending.table_meta["invalid_manual"]["D1"][1]["device"] == "102"

    # 当月合同与收费数都更新后按后台计费，失效记录仍可回查。
    bill = _bill(1, 1)
    changed = pending.synced(CUTOVER, [bill], _source(0))
    again = changed.synced(CUTOVER, [bill], _source(0))
    for current in (changed, again, decode(pack_meta(again), encode(again))):
        model = CollectionView(current)
        assert model.matches == {(2, CUTOVER): bill}
        assert not model.unmatched[CUTOVER] and not model.manual_matched
        assert model.bridge_matched == model.strict_matched == {(2, CUTOVER)}
        assert current.manual_links == pending.manual_links == {"D1": []}
        assert current.table_meta["invalid_manual"] == pending.table_meta["invalid_manual"]
    assert "invalid_manual" not in again.with_manual_link("D1", []).table_meta
    assert "invalid_manual" not in again.with_manual_link("D1", [2]).table_meta


@pytest.mark.parametrize("contract_size, bill_size, resolved", [(2, 2, False), (1, 2, False), (2, 1, False), (1, 1, True)])
def test_unbound_contract_after_removal_needs_one_active_contract_and_one_desk(contract_size, bill_size, resolved):
    old = _history(3)
    rows = [replace(old[0], code="", mode="试用"), *old[1:]]
    source = _source(40)
    source["equipments"][0]["contractNo"] = ""
    source["roster"][0]["createTime"] = "2026-12-02"
    source["contracts"] = {"9": {"contractNo": "C1", "clubName": "甲球房", "contractState": "EFFECTIVE",
                                 "equipmentNum": contract_size, "payNum": contract_size, "startTime": "2026-10-01"}}
    bill = _bill(bill_size, bill_size, "0")
    model = CollectionView(Ledger(rows).synced(CUTOVER, [bill], source))
    assert model.payment(rows[0], CUTOVER) == ("未付" if resolved else "待核对")
    assert bool(model.matches) == resolved
    assert not model.groups(CUTOVER)[2]
