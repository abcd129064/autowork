"""只读核对球桌管理与历史台账的设备差异。"""
from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout,
                               QHeaderView, QTableWidgetItem)
from qfluentwidgets import (BodyLabel, CaptionLabel, ComboBox, FluentIcon, PushButton,
                            SearchLineEdit, TableWidget, TextEdit)

from core.design_tokens import DIALOG_SIZE
from core.payment_ledger import export_xlsx, text
from core.table_shortcuts import bind_table_copy_shortcut
from database.table_db import natural_sort_key
from windows.payment.common import COLUMN_WIDTHS, SIZE, SPACE
from windows.payment.dialogs import PaymentDialog


KINDS = ("仅历史台账", "场地不符", "重复桌号", "场地缺失")
HEADERS = ("差异类型", "桌号", "设备 ID", "当前球房", "当前场地号", "历史球房", "历史场地号", "台账行号")
DEVICE_FIELDS = (("设备状态", "status"), ("球桌类型", "tableType"), ("安装时间", "createTime"))
DEVICE_LABELS = {"status": {"0": "正常启动", "2": "退单"}, "tableType": {"2": "手动版本"}}


def _summary(model):
    # 固定的历史台账不随新装设备更新，台数净差不能作为待核数量。
    counts = Counter(entry.kind for entry in model.differences)
    return "　".join(f"{kind} {counts[kind]:,}" for kind in KINDS)


def _device_label(key, value):
    # 球桌类型也可能直接返回“斯诺克”等名称，未定义的数字枚举暂不推断含义。
    raw = text(value)
    if key in DEVICE_LABELS and raw.isdecimal():
        return DEVICE_LABELS[key].get(raw, "待核对")
    return raw


def _number(entry):
    row = entry.current or entry.history
    return text(row.no) if row else ""


def _matches(entry, model, keyword):
    if entry.current and keyword in text(model.device(entry.current).get("id")):
        return True
    return any(keyword in text(field).casefold()
               for row in (entry.current, entry.history, *entry.candidates) if row
               for field in (row.club, row.no, row.venue, row.row if row.row > 0 else ""))


def _cells(entry, model):
    current, history = entry.current, entry.history
    device = model.device(current) if current else {}
    # 重号的每个设备占一行，候选行只供核对，不填入已匹配的球房和场地。
    source = text(history.row) if history else ""
    if entry.candidates:
        source = "候选 " + "、".join(text(r.row) for r in entry.candidates)
    return [entry.kind, _number(entry), text(device.get("id")), text(current.club) if current else "",
            text(current.venue) if current else "", text(history.club) if history else "",
            text(history.venue) if history else "", source]


def _candidate_text(entry):
    return "\n".join(_history_text(row) for row in entry.candidates)


def _history_text(row):
    return f"第 {row.row} 行　{row.club or '—'}　场地号 {row.venue or '—'}　桌号 {row.no or '—'}"


class ReconciliationDialog(PaymentDialog):
    """按差异类型和两侧的设备信息筛选，导出顺序与显示顺序一致。"""

    def __init__(self, page, month):
        width, height = DIALOG_SIZE["L"]
        super().__init__(page, f"{month} 设备差异核对", "复制桌号", width=width, height=height)
        self.month = month
        self.model = page.model
        self.filtered_rows = []
        self.summary = BodyLabel(_summary(self.model), self.widget)
        self.summary.setWordWrap(True)
        self.summary.setToolTip("各项按差异记录统计，重号按设备计")
        self.viewLayout.addWidget(self.summary)

        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        self.kind = ComboBox(self.widget)
        self.kind.setAccessibleName("差异类型")
        self.kind.addItems(["全部差异", *KINDS])
        self.kind.setFixedWidth(SIZE["field_mid"])
        self.search = SearchLineEdit(self.widget)
        self.search.setAccessibleName("球房、桌号、场地号、设备 ID、台账行号")
        self.search.setPlaceholderText("球房、桌号、行号")
        self.search.setMaximumWidth(SIZE["field_wide"])
        self.count = CaptionLabel(self.widget)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出差异", self.widget)
        bar.addWidget(self.kind)
        bar.addWidget(self.search, 1)
        bar.addStretch()
        bar.addWidget(self.count)
        bar.addWidget(self.export_btn)
        self.viewLayout.addLayout(bar)

        self.table = TableWidget(self.widget)
        self.table.setColumnCount(len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])

        # 两侧球房列平分剩余空间，场地号与行号在小窗口里也能同时核对。
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        venue_width = COLUMN_WIDTHS["场地号"] + SPACE["lg"]
        for col, size in enumerate((venue_width, COLUMN_WIDTHS["桌号"], COLUMN_WIDTHS["场地号"],
                                    None, venue_width, None, venue_width, SIZE["field_narrow"])):
            if size:
                self.table.setColumnWidth(col, size)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        bind_table_copy_shortcut(self.table)
        self.viewLayout.addWidget(self.table, 1)

        self.empty = BodyLabel(self.widget)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewLayout.addWidget(self.empty, 1)
        self.details = TextEdit(self.widget)
        self.details.setReadOnly(True)
        self.details.setFixedHeight(SIZE["overview_card"])
        self.viewLayout.addWidget(self.details)
        self.message = CaptionLabel(self.buttonGroup)
        self.buttonLayout.insertWidget(0, self.message)

        self.kind.currentIndexChanged.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        self.table.itemSelectionChanged.connect(self._selection)
        self.export_btn.clicked.connect(self._export)
        self._filter()

    def _filter(self):
        kind = self.kind.currentText() if self.kind.currentIndex() > 0 else ""
        term = self.search.text().strip().casefold()
        self.filtered_rows = [row for row in self.model.differences
                              if (not kind or row.kind == kind) and (not term or _matches(row, self.model, term))]
        count = len(self.filtered_rows)
        self.count.setText(f"共 {count:,} 条")
        self.export_btn.setEnabled(bool(count))
        self.table.setVisible(bool(count))
        self.details.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.empty.setText("没有符合条件的差异" if self.model.differences else "暂无设备差异记录")
        self.message.clear()

        # 更新列表期间不读取旧选区，避免复制到筛选前的桌号。
        self.table.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.table):
                self.table.clearContents()
                self.table.setRowCount(count)
                for index, entry in enumerate(self.filtered_rows):
                    for col, value in enumerate(_cells(entry, self.model)):
                        item = QTableWidgetItem(value or "—")
                        if col == len(HEADERS) - 1:
                            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                        self.table.setItem(index, col, item)
                if count:
                    self.table.setCurrentCell(0, 0)
                    self.table.selectRow(0)
                    self.table.scrollToTop()
        finally:
            self.table.setUpdatesEnabled(True)
        self._selection()

    def _selected(self):
        index = self.table.currentRow()
        if self.table.selectedItems() and 0 <= index < len(self.filtered_rows):
            return self.filtered_rows[index]
        return None

    def _device(self, entry):
        device = self.model.device(entry.current) if entry.current else {}
        return [_device_label(key, device.get(key)) for _, key in DEVICE_FIELDS]

    def _selection(self):
        entry = self._selected()
        self.yesButton.setText("复制桌号")
        self.yesButton.setEnabled(bool(entry and _number(entry)))
        if not entry:
            self.details.clear()
            return
        lines = []
        if entry.current:
            row = entry.current
            lines.append(f"球桌管理　{row.club or '—'}　场地号 {row.venue or '—'}　桌号 {row.no or '—'}")
            lines.append("　".join(f"{title} {value or '—'}"
                                  for (title, _), value in zip(DEVICE_FIELDS, self._device(entry))))
        if entry.history:
            lines.append("历史台账　" + _history_text(entry.history))
        if entry.kind == "仅历史台账":
            row = entry.history
            lines.append("球桌管理中没有同号设备，历史收款记录保留。")
            if row.club and row.venue:
                numbers = {r.no for r in self.model.current if r.club == row.club and r.venue == row.venue and r.no}
                if numbers:
                    lines.append("同场地桌号　" + "、".join(sorted(numbers, key=natural_sort_key)))
        if entry.candidates:
            lines.append("候选历史行　" + _candidate_text(entry))
        self.details.setPlainText("\n".join(lines))

    def validate(self):
        entry = self._selected()
        if entry and _number(entry):
            QApplication.clipboard().setText(_number(entry))
            self.yesButton.setText("已复制")
        return False

    def _export(self):
        if not self.filtered_rows:
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出设备差异", f"设备差异_{self.month}.xlsx",
                                              "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        headers = [*HEADERS, *(name for name, _ in DEVICE_FIELDS), "候选历史行"]
        rows = [[*_cells(row, self.model), *self._device(row), _candidate_text(row)]
                for row in self.filtered_rows]
        try:
            count = export_xlsx(path, headers, rows, sheet_title="设备差异")
        except PermissionError:
            self.message.setText("导出失败，文件被占用或没有写入权限。")
        except (OSError, ValueError, ImportError):
            self.message.setText("导出失败，请检查保存位置和数据。")
        else:
            self.message.setText(f"已导出 {count:,} 条设备差异")
