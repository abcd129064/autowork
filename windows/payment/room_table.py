"""催款球房按需展开未付桌台，翻页和导出仍按球房统计。"""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import QTableWidgetItem
from qfluentwidgets import FluentIcon, getFont, isDarkTheme, themeColor
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

from core.design_tokens import SEMANTIC, UI_V2, ui_color
from core.payment_ledger import money_text
from windows.payment.common import SPACE
from windows.record_widgets import RecordTable


_GROUP = Qt.ItemDataRole.UserRole
_DESK = _GROUP + 1
_FIELDS = _GROUP + 2


class _DeskDelegate(TableItemDelegate):
    """子行横跨球房列，按可用宽度对齐各桌的账单字段。"""

    def paint(self, painter, option, index):
        fields = index.data(_FIELDS)
        if not fields:
            return super().paint(painter, option, index)

        # 一桌可能欠多个月。只绘制可见行，避免为每条记录创建一组控件。
        dark = isDarkTheme()
        tint = themeColor()
        tint.setAlphaF(.13 if index.row() in self.selectedRows or index.row() == self.hoverRow else .055)
        ink = QColor(ui_color("title", dark))
        muted = QColor(ui_color("secondary", dark))
        link = QColor(SEMANTIC["info"])
        warning = QColor(SEMANTIC["warning"])
        colors = (ink, warning.lighter(145) if dark else warning.darker(140), ink, muted, muted,
                  ink, muted, ink, link.lighter(165) if dark else link.darker(115))
        weights = (11, 6, 11, 10, 8, 21, 14, 13, 6)
        painter.save()
        painter.setClipRect(option.rect)
        painter.fillRect(option.rect, tint)
        # 年度主表可横向滚动，子行的桌号和详情入口始终留在可视区域。
        rect = option.rect
        rect.setLeft(max(rect.left(), 0) + SPACE["xl"])
        rect.setRight(min(rect.right(), self.parent().viewport().rect().right()) - SPACE["sm"])
        font = getFont(UI_V2["type"]["body"]["size"])
        painter.setFont(font)
        metrics = QFontMetrics(font)
        left = rect.left()
        total = sum(weights)
        for text, color, weight in zip(fields, colors, weights):
            width = rect.width() * weight // total
            box = rect.adjusted(left - rect.left(), 0, 0, 0)
            box.setWidth(max(0, width - SPACE["xs"]))
            painter.setPen(color)
            painter.drawText(box, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             metrics.elidedText(text, Qt.TextElideMode.ElideRight, box.width()))
            left += width
        painter.restore()


class RoomTable(RecordTable):
    """展开行复用主表的滚动、选择和复制，不增加第二层滚动区。"""

    deskRequested = Signal(object, str)

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.setItemDelegate(_DeskDelegate(self))
        self.setIconSize(QSize(SPACE["sm"], SPACE["sm"]))
        self.cellClicked.connect(self._activate)
        self.horizontalScrollBar().valueChanged.connect(self.viewport().update)

    def mark_group(self, index):
        # 表格行号会随展开变化，在首格保存本页球房下标。
        self.item(index, 0).setData(_GROUP, index)
        self._arrow(index, False)

    def _arrow(self, index, expanded):
        cell = self.item(index, self.page.headers.index("未付桌号"))
        icon = FluentIcon.CARE_UP_SOLID if expanded else FluentIcon.CARE_DOWN_SOLID
        cell.setIcon(icon.icon())
        cell.setData(Qt.ItemDataRole.AccessibleDescriptionRole, "收起未付桌台" if expanded else "展开未付桌台")

    def reminder_index(self, index, column):
        # 子行和箭头的双击只触发第一次单击。底部催款按钮始终使用所属球房。
        item = self.item(index, 0)
        if item is None or (column >= 0 and (item.data(_DESK) or self.page.headers[column] == "未付桌号")):
            return -1
        return item.data(_GROUP)

    def keyPressEvent(self, event):
        if (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and self.currentRow() >= 0 and self._activate(self.currentRow(), self.currentColumn())):
            return
        super().keyPressEvent(event)

    def _activate(self, index, column):
        item = self.item(index, 0)
        group = item.data(_GROUP)
        target = item.data(_DESK)
        if target:
            position, month = target
            self.deskRequested.emit(self.page.group_rows[group][position], month)
        elif self.page.headers[column] == "未付桌号":
            self._toggle(index, group)
        else:
            return False
        return True

    def _toggle(self, index, group):
        start = index + 1
        expanded = start < self.rowCount() and self.item(start, 0).data(_GROUP) == group
        offset = self.horizontalScrollBar().value()
        self.setUpdatesEnabled(False)
        try:
            if expanded:
                while start < self.rowCount() and self.item(start, 0).data(_GROUP) == group:
                    self.removeRow(start)
            else:
                last = index
                for item in self._children(group):
                    last += 1
                    self.insertRow(last)
                    self.setSpan(last, 0, 1, self.columnCount())
                    self.setItem(last, 0, item)
                if last == index:
                    return
                # 新增行后 Qt 会延迟更新滚动范围，末行球房的子行会留在屏幕外。
                self.updateGeometries()
                visible = max(1, self.viewport().height() // self.rowHeight(index) - 1)
                self.scrollToItem(self.item(min(last, index + visible), 0))
            self._arrow(index, not expanded)
            self.horizontalScrollBar().setValue(offset)
        finally:
            self.setUpdatesEnabled(True)

    def _children(self, group):
        page = self.page
        for position, row in enumerate(page.group_rows[group]):
            # 复用已筛选的催款月份，不能把全店欠费月份套在每张桌上。
            months = page.annual.due_months(row) if page.annual else [page.month.currentText()]
            for month in reversed(months):
                bill = page.model.matches.get((row.row, month))
                mode = page.model.charge_mode(row, month)
                code = f"合同编号 {bill.contract or '—'}" if bill else f"台账编号 {row.code}"
                # 账单可覆盖多桌，只列接口明确返回的单台租金。
                fields = (row.no, "未付", month, row.owner or "—", mode or "—", code,
                          f"账单 ID {bill.id}" if bill else "",
                          f"单台月租 {money_text(bill.rent)}" if bill and bill.rent else "")
                item = QTableWidgetItem("\t".join(fields))
                item.setToolTip("　".join(filter(None, fields)))
                item.setData(_GROUP, group)
                item.setData(_DESK, (position, month))
                item.setData(_FIELDS, (*fields, "详情"))
                yield item
