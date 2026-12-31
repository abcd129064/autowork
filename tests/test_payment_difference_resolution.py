"""核对原表多录和同场地更名的确认、撤销、跨端保存和失效条件。"""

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


def _renamed_devices():
    return [dict(_device(i), roomName="甲俱乐部") for i in (1, 2)]


def test_same_site_batch_correction_preserves_both_sources_and_undo(ledger, tmp_path):
    from core.payment_year import PaymentYear

    devices = _renamed_devices()
    original = ledger.with_roster(devices)
    before = CollectionView(original)
    assert len(before.differences) == 2 and all(d.can_correct_name for d in before.differences)
    updated = original.with_difference_resolutions(before.differences, "原名有误")
    model = CollectionView(updated)
    assert not model.differences and len(model.resolved_differences) == 2
    assert [r.club for r in model.rows_for(HISTORY[-1])] == ["甲球房"] * 2
    assert [r.club for r in model.current] == ["甲俱乐部"] * 2
    assert len(PaymentYear(before, 2026).rows) == 4 and len(PaymentYear(model, 2026).rows) == 2
    assert encode(original) == encode(updated)
    assert updated.bindings == original.bindings and not model.roster.flags
    for entry in model.resolved_differences:
        assert entry.current.row == entry.history.row
        assert str(model.device(entry.current)["id"]) == entry.device_id
        assert model.payment(entry.current, HISTORY[-1]) == "未付"
        assert model.difference_note(entry) == "球房更名　原名有误"

    saved = updated.synced(CUTOVER, [], {"roster": devices}).with_roster(devices)
    saved = saved.imported([replace(r, row=100 + r.row) for r in saved.bindings])
    path = tmp_path / "renamed.json"
    saved.save(path)
    assert saved == Ledger.load(path) == decode(json.loads(json.dumps(pack_meta(saved))), encode(saved))
    first, second = CollectionView(saved).resolved_differences
    assert first.current.row == 102 and second.current.row == 103
    undone = saved.with_difference_resolution(first, None)
    assert [d.current.no for d in CollectionView(undone).differences] == ["01-1"]
    assert CollectionView(undone).resolved_differences == [second]
    assert "difference_resolutions" not in undone.with_difference_resolution(second, None).table_meta


def test_renamed_and_missing_confirmations_coexist(ledger):
    source = ledger.with_roster(_renamed_devices()[:1])
    renamed, missing = CollectionView(source).differences
    saved = source.with_difference_resolution(missing).with_difference_resolution(renamed)
    result = CollectionView(saved)
    assert not result.differences
    assert {result.difference_note(d) for d in result.resolved_differences} == {"球房更名", "原表多录"}
    restored = saved.with_difference_resolution(missing, None)
    assert CollectionView(restored).differences == [missing]
    assert [r.row for r in CollectionView(restored).current] == [2]


@pytest.mark.parametrize("change", [{"id": 999}, {"roomCode": "02"}, {"roomName": "另一球房"}, {"name": "01-9"}])
def test_rename_cannot_follow_replaced_device_or_different_site(ledger, change):
    devices = _renamed_devices()
    source = ledger.with_roster(devices)
    entry = CollectionView(source).differences[0]
    saved = source.with_difference_resolution(entry)
    changed = saved.with_roster([dict(devices[0], **change), devices[1]])
    assert not CollectionView(changed).resolved_differences
    assert not CollectionView(changed.with_roster(devices)).resolved_differences
    with pytest.raises(ValueError):
        changed.with_difference_resolution(entry)


def test_rename_rejects_mixed_duplicate_and_stale_entries(ledger):
    devices = _renamed_devices()
    source = ledger.with_roster(devices)
    first, second = CollectionView(source).differences
    changed = source.with_roster([devices[0], dict(devices[1], roomName="乙球房")])
    for group in ([first, first], [first, second], CollectionView(changed).differences, []):
        with pytest.raises(ValueError):
            changed.with_difference_resolutions(group)
    assert not CollectionView(changed).resolved_differences
    with pytest.raises(ValueError):
        source.with_difference_resolution(first, "字" * 101)
    saved = source.with_difference_resolution(first)
    for duplicate in (saved.with_roster([*devices, dict(devices[0], id=200)]),
                      saved.imported([*saved.bindings, replace(saved.bindings[0], row=10)]),
                      saved.imported([replace(saved.bindings[0], code="改合同"), saved.bindings[1]])):
        assert not CollectionView(duplicate).resolved_differences


def test_confirming_name_alone_cannot_pay_desks_from_old_contract(ledger):
    devices = _renamed_devices()
    bill = Bill("1", "C1", "甲俱乐部", "", 1, "1", False, "350", "O1", pay_count=1)
    original = ledger.synced(CUTOVER, [bill], {"roster": devices})
    saved = original.with_difference_resolutions(CollectionView(original).differences)
    model = CollectionView(saved)
    assert not model.matches and model.unmatched[CUTOVER] == [bill]
    linked = {"roster": devices, "equipments": [{"tableNo": "01-1", "contractNo": "C1", "clubName": "甲俱乐部"}]}
    model = CollectionView(saved.synced(CUTOVER, [bill], linked))
    assert model.payment(model.current[0], CUTOVER) == "已付"
    assert model.payment(model.current[1], CUTOVER) == "无合同"
    assert model.payment(model.current[0], HISTORY[-1]) == "未付"


def test_rename_keeps_live_manual_links_by_id_and_historical_links_by_row(ledger):
    due = Bill("12", "N1", "甲俱乐部", "", 1, "0", False, "350", "O1", pay_count=1)
    paid = replace(due, id="11", club="甲球房", contract="C1", state="1", order="O2")
    meta = {"roster": _renamed_devices(), "related_bills": {HISTORY[-1]: [paid]}}
    original = ledger.synced(CUTOVER, [due], meta).with_manual_link("12", [-101]).with_manual_link("11", [2])
    saved = original.with_difference_resolution(CollectionView(original).differences[0])
    assert saved.manual_links == {"12": [2], "11": [2]}
    imported = saved.imported([replace(r, row=r.row + 20) for r in saved.bindings])
    restored = decode(json.loads(json.dumps(pack_meta(imported))), encode(imported))
    assert restored.manual_links == {"12": [22], "11": [22]}
    model = CollectionView(restored)
    assert model.payment(model.current[0], HISTORY[-1]) == "已付"
    assert model.payment(model.current[0], CUTOVER) == "未付"
    assert restored.with_difference_resolution(model.resolved_differences[0], None).manual_links == {
        "12": [-101], "11": [22]}
