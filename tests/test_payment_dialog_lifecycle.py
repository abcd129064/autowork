"""离屏验证收款弹窗退出、跨窗口操作和登录回包时序。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from core.payment_ledger import Binding, CUTOVER, HISTORY, Ledger


@pytest.fixture
def pages(tmp_path, monkeypatch):
    from core import app_paths
    from database import backend, table_db

    # 两个宿主共享临时账本，登录和数据库都不能访问真实服务。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    app = QApplication.instance() or QApplication([])
    from windows.payment import login
    from windows.payment.common import TABLES
    from windows.payment.page import PaymentPage
    from windows.payment.session import PaymentSession

    monkeypatch.setattr(login, "saved_account", lambda: None)
    monkeypatch.setattr(login, "captcha", lambda: ("", b""))
    monkeypatch.setattr(login, "authenticate", lambda *_: "offline")
    monkeypatch.setattr(login, "remember_account", Mock(return_value=True))
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    monkeypatch.setattr(QDialog, "exec", Mock(side_effect=AssertionError("收款弹窗不能阻塞调用方")))

    session = PaymentSession(None, tmp_path / "test.json", tmp_path / "none.xlsx")
    row = Binding(2, "甲球房", "01", "001", "", "小王", "月收", "生效中", "普通",
                  {month: "已付" for month in HISTORY})
    assert session.apply_local(Ledger([row]))
    hosts = [QWidget(), QWidget()]
    result = []
    for host in hosts:
        host.session = session
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        host.resize(1100, 680)
        page = PaymentPage(host, TABLES)
        page.resize(host.size())
        host.button = QPushButton("测试", host)
        host.show()
        result.append(page)
    app.processEvents()
    try:
        yield result
    finally:
        for host in hosts:
            host.hide()
            host.deleteLater()
            app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def _click_under_mask(host):
    # 先命中实际控件。直接把鼠标事件发给按钮会穿过仍在挡住窗口的透明遮罩。
    target = host.childAt(host.button.geometry().center())
    assert target is host.button
    clicked = QSignalSpy(host.button.clicked)
    QTest.mouseClick(target, Qt.MouseButton.LeftButton)
    assert clicked.count() == 1


def test_nested_details_release_one_mask_at_a_time(pages):
    from windows.payment.details import TableDetailDialog, MonthDetailDialog

    page, other = pages
    host = page.window()
    page._open_summary(0)
    table = host.findChild(TableDetailDialog)
    assert table.widget.isVisible() and table.graphicsEffect() is None
    assert host.childAt(host.button.geometry().center()) is table.windowMask
    _click_under_mask(other.window())

    # 单月返回后保留桌台详情，连续打开同一笔时只保留一个可交互的遮罩。
    table.open_month(HISTORY[-1])
    table.open_month(HISTORY[-1])
    month, = [d for d in table.findChildren(MonthDetailDialog) if d.isVisible()]
    assert month.widget.isVisible()
    QTest.keyClick(month.table, Qt.Key.Key_Escape)
    assert not month.isVisible() and table.isVisible()
    table.cancelButton.click()
    _click_under_mask(host)
    QApplication.sendPostedEvents(table, QEvent.Type.DeferredDelete)
    assert host.findChild(TableDetailDialog) is None


def test_hidden_panel_releases_nested_details_before_reopen(pages):
    from windows.payment.details import TableDetailDialog, MonthDetailDialog

    _, page = pages
    host = page.window()
    page._open_summary(0)
    table = host.findChild(TableDetailDialog)
    table.open_month(HISTORY[-1])
    month = table.findChild(MonthDetailDialog)
    finished = [QSignalSpy(d.finished) for d in (table, month)]
    host.hide()
    host.show()
    assert [spy.count() for spy in finished] == [1, 1]
    assert table.isHidden() and month.isHidden()
    _click_under_mask(host)


def test_disabled_primary_action_keeps_keyboard_on_dialog(pages):
    from windows.payment.details import MonthDetailDialog

    page, _ = pages
    dialog = MonthDetailDialog(page, page.model, page.ledger.bindings[0], HISTORY[-1])
    dialog.present()
    assert not dialog.yesButton.isEnabled()
    assert dialog.focusWidget() is dialog.cancelButton
    for key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
        QTest.keyClick(dialog.focusWidget(), key)
        assert dialog.isAncestorOf(dialog.focusWidget())
    QTest.keyClick(dialog.focusWidget(), Qt.Key.Key_Escape)
    assert dialog.isHidden()
    _click_under_mask(page.window())


def test_login_cancel_ignores_late_reply(pages, monkeypatch):
    from windows.payment import login

    page, _ = pages
    tasks = []
    pool = SimpleNamespace(start=tasks.append)
    monkeypatch.setattr(login, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    page._login()
    form = page.window().findChild(login.LeaseLogin)
    form.username.setText("offline")
    form.secret.setText("temporary")
    form.yesButton.click()
    tasks.pop().run()
    auth = tasks.pop()
    assert not form.yesButton.isEnabled() and form.cancelButton.isEnabled()
    page.window().hide()
    assert auth.cancel.is_set() and not form.secret.text()
    auth.signals.done.emit("late-token")
    auth.signals.failed.emit("late-error")
    login.remember_account.assert_not_called()
    assert not page.session.lease_token and form.message.text() != "late-error"
    page.window().show()
    _click_under_mask(page.window())


def test_login_resumes_only_original_window_once(pages, monkeypatch):
    from windows.payment.login import LeaseLogin

    page, other = pages
    request = SimpleNamespace(page=page, month=CUTOVER, message="", challenge=None)
    sync = Mock()
    monkeypatch.setattr(page.session, "sync_month", sync)
    page.session.login_required.emit(request)
    form = page.window().findChild(LeaseLogin)
    assert form.widget.isVisible() and not other.window().findChildren(LeaseLogin)
    form.method.setCurrentIndex(1)
    form.secret.setText("temporary-token")
    form.yesButton.click()
    form.accept()
    assert not form.secret.text() and form.isHidden()
    sync.assert_called_once_with(page, CUTOVER, token="temporary-token", fresh=True)
    _click_under_mask(page.window())
