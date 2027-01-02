"""离屏核对设备收款弹窗的宿主、可用空间和按钮行为。"""
from dataclasses import replace
from time import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QAbstractButton, QApplication, QDialog, QWidget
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
    host.session.sign_in("offline")
    row = Binding(2, "甲球房", "01", "001", "", "小王", "月收", "生效中", "普通",
                  {month: "未付" for month in HISTORY})
    bill = Bill("101", "B1", row.club, "", 1, "1", False, "350", "36")
    ledger = Ledger([row, replace(row, row=3, no="002")]).synced(CUTOVER, [bill])
    assert host.session.apply_local(ledger)
    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    tables = PaymentPage(host, TABLES)
    tables.page_size = 1
    tables.set_period(CUTOVER)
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


def test_payment_detail_uses_one_mask_with_native_sibling(page):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.dialogs import DeskEditDialog

    # 相机预览等控件取过原生句柄后，同一宿主的遮罩也可能成为原生子窗口。
    host = page.window()
    peer = QWidget(host)
    peer.winId()
    detail = MonthDetailDialog(page, page.model, page.ledger.bindings[0], CUTOVER)
    _show(detail, host, "详情")
    detail.edit_remark.click()
    QApplication.processEvents()
    editor = host.findChild(DeskEditDialog)
    for dialog in (detail, editor):
        assert dialog.isVisible() and dialog.window() is host
        assert not dialog.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        assert dialog.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        assert dialog.geometry() == host.rect() == dialog.windowMask.geometry()

    _finish(editor, editor.cancelButton.click, QDialog.DialogCode.Rejected)
    assert detail.isVisible() and detail.windowMask.isVisible()
    _finish(detail, detail.cancelButton.click, QDialog.DialogCode.Rejected)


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
    from workers.payment_worker import LeaseGrant

    queued = []
    pool = SimpleNamespace(start=queued.append)
    monkeypatch.setattr(login, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(login, "saved_account", lambda: None)
    monkeypatch.setattr(login, "captcha", lambda: ("", b""))
    monkeypatch.setattr(login, "authenticate", Mock(return_value=LeaseGrant("session-token", time() + 600)))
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
        {"username": "user", "password": "demo-pass", "code": "", "uuid": ""}, with_expiry=True)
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
    assert page.session.lease_token == "offline"


def _captcha_image(color=Qt.GlobalColor.white):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QPixmap

    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image = QPixmap(96, 32)
    image.fill(color)
    assert image.save(buffer, "PNG")
    return bytes(buffer.data())


@pytest.mark.parametrize("saved", [True, False])
def test_wrong_code_replaces_image_and_uuid_without_resubmitting(page, login_form, monkeypatch, saved):
    from PySide6.QtGui import QColor

    login, tasks = login_form
    account = {"username": "user", "password": "demo-pass"}
    if saved:
        monkeypatch.setattr(login, "saved_account", lambda: account)
    colors = [Qt.GlobalColor.red, Qt.GlobalColor.blue]
    monkeypatch.setattr(login, "captcha", Mock(side_effect=[
        (str(i), _captcha_image(color)) for i, color in enumerate(colors, 1)]))
    dialog = login.LeaseLogin(page, manage=True, challenge=("0", _captcha_image()))
    _show(dialog, page.window(), "登录")
    if not saved:
        dialog.username.setText(account["username"])
        dialog.secret.setText(account["password"])
    login.authenticate.side_effect = ValueError("登录失败")

    # 每次失败只取一张新图，保留账号密码，等待用户输入新的验证码。
    for i, color in enumerate(colors, 1):
        dialog.code.setText("wrong")
        dialog.code.returnPressed.emit()
        tasks.pop().run()
        assert len(tasks) == 1 and dialog.uuid is None and not dialog.code.text()
        assert not dialog.yesButton.isEnabled() and not dialog.reload.isEnabled()
        tasks.pop().run()
        assert not tasks and login.authenticate.call_count == login.captcha.call_count == i
        assert dialog.image.isVisible() and dialog.image.pixmap().toImage().pixelColor(0, 0) == QColor(color)
        assert dialog.credentials() == {**account, "uuid": str(i), "code": ""}
        assert dialog.message.text() == "登录失败" and dialog.window().focusWidget() == dialog.code
        assert dialog.yesButton.isEnabled() and dialog.reload.isEnabled()
        login.remember_account.assert_not_called()

    login.authenticate.side_effect = None
    dialog.code.setText("correct")
    dialog.yesButton.click()
    _finish(dialog, tasks.pop().run, QDialog.DialogCode.Accepted)
    login.authenticate.assert_called_with({**account, "uuid": "2", "code": "correct"}, with_expiry=True)


@pytest.mark.parametrize("failure", [ValueError("获取验证码失败"), ("bad", b"invalid")])
def test_auto_refresh_failure_allows_manual_retry_without_loop(page, login_form, monkeypatch, failure):
    login, tasks = login_form
    login.authenticate.side_effect = ValueError("登录失败")
    monkeypatch.setattr(login, "captcha", Mock(side_effect=[failure, ("fresh", _captcha_image())]))
    dialog = login.LeaseLogin(page, challenge=("old", _captcha_image()))
    _show(dialog, page.window(), "登录")
    dialog.username.setText("user")
    dialog.secret.setText("demo-pass")
    dialog.code.setText("wrong")
    dialog.yesButton.click()
    tasks.pop().run()
    tasks.pop().run()
    assert not tasks and dialog.uuid is None and dialog.reload.isEnabled()
    assert "验证码" in dialog.message.text() and dialog.image.pixmap().isNull()
    dialog.reload.click()
    tasks.pop().run()
    assert dialog.uuid == "fresh" and not dialog.image.pixmap().isNull()
    assert login.authenticate.call_count == 1 and not tasks
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)


def test_saved_account_challenge_and_forget(page, login_form, monkeypatch):
    login, tasks = login_form
    account = {"username": "user", "password": "demo-pass"}
    monkeypatch.setattr(login, "saved_account", lambda: account)
    monkeypatch.setattr(login, "forget_account", Mock(return_value=True))
    dialog = login.LeaseLogin(page, challenge=("challenge", _captcha_image()))
    _show(dialog, page.window(), "登录")
    assert dialog.username.isReadOnly() and dialog.username.text() == "user"
    assert dialog.secret.isHidden() and not dialog.secret.text()
    assert dialog.code.isVisible() and not dialog.image.pixmap().isNull()
    dialog.code.setText("1234")
    dialog.yesButton.click()
    _finish(dialog, tasks.pop().run, QDialog.DialogCode.Accepted)
    login.authenticate.assert_called_once_with({**account, "uuid": "challenge", "code": "1234"}, with_expiry=True)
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


def _show_assignment(dialog, page):
    from qfluentwidgets.window.fluent_window import FluentTitleBar

    dialog.show()
    QApplication.processEvents()
    assert dialog.isWindow() and dialog.window() is not page.window()
    assert isinstance(dialog.titleBar, FluentTitleBar)
    assert dialog.titleBar.maxBtn.isVisible() and "账单核对" in dialog.windowTitle()
    dialog.resize(dialog.minimumSize())
    QApplication.processEvents()
    assert dialog.size() == dialog.minimumSize()
    assert dialog.splitter.count() == dialog.compare.count() == 2
    assert dialog.bill_table.isVisible() and dialog.candidates.isVisible()
    assert dialog.bill_table.horizontalScrollBar().maximum() == 0
    assert dialog.candidates.horizontalScrollBar().maximum() == 0
    buttons = {button.text() for button in dialog.findChildren(QAbstractButton)}
    assert buttons.isdisjoint({"保存归属", "清除归属"})
    assert all(word in dialog.message.text() for word in ("后台", "合同", "设备类型", "同步账单"))


def _assert_read_only(item):
    assert item.data(Qt.ItemDataRole.CheckStateRole) is None
    assert not item.flags() & (Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEditable)


def test_candidate_mouse_and_keyboard_never_assign_or_save(page, monkeypatch):
    from windows.payment.assignment import ConflictDialog

    before = page.session.cache.read_bytes()
    saved = Mock(wraps=page.session.apply_local)
    monkeypatch.setattr(page.session, "apply_local", saved)
    changed = QSignalSpy(page.session.changed)
    dialog = ConflictDialog(page, CUTOVER)
    _show_assignment(dialog, page)
    candidates = dialog.candidates
    assert isinstance(candidates, ListWidget) and candidates.count() == 2
    # 旧版整行点击和空格键都能勾选，逐次验证，避免两次切换抵消后漏检。
    for i in range(candidates.count()):
        candidates.setCurrentRow(i)
        target = candidates.item(i)
        _assert_read_only(target)
        rect = candidates.visualItemRect(target)
        assert rect.isValid()
        QTest.mouseClick(candidates.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        _assert_read_only(target)
        QTest.keyClick(candidates, Qt.Key.Key_Space)
        _assert_read_only(target)
        QTest.keyClick(candidates, Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.current_bill().id == "101"
    dialog.cancelButton.click()
    assert not dialog.isVisible()
    saved.assert_not_called()
    assert not changed.count() and page.session.cache.read_bytes() == before
    assert not page.ledger.manual_links and not page.model.manual_matched


def test_unpaid_desk_has_direct_link_to_contract_blocking_reminders(page, formal_meta):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.details import MonthDetailDialog

    row = replace(page.ledger.bindings[0], code="B1")
    bill = replace(page.ledger.snapshots[CUTOVER][0], state="0", pay_count=1)
    meta = formal_meta(bill, roster=[dict(id="11", name=row.no, roomName=row.club, roomCode=row.venue,
                                         feeStatus="0", status="0")],
                       equipments=[dict(tableNo=row.no, clubName=row.club, contractNo=row.code)])
    meta["contracts"][row.code].update(equipmentNum="3", payNum="3")
    assert page.session.apply_local(Ledger([row]).synced(CUTOVER, [bill], meta))
    cell = page.table.item(0, page.headers.index(CUTOVER))
    assert cell.text() == "未付" and not cell.icon().isNull()
    assert "暂停催款" in cell.toolTip() and "合同约定 3 台" in cell.toolTip()
    assert page.contracts.text() == "合同核对 (1)" and page.pending.isHidden()

    # 账单可以精确定位到桌，但合同约定台数有误。跳转时仍需定位合同页。
    page._open_month(row, CUTOVER)
    QApplication.processEvents()
    detail = page.window().findChild(MonthDetailDialog)
    next(b for b in detail.summary.findChildren(QAbstractButton) if b.text() == "查看合同核对").click()
    QApplication.processEvents()
    dialog = page.findChild(ConflictDialog)
    assert dialog.isVisible() and dialog.stack.currentWidget() is dialog.contract_page
    assert dialog.contract_page.search.text() == row.no
    assert [i.contract for i in dialog.contract_page.filtered_rows] == [bill.contract]
    dialog.close()
    page.set_period(HISTORY[-1])
    assert page.contracts.isHidden()


def test_conflict_window_resizes_and_copies_only_current_contract(page, monkeypatch):
    source = page.ledger.snapshots[CUTOVER][0]
    other = replace(source, id="102", contract="B2")
    # 两笔账单共用三张候选桌，切换账单不能改变待核结果。
    rows = [*page.ledger.bindings, replace(page.ledger.bindings[0], row=4, no="003")]
    assert page.session.apply_local(Ledger(rows).synced(CUTOVER, [source, other]))
    dialog = page._open_conflict(CUTOVER)
    _show_assignment(dialog, page)
    assert page._open_conflict(CUTOVER) is dialog
    # 离屏 Qt 没有 Win32 句柄，跳过系统模糊效果的刷新，仍由 Qt 执行最大化和还原。
    if QApplication.platformName() == "offscreen" and hasattr(dialog, "refreshBackgroundBlurEffect"):
        from qframelesswindow.windows import win_utils
        monkeypatch.setattr(win_utils, "isMaximized", lambda hwnd: False)
    dialog.showMaximized()
    QApplication.processEvents()
    assert dialog.isMaximized()
    dialog.showNormal()
    QApplication.processEvents()
    assert not dialog.isMaximized() and not page.window().isMaximized()
    dialog.resize(1260, 700)
    dialog.splitter.setSizes([380, 860])
    dialog.compare.setSizes([340, 500])
    QApplication.processEvents()
    assert dialog.splitter.sizes()[0] == 380 and dialog.compare.sizes()[0] == 340

    assert dialog.current_bill() == source and dialog.candidates.count() == 3
    dialog.next_btn.click()
    assert dialog.current_bill() == other and dialog.candidates.count() == 3
    copied = []
    with monkeypatch.context() as patch:
        patch.setattr(QApplication, "clipboard", staticmethod(lambda: SimpleNamespace(setText=copied.append)))
        dialog.copy_contract.click()
    assert copied == [other.contract] and dialog.copy_contract.text() == "已复制"
    dialog.prev_btn.click()
    assert dialog.current_bill() == source and dialog.copy_contract.text() == "复制合同号"
    assert page._open_conflict(CUTOVER, other.id) is dialog
    assert dialog.current_bill() == other
    assert page.model.unmatched[CUTOVER] == [source, other] and not page.session.ledger.manual_links
    dialog.close()


def test_conflict_scopes_and_confirmed_billing_start_in_detail(page):
    from windows.payment.details import MonthDetailDialog

    row, other = page.ledger.bindings
    third = replace(row, no="003", row=4, club="乙球房", venue="02")
    rows = [row, other, third]
    roster = [dict(id=str(r.row), name=r.no, roomName=r.club, roomCode=r.venue) for r in rows]
    bill = page.ledger.snapshots[CUTOVER][0]
    meta = {"roster": roster, "equipments": [{"contractNo": bill.contract, "tableNo": row.no}]}
    ledger = Ledger(rows).synced(CUTOVER, [replace(bill, count=2)], meta)
    assert page.session.apply_local(ledger)
    dialog = page._open_conflict(CUTOVER)
    for index, expected in enumerate((1, 2, 3)):
        dialog.desk_scope.setCurrentIndex(index)
        assert dialog.candidates.count() == expected
    dialog.keyword.setText("003")
    assert dialog.candidates.count() == 1
    assert dialog.candidates.item(0).data(Qt.ItemDataRole.UserRole) == third.row
    dialog.keyword.clear()
    assert page.session.apply_local(ledger.with_billing_start(
        row.club, row.venue, "B1", "2027-01", {row.row: row.no}))
    dialog.desk_scope.setCurrentIndex(2)
    assert {dialog.candidates.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(dialog.candidates.count())} == {other.row, third.row}
    for month in (HISTORY[-1], CUTOVER):
        detail = MonthDetailDialog(page, page.session.model, row, month)
        assert detail.value_of("起收月") == "2027-01"
        assert detail.value_of("支付状态") == "/"
        if month < CUTOVER:
            assert detail.value_of("Excel 原值") == "未付"
        detail.deleteLater()
    dialog.close()


def test_conflict_window_closes_when_host_detaches(page):
    from windows.payment.hub import PaymentHub

    hub = PaymentHub(session=page.session)
    window = hub.tables_page._open_conflict(CUTOVER)
    assert window.isVisible()
    hub.detach_workers()
    assert not window.isVisible()
    hub.deleteLater()


def test_cancelled_month_displays_cancellation_date_and_preserves_unpaid_invoice(page):
    from windows.payment.details import MonthDetailDialog

    desk = replace(page.ledger.bindings[0], no="62-08", venue="62", code="B1")
    due = replace(page.ledger.snapshots[CUTOVER][0], state="0", order="", bill_payable="350")
    device = dict(id="80", name=desk.no, roomName=desk.club, roomCode=desk.venue,
                  status="2", cancelOrderDate="2026-12-31")
    ledger = Ledger([desk]).synced("2027-01", [due]).with_roster([device])
    assert page.session.apply_local(ledger)
    page.set_period("2027-01")
    col = next(i for i, m in page.month_columns.items() if m == "2027-01")
    assert page.table.item(0, col).text() == "退单"
    detail = MonthDetailDialog(page, page.model, desk, "2027-01")
    _show(detail, page.window(), "2027-01")
    assert detail.value_of("支付状态") == "退单" and detail.value_of("退单日期") == "2026-12-31"
    assert detail.value_of("支付状态（接口）") == "未付"
    assert detail.value_of("账单 ID") == due.id and detail.yesButton.isEnabled()
    _finish(detail, detail.cancelButton.click, QDialog.DialogCode.Rejected)


@pytest.mark.parametrize("paid", [True, False])
def test_expired_trial_detail_uses_the_period_contract_for_display_and_copy(page, monkeypatch, paid):
    from windows.payment.details import MonthDetailDialog

    row = replace(page.ledger.bindings[0], no="31-05", venue="31")
    code = "20261117002"
    meta = {"equipments": [dict(tableNo=row.no, clubName=row.club, contractNo=code)],
            "trial_contracts": {"1": dict(contractNo=code, clubName=row.club, startTime="2026-11-17")}}
    receipt = replace(page.ledger.snapshots[CUTOVER][0], contract=code, bill_payable="350")
    assert page.session.apply_local(Ledger([row]).synced(CUTOVER, [receipt] if paid else [], meta))
    page.set_period(CUTOVER)
    assert page.table.item(0, next(i for i, m in page.month_columns.items() if m == CUTOVER)).text() == "试用"
    detail = MonthDetailDialog(page, page.model, row, CUTOVER)
    _show(detail, page.window(), CUTOVER)
    assert detail.value_of("来源") == "试用合同" and detail.value_of("合同编号") == code
    assert detail.value_of("合同开始时间") == "2026-11-17"
    assert detail.table.item(detail.month_order.index(CUTOVER), 1).text() == code
    if paid:
        assert detail.value_of("支付状态（接口）") == "已付"
        assert detail.table.item(detail.month_order.index(CUTOVER), 3).text() == "350 元"
    copied = []
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: SimpleNamespace(setText=copied.append)))
    detail.yesButton.click()
    assert copied == [code]
    detail._select_month(HISTORY[-1])
    assert not detail.yesButton.isEnabled()
    _finish(detail, detail.cancelButton.click, QDialog.DialogCode.Rejected)


def test_version_change_details_and_assignment_only_offer_new_table(page):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.details import MonthDetailDialog
    from windows.payment.detail_widgets import DetailValue

    row = page.ledger.bindings[0]
    old = replace(row, mode="退单", state="未绑账单")
    new = replace(row, row=3, mode="试用", code="C")
    common = {"name": row.no, "roomName": row.club, "roomCode": row.venue}
    meta = {"roster": [dict(common, id="1", tableType="2", status="2", createTime="2025-12-18"),
                       dict(common, id="2", tableType="1", status="0", createTime="2026-12-04")],
            "contracts": {"1": {"contractNo": "C", "startTime": "2027-01-01"}},
            "equipments": [{"tableNo": row.no, "clubName": row.club, "contractId": 1}]}
    ledger = Ledger([old, new]).synced(CUTOVER, [], meta)
    assert page.session.apply_local(ledger)
    # 同号桌的手动版和自动版在档案中保留各自的设备 ID。
    for desk, field, expected, device, change in [
        (old, "退单日期", "未提供", "1", "手动版已退单"),
        (new, "合同开始时间", "2027-01-01", "2", "自动版"),
    ]:
        detail = MonthDetailDialog(page, page.model, desk, CUTOVER)
        assert detail.value_of("支付状态") == desk.mode and detail.value_of(field) == expected
        fields = {w.accessibleName(): w.raw for w in detail.archive.body.findChildren(DetailValue)}
        assert fields["设备 ID"] == device and fields["设备变更"] == change
        assert fields["已付月份"] == "暂无"
        detail.deleteLater()

    other = Bill("102", "B", row.club, "", 1, "1", False, "350", "36")
    assert page.session.apply_local(ledger.synced(CUTOVER, [other]))
    dialog = ConflictDialog(page, CUTOVER, bill_id=other.id)
    assert dialog.candidates.count() == 1
    candidate = dialog.candidates.item(0)
    _assert_read_only(candidate)
    assert candidate.data(Qt.ItemDataRole.UserRole) == new.row
    assert "自动版" in candidate.text() and "设备 ID 2" in candidate.text()
    dialog.deleteLater()


def test_quantity_conflict_stays_pending_until_verified_binding_is_synced(page, monkeypatch):
    from windows.payment import assignment, session
    from windows.payment.details import MonthDetailDialog

    # 同一合同在台账出现两次，当前月设备接口只绑定第二桌。
    rows = [replace(row, code="B1") for row in page.ledger.bindings]
    source = page.ledger.snapshots[CUTOVER][0]
    bill = replace(source, pay_count=1, order_no="DD001", order_price="1050",
                   bill_price="350", discount_amount="0", bill_payable="350")
    other = replace(bill, id="102", contract="B2", club="乙球房", order_no="DD002")
    meta = {"equipments": [{"contractNo": bill.contract, "tableNo": rows[1].no}]}
    assert page.session.apply_local(Ledger(rows).synced(CUTOVER, [other, bill], meta))
    assert page.pending.text() == "冲突核对 (2)"
    opened = []
    month = MonthDetailDialog(page, page.model, rows[0], CUTOVER,
                              on_conflict=lambda period, key: opened.append((period, key, month.isVisible())))
    _show(month, page.window(), CUTOVER)
    assert month.value_of("支付状态") == "待核对"
    assert "收费 1 台" in month.value_of("待核原因")
    assert month.value_of("候选订单号") == "DD001"
    assert month.yesButton.text() == "冲突核对"
    _finish(month, month.yesButton.click, QDialog.DialogCode.Accepted)
    assert opened == [(CUTOVER, bill.id, False)]

    dialog = assignment.ConflictDialog(page, CUTOVER, bill_id=bill.id)
    _show_assignment(dialog, page)
    assert dialog.current_bill() == bill
    dialog.bill_search.setText("dd001")
    assert dialog.bill_table.rowCount() == 1
    assert "接口绑定" in dialog.candidates.item(0).text()
    assert "待核候选" in dialog.candidates.item(1).text()
    assert [page.model.payment(r, CUTOVER) for r in rows] == ["待核对", "待核对"]
    assert page.model.unmatched[CUTOVER] == [other, bill] and not page.ledger.manual_links
    dialog.cancelButton.click()
    assert not dialog.isVisible()

    # 后台补齐当月设备清单，明确同一合同只收第二桌。实际同步后第一桌不能跟着变为已付。
    roster = [dict(id=r.row, name=r.no, roomName=r.club, roomCode=r.venue, status=0, feeStatus=0)
              for r in rows]
    meta = {"roster": roster, "equipments": [
        {"contractNo": bill.contract, "tableNo": rows[1].no, "clubName": bill.club}]}
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(session, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(session, "fetch_bill_window", lambda *args: ({CUTOVER: [other, bill], "2027-01": []}, meta))
    page.session.sync_month(page, CUTOVER, token="test")
    page.session.task.run()
    assert [page.model.payment(r, CUTOVER) for r in rows] == ["无合同", "已付"]
    assert page.model.unmatched[CUTOVER] == [other] and not page.ledger.manual_links
    detail = MonthDetailDialog(page, page.model, rows[1], CUTOVER)
    assert detail.value_of("本期实际应收（账单 price）") == "350 元"
    assert detail.value_of("本期优惠（账单 discountAmount）") == "0 元"
    assert detail.value_of("本期实际付款（账单 payableAmount）") == "350 元"
    assert detail.value_of("订单实付金额（整笔订单）") == "1050 元"
    detail.deleteLater()


def test_historical_settlement_keeps_excel_value_without_opening_conflict(page):
    from windows.payment.details import MonthDetailDialog

    # 一月的订单含十一月补缴，订单总额不能当成十一月实付。
    month = "2026-11"
    row = replace(page.ledger.bindings[0], code="B1")
    paid = replace(page.ledger.snapshots[CUTOVER][0], pay_count=1, channel="WX_PAY",
                   order_no="DD001", order_price="650", payable="300",
                   bill_price="350", discount_amount="50", bill_payable="300")
    january = replace(paid, id="102", bill_payable="350", payable="350", discount_amount="0")
    meta = {"related_bills": {month: [paid]}}
    assert page.session.apply_local(Ledger([row]).synced("2027-01", [january], meta))
    detail = MonthDetailDialog(page, page.model, row, month)
    _show(detail, page.window(), month)
    assert detail.value_of("支付状态") == "已付"
    assert detail.value_of("Excel 原值") == row.history[month] == "未付"
    assert detail.value_of("来源") == "接口补缴"
    assert detail.value_of("订单编号（orderNo）") == "DD001"
    assert detail.value_of("合同编号（contractNo）") == "B1"
    assert detail.value_of("本期实际应收（账单 price）") == "350 元"
    assert detail.value_of("本期优惠（账单 discountAmount）") == "50 元"
    assert detail.value_of("本期实际付款（账单 payableAmount）") == "300 元"
    assert detail.value_of("订单实付金额（整笔订单）") == "650 元"
    assert detail.value_of("付款渠道") == "微信" and detail.value_of("归属方式")
    _finish(detail, detail.cancelButton.click, QDialog.DialogCode.Rejected)

    # 同一合同多出一桌后无法确定补缴归属，详情回到原表，不再提供核对入口。
    other = replace(row, row=3, no="002")
    assert page.session.apply_local(Ledger([row, other]).synced("2027-01", [january], meta))
    opened = Mock()
    conflict = MonthDetailDialog(page, page.model, row, month, on_conflict=opened)
    _show(conflict, page.window(), month)
    assert conflict.value_of("支付状态") == conflict.value_of("Excel 原值") == "未付"
    assert "预填历史" in conflict.value_of("来源")
    assert not conflict.value_of("待核原因") and not conflict.value_of("候选订单号")
    assert conflict.yesButton.text() != "冲突核对"
    _finish(conflict, conflict.cancelButton.click, QDialog.DialogCode.Rejected)
    opened.assert_not_called()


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


def test_detail_select_and_copy_table_number_or_club_without_month(page):
    from PySide6.QtCore import QPoint
    from qfluentwidgets import StrongBodyLabel
    from windows.payment.details import MonthDetailDialog

    row = replace(page.ledger.bindings[0], no="293-12", club="甲球房东店")
    dialog = MonthDetailDialog(page, page.model, row, CUTOVER)
    _show(dialog, page.window(), CUTOVER)
    clipboard = QApplication.clipboard()

    # 标题与球房名保留原有排版，拖选部分文字不触发复制。
    def drag_copy(label, text):
        clipboard.setText("原内容")
        y = label.height() // 2
        end = QPoint(label.fontMetrics().horizontalAdvance(text), y)
        QTest.mouseMove(label, QPoint(1, y))
        assert label.cursor().shape() == Qt.CursorShape.IBeamCursor
        QTest.mousePress(label, Qt.LeftButton, Qt.NoModifier, QPoint(1, y))
        QTest.mouseMove(label, end)
        assert label.cursor().shape() == Qt.CursorShape.IBeamCursor
        QTest.mouseRelease(label, Qt.LeftButton, Qt.NoModifier, end)
        assert label.selectedText() == text and clipboard.text() == "原内容"
        QTest.keyClick(label, Qt.Key_C, Qt.ControlModifier)
        assert clipboard.text() == text

    drag_copy(dialog.titleLabel, row.no)
    club = next(w for w in dialog.summary.findChildren(StrongBodyLabel) if w.accessibleName() == "球房")
    drag_copy(club, "甲球房")
    dialog._select_month(HISTORY[-1])
    QApplication.processEvents()
    club = next(w for w in dialog.summary.findChildren(StrongBodyLabel) if w.accessibleName() == "球房")
    drag_copy(club, row.club)
    dialog.reject()


def test_table_selects_cells_for_copy_and_keeps_row_copy_on_menu(page, monkeypatch):
    from qfluentwidgets import RoundMenu

    page.setGeometry(page.window().rect())
    QApplication.processEvents()
    table = page.table
    clipboard = QApplication.clipboard()
    clipboard.setText("原内容")
    club, number = (table.visualItemRect(table.item(0, col)).center() for col in (0, 1))
    QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.NoModifier, club)
    assert page.details.isEnabled() and clipboard.text() == "原内容"
    QTest.keyClick(table, Qt.Key_C, Qt.ControlModifier)
    assert clipboard.text() == "甲球房"

    # 在选区内右键保留选中的多格，在选区外右键改为复制目标格。
    QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.ShiftModifier, number)
    menus = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, pos: menus.append(menu.menuActions()))
    table.customContextMenuRequested.emit(club)
    cells, rows, edit = menus[-1]
    assert edit.text() == "编辑备注"
    cells.trigger()
    assert clipboard.text() == "甲球房\t001"
    rows.trigger()
    assert clipboard.text() == "\t".join(table.item(0, col).text() for col in range(table.columnCount()))
    table.clearSelection()
    table.customContextMenuRequested.emit(number)
    menus[-1][0].trigger()
    assert clipboard.text() == "001"


def test_edit_remark_from_table_and_detail(page):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.dialogs import DeskEditDialog

    host = page.window()
    column = page.headers.index("备注")
    page.table.cellDoubleClicked.emit(0, column)
    editor = host.findChild(DeskEditDialog)
    assert editor.isVisible() and not editor.edit.toPlainText()
    editor.edit.setPlainText("已核对\n下月跟进")
    _finish(editor, editor.yesButton.click, QDialog.DialogCode.Accepted)
    assert page.table.item(0, column).text() == "已核对　下月跟进"
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    detail = MonthDetailDialog(page, page.model, page.group_rows[0], CUTOVER)
    _show(detail, host, CUTOVER)
    assert detail.archive_values["备注"].raw == "已核对\n下月跟进"
    detail.edit_remark.click()
    editor = host.findChild(DeskEditDialog)
    assert editor.edit.toPlainText() == detail.value_of("备注")
    editor.edit.clear()
    _finish(editor, editor.yesButton.click, QDialog.DialogCode.Accepted)
    assert not detail.value_of("备注") and detail.archive_values["备注"].raw == "—"
    assert page.table.item(0, column).text() == "—"
    detail.reject()


def test_history_edit_menu_targets_clicked_month_and_detail_can_restore(page, monkeypatch):
    from qfluentwidgets import RoundMenu
    from windows.payment.details import MonthDetailDialog
    from windows.payment.dialogs import DeskEditDialog

    page.setGeometry(page.window().rect())
    QApplication.processEvents()
    menus = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, pos: menus.append(menu.menuActions()))
    month = HISTORY[-1]
    table = page.table
    for period in (CUTOVER, month):
        item = table.item(0, page.headers.index(period))
        table.customContextMenuRequested.emit(table.visualItemRect(item).center())
    assert len(menus[0]) == 3
    assert menus[1][2].text() == f"修改 {month} 支付状态"
    menus[1][2].trigger()
    host = page.window()
    editor = host.findChild(DeskEditDialog)
    assert editor.month == month and editor.edit.currentText() == "未付"
    editor.edit.setCurrentIndex(editor.edit.findText("已付"))
    _finish(editor, editor.yesButton.click, QDialog.DialogCode.Accepted)
    assert table.item(0, page.headers.index(month)).text() == "已付"
    assert page.month.currentText() == CUTOVER
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    detail = MonthDetailDialog(page, page.model, page.group_rows[0], CUTOVER)
    _show(detail, host, CUTOVER)
    assert not any(b.text() == "修改支付状态" for b in detail.summary.findChildren(PushButton))
    detail._select_month(month)
    assert detail.value_of("来源") == "人工修正" and detail.value_of("Excel 原值") == "未付"
    next(b for b in detail.summary.findChildren(PushButton) if b.text() == "修改支付状态").click()
    editor = host.findChild(DeskEditDialog)
    editor.edit.setCurrentIndex(editor.edit.findText("恢复表格原值"))
    _finish(editor, editor.yesButton.click, QDialog.DialogCode.Accepted)
    assert detail.state == "未付" and detail.table.item(detail.month_order.index(month), 4).text() == "未付"
    assert month not in detail.paid and not page.model.edited_months
    detail.reject()


def test_history_editor_cannot_overwrite_settlement_synced_in_another_window(page):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.dialogs import DeskEditDialog

    month = HISTORY[-1]
    paid = page.ledger.snapshots[CUTOVER][0]
    row = replace(page.ledger.bindings[0], code=paid.contract)
    assert page.session.apply_local(Ledger([row]))
    page.set_period(month)
    page._edit_desk(page.model, row, month)
    editor = page.window().findChild(DeskEditDialog)
    editor.edit.setCurrentText("未付")

    # 另一个面板同步了整笔补缴，旧弹窗里的输入不能覆盖新快照。
    ledger = page.ledger.synced(CUTOVER, [replace(paid, id="12")], {"related_bills": {month: [paid]}})
    assert page.session.apply_local(ledger)
    editor.yesButton.click()
    assert editor.isVisible() and "已更新" in editor.message.text()
    assert page.ledger is ledger and page.table.item(0, page.headers.index(month)).text() == "已付"
    _finish(editor, editor.cancelButton.click, QDialog.DialogCode.Rejected)

    detail = MonthDetailDialog(page, page.model, row, month)
    _show(detail, page.window(), month)
    assert detail.value_of("来源") == "接口补缴"
    assert not any(b.text() == "修改支付状态" for b in detail.summary.findChildren(PushButton))
    detail.reject()


def test_month_detail_one_payment_state_and_copyable_fields(page):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.detail_widgets import DetailPanel, DetailValue, PaymentBadge

    # 同一笔订单覆盖多期，月实付、整单实付和单台月租各有自己的口径。
    row = replace(page.ledger.bindings[0], code="B1", remark="设备备注")
    bill = replace(page.ledger.snapshots[CUTOVER][0], order_no="D" + "1234567890" * 6,
                   bill_price="350", bill_payable="300", discount_amount="50", rent="350",
                   order_price="1050", channel="WX_PAY")
    assert page.session.apply_local(Ledger([row]).synced(CUTOVER, [bill]))
    dialog = MonthDetailDialog(page, page.model, row, CUTOVER)
    _show(dialog, page.window(), CUTOVER)
    badges = dialog.summary.findChildren(PaymentBadge)
    assert [b.accessibleName() for b in badges] == ["已付"]
    fields = {w.accessibleName(): w for w in dialog.summary.findChildren(DetailValue)}
    assert fields["单台月租"].raw == "350 元"
    assert fields["本期实付"].raw == "300 元"
    assert fields["付款渠道"].width() > 0 and fields["付款渠道"].raw == "微信"
    assert [dialog.table.horizontalHeaderItem(i).text() for i in range(dialog.table.columnCount())] == [
        "账期", "合同编号", "付款渠道", "本期实付", "支付状态"]
    current = dialog.month_order.index(CUTOVER)
    assert dialog.table.item(current, 3).text() == "300 元"
    assert dialog.table.item(current, 4).text() == "已付"

    # 展示长编号允许换行，双击和键盘复制都要得到可直接查询的原文。
    order = fields["订单编号"]
    assert order.cursor().shape() == Qt.CursorShape.IBeamCursor
    QTest.mouseDClick(order, Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == bill.order_no
    QApplication.clipboard().clear()
    QTest.keyClick(order, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert QApplication.clipboard().text() == bill.order_no
    dialog.yesButton.click()
    assert dialog.isVisible() and QApplication.clipboard().text() == bill.contract

    # 宿主来回缩放时，不让长编号撑宽单侧卡片或把操作挤出遮罩。
    cards = [c for c in dialog.summary.findChildren(DetailPanel) if c.objectName() == "paymentFacts"]
    for size in ((1000, 600), (1920, 1080), (1000, 600)):
        page.window().resize(*size)
        QApplication.processEvents()
        assert len(cards) == 2 and abs(cards[0].width() - cards[1].width()) <= 1
        assert dialog.table.horizontalScrollBar().maximum() == 0
        assert dialog.rect().contains(dialog.widget.geometry())
        assert dialog.widget.rect().contains(dialog.buttonGroup.geometry())
    dialog.archive.button.click()
    assert dialog.archive.body.isVisible()
    dialog.timeline.button.click()
    assert dialog.table.isHidden()
    next(b for b in dialog.summary.findChildren(PushButton) if b.text() == "支付记录").click()
    QTest.qWait(20)
    assert dialog.table.isVisible()
    bar = dialog.scroll.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)


def test_month_switch_reuses_mask_and_targets_selected_conflict(page):
    from windows.payment.details import MonthDetailDialog

    # 从历史月份切到接口月，原弹窗中的核对入口必须跟随新账期。
    row = page.ledger.bindings[0]
    opened = Mock()
    dialog = MonthDetailDialog(page, page.model, row, HISTORY[-1], on_conflict=opened)
    _show(dialog, page.window(), HISTORY[-1])
    assert not dialog.yesButton.isEnabled()
    dialog.table.cellWidget(dialog.month_order.index(CUTOVER), 0).click()
    QApplication.processEvents()
    assert dialog.month == CUTOVER and CUTOVER in dialog.titleLabel.text()
    assert dialog.yesButton.isEnabled() and dialog.yesButton.text() == "冲突核对"
    assert [d for d in page.window().findChildren(MonthDetailDialog) if d.isVisible()] == [dialog]
    _finish(dialog, dialog.yesButton.click, QDialog.DialogCode.Accepted)
    opened.assert_called_once_with(CUTOVER, page.ledger.snapshots[CUTOVER][0].id)


def test_trial_details_keep_latest_flag_and_scope_payments_to_year(page):
    from windows.payment.common import TRIALS
    from windows.payment.details import MonthDetailDialog
    from windows.payment.detail_widgets import DetailValue
    from windows.payment.page import PaymentPage

    # 新年同步后回看上年，保留最新试用标记的真实日期，实付记录只列当年。
    row = replace(page.ledger.bindings[0], code="B1", remark="设备备注")
    bill = page.ledger.snapshots[CUTOVER][0]
    ledger = Ledger([row]).synced(CUTOVER, [bill]).synced("2027-01", [replace(bill, id="102", trial=True)])
    assert page.session.apply_local(ledger)
    trials = PaymentPage(page.window(), TRIALS)
    trials.set_period("2026")
    trials.table.setCurrentCell(0, 0)
    trials.details.click()
    dialog = page.window().findChild(MonthDetailDialog)
    _show(dialog, page.window(), CUTOVER)
    assert dialog.month_order == trials.annual.months[::-1] and dialog.archive.body.isVisible()
    fields = {w.accessibleName(): w.raw for w in dialog.archive.body.findChildren(DetailValue)}
    assert fields["已付月份"] == CUTOVER and fields["试用标记"] == "2027-01　是"
    assert fields["台账编号"] == "B1" and fields["台账类型"] == row.kind
    assert fields["台账状态"] == row.state and fields["台账模式"] == row.mode
    assert fields["备注"] == row.remark
    assert any("试用状态待后台核实" in label.text() for label in dialog.summary.findChildren(CaptionLabel))

    # 两个复制按钮都留在当前页，且只给最近复制的内容反馈。
    assert dialog.cancelButton.text() == "关闭" and dialog.copy_table.text() == "复制桌号"
    dialog.yesButton.click()
    assert QApplication.clipboard().text() == bill.contract
    dialog.copy_table.click()
    assert QApplication.clipboard().text() == row.no and dialog.yesButton.text() == "复制合同编号"
    dialog.table.cellWidget(dialog.month_order.index(HISTORY[-1]), 0).click()
    assert dialog.copy_table.text() == "复制桌号" and not dialog.yesButton.isEnabled()
    dialog.copy_table.click()
    assert dialog.isVisible() and QApplication.clipboard().text() == row.no
    _finish(dialog, dialog.cancelButton.click, QDialog.DialogCode.Rejected)


def test_renumbered_detail_distinguishes_missing_archive_from_no_contract(page):
    from windows.payment.details import MonthDetailDialog

    old = replace(page.ledger.bindings[0], no="293-11", mode="试用")
    device = dict(id=12, name="293-12", roomName=old.club, roomCode=old.venue, status=0)
    rental = dict(tableNo=device["name"], clubName=old.club, installTime="2026-08-06")
    ledger = Ledger([old]).with_roster([device]).renumbered(old.row, device["id"])
    for records, state, message in [
        ([], "待核对", "本月没有匹配到该桌的账单"),
        ([rental], "无合同", "桌号已由 293-11 改为 293-12，本月未绑定合同。"),
    ]:
        assert page.session.apply_local(ledger.synced(CUTOVER, [], {"equipments": records}))
        row, = page.model.current
        dialog = MonthDetailDialog(page, page.model, row, CUTOVER, on_conflict=Mock())
        assert dialog.state == state and message in dialog.value_of("说明")
        assert not dialog.pending and dialog.yesButton.text() != "冲突核对"
        assert not page.pending.isVisible()
        dialog.deleteLater()


def test_renamed_room_keeps_device_identity_in_selected_month(page):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.detail_widgets import DetailValue

    # 更名前后的月份共用设备档案，变更记录仍能查到原球房名。
    row = page.ledger.bindings[0]
    device = dict(id=10, name=row.no, roomName="新球房", roomCode=row.venue, status=0)
    ledger = Ledger([row], table_meta={"roster": [device]})
    assert page.session.apply_local(ledger.with_difference_resolution(ledger.roster().differences[0]))
    detail = MonthDetailDialog(page, page.model, page.model.current[0], CUTOVER)
    detail.table.cellWidget(detail.month_order.index(HISTORY[-1]), 0).click()
    fields = {w.accessibleName(): w.raw for w in detail.archive.body.findChildren(DetailValue)}
    assert fields["设备 ID"] == "10" and fields["球房更名"] == "甲球房 改为 新球房"
    assert "设备差异" not in fields
    detail.deleteLater()
