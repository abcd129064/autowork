"""球桌管理、跑视频和设备收款共用的记录表与概览卡布局。"""
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout
from qfluentwidgets import CaptionLabel, TableWidget

from core.design_tokens import UI_V2
from core.table_shortcuts import bind_table_copy_shortcut


RECORD_ROW_HEIGHT = 38


def metric_labels(card, title, *, detail=False):
    """标题和数值左对齐，第三行可放统计范围或分项。"""
    space = UI_V2["space"]
    card.setFixedHeight(UI_V2["size"]["overview_card"])
    layout = QVBoxLayout(card)
    layout.setContentsMargins(space["md"], space["xs"], space["md"], space["xs"])
    layout.setSpacing(space["2xs"])
    caption = CaptionLabel(title, card)
    layout.addWidget(caption)
    if not detail:
        layout.addStretch(1)

    number = QLabel("0", card)
    font = QFont()
    font.setPixelSize(UI_V2["type"]["number"]["size"])
    font.setWeight(QFont.Weight.DemiBold)
    number.setFont(font)
    layout.addWidget(number)
    subtitle = CaptionLabel(card) if detail else None
    if detail:
        layout.addWidget(subtitle)
    return caption, number, subtitle


class SortableTableWidget(TableWidget):
    """分页排序由页面处理，表头只同步箭头，避免 Qt 单独重排当前页。"""

    def sortByColumn(self, column, order):
        header = self.horizontalHeader()
        header.setSortIndicatorShown(column >= 0)
        if column >= 0:
            header.setSortIndicator(column, order)

    def setSortIndicator(self, column, order):
        self.sortByColumn(column, order)


class RecordTable(SortableTableWidget):
    """只读记录表。切换表头时按字段保留本窗口拖过的列宽。"""

    def __init__(self, parent, row_height=RECORD_ROW_HEIGHT, *, extended=False, copy_slot=None):
        super().__init__(parent)
        self._columns = ()
        self._expand = ()
        self._fitting = False
        self._widths = {}
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        modes = QAbstractItemView.SelectionMode
        self.setSelectionMode(modes.ExtendedSelection if extended else modes.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(row_height)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.horizontalHeader().setStretchLastSection(False)
        self.horizontalHeader().sectionResized.connect(self._remember_width)
        # 诊断表还要复制单元格外的调用栈，复用同一个快捷键。
        bind_table_copy_shortcut(self, slot=copy_slot)

    def _remember_width(self, index, old, width):
        # 隐藏列和窗口自适应都不覆盖手动设置。
        if not self._fitting and 0 <= index < len(self._columns) and width > 0:
            if self.horizontalHeader().sectionResizeMode(index) == QHeaderView.ResizeMode.Interactive:
                self._widths[self._columns[index][0]] = width

    def set_columns(self, columns, *, expand=()):
        """每列传入稳定键、表头和默认宽度。expand 指定可平分空白的字段。"""
        columns = tuple(columns)
        if columns == self._columns and expand == self._expand:
            return

        self._columns = ()
        self.setColumnCount(len(columns))
        for i, (_, title, _) in enumerate(columns):
            self.setHorizontalHeaderItem(i, QTableWidgetItem(title))
        self._columns = columns
        self._expand = expand
        self._fit_widths()

    def _fit_widths(self):
        # 只给还没手调的长文本列分配余量。窄窗保留默认宽度，超出部分横向滚动。
        if self._fitting:
            return
        self._fitting = True
        try:
            widths = [self._widths.get(key, default) for key, _, default in self._columns]
            flexible = [i for i, (key, _, _) in enumerate(self._columns)
                        if key in self._expand and key not in self._widths and not self.isColumnHidden(i)]
            available = self.viewport().width() - sum(w for i, w in enumerate(widths) if not self.isColumnHidden(i))
            if flexible and available > 0:
                extra, remainder = divmod(available, len(flexible))
                for j, i in enumerate(flexible):
                    widths[i] += extra + (j < remainder)
            for i, width in enumerate(widths):
                if self.columnWidth(i) != width and not self.isColumnHidden(i):
                    self.setColumnWidth(i, width)
        finally:
            self._fitting = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._expand:
            self._fit_widths()
