# -*- coding: utf-8 -*-
"""查询在途骨架屏：数据层灰行占位。

查询发起到结果落地之间，表格 viewport 上叠一层灰色占位行，替代等待期
的空白表。三条硬约束：
- 只在表格没有数据行时显示——不盖住用户正在读的旧数据（记录页三态
  契约的延续：有旧数据时加载/失败都不藏表格）；
- 延迟显示（默认 150ms）：延迟内返回的快查询永远看不到骨架，避免闪一下；
- 纯 QPainter 自绘、零 cellWidget——上百行的表格不能为占位增加控件开销。
颜色走 core/design_tokens 的纯中性灰，亮暗主题按角色反相，不另调配色。
"""

from PySide6.QtCore import Qt, QTimer, QEvent
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import QWidget
from qfluentwidgets import isDarkTheme

from core.design_tokens import NEUTRAL

# 占位条宽度比例：确定性序列而非随机数，重绘时图案稳定不跳动
_WIDTH_PATTERN = (0.82, 0.55, 0.68, 0.45, 0.75, 0.60)
# 每隔几格用深一档灰做「重点字段」暗示，纯装饰、不承载语义
_ACCENT_EVERY = 5
_BAR_HEIGHT = 12
_CELL_PAD = 12
# 窄列（勾选列等）画小方块而不是长条
_NARROW_COL = 56
_CHECK_SQUARE = 14
# 单次绘制的行数上限：viewport 再高也不无限画，滚动加载场景够用
_MAX_ROWS = 40


class TableSkeleton(QWidget):
    """挂在表格 viewport 上的骨架覆盖层，随查询 begin/end 显隐。

    用法：建表后实例化一次；查询发起处 begin()，结果/错误回调处 end()。
    begin 只是启动延迟定时器，真正显示前再检查一次「无数据行 + 表格可见」，
    因此对已有数据的表格调用 begin 是安全的（定时器空转后自行放弃）。
    """

    def __init__(self, table, delay_ms: int = 150):
        # 父级是 viewport 而非表格本体：覆盖区天然对齐数据区，不含表头
        super().__init__(table.viewport())
        self._table = table
        self._pending = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(0, int(delay_ms)))
        self._timer.timeout.connect(self._maybe_show)
        # viewport 尺寸变化时同步覆盖区；表格由隐藏转可见时补一次显示判定
        table.viewport().installEventFilter(self)
        table.installEventFilter(self)

    # ---------- 对外契约 ----------

    def begin(self):
        """查询发起：重启延迟计时。重复 begin 以最新一次为准。"""
        self._pending = True
        self._timer.start()

    def end(self):
        """结果/错误落地：取消未触发的延迟并立即收起。"""
        self._pending = False
        self._timer.stop()
        self.hide()

    # ---------- 内部 ----------

    def _maybe_show(self):
        # 有数据行绝不盖数据；表格不可见（懒构建未展开/页签切走）也不画，
        # 但保留 pending：Show 事件到来时补判定，别把骨架漏在隐藏期
        if not self._pending:
            return
        if self._table.rowCount() > 0 or not self._table.isVisible():
            return
        self._pending = False
        self.setGeometry(self._table.viewport().rect())
        self.show()
        self.raise_()

    def eventFilter(self, obj, event):
        if obj is self._table.viewport() and event.type() == QEvent.Type.Resize:
            if self.isVisible():
                self.setGeometry(self._table.viewport().rect())
        elif obj is self._table and event.type() == QEvent.Type.Show:
            # 延迟定时器可能在页面展开前就烧完了：pending 还在就补显示
            if self._pending and not self.isVisible():
                self._maybe_show()
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        # 兜底：结果绕过 end 直接填了行（如外部 populate），立刻让位
        if self._table.rowCount() > 0:
            self._pending = False
            self.hide()
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        dark = isDarkTheme()
        base = QColor(NEUTRAL[800] if dark else NEUTRAL[200])
        accent = QColor(NEUTRAL[700] if dark else NEUTRAL[300])
        row_h = max(24, self._table.verticalHeader().defaultSectionSize())
        # 可见列按逻辑顺序累加列宽；空表无横向滚动，不必处理 scrollOffset
        cols = []
        x = 0
        for ci in range(self._table.columnCount()):
            if self._table.isColumnHidden(ci):
                continue
            cw = self._table.columnWidth(ci)
            cols.append((x, cw))
            x += cw
        rows = min(_MAX_ROWS, (self.height() + row_h - 1) // row_h)
        for r in range(rows):
            y = r * row_h
            if y >= self.height():
                break
            for i, (cx, cw) in enumerate(cols):
                avail = cw - 2 * _CELL_PAD
                if avail < 8:
                    # 勾选列这类窄列：居中小方块，长条塞不下也不硬塞
                    if cw >= _CHECK_SQUARE + 8:
                        p.setBrush(base)
                        p.drawRoundedRect(
                            cx + (cw - _CHECK_SQUARE) // 2,
                            y + (row_h - _CHECK_SQUARE) // 2,
                            _CHECK_SQUARE, _CHECK_SQUARE, 4, 4)
                    continue
                ratio = _WIDTH_PATTERN[(r + i) % len(_WIDTH_PATTERN)]
                bw = max(16, int(avail * ratio))
                p.setBrush(accent if (r + i) % _ACCENT_EVERY == 0 else base)
                p.drawRoundedRect(cx + _CELL_PAD,
                                  y + (row_h - _BAR_HEIGHT) // 2,
                                  bw, _BAR_HEIGHT, 4, 4)
        p.end()