"""核对原表多录的确认、撤销、跨端保存和失效条件。"""

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger
from database import backend
from database.payment_codec import decode, encode, pack_meta


def _device(number):
    return {"id": str(100 + number), "name": f"01-{number}", "roomName": "甲球房",
            "roomCode": "01", "status": 0}


@pytest.fixture
def ledger(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    rows = [Binding(i + 1, "甲球房", "01", f"01-{i}", f"C{i}", "小王", "月收", "生效中", "普通",
                    dict.fromkeys(HISTORY, "未付")) for i in (1, 2)]
    return Ledger(rows).with_roster([_device(1)])


def _only_history(ledger):
    entry, = CollectionView(ledger).differences
    assert entry.kind == "仅历史台账"
    return entry


def _resolved(ledger, note=""):
    model = CollectionView(ledger)
    assert not model.differences
    entry, = model.resolved_differences
    description = model.difference_note(entry)
    assert "原表多录" in description and note in description
    return entry


def test_resolve_and_undo_preserve_historical_payments_and_manual_links(ledger):
    # 多录行仍有接口补缴和人工归属，确认差异只改变待核列表。
    due = Bill("12", "C1", "甲球房", "", 1, "0", False, "350", "O1", pay_count=1)
    paid = replace(due, id="11", contract="C2", state="1", order="O2")
    meta = {"roster": [_device(1)], "related_bills": {HISTORY[-1]: [paid]}}
    source = ledger.synced(CUTOVER, [due], meta).with_manual_link("12", [2]).with_manual_link("11", [3])
    before = deepcopy(source)
    entry = _only_history(source)
    saved = source.with_difference_resolution(entry)
    assert _resolved(saved) == entry
    assert source == before and _only_history(source) == entry
    restored = saved.with_difference_resolution(entry, None)
    assert _only_history(restored) == entry and not CollectionView(restored).resolved_differences
    assert _resolved(saved) == entry

    for current in (saved, restored):
        assert current.bindings == before.bindings
        assert current.snapshots == before.snapshots and current.related_bills == before.related_bills
        assert current.manual_links == before.manual_links == {"12": [2], "11": [3]}
        model = CollectionView(current)
        assert model.payment(entry.history, HISTORY[-1]) == "已付"
        assert model.payment(entry.history, CUTOVER) == "/"
        assert model.payment(current.bindings[0], CUTOVER) == "未付"
        assert model.manual_matched == {(3, HISTORY[-1]), (2, CUTOVER)}


def test_note_boundary_and_persistence_across_sync_reimport_and_storage(ledger, tmp_path):
    note = "核" * 100
    entry = _only_history(ledger)
    with pytest.raises(ValueError):
        ledger.with_difference_resolution(entry, note + "验")
    saved = ledger.with_difference_resolution(entry, note)
    refreshed = saved.with_roster([_device(1), _device(3)])
    synced = refreshed.synced(CUTOVER, [], {"roster": [_device(1)]})
    for current in (saved, refreshed, synced):
        assert _resolved(current, note) == entry

    # 重导后同一行号给另一桌使用，备注仍应随球房、场地、桌号和合同移动。
    new_rows = [replace(ledger.bindings[0], row=3), replace(entry.history, row=20)]
    imported = synced.imported(new_rows)
    path = tmp_path / "history.json"
    imported.save(path)
    from_file = Ledger.load(path)
    meta = json.loads(json.dumps(pack_meta(imported), sort_keys=True))
    from_sql = decode(meta, {key: list(reversed(rows)) for key, rows in encode(imported).items()})
    assert from_file == from_sql == imported
    for current in (imported, from_file, from_sql):
        resolved = _resolved(current, note)
        assert resolved.history == new_rows[1]
        assert _only_history(current.with_difference_resolution(resolved, None)) == resolved


@pytest.mark.parametrize("change", [{"club": "乙球房"}, {"venue": "09"}, {"no": "01-9"}, {"code": "C9"}])
def test_identity_change_invalidates_resolution_and_stale_entry(ledger, change):
    entry = _only_history(ledger)
    saved = ledger.with_difference_resolution(entry, "原表有误")
    changed = replace(entry.history, **change)
    current = saved.imported([ledger.bindings[0], changed])
    assert _only_history(current).history == changed
    assert not CollectionView(current).resolved_differences
    with pytest.raises(ValueError):
        current.with_difference_resolution(entry, "旧窗口")


def test_duplicate_identity_needs_a_new_review(ledger):
    entry = _only_history(ledger)
    saved = ledger.with_difference_resolution(entry)
    duplicate = replace(entry.history, row=4)
    current = saved.imported([*ledger.bindings, duplicate])
    model = CollectionView(current)
    assert not model.resolved_differences
    assert {d.history.row for d in model.differences} == {3, 4}
    for difference in model.differences:
        with pytest.raises(ValueError):
            current.with_difference_resolution(difference)


def test_same_number_in_another_club_never_inherits_confirmation(ledger):
    entry = _only_history(ledger)
    saved = ledger.with_difference_resolution(entry)
    other = replace(entry.history, row=4, venue="02", club="乙球房")
    model = CollectionView(saved.imported([*ledger.bindings, other]))
    assert other in [d.history for d in model.differences]
    assert other not in [d.history for d in model.resolved_differences]


@pytest.mark.parametrize("via_sync", [False, True])
def test_reappearing_desk_cancels_confirmation_even_if_missing_again(ledger, via_sync):
    entry = _only_history(ledger)
    saved = ledger.with_difference_resolution(entry)
    devices = [_device(1), _device(2)]
    current = saved.synced(CUTOVER, [], {"roster": devices}) if via_sync else saved.with_roster(devices)
    model = CollectionView(current)
    assert not model.differences and not model.resolved_differences
    with pytest.raises(ValueError):
        current.with_difference_resolution(entry)
    missing_again = current.with_roster([_device(1)])
    assert _only_history(missing_again) == entry
    assert not CollectionView(missing_again).resolved_differences


def test_site_conflict_is_not_a_history_only_difference(ledger):
    current = ledger.with_roster([_device(1), {**_device(2), "roomCode": "02"}])
    entry, = CollectionView(current).differences
    assert entry.kind == "场地不符"
    with pytest.raises(ValueError):
        current.with_difference_resolution(entry)
