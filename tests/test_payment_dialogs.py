"""离屏核对设备收款弹窗的宿主、可用空间和按钮行为。"""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QDialog, QStyle, QStyleOptionViewItem, QWidget
from qfluentwidgets import (CaptionLabel, ComboBox, LineEdit, ListWidget, MessageBoxBase,
                            PasswordLineEdit, PushButton, SubtitleLabel, TextEdit)

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger


@pytest.fixture
def page(tmp_path, monkeypatch):
    from core import app_paths, perf
    from database import backend, table_db

    # 只给弹窗提供本地快照，跳过用户配置和真实数据库。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(perf, "get_animation", lambda *_: False)
    monkeypatch.setattr(perf, "_over_dpi_degrade", lambda *_: False)
    app = QApplication.instance() or QApplication([])
    from windows.payment.common import TABLES
    from windows.payment.page import PaymentPage
    from windows.payment.session import PaymentSession

    # 一个球房有两张桌和一笔未归属账单，分页和归属都走实际页面逻辑。
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.resize(1000, 600)
    host.session = PaymentSession(host, tmp_path / "cache.json", tmp_path / "absent.xlsx")
    row = Binding(2, "甲球房", "01", "001", "", "小王", "月收", "生效中", "普通",
                  {month: "未付" for month in HISTORY})
    bill = Bill("101", "B1", row.club, "", 1, "1", False, "350", "36")
    ledger = Ledger([row, replace(row, row=3, no="002")]).synced(CUTOVER, [bill])
    assert host.session.apply_local(ledger)
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    tables = PaymentPage(host, TABLES)
    tables.page_size = 1
    tables._reset()
    host.show()
    app.processEvents()
    try:
        yield tables
    finally:
        host.hide()
        host.deleteLater()
        app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def _show(dialog, host, title):
    from windows.payment.dialogs import PaymentDialog

    dialog.show()
    QApplication.processEvents()
    assert isinstance(dialog, PaymentDialog) and isinstance(dialog, MessageBoxBase)
    assert dialog.parentWidget() is host and dialog.size() == host.size()
    assert dialog.windowMask.isVisible() and dialog.widget.isVisible()
    heading = dialog.widget.findChild(SubtitleLabel)
    assert heading.isVisible() and heading.text() == dialog.windowTitle()
    assert title in heading.text()

    # 在最小宿主内，居中内容和固定操作区都要完整可见。
    assert dialog.rect().contains(dialog.widget.geometry())
    assert dialog.widget.rect().contains(dialog.buttonGroup.geometry())
    assert dialog.viewLayout.geometry().height() > 0
    assert not dialog.viewLayout.geometry().intersects(dialog.buttonGroup.geometry())
    assert dialog.yesButton.isVisible() and dialog.cancelButton.isVisible()


def _finish(dialog, click, expected):
    # QFW 关闭动画可能推迟 finished，不能拿初始为 0 的 result 判断取消。
    finished = QSignalSpy(dialog.finished)
    click()
    assert finished.count() or finished.wait(1000)
    assert dialog.result() == expected and not dialog.isVisible()


def _stay_open(dialog):
    QTest.qWait(160)
    assert dialog.isVisible() and not dialog.result()


def test_jump_invalid_then_return_accepts(page):
    from windows.payment.dialogs import JumpDialog

    dialog = JumpDialog(page)
    _show(dialog, page.window(), "跳页")
    edit = dialog.findChild(LineEdit)
    edit.setText("3")
    dialog.yesButton.click()
    _stay_open(dialog)
    assert dialog.findChild(CaptionLabel, "jumpError").isVisible() and page.page == 0
    edit.setText("2")
    _finish(dialog, edit.returnPressed.emit, QDialog.DialogCode.Accepted)
    assert page.page == 1


def test_login_requires_secret_and_accepts_token_without_request(page, monkeypatch):
    from windows.payment import login

    captcha = Mock(return_value=("", b""))
    monkeypatch.setattr(login, "captcha", captcha)
    monkeypatch.setattr(login, "saved_account", lambda: None)
    dialog = login.LeaseLogin(page)
    _show(dialog, page.window(), "登录")
    initial = dialog.message.text()
    dialog.yesButton.click()
    _stay_open(dialog)
    assert dialog.message.text() != initial and "密码" in dialog.message.text()
    dialog.findChild(ComboBox).setCurrentIndex(1)
    dialog.findChild(PasswordLineEdit).setText("offline-token")
    _finish(dialog, dialog.yesButton.click, QDialog.DialogCode.Accepted)
    assert dialog.credentials() == "offline-token"
    captcha.assert_not_called()


@pytest.fixture
def login_form(page, monkeypatch):
    from windows.payment import login

    queued = []
    pool = SimpleNamespace(start=queued.append)
    monkeypatch.setattr(login, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(login, "saved_account", lambda: None)
    monkeypatch.setattr(login, "captcha", lambda: ("", b""))
    monkeypatch.setattr(login, "authenticate", Mock(return_value="session-token"))
    monkeypatch.setattr(login, "remember_account", Mock(return_value=True))
    return login, queued


@pytest.mark.parametrize("remember", [True, False])
def test_login_without_captcha_commits_only_after_success(page, login_form, remember):
    login, tasks = login_form
    dialog = login.LeaseLogin(page)
    _show(dialog, page.window(), "登录")
    dialog.username.setText(" user ")
    dialog.secret.setText("demo-pass")
    assert dialog.remember.isChecked()
    dialog.remember.setChecked(remember)
    dialog.yesButton.click()
    tasks.pop().run()
    login.remember_account.assert_not_called()
    _finish(dialog, tasks.pop().run, QDialog.DialogCode.Accepted)
    login.authenticate.assert_called_once_with(
        {"username": "user", "password": "demo-pass", "code": "", "uuid": ""})
    assert login.remember_account.call_count == int(remember)
    assert page.session.lease_token == "session-token"


def test_login_failure_and_cancellation_never_replace_saved_account(page, login_form):
    login, tasks = login_form
    login.authenticate.side_effect = ValueError("登录失败")
    dialog = login.LeaseLogin(page)
    _show(dialog, page.window(), "登录")
    dialog.username.setText("user")
    dialog.secret.setText("demo-pass")
    dialog.yesButton.click()
    tasks.pop().run()
    tasks.pop().run()
    assert dialog.isVisible() and dialog.yesButton.isEnabled()
    assert dialog.message.text() == "登录失败"
    login.authenticate.side_effect = None
    dialog.yesButton.click()
    tasks.pop().run()
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)
    tasks.pop().run()
    login.remember_account.assert_not_called()
    assert not page.session.lease_token


def test_saved_account_challenge_and_forget(page, login_form, monkeypatch):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QPixmap

    login, tasks = login_form
    account = {"username": "user", "password": "demo-pass"}
    monkeypatch.setattr(login, "saved_account", lambda: account)
    monkeypatch.setattr(login, "forget_account", Mock(return_value=True))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image = QPixmap(96, 32)
    image.fill(Qt.GlobalColor.white)
    assert image.save(buffer, "PNG")
    dialog = login.LeaseLogin(page, challenge=("challenge", bytes(buffer.data())))
    _show(dialog, page.window(), "登录")
    assert dialog.username.isReadOnly() and dialog.username.text() == "user"
    assert dialog.secret.isHidden() and not dialog.secret.text()
    assert dialog.code.isVisible() and not dialog.image.pixmap().isNull()
    dialog.code.setText("1234")
    dialog.yesButton.click()
    _finish(dialog, tasks.pop().run, QDialog.DialogCode.Accepted)
    login.authenticate.assert_called_once_with({**account, "uuid": "challenge", "code": "1234"})
    login.remember_account.assert_not_called()

    manage = login.LeaseLogin(page, manage=True)
    _show(manage, page.window(), "登录")
    manage.forget.click()
    login.forget_account.assert_called_once()
    assert not page.session.lease_token and not manage.username.text()
    assert not manage.username.isReadOnly() and manage.secret.isVisible() and manage.forget.isHidden()
    _finish(manage, manage.cancelButton.click, QDialog.DialogCode.Rejected)


def test_reminder_copies_only_draft_and_cancel_closes(page, monkeypatch):
    from windows.payment.dialogs import ReminderDialog

    draft = "甲球房，请核对 001 的缴费记录。"
    dialog = ReminderDialog(page, "催款明细", "账单编号 101\n" + draft, draft, "复制文案")
    _show(dialog, page.window(), "催款明细")
    assert dialog.findChild(TextEdit).isReadOnly()
    copied = []
    clipboard = SimpleNamespace(setText=copied.append)
    with monkeypatch.context() as patch:
        patch.setattr(QApplication, "clipboard", staticmethod(lambda: clipboard))
        dialog.yesButton.click()
    _stay_open(dialog)
    assert copied == [draft] and dialog.yesButton.text() == "已复制"
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)


def test_assignment_saves_without_dismissing_list(page):
    from windows.payment.assignment import ConflictDialog

    dialog = ConflictDialog(page, CUTOVER)
    _show(dialog, page.window(), "归属")
    candidates = dialog.findChild(ListWidget)
    assert candidates.isVisible() and candidates.count() == 2
    target = candidates.item(0)
    number = target.data(Qt.ItemDataRole.UserRole)
    option = QStyleOptionViewItem()
    candidates.itemDelegate().initStyleOption(option, candidates.indexFromItem(target))
    option.rect = candidates.visualItemRect(target)
    check = candidates.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, candidates)
    QTest.mouseClick(candidates.viewport(), Qt.MouseButton.LeftButton, pos=check.center())
    assert target.checkState() == Qt.CheckState.Checked
    dialog.yesButton.click()
    _stay_open(dialog)
    assert Ledger.load(page.session.cache).manual_links == {"101": [number]}
    assert (number, CUTOVER) in page.model.manual_matched
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)


def test_standalone_detail_releases_temporary_host(page):
    from windows.payment.details import MonthDetailDialog

    # 独立打开详情时不保留临时父窗口。延迟释放后继续处理事件，覆盖连续打开窗口的场景。
    dialog = MonthDetailDialog(None, page.model, page.ledger.bindings[0], CUTOVER)
    assert dialog.isWindow() and dialog.parentWidget() is None
    released = QSignalSpy(dialog.destroyed)
    dialog.deleteLater()
    QApplication.sendPostedEvents(dialog, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    assert released.count() == 1


def test_detail_mask_follows_window_and_nested_month_returns_to_table(page):
    from windows.payment.details import MonthDetailDialog, TableDetailDialog

    row = page.ledger.bindings[0]
    table = TableDetailDialog(page, page.model, row, page.months)
    _show(table, page.window(), "桌台详情")
    month = MonthDetailDialog(table, page.model, row, CUTOVER, back_to_table=True)
    _show(month, table, CUTOVER)
    assert month.cancelButton.text() == "返回整台详情"
    _finish(month, month.cancelButton.click, QDialog.DialogCode.Rejected)
    assert table.isVisible() and table.month_table.isVisible()
    _finish(table, table.cancelButton.click, QDialog.DialogCode.Rejected)

    # 从列表直达月份时，打开整台详情前必须先收起当前遮罩。
    opened = []
    direct = MonthDetailDialog(page, page.model, row, CUTOVER,
                               on_open_table=lambda target: opened.append((target, direct.isVisible())))
    _show(direct, page.window(), CUTOVER)
    button = next(b for b in direct.buttonGroup.findChildren(PushButton) if b.text() == "整台详情")
    _finish(direct, button.click, QDialog.DialogCode.Accepted)
    assert opened == [(row, False)]
