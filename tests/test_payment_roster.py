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


def test_counts_are_per_record_and_not_the_net_difference():
    rows = [history(2, "A", code="A"), history(3, "B"), history(4, "C"),
            history(5, "D"), history(6, "D")]
    devices = [desk(11, "a"), desk(12, "B", "乙球房", "02"), desk(13, "D"),
               desk(14, "D", status="2"), desk(15, "E", tableType="2"), desk(16, "F")]
    original = Ledger(rows).synced(CUTOVER, [bill(1, "A")])
    view = CollectionView(original.with_roster(devices))
    assert view.groups(HISTORY[-1]) == CollectionView(original).groups(HISTORY[-1])
    assert len(view.groups(CUTOVER)[0]) == len(devices)
    assert Counter(d.kind for d in view.differences) == {
        "仅球桌管理": 2, "仅历史台账": 1, "场地不符": 1, "重复桌号": 2}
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


@pytest.mark.parametrize("club,venue", [("", ""), ("甲球房", ""), ("", "01")])
def test_missing_history_site_is_filled_only_for_interface_months(club, venue):
    original = history(108, "A", club, venue, "C")
    other = history(109, "B", code="C")
    devices = [desk(10, "A"), desk(11, "B")]
    meta = {"roster": devices, "equipments": [
        {"tableNo": d["name"], "clubName": "甲球房", "contractNo": "C"} for d in devices]}
    unpaid = replace(bill(1, "C"), count=2, pay_count=2, payable="700")
    paid = replace(unpaid, id="2", state="1")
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


def test_transfer_does_not_inherit_old_debt_or_contract():
    row = history(2, "01", code="A")
    device = desk(10, "01", "乙球房", "02")
    ledger = Ledger([row]).synced(CUTOVER, [bill(1, "A")], {
        "roster": [device], "equipments": [{"tableNo": "01", "clubName": row.club, "contractNo": "A"}]})
    model = CollectionView(ledger)
    current, = model.current
    assert model.groups(HISTORY[-1])[2] == [[row]]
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
    assert view.payment(row, CUTOVER) == "未付" and not view.eligible(row, CUTOVER)
    assert view.table_fields(row)["cancel_date"] == "2026-12-10"
    assert view.eligible(row, HISTORY[-1])
    with pytest.raises(ValueError):
        ledger.with_roster([])
    with pytest.raises(ValueError):
        CollectionView(ledger.with_roster([devices[0], devices[0]]))


def test_refresh_without_lease_login_and_cancel_keep_snapshot(tmp_path, monkeypatch):
    from database import backend
    from windows.payment import session as api

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(api, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(api, "fetch_roster", lambda cancelled: [desk(10, "A"), desk(11, "B")])
    monkeypatch.setattr(api, "authenticate", lambda *_: pytest.fail("不应登录"))
    session = api.PaymentSession(None, tmp_path / "cache.json", tmp_path / "absent.xlsx")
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
        assert "设备 ID" not in exports[1][0] and len(exports[1][1]) == 1
        other.month.setCurrentText(CUTOVER)
        app.processEvents()
        assert len(other.filtered_rows) == 2 and len(tasks) == 1
    finally:
        for window in (popup, hub):
            window.deleteLater()
            app.sendPostedEvents(window, QEvent.Type.DeferredDelete)
