"""核对设备差异，保留历史收款记录和多录、更名处理说明。"""
from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QHBoxLayout,
                               QHeaderView, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, FluentIcon, LineEdit,
                            PrimaryPushButton, PushButton, SearchLineEdit, SegmentedWidget,
                            TableWidget, TextEdit)

from core.payment_ledger import export_xlsx, text
from core.table_shortcuts import bind_table_copy_shortcut
from database.table_db import natural_sort_key
from windows.payment.common import COLUMN_WIDTHS, SIZE, SPACE


KINDS = ("仅历史台账", "场地不符", "重复桌号", "场地缺失")
HEADERS = ("差异类型", "桌号", "设备 ID", "当前球房", "当前场地号", "历史球房", "历史场地号", "台账行号", "处理说明")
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
    if keyword in model.difference_note(entry).casefold():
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
            text(history.venue) if history else "", source, model.difference_note(entry)]


def _candidate_text(entry):
    return "\n".join(_history_text(row) for row in entry.candidates)


def _history_text(row):
    return f"第 {row.row} 行　{row.club or '—'}　场地号 {row.venue or '—'}　桌号 {row.no or '—'}"


def _editable(entry):
    return bool(entry and entry.history and (entry.kind == "仅历史台账" or entry.can_correct_name))


def _rename_key(entry):
    if entry and entry.can_correct_name:
        return entry.current.venue, entry.history.club, entry.current.club
    return None


class DifferencePage(QWidget):
    """在核对窗口内处理历史多录和同场地球房更名。"""

    open_bill = Signal(str)

    def __init__(self, parent, session, month):
        super().__init__(parent)
        self.session = session
        self.month = month
        self.model = session.model
        self.filtered_rows = []
        self._entry = None
        self._rename_group = ()
        self._applying = False
        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        root.setSpacing(SPACE["sm"])
        self._setup_filters(root)
        self._setup_table(root)
        self._setup_actions(root)
        self.session.changed.connect(self.refresh)
        self.session.status.connect(self._controls)
        self.session.assignment_finished.connect(self._apply_finished)
        self.refresh()

    def _setup_filters(self, root):
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        self.scope = SegmentedWidget(self)
        self.scope.addItem("pending", "待处理")
        self.scope.addItem("resolved", "已处理")
        self.scope.setCurrentItem("pending")
        self.kind = ComboBox(self)
        self.kind.setAccessibleName("差异类型")
        self.kind.addItems(["全部差异", *KINDS])
        self.kind.setFixedWidth(SIZE["field_narrow"])
        self.search = SearchLineEdit(self)
        self.search.setAccessibleName("球房、桌号、场地号、设备 ID、台账行号、处理说明")
        self.search.setPlaceholderText("球房、桌号、行号")
        self.search.setMaximumWidth(SIZE["field_wide"])
        self.count = CaptionLabel(self)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出差异", self)
        bar.addWidget(self.scope, 0, Qt.AlignmentFlag.AlignLeft)
        bar.addWidget(self.kind)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.count)
        bar.addStretch()
        bar.addWidget(self.export_btn)
        root.addLayout(bar)
        status = QHBoxLayout()
        self.summary = BodyLabel(self)
        self.summary.setToolTip("各项按差异记录统计，重号按设备计")
        self.message = CaptionLabel(self)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.message.setWordWrap(True)
        status.addWidget(self.summary)
        status.addWidget(self.message, 1)
        root.addLayout(status)
        self.scope.currentItemChanged.connect(self._filter)
        self.kind.currentIndexChanged.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        self.export_btn.clicked.connect(self._export)

    def _setup_table(self, root):
        self.table = TableWidget(self)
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
                                    None, venue_width, None, venue_width, SIZE["field_narrow"], None)):
            if size:
                self.table.setColumnWidth(col, size)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        bind_table_copy_shortcut(self.table)
        self.table.itemSelectionChanged.connect(self._selection)
        root.addWidget(self.table, 1)

        self.empty = BodyLabel(self)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty, 1)
        self.details = TextEdit(self)
        self.details.setReadOnly(True)
        self.details.setFixedHeight(SIZE["overview_card"])
        root.addWidget(self.details)

    def _setup_actions(self, root):
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        self.copy_btn = PushButton(FluentIcon.COPY, "复制桌号", self)
        self.bill_choice = ComboBox(self)
        self.bill_choice.setAccessibleName("同球房账单")
        self.bill_choice.setMinimumWidth(SIZE["field_mid"])
        self.bill_choice.setMaximumWidth(SIZE["field_wide"])
        self.bill_btn = PushButton("核对账单", self)
        self.batch = CheckBox(self)
        self.batch.setToolTip("限筛选结果中的同一对新旧球房名称")
        self.note = LineEdit(self)
        self.note.setPlaceholderText("备注（选填）")
        self.note.setMaxLength(100)
        self.note.setToolTip("备注最多 100 字")
        self.note.setMaximumWidth(SIZE["field_wide"])
        self.confirm_btn = PrimaryPushButton("确认多录", self)
        self.undo_btn = PushButton("撤销处理", self)
        self.close_btn = PushButton("关闭", self)
        for button in (self.confirm_btn, self.undo_btn, self.bill_btn, self.close_btn):
            button.setMinimumWidth(SIZE["button_min_w"])
        bar.addWidget(self.copy_btn)
        bar.addWidget(self.bill_choice, 1)
        bar.addWidget(self.bill_btn)
        bar.addStretch()
        bar.addWidget(self.batch)
        bar.addWidget(self.note, 1)
        bar.addWidget(self.confirm_btn)
        bar.addWidget(self.undo_btn)
        bar.addWidget(self.close_btn)
        root.addLayout(bar)

        self.close_btn.clicked.connect(lambda: self.window().close())
        self.copy_btn.clicked.connect(self._copy)
        self.batch.toggled.connect(self._show_details)
        self.confirm_btn.clicked.connect(lambda: self._apply(False))
        self.undo_btn.clicked.connect(lambda: self._apply(True))
        self.bill_choice.currentIndexChanged.connect(self._controls)
        self.bill_btn.clicked.connect(self._open_bill)

    @property
    def resolved(self):
        return self.scope.currentRouteKey() == "resolved"

    def refresh(self, *_):
        self.model = self.session.model
        self.scope.widget("pending").setText(f"待处理 {len(self.model.differences):,}")
        self.scope.widget("resolved").setText(f"已处理 {len(self.model.resolved_differences):,}")
        self._filter(refresh=True)

    def _filter(self, *_, refresh=False):
        # 更名需要对照两边的名称和设备 ID，只有多录记录时仍把空间留给处理说明。
        resolved = self.resolved
        source = self.model.resolved_differences if resolved else self.model.differences
        self.kind.setVisible(not resolved)
        renamed = sum(row.can_correct_name for row in source) if resolved else 0
        summary = "原表多录，历史收款记录保留。" if resolved else _summary(self.model)
        self.summary.setText(f"原表多录 {len(source) - renamed}　球房更名 {renamed}" if renamed else summary)
        for col in (2, 3, 4):
            self.table.setColumnHidden(col, resolved and not renamed)
        self.table.setColumnHidden(len(HEADERS) - 1, not resolved)
        kind = self.kind.currentText() if not resolved and self.kind.currentIndex() > 0 else ""
        term = self.search.text().strip().casefold()
        self.filtered_rows = [row for row in source
                              if (not kind or row.kind == kind) and (not term or _matches(row, self.model, term))]
        count = len(self.filtered_rows)
        self.count.setText(f"共 {count:,} 条")
        self.export_btn.setEnabled(bool(count))
        self.table.setVisible(bool(count))
        self.details.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.empty.setText("没有符合条件的差异" if source else
                           "暂无已处理的设备差异" if resolved else "暂无待处理的设备差异")

        # 更新列表期间不读取旧选区，避免复制到筛选前的桌号。
        self.table.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.table):
                self.table.clearSelection()
                self.table.clearContents()
                self.table.setRowCount(count)
                for index, entry in enumerate(self.filtered_rows):
                    for col, value in enumerate(_cells(entry, self.model)):
                        item = QTableWidgetItem(value or "—")
                        if HEADERS[col] == "台账行号":
                            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                        if value:
                            item.setToolTip(value)
                        self.table.setItem(index, col, item)
                # 确认和外部刷新后不自动选中下一条，避免连点处理另一张桌。
                if count and self._entry in self.filtered_rows:
                    self.table.selectRow(self.filtered_rows.index(self._entry))
                elif count and (not refresh or self._entry is None):
                    self.table.selectRow(0)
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
        if self._entry != entry:
            self.note.clear()
            self.message.clear()
        self._entry = entry
        self.copy_btn.setText("复制桌号")
        self.copy_btn.setEnabled(bool(entry and _number(entry)))
        # 筛选、换行或刷新都要重新确认范围，预览和保存共用这次筛选出的同组桌台。
        key = _rename_key(entry)
        self._rename_group = (tuple(row for row in self.filtered_rows if _rename_key(row) == key)
                              if key and not self.resolved else ())
        with QSignalBlocker(self.batch):
            self.batch.setChecked(False)
        self.batch.setText(f"同场地更名（共 {len(self._rename_group)} 桌）")
        self.batch.setVisible(len(self._rename_group) > 1)
        self.note.setAccessibleName("更名备注" if key else "多录备注")
        self.confirm_btn.setText("确认更名" if key else "确认多录")
        self._set_bills(entry)
        self._controls()
        self._show_details()

    def _show_details(self):
        entry = self._entry
        if not entry:
            self.details.clear()
            return
        # 批量预览多出一行桌号，两侧的球房名和处理说明仍需一起看清。
        extra = SIZE["control"] if self.batch.isChecked() else 0
        self.details.setFixedHeight(SIZE["overview_card"] + extra)
        lines = []
        if self.batch.isChecked():
            numbers = sorted((_number(r) for r in self._rename_group), key=natural_sort_key)
            lines.append("本次更名桌号　" + "、".join(numbers))
        if entry.current:
            row = entry.current
            device_id = text(self.model.device(row).get("id"))
            lines.append(f"球桌管理　{row.club or '—'}　场地号 {row.venue or '—'}　"
                         f"桌号 {row.no or '—'}　设备 ID {device_id or '—'}")
            lines.append("　".join(f"{title} {value or '—'}"
                                  for (title, _), value in zip(DEVICE_FIELDS, self._device(entry))))
        if entry.history:
            lines.append("历史台账　" + _history_text(entry.history))
        if entry.can_correct_name:
            note = self.model.difference_note(entry)
            lines.append("处理说明　" + note if note else "更名后按当前球房关联设备，历史名称和收款记录保留。")
        if entry.kind == "仅历史台账":
            row = entry.history
            note = self.model.difference_note(entry)
            lines.append("处理说明　" + note if note else "球桌管理中没有同号设备，历史收款记录保留。")
            if row.club and row.venue:
                numbers = {r.no for r in self.model.current if r.club == row.club and r.venue == row.venue and r.no}
                if numbers:
                    lines.append("同场地桌号　" + "、".join(sorted(numbers, key=natural_sort_key)))
        if entry.candidates:
            lines.append("候选历史行　" + _candidate_text(entry))
        self.details.setPlainText("\n".join(lines))

    def _set_bills(self, entry):
        # 优先定位同球房待核账单。没有待核时才回查人工归属，避免打开无法核对的自动匹配项。
        rows = (entry.current, entry.history, *entry.candidates) if entry else ()
        clubs = {r.club for r in rows if r and r.club}
        bills = [b for b in self.model.unmatched.get(self.month, ()) if b.club in clubs]
        if clubs and not bills:
            bills = [b for b in self.model.manual_records.get(self.month, ()) if b.club in clubs]
        with QSignalBlocker(self.bill_choice):
            self.bill_choice.clear()
            if len(bills) > 1:
                self.bill_choice.addItem("选择账单")
            for bill in bills:
                label = f"账单 {bill.id}　{bill.contract or '未绑合同'}　{bill.club}"
                self.bill_choice.addItem(label, userData=bill.id)
        self.bill_choice.setVisible(len(bills) > 1)
        self.bill_btn.setVisible(bool(bills))

    def _open_bill(self):
        bill_id = self.bill_choice.currentData()
        if bill_id and self._selected() and not self._applying:
            self.open_bill.emit(bill_id)

    def _controls(self, *_):
        editable = _editable(self._entry)
        available = editable and not self._applying and not self.session.task
        self.note.setVisible(editable and not self.resolved)
        self.confirm_btn.setVisible(editable and not self.resolved)
        self.undo_btn.setVisible(editable and self.resolved)
        self.confirm_btn.setEnabled(available and not self.resolved)
        self.undo_btn.setEnabled(available and self.resolved)
        self.bill_btn.setEnabled(bool(self.bill_choice.currentData()) and not self._applying)
        for control in (self.table, self.scope, self.kind, self.search, self.batch, self.note, self.bill_choice):
            control.setEnabled(not self._applying)

    def _apply(self, undo):
        entry = self._selected()
        if (self._applying or self.session.task or not _editable(entry) or self._entry != entry
                or self.resolved != undo):
            return
        if self.model is not self.session.model:
            self.refresh()
            self.message.setText("收款数据已更新，请重新核对。")
            return
        group = self._rename_group if self.batch.isChecked() and not undo else ()
        note = None if undo else self.note.text().strip()
        try:
            if len(group) > 1:
                ledger = self.session.ledger.with_difference_resolutions(group, note)
            else:
                ledger = self.session.ledger.with_difference_resolution(entry, note)
        except ValueError as error:
            self.message.setText(str(error))
            return

        # 本机保存同步返回。共享保存由发起操作的页面接收结果，失败时保留原选择和备注。
        target = f"第 {entry.history.row} 行　{entry.history.no}"
        if entry.can_correct_name:
            if len(group) > 1:
                target = f"{entry.current.venue}　{len(group)} 桌"
            message = f"{target} 已撤销更名。" if undo else f"{target} 已确认更名。"
        else:
            message = f"{target} 已撤销多录确认。" if undo else f"{target} 已确认原表多录。"
        self._applying = True
        self._controls()
        self.message.setText("正在保存设备差异")
        accepted = self.session.apply_local(ledger, message)
        if not accepted or not self.session.shared:
            self._apply_finished(message if accepted else self.session.message)

    def _apply_finished(self, message):
        if self._applying:
            self._applying = False
            self._controls()
            self.message.setText(message)

    def _copy(self):
        entry = self._selected()
        if entry and _number(entry):
            QApplication.clipboard().setText(_number(entry))
            self.copy_btn.setText("已复制")

    def _export(self):
        if not self.filtered_rows:
            return
        # 文件选择期间共享账本可能更新，导出用户打开对话框时看到的这一批。
        prefix = "设备差异_已处理" if self.resolved else "设备差异"
        headers = [*HEADERS, *(name for name, _ in DEVICE_FIELDS), "候选历史行"]
        rows = [[*_cells(row, self.model), *self._device(row), _candidate_text(row)]
                for row in self.filtered_rows]
        path, _ = QFileDialog.getSaveFileName(self, "导出设备差异", f"{prefix}_{self.month}.xlsx",
                                              "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            count = export_xlsx(path, headers, rows, sheet_title="设备差异")
        except PermissionError:
            self.message.setText("导出失败，文件被占用或没有写入权限。")
        except (OSError, ValueError, ImportError):
            self.message.setText("导出失败，请检查保存位置和数据。")
        else:
            self.message.setText(f"已导出 {count:,} 条设备差异")
