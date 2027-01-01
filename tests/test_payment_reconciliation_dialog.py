"""设备差异的双侧核对、历史多录、球房更名和账单定位。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QVBoxLayout, QWidget

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger


@pytest.fixture
def dialog(tmp_path, monkeypatch):
    from core import app_paths, perf
    from database import backend

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(perf, "get_animation", lambda *_: False)
    monkeypatch.setattr(perf, "_over_dpi_degrade", lambda *_: False)
    app = QApplication.instance() or QApplication([])
    from windows.payment.reconciliation import DifferencePage
    from windows.payment.session import PaymentSession

    # 004 在两侧各有两条，设备 ID 不同，历史候选的场地号也不同。
    row = Binding(3, "历史球房", "B2", "003", "", "", "", "", "", {m: "/" for m in HISTORY})
    history = [row, replace(row, row=4, no="001"), replace(row, row=6, no="004"),
               replace(row, row=7, no="004", venue="BB4", club="丙球房")]
    devices = [dict(id=101 + i, name=no, roomName="当前球房", roomCode="A1",
                    status=0, tableType=2, createTime="2026-12-08")
               for i, no in enumerate(("002", "001", "004", "004"))]
    devices[0].update(roomName="历史球房", roomCode="B2")
    devices[1].update(status=1, tableType=1)
    devices.append(dict(id=105, name="005", roomName="当前球房", roomCode="", status=2, tableType="斯诺克"))
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.resize(1000, 600)
    session = PaymentSession(host, tmp_path / "cache.json", tmp_path / "absent.xlsx")
    session.sign_in("offline")
    assert session.apply_local(Ledger(history, table_meta={"roster": devices}))
    page = DifferencePage(host, session, CUTOVER)
    QVBoxLayout(host).addWidget(page)
    host.show()
    app.processEvents()
    try:
        yield page
    finally:
        host.hide()
        host.deleteLater()
        app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_compare_current_and_history_without_binding(dialog, monkeypatch):
    assert dialog.window().rect().contains(dialog.geometry())
    assert dialog.table.editTriggers() == QAbstractItemView.EditTrigger.NoEditTriggers
    assert dialog.table.rowCount() == 5 and dialog.details.isReadOnly()
    summary = dialog.summary.text()
    assert summary == "仅历史台账 1　场地不符 1　重复桌号 2　场地缺失 1"
    assert "仅球桌管理" not in [dialog.kind.itemText(i) for i in range(dialog.kind.count())]
    dialog.kind.setCurrentText("场地缺失")
    assert "设备状态 退单" in dialog.details.toPlainText() and "斯诺克" in dialog.details.toPlainText()
    dialog.kind.setCurrentText("仅历史台账")
    assert dialog.table.rowCount() == 1 and dialog.table.item(0, 1).text() == "003"
    assert "球桌管理中没有同号设备" in dialog.details.toPlainText()
    assert "同场地桌号　002" in dialog.details.toPlainText()
    dialog.kind.setCurrentText("场地不符")
    assert dialog.table.rowCount() == 1 and dialog.table.item(0, 1).text() == "001"
    dialog.search.setText("历史球房")
    assert dialog.summary.text() == summary
    assert "当前球房" in dialog.details.toPlainText() and "第 4 行" in dialog.details.toPlainText()
    assert "候选" not in dialog.details.toPlainText()
    assert "设备状态 待核对" in dialog.details.toPlainText() and "球桌类型 待核对" in dialog.details.toPlainText()

    # 复制只取当前行桌号，筛选为空后不能沿用之前的选区。
    copied = []
    clipboard = SimpleNamespace(setText=copied.append)
    with monkeypatch.context() as patch:
        patch.setattr(QApplication, "clipboard", staticmethod(lambda: clipboard))
        dialog.copy_btn.click()
    assert copied == ["001"] and dialog.isVisible()
    dialog.search.setText("003")
    assert dialog.empty.isVisible() and not dialog.export_btn.isEnabled()
    assert not dialog.copy_btn.isEnabled() and not dialog.model.ledger.manual_links


def test_new_table_without_history_is_not_flagged_in_details(dialog):
    from windows.payment.details import MonthDetailDialog
    from windows.payment.detail_widgets import DetailValue

    # 清单独有设备仍可查看每月状态，未找到对应账单不代表台账有差异。
    view = CollectionView(dialog.model.ledger.synced(CUTOVER, []))
    added = next(r for r in view.current if r.no == "002")
    month = MonthDetailDialog(dialog, view, added, CUTOVER)
    assert month.value_of("支付状态") == "待核对"
    assert month.value_of("来源") == "球桌管理清单"
    assert "设备差异" not in dict(month.pairs)
    fields = {w.accessibleName(): w.raw for w in month.archive.body.findChildren(DetailValue)}
    assert fields["设备来源"] == "球桌管理清单" and "台账一致" not in fields.values()
    month.deleteLater()


def test_repeated_numbers_export_separate_devices_and_candidate_rows(dialog, monkeypatch, tmp_path):
    from openpyxl import load_workbook
    from windows.payment import reconciliation

    # 设备 ID 只对应一台，历史行号可同时命中两台同号设备。
    dialog.search.setText("104")
    assert dialog.table.rowCount() == 1 and dialog.table.item(0, 2).text() == "104"
    dialog.search.setText("7")
    assert dialog.table.rowCount() == 2
    dialog.search.setText(" bb4 ")
    assert dialog.table.rowCount() == 2
    assert "丙球房" in dialog.details.toPlainText()
    assert all(row.history is None for row in dialog.filtered_rows)
    target = tmp_path / "diff.xlsx"
    monkeypatch.setattr(reconciliation.QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    dialog.export_btn.click()

    book = load_workbook(target, read_only=True)
    try:
        headers, *records = book.active.values
        rows = [dict(zip(headers, values)) for values in records]
        assert [r["设备 ID"] for r in rows] == ["103", "104"]
        assert all(r["桌号"] == "004" and r["设备状态"] == "正常启动" for r in rows)
        assert all(r["球桌类型"] == "手动版本" for r in rows)
        assert all(r["台账行号"] == "候选 6、7" and "丙球房" in r["候选历史行"] for r in rows)
        assert all(not r["历史场地号"] and not r["历史球房"] for r in rows)
    finally:
        book.close()


def test_only_history_resolution_restores_without_changing_payments(dialog, monkeypatch):
    from windows.payment import reconciliation

    dialog.kind.setCurrentText("仅历史台账")
    assert dialog.note.isVisible() and dialog.confirm_btn.isEnabled()
    assert dialog.note.maxLength() == 100 and dialog.undo_btn.isHidden()
    session = dialog.session
    original = session.ledger
    dialog.note.setText("已向门店核实")
    dialog.confirm_btn.click()
    assert "确认原表多录" in dialog.message.text()
    assert len(dialog.model.differences) == 4 and len(dialog.model.resolved_differences) == 1
    assert not dialog.confirm_btn.isEnabled() and dialog.empty.isVisible()
    assert session.ledger.bindings == original.bindings and session.ledger.snapshots == original.snapshots
    assert session.ledger.manual_links == original.manual_links

    dialog.scope.setCurrentItem("resolved")
    dialog.search.setText("门店")
    assert dialog.table.rowCount() == 1 and dialog.undo_btn.isEnabled()
    assert dialog.confirm_btn.isHidden() and dialog.note.isHidden()
    note = dialog.model.difference_note(dialog.filtered_rows[0])
    assert "原表多录" in note and "已向门店核实" in note and note in dialog.details.toPlainText()
    assert note == dialog.table.item(0, dialog.table.columnCount() - 1).text()

    # 已处理页的导出行保留历史行号和实际处理说明。
    rows = []
    monkeypatch.setattr(reconciliation.QFileDialog, "getSaveFileName", lambda *_: ("result.xlsx", ""))
    monkeypatch.setattr(reconciliation, "export_xlsx",
                        lambda _, headers, data, **kw: rows.extend(dict(zip(headers, r)) for r in data) or len(data))
    dialog.export_btn.click()
    assert len(rows) == 1 and rows[0]["处理说明"] == note and rows[0]["台账行号"] == "3"
    dialog.undo_btn.click()
    assert session.ledger == original
    assert "已撤销" in dialog.message.text() and not dialog.model.resolved_differences
    dialog.search.clear()
    dialog.scope.setCurrentItem("pending")
    assert dialog.kind.currentText() == "仅历史台账" and dialog.table.rowCount() == 1
    assert not dialog.note.text()


def test_other_kinds_cannot_be_hidden_and_duplicate_history_stays_pending(dialog):
    session = dialog.session
    original = session.ledger
    for kind in ("场地不符", "重复桌号", "场地缺失"):
        dialog.kind.setCurrentText(kind)
        assert dialog.confirm_btn.isHidden() and dialog.undo_btn.isHidden() and dialog.note.isHidden()
        dialog._apply(False)
        assert session.ledger is original
    first = original.bindings[0]
    repeated = replace(original, bindings=[*original.bindings, replace(first, row=9)])
    assert session.apply_local(repeated)
    dialog.kind.setCurrentText("仅历史台账")
    dialog.confirm_btn.click()
    assert "无法唯一确认" in dialog.message.text() and len(dialog.filtered_rows) == 2
    assert not session.model.resolved_differences


def _rename_ledger():
    # 前三桌同组，后面分别换了场地、旧名和新名，不能跟着一起确认。
    groups = [("A1", "老球房", "新球房")] * 3 + [
        ("A2", "老球房", "新球房"), ("A1", "另一旧名", "新球房"), ("A1", "老球房", "另一新名")]
    history, devices = [], []
    for i, (venue, old, new) in enumerate(groups):
        no = ("01-01", "01-02", "01-11", "02-01", "01-03", "01-04")[i]
        history.append(Binding(i + 2, old, venue, no, "", "", "月收", "", "", dict.fromkeys(HISTORY, "已付")))
        devices.append(dict(id=201 + i, name=no, roomName=new, roomCode=venue, status=0))
    return Ledger(history, table_meta={"roster": devices})


def test_same_site_name_correction_defaults_to_one_and_keeps_lookup_and_undo(dialog, monkeypatch):
    from windows.payment import reconciliation

    original = _rename_ledger()
    assert dialog.session.apply_local(original)
    dialog.kind.setCurrentText("场地不符")
    assert dialog.confirm_btn.text() == "确认更名" and dialog.note.isVisible()
    assert dialog.batch.isVisible() and not dialog.batch.isChecked() and "3 桌" in dialog.batch.text()
    dialog.note.setText("门店已确认")
    dialog.confirm_btn.click()
    assert "已确认更名" in dialog.message.text()
    assert len(dialog.model.differences) == 5 and not dialog.confirm_btn.isEnabled()
    assert dialog.session.ledger.bindings == original.bindings
    assert not dialog.table.selectedItems()

    # 已处理页可按两侧名称、设备编号和备注检索，导出也保留这些核对依据。
    dialog.scope.setCurrentItem("resolved")
    for term in ("老球房", "新球房", "201", "门店已确认"):
        dialog.search.setText(term)
        assert dialog.table.rowCount() == 1
    assert dialog.undo_btn.isEnabled() and dialog.batch.isHidden() and dialog.confirm_btn.isHidden()
    for col, value in ((2, "201"), (3, "新球房"), (5, "老球房"), (8, "门店已确认")):
        assert not dialog.table.isColumnHidden(col)
        assert value in dialog.table.item(0, col).text() and value in dialog.details.toPlainText()
    exported = []
    monkeypatch.setattr(reconciliation.QFileDialog, "getSaveFileName", lambda *_: ("result.xlsx", ""))
    monkeypatch.setattr(reconciliation, "export_xlsx",
                        lambda _, headers, data, **kw: exported.extend(dict(zip(headers, r)) for r in data) or len(data))
    dialog.export_btn.click()
    record, = exported
    assert (record["设备 ID"], record["当前球房"], record["历史球房"]) == ("201", "新球房", "老球房")
    assert "门店已确认" in record["处理说明"]
    dialog.undo_btn.click()
    assert "已撤销更名" in dialog.message.text() and not dialog.model.resolved_differences
    assert len(dialog.model.differences) == 6


def test_batch_name_correction_is_limited_to_visible_group_and_undo_is_single(dialog):
    original = _rename_ledger()
    assert dialog.session.apply_local(original)
    dialog.kind.setCurrentText("场地不符")
    dialog.batch.click()
    assert "01-01、01-02、01-11" in dialog.details.toPlainText()
    dialog.table.selectRow(1)
    assert not dialog.batch.isChecked()
    dialog.batch.click()
    dialog.search.setText("01-0")
    assert not dialog.batch.isChecked() and "2 桌" in dialog.batch.text()
    dialog.batch.click()
    preview = dialog.details.toPlainText()
    assert "01-01、01-02" in preview and all(no not in preview for no in ("01-03", "01-04", "01-11"))
    dialog.confirm_btn.click()
    assert "2 桌" in dialog.message.text() and not dialog.table.selectedItems()
    assert {x.history.no for x in dialog.model.resolved_differences} == {"01-01", "01-02"}
    assert len(dialog.model.differences) == 4 and dialog.session.ledger.bindings == original.bindings

    dialog.scope.setCurrentItem("resolved")
    assert dialog.table.rowCount() == 2 and dialog.batch.isHidden()
    dialog.undo_btn.click()
    assert len(dialog.model.resolved_differences) == 1 and len(dialog.model.differences) == 5
    assert not dialog.table.selectedItems() and not dialog.undo_btn.isEnabled()


def test_filtered_single_name_correction_and_async_save_retry(dialog, monkeypatch):
    session = dialog.session
    assert session.apply_local(_rename_ledger())
    dialog.search.setText("01-01")
    assert dialog.batch.isHidden() and dialog.confirm_btn.isEnabled()
    dialog.search.clear()
    dialog.batch.click()
    dialog.note.setText("核实同一球房")
    writes = []
    monkeypatch.setattr(session, "shared", True)
    monkeypatch.setattr(session, "apply_local", lambda ledger, message: writes.append(ledger) or True)
    dialog.confirm_btn.click()
    dialog.confirm_btn.click()
    assert not dialog.batch.isEnabled() and len(writes) == 1
    assert len(CollectionView(writes[0]).resolved_differences) == 3
    session.assignment_finished.emit("未保存")
    assert dialog.batch.isEnabled() and dialog.batch.isChecked() and dialog.note.text() == "核实同一球房"
    assert dialog.message.text() == "未保存"
    dialog.refresh()
    assert not dialog.batch.isChecked()


def test_bookkeeping_result_belongs_to_initiating_page(dialog, monkeypatch):
    from windows.payment.reconciliation import DifferencePage

    session = dialog.session
    other = DifferencePage(dialog.window(), session, CUTOVER)
    dialog.kind.setCurrentText("仅历史台账")
    dialog.note.setText("核对后保留")
    writes = []

    # 模拟异步失败后重试，另一个窗口不显示本次操作的提示。
    def apply(ledger, message):
        writes.append((ledger, message))
        return True

    monkeypatch.setattr(session, "apply_local", apply)
    monkeypatch.setattr(session, "shared", True)
    dialog.confirm_btn.click()
    dialog.confirm_btn.click()
    assert len(writes) == 1 and not dialog.note.isEnabled()
    session.assignment_finished.emit("未保存")
    assert dialog.message.text() == "未保存" and not other.message.text()
    assert dialog.confirm_btn.isEnabled() and dialog.note.text() == "核对后保留"
    dialog.confirm_btn.click()
    ledger, message = writes[-1]
    session.ledger, session.model = ledger, CollectionView(ledger)
    session.changed.emit(ledger, session.model)
    session.assignment_finished.emit(message)
    assert dialog.message.text() == message and not other.message.text()
    assert len(other.model.resolved_differences) == 1
    session.assignment_finished.emit("另一笔账单的结果")
    assert dialog.message.text() == message and not other.message.text()


def test_bill_jump_requires_explicit_choice_and_does_not_assign(dialog):
    session = dialog.session
    opened = []
    dialog.open_bill.connect(opened.append)
    first = Bill("B01", "HT01", "历史球房", "不存在", 1, "0", False, "350", "")
    other = replace(first, id="B02", contract="HT02")
    different = replace(first, id="B03", club="其他球房")
    dialog.kind.setCurrentText("仅历史台账")
    assert session.apply_local(session.ledger.synced(CUTOVER, [first, different]))
    assert dialog.bill_btn.isVisible() and dialog.bill_choice.isHidden()
    dialog.bill_btn.click()
    assert opened == ["B01"]
    assert session.apply_local(session.ledger.synced(CUTOVER, [first, other, different]))
    assert dialog.bill_choice.isVisible() and not dialog.bill_btn.isEnabled()
    dialog.bill_btn.click()
    assert opened == ["B01"]
    assert dialog.bill_choice.count() == 3
    dialog.bill_choice.setCurrentIndex(2)
    dialog.bill_btn.click()
    assert opened == ["B01", "B02"] and not session.ledger.manual_links
    dialog.search.setText("不匹配")
    assert not dialog.bill_btn.isVisible() and dialog.bill_choice.currentData() is None


def test_bill_jump_can_revisit_manual_assignment(dialog):
    session = dialog.session
    bill = Bill("B01", "HT01", "历史球房", "", 1, "1", False, "350", "36")
    row = next(r for r in session.model.current if r.no == "002")
    ledger = session.ledger.synced(CUTOVER, [bill]).with_manual_link(bill.id, [row.row])
    assert session.apply_local(ledger)
    dialog.kind.setCurrentText("仅历史台账")
    opened = []
    dialog.open_bill.connect(opened.append)
    dialog.bill_btn.click()
    assert opened == [bill.id] and session.ledger.manual_links == ledger.manual_links


@pytest.mark.parametrize("rename", [False, True])
def test_minimum_review_window_fits_all_actions(dialog, rename):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.common import SIZE

    # 最窄窗口下，多笔账单下拉框、备注和两组操作都要同时可用。
    first = Bill("B01", "HT01", "新球房" if rename else "历史球房", "不存在", 1, "0", False, "350", "")
    other = replace(first, id="B02", contract="HT02")
    ledger = _rename_ledger() if rename else dialog.session.ledger
    assert dialog.session.apply_local(ledger.synced(CUTOVER, [first, other]))
    window = ConflictDialog(dialog, CUTOVER)
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.resize(SIZE["window_min_w"], SIZE["window_min_h"])
    window.pivot.setCurrentItem("devices")
    page = window.difference_page
    page.kind.setCurrentText("场地不符" if rename else "仅历史台账")
    window.show()
    QApplication.processEvents()
    try:
        assert window.width() == SIZE["window_min_w"] and window.height() == SIZE["window_min_h"]
        assert not page.table.horizontalScrollBar().maximum()
        controls = (page.scope, page.search, page.export_btn, page.details, page.copy_btn, page.bill_choice,
                    page.bill_btn, page.note, page.confirm_btn, page.close_btn)
        if rename:
            controls += (page.batch,)
        for control in controls:
            assert control.isVisible() and page.rect().contains(control.geometry())
            assert not any(control.geometry().intersects(other.geometry()) for other in controls if other is not control)
    finally:
        window.close()
        window.deleteLater()


def test_confirm_does_not_select_or_hide_next_history_row(dialog):
    session = dialog.session
    original = session.ledger
    another = replace(original.bindings[0], row=12, no="006")
    assert session.apply_local(replace(original, bindings=[*original.bindings, another]))
    dialog.kind.setCurrentText("仅历史台账")
    dialog.confirm_btn.click()
    dialog.confirm_btn.click()
    assert len(dialog.filtered_rows) == len(session.model.resolved_differences) == 1
    assert dialog.filtered_rows[0].history == another
    assert not dialog.confirm_btn.isEnabled() and not dialog.table.selectedItems()
    dialog.table.selectRow(0)
    assert dialog.confirm_btn.isEnabled() and not dialog.note.text()
