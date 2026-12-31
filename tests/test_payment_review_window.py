"""离屏核对设备差异与账单共用窗口，并验证多录标记能跨收款会话同步。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger
from test_payment_db import server


def _ledger():
    # 两张在用桌与两笔未绑定的账单需要人工核对。第三张只出现在旧表里。
    row = Binding(2, "甲球房", "01", "001", "", "小王", "月收", "生效中", "普通",
                  dict.fromkeys(HISTORY, "/"))
    rows = [row, replace(row, row=3, no="002"), replace(row, row=4, no="003")]
    devices = [dict(id=100 + r.row, name=r.no, roomName=r.club, roomCode=r.venue, status=0)
               for r in rows[:2]]
    first = Bill("101", "B1", row.club, "", 1, "1", False, "350", "51")
    second = replace(first, id="102", contract="B2", order="52")
    older = replace(first, id="103", contract="B3", order="53")
    return Ledger(rows).synced(CUTOVER, [first, second], {
        "roster": devices, "related_bills": {HISTORY[-1]: [older]},
    })


@pytest.fixture
def app(tmp_path, monkeypatch):
    from core import app_paths, perf
    from database import table_db

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(perf, "get_animation", lambda *_: False)
    monkeypatch.setattr(perf, "_over_dpi_degrade", lambda *_: False)
    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(app, tmp_path, monkeypatch):
    from database import backend

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    from windows.payment.assignment import ConflictDialog
    from windows.payment.common import TABLES
    from windows.payment.page import PaymentPage
    from windows.payment.session import PaymentSession

    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.resize(1180, 700)
    host.session = PaymentSession(host, tmp_path / "cache.json", tmp_path / "absent.xlsx")
    assert host.session.apply_local(_ledger())
    tables = PaymentPage(host, TABLES)
    tables.setGeometry(host.rect())
    host.show()
    app.processEvents()
    try:
        yield tables
    finally:
        for dialog in tables.findChildren(ConflictDialog):
            if dialog.isVisible():
                dialog.close()
        host.hide()
        host.deleteLater()
        app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def _open_differences(page):
    from windows.payment.assignment import ConflictDialog

    dialog = page._show_differences()
    QApplication.processEvents()
    assert [w for w in page.findChildren(ConflictDialog) if w.isVisible()] == [dialog]
    assert dialog.stack.currentWidget() is dialog.difference_page
    return dialog


def test_two_entry_points_share_window_and_locate_exact_bill(page):
    dialog = _open_differences(page)
    assert page._open_conflict(CUTOVER, "102") is dialog
    assert dialog.stack.currentWidget() is dialog.bill_page
    assert dialog.current_bill().id == "102"

    # 上次搜索挡住了目标账单，从差异页跳转时应清除旧筛选。
    dialog.bill_search.setText("B2")
    assert _open_differences(page) is dialog
    dialog.difference_page.open_bill.emit("101")
    assert dialog.stack.currentWidget() is dialog.bill_page
    assert dialog.current_bill().id == "101" and not dialog.bill_search.text()
    assert _open_differences(page) is dialog
    assert page._open_conflict(CUTOVER) is dialog
    assert dialog.stack.currentWidget() is dialog.bill_page


def test_jump_to_legacy_assignment_allows_review_without_clearing(page):
    # 模拟旧版保存的记录。显示原归属时只允许核对，删除键和空格都不能改动原数据。
    legacy = replace(page.ledger, manual_links={"101": [2]})
    assert page.session.apply_local(legacy)
    before = page.session.cache.read_bytes()
    dialog = _open_differences(page)
    dialog.difference_page.open_bill.emit("101")
    assert dialog.stack.currentWidget() is dialog.bill_page
    assert dialog.scope.currentIndex() == 1 and dialog.current_bill().id == "101"
    assert dialog.scope.currentText() == "人工归属"
    assert (2, CUTOVER) in page.model.manual_matched and "沿用原人工归属" in dialog.reason.text()
    items = [dialog.candidates.item(i) for i in range(dialog.candidates.count())]
    target = next(item for item in items if item.data(Qt.ItemDataRole.UserRole) == 2)
    assert "人工归属" in target.text()
    assert not any(button.text() in ("保存归属", "清除归属") for button in dialog.findChildren(QAbstractButton))
    dialog.candidates.setCurrentItem(target)
    QTest.keyClick(dialog.candidates, Qt.Key.Key_Space)
    QTest.keyClick(dialog.candidates, Qt.Key.Key_Delete)
    assert target.data(Qt.ItemDataRole.CheckStateRole) is None
    assert page.session.cache.read_bytes() == before and page.ledger.manual_links == {"101": [2]}


def test_marking_extra_history_row_preserves_current_bill(page):
    dialog = page._open_conflict(CUTOVER, "102")
    assert dialog.current_bill().id == "102"

    assert _open_differences(page) is dialog
    entry, = page.model.differences
    assert entry.kind == "仅历史台账" and entry.history.no == "003"
    original = page.ledger
    dialog.difference_page.confirm_btn.click()
    assert not page.model.differences and page.model.resolved_differences == [entry]
    assert dialog.stack.currentWidget() is dialog.difference_page
    assert page._open_conflict(CUTOVER) is dialog
    assert dialog.current_bill().id == "102"
    assert not page.ledger.manual_links and page.ledger.bindings == original.bindings


def test_historical_period_has_only_bill_review(page):
    page.month.setCurrentText(HISTORY[-1])
    assert not page.differences.isVisible()
    dialog = page._open_conflict(HISTORY[-1], "103")
    assert dialog.stack.count() == 1 and dialog.stack.currentWidget() is dialog.bill_page
    assert dialog.current_bill().id == "103"


def test_shared_resolution_reaches_other_session_without_changing_bills(app, server, tmp_path, monkeypatch):
    from database import payment_db
    from windows.payment import session as api
    from windows.payment.assignment import ConflictDialog

    # 复用内存数据库的 MySQL 适配器，只手动排定两个客户端的任务先后顺序。
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(api, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(api, "QStandardPaths", SimpleNamespace(
        StandardLocation=api.QStandardPaths.StandardLocation, writableLocation=lambda *_: str(tmp_path)))
    original = _ledger()
    assert payment_db.initialize(original) == 1
    office, home = (api.PaymentSession(None, None, None) for _ in range(2))
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.session = home
    try:
        for client in (office, home):
            assert client.shared
            client.start()
            client.task.run()
            assert client.ledger == original
        # 家里正在核对第二笔账单，公司只确认多录，不应跳回第一笔。
        dialog = ConflictDialog(host, CUTOVER, bill_id="102")
        dialog.desk_scope.setCurrentIndex(2)
        dialog.keyword.setText("002")
        assert dialog.current_bill().id == "102"
        entry, = office.model.differences
        updated = office.ledger.with_difference_resolution(entry, note="历史表重复录入")
        assert office.apply_local(updated) and office.saving
        assert office.ledger == home.ledger == original
        office.task.run()
        assert office.ledger == updated and payment_db.load() == (updated, 2)
        assert home.model.differences == [entry]
        home.poll_now()
        home._probe.run()
        home.task.run()
        assert home.ledger == updated and not home.model.differences
        resolved, = home.model.resolved_differences
        assert "历史表重复录入" in home.model.difference_note(resolved)
        assert dialog.current_bill().id == "102" and dialog.stack.currentWidget() is dialog.bill_page
        assert dialog.keyword.text() == "002" and dialog.desk_scope.currentIndex() == 2
        assert dialog.candidates.count() == 1
        assert dialog.candidates.item(0).data(Qt.ItemDataRole.UserRole) == 3
        assert home.ledger.snapshots == original.snapshots and home.ledger.bindings == original.bindings
        assert not home.cache.exists() and payment_db.revision() == 2
    finally:
        host.deleteLater()
        app.sendPostedEvents(host, QEvent.Type.DeferredDelete)
        for client in (office, home):
            client.shutdown()
            client.deleteLater()
            app.sendPostedEvents(client, QEvent.Type.DeferredDelete)
