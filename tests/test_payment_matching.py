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


def test_reimport_follows_the_desk_instead_of_the_sheet_row(tmp_path):
    second = replace(OTHER, club="乙", venue="02")
    ledger = Ledger([DESK, second]).synced(CUTOVER, [DUE]).with_manual_link("1", [2])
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
    ledger = Ledger([DESK, OTHER]).synced(CUTOVER, [DUE]).with_manual_link("1", [2, 3])
    path = tmp_path / "ledger.json"
    ledger.imported(rows).save(path)
    loaded = Ledger.load(path)
    model = CollectionView(loaded)
    assert loaded.manual_links == {"1": []}
    assert model.unmatched[CUTOVER] == [DUE]
    assert not model.matches and not model.groups(CUTOVER)[2]
    assert CollectionView(loaded.with_manual_link("1", [2])).manual_matched == {(2, CUTOVER)}


def test_pending_manual_link_stays_pending_until_reassigned_or_cleared():
    ledger = Ledger([DESK, replace(DESK, row=3)]).synced(CUTOVER, [DUE]).with_manual_link("1", [2])
    pending = ledger.imported([DESK]).imported([DESK])
    assert pending.manual_links == {"1": []}
    assert CollectionView(pending).unmatched[CUTOVER] == [DUE]
    assert CollectionView(pending.with_manual_link("1", [])).strict_matched == {(2, CUTOVER)}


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
