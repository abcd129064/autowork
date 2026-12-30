"""设备差异弹窗只读核对两侧记录，重号设备单列，导出与筛选一致。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QWidget

from core.payment_ledger import Binding, CollectionView, CUTOVER, HISTORY, Ledger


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
    from windows.payment.reconciliation import ReconciliationDialog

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
    page = QWidget(host)
    page.model = CollectionView(Ledger(history, table_meta={"roster": devices}))
    host.show()
    popup = ReconciliationDialog(page, CUTOVER)
    popup.show()
    app.processEvents()
    try:
        yield popup
    finally:
        host.hide()
        host.deleteLater()
        app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_compare_current_and_history_without_binding(dialog, monkeypatch):
    assert dialog.rect().contains(dialog.widget.geometry())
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
        dialog.yesButton.click()
    assert copied == ["001"] and dialog.isVisible()
    dialog.search.setText("003")
    assert dialog.empty.isVisible() and not dialog.export_btn.isEnabled()
    assert not dialog.yesButton.isEnabled() and not dialog.model.ledger.manual_links


def test_new_table_without_history_is_not_flagged_in_details(dialog):
    from windows.payment.details import MonthDetailDialog, TableDetailDialog
    from qfluentwidgets import TextEdit

    # 清单独有设备仍可查看每月状态，未找到对应账单不代表台账有差异。
    view = CollectionView(dialog.model.ledger.synced(CUTOVER, []))
    added = next(r for r in view.current if r.no == "002")
    month = MonthDetailDialog(dialog, view, added, CUTOVER)
    assert month.value_of("支付状态") == "待核对"
    assert month.value_of("来源") == "球桌管理清单"
    assert "设备差异" not in dict(month.pairs)
    table = TableDetailDialog(dialog, view, added, [CUTOVER])
    summary = table.findChild(TextEdit).toPlainText()
    assert "球桌管理清单" in summary and "台账一致" not in summary
    month.deleteLater()
    table.deleteLater()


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
