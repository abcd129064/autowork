"""离屏核对账单、合同和设备差异共用窗口，并验证多录标记能跨收款会话同步。"""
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
    host.session.sign_in("offline")
    assert host.session.apply_local(_ledger())
    tables = PaymentPage(host, TABLES)
    tables.set_period(CUTOVER)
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


def test_table_summary_description_only_for_exception_or_filter(page):
    assert page.description.isHidden()
    assert "球桌管理清单" in page.cards[0].toolTip()
    page._filter_status(2)
    assert not page.description.isHidden()
    assert "不计催款" in page.description.text()
    page._filter_status(0)
    assert page.description.isHidden()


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


def test_historical_period_has_no_review_and_annual_review_only_includes_api_months(page, monkeypatch):
    page.month.setCurrentText(HISTORY[-1])
    assert not page.differences.isVisible() and not page.pending.isVisible()
    assert not page.contracts.isVisible() and page._open_conflict(HISTORY[-1], contracts=True) is None
    assert page._open_conflict(HISTORY[-1], "103") is None
    assert page.origin.text() == "表格预填" and "账单待核" not in page.info.text()
    assert page.pay_state.findText("待核对") < 0 and not page.cards[3].detail.text()
    column = page.headers.index(HISTORY[-1])
    assert "接口补缴" not in page.table.horizontalHeaderItem(column).toolTip()

    # 旧版人工归属可修正付款状态，但不能让历史账单重新出现在年度核对菜单。
    assert page.session.apply_local(page.ledger.with_manual_link("103", [2]))
    assert not page.pending.isVisible() and page.origin.text() == "表格预填、接口补缴"
    page.set_period("2026")
    assert page.pending.text() == "冲突核对 (2)" and "2 笔账单待核" in page.info.text()
    months = []
    monkeypatch.setattr(page, "_month_menu", lambda button, values, callback: months.extend(values))
    page._show_pending()
    assert months == [CUTOVER]
    page.set_period(CUTOVER)
    assert page.pending.isVisible() and page.differences.isVisible()
    assert page._open_conflict(CUTOVER, "102").current_bill().id == "102"


def test_contract_review_opens_without_bills_and_keeps_trial_and_formal_separate(page, monkeypatch):
    from windows.payment.assignment import ConflictDialog

    row = page.ledger.bindings[0]
    meta = dict(roster=page.ledger.table_meta["roster"][:1],
                equipments=[dict(tableNo=row.no, clubName=row.club, contractNo="TRY", trialContractId="1")],
                contracts={"1": dict(contractNo="REG", clubName=row.club, equipmentNum=3, payNum=3,
                                     startTime="2026-12-01", contractState="EFFECTIVE")},
                trial_contracts={"1": dict(contractNo="TRY", clubName=row.club, equipmentNum=2,
                                           startTime="2026-11-01", contractState="EFFECTIVE")})
    assert page.session.apply_local(Ledger([row]).synced(CUTOVER, [], meta))
    assert not page.pending.isVisible() and page.contracts.isVisible()
    assert page.contracts.text() == "合同核对 (2)"
    page.contracts.click()
    dialog = page.findChild(ConflictDialog)
    review = dialog.contract_page
    assert dialog.stack.currentWidget() is review and "合同核对" in dialog.windowTitle()
    assert {i.contract: (i.equipment_count, i.bound_count) for i in review.filtered_rows} == {
        "REG": (3, 0), "TRY": (2, 1)}
    review.search.setText("reg")
    assert review.table.item(0, 6).text() == "0" and review.table.item(0, 7).text() == "—"
    assert "未绑定" in review.details.toPlainText()
    assert not review.bill_btn.isVisible() and not review.copy_tables.isVisible()
    assert page._open_conflict(CUTOVER, contracts=True, table_no=row.no) is dialog
    assert review.search.text() == row.no and [i.contract for i in review.filtered_rows] == ["TRY"]
    assert page.model.payment(row, CUTOVER) == "试用" and not page.ledger.manual_links

    # 年度菜单只提供已核对合同的接口账期，历史预填月份不参与。
    page.set_period("2026")
    months = []
    monkeypatch.setattr(page, "_month_menu", lambda button, values, callback: months.extend(values))
    page._show_contracts()
    assert months == [CUTOVER]


def test_paid_unbound_contract_stays_in_review_with_zero_bound_desks(page):
    row = replace(page.ledger.bindings[0], code="F")
    contract = dict(contractNo="F", clubName=row.club, startTime="2026-12-01",
                    contractState="EFFECTIVE", equipmentNum=1, payNum=1)
    meta = dict(roster=page.ledger.table_meta["roster"][:1], equipments=[], contracts={"1": contract})
    paid = Bill("101", "F", row.club, "", 1, "1", False, "350", "51", pay_count=1, channel="MANUAL")
    assert page.session.apply_local(Ledger([row]).synced(CUTOVER, [paid], meta))
    dialog = page._open_conflict(CUTOVER, contracts=True)
    dialog.resize(dialog.minimumSize())
    review = dialog.contract_page
    review.scope.setCurrentItem("核对")
    QApplication.processEvents()
    assert review.table.item(0, 0).text() == "需核对" and review.table.item(0, 6).text() == "0"
    assert "本期账单已付" in review.details.toPlainText() and row.no in review.details.toPlainText()
    assert review.details.verticalScrollBar().maximum() == 0 and not review.bill_btn.isVisible()
    assert page.model.payment(row, CUTOVER) == "已付" and not page.pending.isVisible()


def test_contract_review_can_filter_copy_jump_and_export_original_selection(page, tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from core.payment_contracts import ContractIssue
    from windows.payment import contract_review
    from windows.payment.assignment import ConflictDialog

    issue = ContractIssue(CUTOVER, "甲球房", "B1", "正式", "严重", "账单合同与设备绑定不一致。",
                          3, 2, 0, 1, 1, bill_ids=("101",))
    other = replace(issue, level="提醒", contract="B2", club="乙球房", tables=("0010",), bill_ids=())
    check = replace(issue, level="核对", contract="T3", kind="试用", tables=("002",), bill_ids=())
    page.model.contract_issues[CUTOVER] = [other, check, issue]
    page.model.contract_alerts[2, CUTOVER] = [issue]
    before = page.session.cache.read_bytes()
    dialog = ConflictDialog(page, CUTOVER, contracts=True)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    dialog.resize(dialog.minimumSize())
    dialog.show()
    QApplication.processEvents()
    review = dialog.contract_page
    table = review.table
    assert review.filtered_rows == [issue, check, other] and not table.horizontalScrollBar().maximum()
    for control in (review.scope, review.search, review.details, review.bill_btn, review.copy_contract,
                    review.copy_tables, review.export_btn, review.close_btn):
        assert control.isVisible() and review.rect().contains(control.geometry())
    table.horizontalHeader().sectionClicked.emit(0)
    assert review.filtered_rows == [other, check, issue] and issue.reason in review.details.toPlainText()
    table.setColumnWidth(1, 225)
    review.scope.setCurrentItem("提醒")
    assert review.filtered_rows == [other] and not review.bill_btn.isVisible()
    review.search.setText("甲")
    assert review.empty.isVisible() and not review.export_btn.isEnabled()

    # 只关联到旧台账桌号的账单也能从详情定位，不能误选前缀相同的桌号。
    dialog.show_contracts("001")
    assert review.filtered_rows == [issue] and table.columnWidth(1) == 225
    assert review.scope.currentRouteKey() == "all" and "001" in review.details.toPlainText()
    review.copy_tables.click()
    assert QApplication.clipboard().text() == "001"
    review.copy_contract.click()
    assert QApplication.clipboard().text() == "B1"
    review.bill_btn.click()
    assert dialog.stack.currentWidget() is dialog.bill_page and dialog.current_bill().id == "101"
    dialog.show_contracts()
    assert review.filtered_rows == [issue] and page.session.cache.read_bytes() == before

    path = tmp_path / "contracts.xlsx"

    def refresh_while_choosing_path(*_):
        assert page.session.apply_local(_ledger())
        return str(path), ""

    monkeypatch.setattr(contract_review.QFileDialog, "getSaveFileName", refresh_while_choosing_path)
    review.export_btn.click()
    book = load_workbook(path)
    try:
        header, row = book.active.values
        result = dict(zip(header, row, strict=True))
        assert result["级别"] == "严重" and result["合同编号"] == "B1"
        assert result["核对原因"] == issue.reason and result["关联桌号"] == "001"
        assert result["实际绑定数"] == "0" and result["账单 ID"] == "101"
    finally:
        book.close()

    # 缺少同期资料的旧缓存不能显示成已核对且零异常。
    page.model.contract_issues.pop(CUTOVER, None)
    page.session.changed.emit(page.ledger, page.model)
    assert page.contracts.isVisible() and page.contracts.text() == "合同核对 (待同步)"
    assert CUTOVER in page.contracts.toolTip()
    assert "待同步" in dialog.pivot.widget("contracts").text()
    assert review.empty.isVisible() and "重新同步" in review.empty.text()
    assert not review.copy_tables.isVisible() and not review.export_btn.isEnabled()


def test_contract_bill_and_binding_counts_follow_bill_not_filter(page, monkeypatch, tmp_path):
    from openpyxl import load_workbook
    from windows.payment import assignment

    # 两桌都绑了合同，本期账单只收一桌。同球房还存在另一份合同。
    original = page.ledger
    first, second = original.snapshots[CUTOVER]
    meta = {**original.table_meta, "contracts": {
        "1": dict(contractNo="B1", clubName=first.club, equipmentNum="2"),
        "2": dict(contractNo="B2", clubName=first.club, equipmentNum=4),
    }, "equipments": [dict(contractId=1, tableNo=no) for no in ("001", "002", "002")]}
    ledger = original.synced(CUTOVER, [replace(first, pay_count=1), replace(second, count=3, pay_count=-1)], meta)
    assert page.session.apply_local(ledger)
    dialog = page._open_conflict(CUTOVER, "101")
    dialog.keyword.setText("001")
    assert dialog.candidates.count() == 1
    assert {k: v.text() for k, v in dialog.count_labels.items()} == {
        "合同设备数": "2 台", "账单设备数": "1 台", "实际绑定数": "2 台"}
    assert dialog.facts["收费设备数"].text() == "1 台"
    assert dialog.binding_label.text().endswith("001、002")

    # 切换账单后，窗口和导出按各自的合同显示。没有绑定和没有数据分开处理。
    dialog.next_btn.click()
    assert dialog.current_bill().id == "102"
    assert dialog.counts == (4, 3, 0)
    assert dialog.binding_label.text().endswith("未绑定")
    path = tmp_path / "pending.xlsx"

    def refresh_while_choosing_path(*_):
        assert page.session.apply_local(original)
        return str(path), ""

    monkeypatch.setattr(assignment.QFileDialog, "getSaveFileName", refresh_while_choosing_path)
    monkeypatch.setattr("core.utils.show_info_bar", lambda *a, **kw: None)
    dialog.export_btn.click()
    assert dialog.counts == (None, 1, None)
    book = load_workbook(path)
    try:
        header, *rows = book.active.values
        columns = (*dialog.count_labels, "接口绑定桌号", "收费设备数")
        assert [[row[header.index(k)] for k in columns] for row in rows] == [
            ["2", "1", "2", "001、002", "1"], ["4", "3", "0", None, None]]
    finally:
        book.close()
    dialog.bill_search.setText("无匹配")
    assert not dialog.count_bar.isVisible()


def test_unbound_reason_and_amount_fit_in_smallest_review_window(page):
    from windows.payment.details import MonthDetailDialog

    original = page.ledger
    bill = replace(original.snapshots[CUTOVER][0], pay_count=1)
    meta = dict(original.table_meta, contracts={"1": dict(contractNo="B1", clubName=bill.club, equipmentNum=2)},
                equipments=[dict(contractNo="B2", tableNo="003")])
    meta["roster"] = [dict(row, feeStatus=fee) for row, fee in zip(meta["roster"], (0, 50))]
    assert page.session.apply_local(original.synced(CUTOVER, [bill], meta))
    page._open_month(page.model.current[0], CUTOVER)
    detail = page.window().findChild(MonthDetailDialog)
    reason = detail.value_of("待核原因")
    assert len(reason.splitlines()) == 3 and "本期未绑定球桌" in reason
    detail.reject()

    dialog = page._open_conflict(CUTOVER, bill.id)
    dialog.resize(dialog.minimumSize())
    QApplication.processEvents()
    assert dialog.reason.text() == reason and dialog.counts == (2, 1, 0)
    assert dialog.reason.height() >= dialog.reason.heightForWidth(dialog.reason.width())
    amount = dialog.facts["应付参考"]
    assert amount.parentWidget().rect().contains(amount.geometry())


def test_trial_review_opens_correct_bill_and_prioritizes_trial_without_assigning(page):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.details import MonthDetailDialog

    # 同店首桌已付，第二桌仍绑试用合同。本期另有一笔未绑定的正式账单。
    first, second = page.ledger.bindings[:2]
    paid, due = page.ledger.snapshots[CUTOVER]
    trial = "TRY-02"
    due = replace(due, state="0", pay_count=1)
    meta = dict(roster=page.ledger.table_meta["roster"],
                contracts={"2": dict(contractNo=due.contract, clubName=due.club, startTime="2026-12-01",
                                     contractState="EFFECTIVE", equipmentNum=1)},
                trial_contracts={"3": dict(contractNo=trial, clubName=due.club, startTime="2026-11-01")},
                equipments=[dict(tableNo=first.no, clubName=paid.club, contractNo=paid.contract),
                            dict(tableNo=second.no, clubName=due.club, contractNo=trial)])
    ledger = Ledger([first, second]).synced(CUTOVER, [paid, due], meta)
    assert page.session.apply_local(ledger)
    page.page_size = 20
    page.set_period(CUTOVER)
    page.pay_state.setCurrentText("试用")
    assert page.filtered_rows == [second] and page.cards[3].detail.text() == "疑似试用转正 1 桌"
    col = next(c for c, m in page.month_columns.items() if m == CUTOVER)
    item = page.table.item(0, col)
    assert item.text() == "试用" and "账单待核" in item.toolTip() and not item.icon().isNull()
    page.table.cellDoubleClicked.emit(0, col)
    detail = page.window().findChild(MonthDetailDialog)
    assert detail.state == "试用" and detail.contract == trial and not detail.pending
    assert detail.yesButton.text() == "复制合同编号"
    link, = [w for w in detail.summary.findChildren(QAbstractButton) if due.contract in w.text()]
    assert link.cursor().shape() == Qt.CursorShape.PointingHandCursor
    link.click()
    dialog = page.findChild(ConflictDialog)
    assert dialog.isVisible() and dialog.current_bill() == due
    assert dialog.counts == (1, 1, 0) and not dialog.related_rows
    reason = dialog.reason.text()
    assert dialog.reason.cursor().shape() == Qt.CursorShape.IBeamCursor
    assert "账单收费设备数 1 台，实际绑定 0 台" in reason and f"桌号 {second.no}，试用合同 {trial}" in reason
    assert dialog.candidates.count() == 2 and dialog.desk_scope.currentIndex() == 1
    target = dialog.candidates.item(0)
    assert target.data(Qt.UserRole) == second.row and "疑似试用转正" in target.text()
    dialog.desk_scope.setCurrentIndex(0)
    assert dialog.candidates.count() == 1 and trial in dialog.candidates.item(0).text()
    assert not page.model.conflicts and (second.row, CUTOVER) not in page.model.matches
    assert not ledger.manual_links and not page.model.groups(CUTOVER)[2]


def test_unknown_counts_and_month_specific_bindings():
    from windows.payment.assignment import _review_counts

    ledger = _ledger()
    bill = ledger.snapshots[CUTOVER][0]
    # 旧账期只有空映射，后续月份传回的设备清单不能证明该月为零。
    ledger.table_meta.pop("contract_sources", None)
    ledger.table_meta.update(contracts=None, equipments=[dict(contractNo="B2", tableNo="003")])
    assert _review_counts(ledger, CUTOVER, bill) == ((None, 1, None), ())
    contract = dict(contractNo=bill.contract, clubName=bill.club, equipmentNum="2")
    ledger.table_meta["contracts"] = {"0": None, "1": contract}
    ledger.bridge_by_month.update({CUTOVER: {"B1": ["01-a", "01-A"]}, "2027-01": {"B1": ["002", "003"]}})
    assert _review_counts(ledger, CUTOVER, bill) == ((2, 1, 1), ("01-A",))
    assert _review_counts(ledger, "2027-01", bill) == ((2, 1, 2), ("002", "003"))
    assert _review_counts(ledger, CUTOVER, replace(bill, contract="")) == ((None, 1, None), ())
    ledger.table_meta["contracts"]["2"] = dict(contract, equipmentNum="3")
    assert _review_counts(ledger, CUTOVER, bill) == ((None, 1, None), ())

    # 新版快照按月取同期合同台数。后来扩充设备不会增加十二月的合同设备数。
    old = _ledger().synced(CUTOVER, [bill], {"contracts": {"1": contract}})
    latest = old.synced("2027-01", [replace(bill, id="201")], {
        "contracts": {"1": dict(contract, equipmentNum="3")}})
    assert _review_counts(latest, CUTOVER, bill)[0][0] == 2
    assert _review_counts(latest, "2027-01", latest.snapshots["2027-01"][0])[0][0] == 3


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
            client.sign_in("offline")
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
