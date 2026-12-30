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
    assert page.session.can_renew_lease is remember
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


def _show_assignment(dialog, page):
    from qfluentwidgets.window.fluent_window import FluentTitleBar

    dialog.show()
    QApplication.processEvents()
    assert dialog.isWindow() and dialog.window() is not page.window()
    assert isinstance(dialog.titleBar, FluentTitleBar)
    assert dialog.titleBar.maxBtn.isVisible() and "账单归属" in dialog.windowTitle()
    dialog.resize(dialog.minimumSize())
    QApplication.processEvents()
    assert dialog.size() == dialog.minimumSize()
    assert dialog.splitter.count() == dialog.compare.count() == 2
    assert dialog.bill_table.isVisible() and dialog.candidates.isVisible()
    assert dialog.bill_table.horizontalScrollBar().maximum() == 0
    assert dialog.candidates.horizontalScrollBar().maximum() == 0
    assert dialog.save_btn.isVisible()


def test_assignment_saves_without_dismissing_list(page):
    from windows.payment.assignment import ConflictDialog

    dialog = ConflictDialog(page, CUTOVER)
    _show_assignment(dialog, page)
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
    dialog.save_btn.click()
    assert dialog.isVisible()
    assert Ledger.load(page.session.cache).manual_links == {"101": [number]}
    assert (number, CUTOVER) in page.model.manual_matched
    dialog.cancelButton.click()
    assert not dialog.isVisible()


def test_conflict_window_resizes_preserves_drafts_and_skips_occupied_desks(page):
    source = page.ledger.snapshots[CUTOVER][0]
    other = replace(source, id="102", contract="B2")
    # 留三桌，两笔各收一桌。保存一笔后另一笔仍有两张候选桌，不能自动归属。
    rows = [*page.ledger.bindings, replace(page.ledger.bindings[0], row=4, no="003")]
    assert page.session.apply_local(Ledger(rows).synced(CUTOVER, [source, other]))
    dialog = page._open_conflict(CUTOVER)
    _show_assignment(dialog, page)
    assert page._open_conflict(CUTOVER) is dialog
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

    # 同一张桌暂时存在两笔草稿里。保存一笔后，另一笔不能残留无法取消的勾选。
    item = dialog.candidates.item(0)
    QTest.mouseClick(dialog.candidates.viewport(), Qt.MouseButton.LeftButton,
                     pos=dialog.candidates.visualItemRect(item).center())
    number = item.data(Qt.ItemDataRole.UserRole)
    assert dialog.checked_rows == {number}
    dialog.next_btn.click()
    assert dialog.current_bill() == other and not dialog.checked_rows
    dialog.prev_btn.click()
    assert dialog.checked_rows == {number}
    assert page._open_conflict(CUTOVER, other.id) is dialog
    dialog.candidates.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.save_btn.click()
    assert dialog.current_bill() == source and not dialog.checked_rows
    assert not dialog.save_btn.isEnabled()
    assert page.session.ledger.manual_links == {other.id: [number]}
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
    dialog.candidates.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.keyword.setText("003")
    assert dialog.candidates.count() == 1 and dialog.checked_rows == {row.row}
    assert page.session.apply_local(ledger.with_billing_start(
        row.club, row.venue, "B1", "2027-01", {row.row: row.no}))
    assert not dialog.checked_rows and "重置" in dialog.message.text()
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


def test_version_change_details_and_assignment_only_offer_new_table(page):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.details import MonthDetailDialog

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
    for desk, field, expected in [(old, "退单日期", "未提供"), (new, "合同开始时间", "2027-01-01")]:
        detail = MonthDetailDialog(page, page.model, desk, CUTOVER)
        assert detail.value_of("支付状态") == desk.mode and detail.value_of(field) == expected
        detail.deleteLater()

    other = Bill("102", "B", row.club, "", 1, "1", False, "350", "36")
    assert page.session.apply_local(ledger.synced(CUTOVER, [other]))
    dialog = ConflictDialog(page, CUTOVER, bill_id=other.id)
    assert not dialog.checked_rows and dialog.candidates.count() == 1
    assert dialog.candidates.item(0).data(Qt.ItemDataRole.UserRole) == new.row
    dialog.deleteLater()


def test_quantity_conflict_opens_exact_bill_and_only_pays_selected_table(page, monkeypatch):
    from windows.payment import assignment
    from windows.payment.details import MonthDetailDialog

    # 同一合同在台账出现两次，当前月设备接口只绑定第二桌。
    rows = [replace(row, code="B1") for row in page.ledger.bindings]
    source = page.ledger.snapshots[CUTOVER][0]
    bill = replace(source, pay_count=1, order_no="DD001", order_price="1050",
                   bill_price="350", discount_amount="0", bill_payable="350")
    other = replace(bill, id="102", contract="B2", club="乙球房", order_no="DD002")
    meta = {"equipments": [{"contractNo": bill.contract, "tableNo": rows[1].no}]}
    assert page.session.apply_local(Ledger(rows).synced(CUTOVER, [other, bill], meta))
    assert page.pending.text() == "冲突处理 (2)"
    opened = []
    month = MonthDetailDialog(page, page.model, rows[0], CUTOVER,
                              on_conflict=lambda period, key: opened.append((period, key, month.isVisible())))
    _show(month, page.window(), CUTOVER)
    assert month.value_of("支付状态") == "待核对"
    assert "收费 1 台" in month.value_of("待核原因")
    assert month.value_of("候选订单号") == "DD001"
    assert month.yesButton.text() == "冲突处理"
    _finish(month, month.yesButton.click, QDialog.DialogCode.Accepted)
    assert opened == [(CUTOVER, bill.id, False)]

    dialog = assignment.ConflictDialog(page, CUTOVER, bill_id=bill.id)
    _show_assignment(dialog, page)
    assert dialog.current_bill() == bill
    dialog.bill_search.setText("dd001")
    assert dialog.bill_table.rowCount() == 1
    assert "接口绑定" in dialog.candidates.item(0).text()
    assert "待核候选" in dialog.candidates.item(1).text()
    for i in (0, 1):
        dialog.candidates.item(i).setCheckState(Qt.CheckState.Checked)
    assert not dialog.save_btn.isEnabled() and "最多可人工归属 1 桌" in dialog.message.text()
    dialog.candidates.item(1).setCheckState(Qt.CheckState.Unchecked)
    dialog.save_btn.click()
    assert [page.model.payment(r, CUTOVER) for r in rows] == ["无合同", "已付"]
    assert page.model.unmatched[CUTOVER] == [other]
    dialog.cancelButton.click()
    assert not dialog.isVisible()
    detail = MonthDetailDialog(page, page.model, rows[1], CUTOVER)
    assert detail.value_of("本期实际应收（账单 price）") == "350 元"
    assert detail.value_of("本期优惠（账单 discountAmount）") == "0 元"
    assert detail.value_of("本期实际付款（账单 payableAmount）") == "350 元"
    assert detail.value_of("订单实付金额（整笔订单）") == "1050 元"
    detail.deleteLater()


def test_historical_settlement_keeps_excel_value_and_opens_conflict(page):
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

    # 同一合同多出一桌后保留原值，冲突处理定位到旧账期的那一笔。
    other = replace(row, row=3, no="002")
    assert page.session.apply_local(Ledger([row, other]).synced("2027-01", [january], meta))
    opened = Mock()
    conflict = MonthDetailDialog(page, page.model, row, month, on_conflict=opened)
    _show(conflict, page.window(), month)
    assert conflict.value_of("支付状态") == "待核对" and conflict.value_of("待核原因")
    assert conflict.value_of("Excel 原值") == "未付"
    assert conflict.value_of("候选订单号") == "DD001"
    assert conflict.yesButton.text() == "冲突处理"
    _finish(conflict, conflict.yesButton.click, QDialog.DialogCode.Accepted)
    opened.assert_called_once_with(month, paid.id)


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
