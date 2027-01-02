"""按账期核对合同、设备绑定和收费台数，未出账的合同也能单独查看。"""
from collections import Counter, defaultdict

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QTableWidgetItem,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, FluentIcon, PushButton, SearchLineEdit,
                            SegmentedWidget, TextEdit, getFont, isDarkTheme, qconfig)

from core.design_tokens import UI_V2, text_color
from core.payment_ledger import export_xlsx
from database.table_db import natural_sort_key
from windows.payment.common import COLUMN_WIDTHS, SIZE, SPACE
from windows.record_widgets import RecordTable


_LEVELS = {"严重": "严重", "核对": "需核对", "提醒": "提醒"}
_COLORS = {"严重": "danger", "核对": "warning", "提醒": "info"}
_COUNTS = ("合同设备数", "合同收费数", "实际绑定数", "账单设备数", "账单收费数")
_HEADERS = ("级别", "球房", "合同编号", "类型", *_COUNTS)


def _cells(issue):
    return [_LEVELS[issue.level], issue.club, issue.contract, issue.kind, issue.equipment_count,
            issue.pay_count, issue.bound_count, issue.bill_count, issue.bill_pay_count]


class ContractReviewPage(QWidget):
    """核对记录只读，展示和导出都保留未知台数与零台的区别。"""

    open_bill = Signal(str)

    def __init__(self, parent, session, month):
        super().__init__(parent)
        self.session = session
        self.month = month
        self.filtered_rows = []
        self._selected = None
        self._located = ""
        self._sort_col = 0
        self._descending = False
        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        root.setSpacing(SPACE["sm"])
        self._setup_filters(root)
        self._setup_table(root)
        self._setup_actions(root)
        qconfig.themeChangedFinished.connect(self._colors)
        self.session.changed.connect(self.refresh)
        self.refresh()

    def _setup_filters(self, root):
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        self.scope = SegmentedWidget(self)
        self.scope.addItem("all", "全部")
        for key, title in _LEVELS.items():
            self.scope.addItem(key, title)
        self.scope.setCurrentItem("all")
        self.search = SearchLineEdit(self)
        self.search.setPlaceholderText("球房、桌号、合同")
        self.search.setAccessibleName("球房、桌号、合同编号、账单 ID")
        self.search.setMaximumWidth(SIZE["field_wide"])
        self.count = CaptionLabel(self)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出清单", self)
        bar.addWidget(self.scope)
        bar.addWidget(self.search, 1)
        bar.addWidget(self.count)
        bar.addStretch()
        bar.addWidget(self.export_btn)
        root.addLayout(bar)
        self.scope.currentItemChanged.connect(self._filter)
        self.search.textChanged.connect(self._filter)
        self.export_btn.clicked.connect(self._export)

    def _setup_table(self, root):
        self.table = RecordTable(self, row_height=SIZE["table_row"])
        self.table.setAccessibleName("合同核对清单")
        widths = [SIZE["button_min_w"], COLUMN_WIDTHS["球房"], COLUMN_WIDTHS["合同编号"],
                  SIZE["progress"], *[COLUMN_WIDTHS["场地号"]] * len(_COUNTS)]
        self.table.set_columns([(h, h, w) for h, w in zip(_HEADERS, widths)], expand=("球房", "合同编号"))
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._sort)
        self.table.itemSelectionChanged.connect(self._selection)
        root.addWidget(self.table, 1)
        self.empty = BodyLabel(self)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.empty, 1)
        self.details = TextEdit(self)
        self.details.setAccessibleName("核对原因和关联桌号")
        self.details.setReadOnly(True)
        self.details.setFixedHeight(SIZE["overview_card"])
        root.addWidget(self.details)

    def _setup_actions(self, root):
        bar = QHBoxLayout()
        bar.setSpacing(SPACE["sm"])
        self.message = CaptionLabel(self)
        self.message.setWordWrap(True)
        self.copy_contract = PushButton(FluentIcon.COPY, "复制合同号", self)
        self.copy_tables = PushButton(FluentIcon.COPY, "复制桌号", self)
        self.bill_btn = PushButton("核对账单", self)
        self.close_btn = PushButton("关闭", self)
        bar.addWidget(self.message, 1)
        for button in (self.bill_btn, self.copy_tables, self.copy_contract, self.close_btn):
            button.setMinimumWidth(SIZE["button_min_w"])
            bar.addWidget(button)
        root.addLayout(bar)
        self.copy_contract.clicked.connect(lambda: self._copy(self.copy_contract))
        self.copy_tables.clicked.connect(lambda: self._copy(self.copy_tables))
        self.bill_btn.clicked.connect(self._open_bill)
        self.close_btn.clicked.connect(lambda: self.window().close())

    def refresh(self, *_):
        model = self.session.model
        self.audited = self.month in model.contract_issues
        self.issues = model.contract_issues.get(self.month, ())
        self._bill_ids = {b.id for group in (model.unmatched, model.manual_records)
                          for b in group.get(self.month, ())}
        # 按旧台账归属的账单也能关联到桌台。桌号供检索、复制，实际绑定台数只取合同核对结果。
        links = defaultdict(set)
        for row in model.current:
            for issue in model.contract_alerts.get((row.row, self.month), ()):
                links[issue].add(row.no.upper())
        self._tables = {i: tuple(sorted(links[i].union(i.tables), key=natural_sort_key)) for i in self.issues}
        counts = Counter(i.level for i in self.issues)
        for key, title in _LEVELS.items():
            self.scope.widget(key).setText(f"{title} {counts[key]:,}")
        self._filter()

    def locate(self, table_no):
        # 详情跳转只看完整桌号，不能把 01-01 与 01-010 混在一起。
        with QSignalBlocker(self.scope):
            self.scope.setCurrentItem("all")
        self._located = table_no.strip().casefold()
        if not any(self._located == no.casefold() for tables in self._tables.values() for no in tables):
            self._located = table_no = ""
        if self.search.text() != table_no:
            self.search.setText(table_no)
            return
        self._filter()

    def _sort(self, column):
        self._descending = column == self._sort_col and not self._descending
        self._sort_col = column
        self._filter()

    def _sort_key(self, issue):
        if self._sort_col == 0:
            return tuple(_LEVELS).index(issue.level)
        value = _cells(issue)[self._sort_col]
        if _HEADERS[self._sort_col] in _COUNTS:
            return value if value is not None else -1
        return natural_sort_key(value)

    def _filter(self, *_):
        level = self.scope.currentRouteKey()
        term = self.search.text().strip().casefold()
        if self._located != term:
            self._located = ""

        def matches(issue):
            tables = self._tables[issue]
            if self._located:
                return any(term == no.casefold() for no in tables)
            fields = (issue.club, issue.contract, *tables, *issue.bill_ids)
            return not term or any(term in value.casefold() for value in fields)

        issues = [i for i in self.issues if (level == "all" or level == i.level) and matches(i)]
        self.filtered_rows = sorted(issues, key=self._sort_key, reverse=self._descending)
        count = len(issues)
        self.count.setText(f"共 {count:,} 条")
        self.export_btn.setEnabled(bool(count))
        self.table.setVisible(bool(count))
        self.details.setVisible(bool(count))
        self.empty.setVisible(not count)
        if not self.audited:
            self.empty.setText("缺少本月合同资料，请重新同步账单。")
        else:
            self.empty.setText("没有符合条件的核对记录" if self.issues else "本月暂无合同核对记录")
        order = Qt.SortOrder.DescendingOrder if self._descending else Qt.SortOrder.AscendingOrder
        self.table.setSortIndicator(self._sort_col, order)

        # 筛选和排序时沿用原来的选中项，刷新结束再显示详情，避免复制到旧行。
        digits = getFont(UI_V2["type"]["body"]["size"])
        if hasattr(QFont, "Tag"):
            digits.setFeature(QFont.Tag.fromString("tnum"), 1)
        with QSignalBlocker(self.table):
            self.table.clearContents()
            self.table.setRowCount(count)
            for i, issue in enumerate(self.filtered_rows):
                for col, value in enumerate(_cells(issue)):
                    item = QTableWidgetItem("—" if value in (None, "") else str(value))
                    if _HEADERS[col] in _COUNTS:
                        item.setFont(digits)
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    else:
                        item.setToolTip(item.text())
                    self.table.setItem(i, col, item)
            if count:
                index = self.filtered_rows.index(self._selected) if self._selected in self.filtered_rows else 0
                self.table.setCurrentCell(index, 0)
        self.table.updateSelectedRows()
        self._colors()
        self._selection()

    def _colors(self):
        dark = isDarkTheme()
        for i, issue in enumerate(self.filtered_rows):
            self.table.item(i, 0).setForeground(QColor(text_color(_COLORS[issue.level], dark)))

    def _selection(self):
        index = self.table.currentRow()
        self._selected = issue = self.filtered_rows[index] if 0 <= index < len(self.filtered_rows) else None
        self.copy_contract.setText("复制合同号")
        self.copy_tables.setText("复制桌号")
        self.copy_contract.setVisible(bool(issue and issue.contract))
        self.copy_tables.setVisible(bool(issue and self._tables[issue]))
        # 账单页只列待核和原人工归属，不把正常匹配的账单跳到不相干的记录。
        targets = [key for key in issue.bill_ids if key in self._bill_ids] if issue else []
        self._bill_id = targets[0] if len(targets) == 1 else None
        self.bill_btn.setVisible(bool(self._bill_id))
        self.message.setText("严重项暂停相关催款。请在后台更正后重新同步账单。" if issue else "")
        if not issue:
            self.details.clear()
            return
        lines = [issue.reason, "关联桌号　" + ("、".join(self._tables[issue]) or "—")]
        if issue.bill_ids:
            lines.append("账单 ID　" + "、".join(issue.bill_ids))
        self.details.setPlainText("\n".join(lines))

    def _copy(self, button):
        if self._selected and self.session.check_access():
            value = self._selected.contract if button is self.copy_contract else "、".join(self._tables[self._selected])
            QApplication.clipboard().setText(value)
            button.setText("已复制")

    def _open_bill(self):
        if self._bill_id and self.session.check_access():
            self.open_bill.emit(self._bill_id)

    def _export(self):
        if not self.filtered_rows or not self.session.check_access():
            return
        # 选择路径期间共享数据可能更新，整份清单按打开文件框时的选项导出。
        headers = ["账期", *_HEADERS, "核对原因", "关联桌号", "账单 ID"]
        rows = [[self.month, *_cells(i), i.reason, "、".join(self._tables[i]), "、".join(i.bill_ids)]
                for i in self.filtered_rows]
        path, _ = QFileDialog.getSaveFileName(self, "导出合同核对", f"合同核对_{self.month}.xlsx",
                                              "Excel 工作簿 (*.xlsx)")
        if not path or not self.session.check_access():
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        try:
            count = export_xlsx(path, headers, rows, sheet_title="合同核对")
        except (OSError, ValueError, ImportError):
            self.message.setText("导出失败，请检查文件占用、保存位置和数据。")
        else:
            self.message.setText(f"已导出 {count:,} 条合同核对记录")
