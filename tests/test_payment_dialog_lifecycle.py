"""离屏验证收款弹窗退出、跨窗口操作和登录回包时序。"""
from types import SimpleNamespace
from time import time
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
    from workers.payment_worker import LeaseGrant

    monkeypatch.setattr(login, "saved_account", lambda: None)
    monkeypatch.setattr(login, "captcha", lambda: ("", b""))
    monkeypatch.setattr(login, "authenticate", lambda *a, **kw: LeaseGrant("renewed", time() + 600))
    monkeypatch.setattr(login, "remember_account", Mock(return_value=True))
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    monkeypatch.setattr(QDialog, "exec", Mock(side_effect=AssertionError("收款弹窗不能阻塞调用方")))

    session = PaymentSession(None, tmp_path / "test.json", tmp_path / "none.xlsx")
    session.sign_in("offline")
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


def test_detail_month_switch_and_escape_release_single_mask(pages):
    from windows.payment.details import MonthDetailDialog

    page, other = pages
    host = page.window()
    page._open(0)
    detail = host.findChild(MonthDetailDialog)
    assert detail.widget.isVisible() and detail.graphicsEffect() is None
    assert host.childAt(host.button.geometry().center()) is detail.windowMask
    _click_under_mask(other.window())

    # 重复请求和切换账期都不叠加遮罩，一次 Esc 回到主表。
    page._open(0)
    detail.table.cellWidget(detail.month_order.index(HISTORY[-1]), 0).click()
    assert detail.month == HISTORY[-1]
    assert [d for d in host.findChildren(MonthDetailDialog) if d.isVisible()] == [detail]
    QTest.keyClick(detail.table, Qt.Key.Key_Escape)
    assert detail.isHidden()
    _click_under_mask(host)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert host.findChild(MonthDetailDialog) is None


def test_hidden_panel_releases_detail_before_reopen(pages):
    from windows.payment.details import MonthDetailDialog

    _, page = pages
    host = page.window()
    page._open(0)
    detail = host.findChild(MonthDetailDialog)
    finished = QSignalSpy(detail.finished)
    host.hide()
    host.show()
    assert finished.count() == 1 and detail.isHidden()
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
    assert page.session.lease_token == "offline" and form.message.text() != "late-error"
    page.window().show()
    _click_under_mask(page.window())


def test_expiry_hides_both_windows_and_closes_payment_details(pages, monkeypatch):
    from windows.payment import login, session
    from windows.payment.details import MonthDetailDialog

    page, other = pages
    page._open(0)
    detail = page.window().findChild(MonthDetailDialog)
    review = other._open_conflict(CUTOVER)
    assert detail.isVisible() and review.isVisible()
    # 故意让登录和快照读取排队，分别检查锁定、取消和重登完成时的可见状态。
    tasks = []
    pool = SimpleNamespace(globalInstance=lambda: SimpleNamespace(start=tasks.append))
    for module in (session, login):
        monkeypatch.setattr(module, "QThreadPool", pool)
    page.session.lock()
    assert detail.isHidden() and review.isHidden()
    assert all(p.placeholder.isVisible() and not p.table.isVisible() and not p.table.rowCount() for p in pages)
    QApplication.processEvents()
    form = page.session.login_dialog
    assert form.isVisible() and len(tasks) == 1
    assert sum(d.isVisible() for p in pages for d in p.window().findChildren(login.LeaseLogin)) == 1
    form.cancelButton.click()
    tasks.pop().run()
    assert not page.session.check_access() and not page.session.task
    assert all(p.placeholder.retry.isVisible() for p in pages)

    other.placeholder.retry.click()
    tasks.pop().run()
    form = page.session.login_dialog
    assert form.parentWidget() is other.window() and form.method.count() == 1
    form.username.setText("offline")
    form.secret.setText("secret")
    form.yesButton.click()
    assert not any(p.content.isVisible() for p in pages)
    tasks.pop().run()
    assert not form.secret.text() and form.isHidden() and page.session.lease_token == "renewed"
    tasks.pop().run()
    assert all(p.table.isVisible() and p.table.rowCount() == 1 for p in pages)


def test_expiry_timer_locks_hidden_pages_without_interrupting_another_module(pages):
    page, other = pages
    for item in pages:
        item.hide()
    session = page.session
    changed = QSignalSpy(session.access_changed)
    assert session.sign_in("short", time() + 0.08)
    assert session._expiry_timer.isActive()
    assert changed.wait(1000)
    assert not session.check_access() and not session.login_dialog
    assert all(not p.table.rowCount() for p in pages)
    other.show()
    assert other.placeholder.isVisible() and not other.table.isVisible()
    QApplication.processEvents()
    assert session.login_dialog and session.login_dialog.parentWidget() is other.window()
    other.hide()
    assert session.login_dialog is None


def test_cached_standalone_window_reopens_locked_and_allows_fresh_login(pages, tmp_path, monkeypatch):
    from windows.payment import PaymentWindow, login, session

    # 预置本机快照和已保存账号，打开窗口后只有验证码请求可以运行。
    tasks = []
    pool = SimpleNamespace(globalInstance=lambda: SimpleNamespace(start=tasks.append))
    for module in (login, session):
        monkeypatch.setattr(module, "QThreadPool", pool)
    monkeypatch.setattr(login, "saved_account", lambda: {"username": "offline", "password": "secret"})
    monkeypatch.setenv("AUTOWORK_LEASE_TOKEN", "external")
    cache = tmp_path / "cached.json"
    pages[0].ledger.save(cache)
    window = PaymentWindow(cache=cache, source=tmp_path / "none.xlsx")
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    try:
        for _ in range(2):
            window.showNormal()
            QApplication.processEvents()
            page = window.tables_page
            form = window.session.login_dialog
            assert form.isVisible() and page.placeholder.isVisible() and not page.content.isVisible()
            assert len(tasks) == 1 and not window.session.task
            tasks.pop().run()
            assert form.method.currentData() == "saved" and not tasks
            assert not window.session.check_access() and not page.table.rowCount()
            form.yesButton.click()
            tasks.pop().run()
            tasks.pop().run()
            assert page.table.isVisible() and page.table.rowCount() == 1
            window.close()
            assert not window.session.check_access() and not page.table.rowCount()
    finally:
        window.close()
        window.deleteLater()
        QApplication.sendPostedEvents(window, QEvent.Type.DeferredDelete)
