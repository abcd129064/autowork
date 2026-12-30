# -*- coding: utf-8 -*-
"""轻量表格委托，滚动时复用已绘制的单元格和文本。"""

from collections import OrderedDict
from math import ceil
from typing import NamedTuple

from PySide6.QtCore import Qt, QRect, Slot
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QStyleOptionViewItem, QTableWidget

from qfluentwidgets import getFont, isDarkTheme, qconfig
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

# 文本内边距：与原生 SE_ItemViewItemText 对齐
_TEXT_INSET_L = 15
_TEXT_INSET_R = 9

# 省略号缓存上限：超容量整体清空
_ELIDE_CACHE_MAX = 4000

# 文本层 QPixmap 缓存上限。单格 ~120x38x4B ≈ 18KB，2000 项 ≈ 36MB
_TEXT_PM_CACHE_MAX = 2000

# 整格位图按最近使用顺序淘汰，避免长滚动时整屏重新渲染。
_CELL_PM_CACHE_MAX = 3600

# 预绑定角色与整数标志：热路径每格调用多次，模块级常量省去每次枚举属性查找与 Python Enum 运算
_R_DISP = Qt.ItemDataRole.DisplayRole
_R_FONT = Qt.ItemDataRole.FontRole
_R_FG = Qt.ItemDataRole.ForegroundRole
_R_ALIGN = Qt.ItemDataRole.TextAlignmentRole
_R_CHECK = Qt.ItemDataRole.CheckStateRole
_R_BG = Qt.ItemDataRole.BackgroundRole
_R_DECO = Qt.ItemDataRole.DecorationRole
_ALIGN_DEFAULT = int(Qt.AlignmentFlag.AlignLeft) | int(Qt.AlignmentFlag.AlignVCenter)
_TEXT_WRAP = int(Qt.TextFlag.TextWordWrap)
_SOLID_BRUSH = Qt.BrushStyle.SolidPattern
_NO_PEN = Qt.PenStyle.NoPen


class _CellContent(NamedTuple):
    """仅存模型数据，行状态和缩放在绘制时读取。"""

    text_style: tuple | None
    background: int | None
    check: int | None
    last_column: bool


class LeanTableDelegate(TableItemDelegate):
    """复用 qfluentwidgets 的表格样式，缓存整格和文本位图。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._base_font = None
        self._fm_cache = {}
        self._elide_cache = {}
        self._text_pm_cache = OrderedDict()
        self._cell_pm_cache = OrderedDict()
        self._cell_keys = OrderedDict()
        self._table_model = None
        self._data_watch = None
        self._dark = None

        # 深/浅主题与强调色变化都会改变文本色、勾选框色或指示条色，缓存必须失效
        try:
            qconfig.themeChanged.connect(self._invalidate)
        except Exception:
            pass
        try:
            qconfig.themeColorChanged.connect(self._invalidate)
        except Exception:
            pass

    def setCheckedColor(self, light, dark):
        """勾选框配色变化 → 缓存里的勾选框会过期，先清空再换色。"""
        self._invalidate()
        super().setCheckedColor(light, dark)

    # 缓存

    def _invalidate(self, *_args):
        """主题/字体变化后清空缓存。"""
        self._base_font = None
        self._fm_cache.clear()
        self._elide_cache.clear()
        self._text_pm_cache.clear()
        self._cell_pm_cache.clear()
        self._cell_keys.clear()
        self._dark = None

    def _watch_table(self, view):
        """首次绘制才监听表格模型，避免首次填表逐格回调。"""
        model = view.model()
        for signal in (model.modelReset, model.layoutChanged,
                       model.rowsInserted, model.rowsRemoved, model.rowsMoved,
                       model.columnsInserted, model.columnsRemoved, model.columnsMoved):
            signal.connect(self._clear_cell_keys)
        self._table_model = model

    @Slot()
    def _clear_cell_keys(self):
        """行列位置或内容变化后重新取值，相同内容仍能复用位图。"""
        self._cell_keys.clear()

    def _content_at(self, view, index, pos):
        """仅缓存 QTableWidget 内置模型的坐标，动态模型每次按实时数据绘制。"""
        if self._table_model is None and isinstance(view, QTableWidget):
            self._watch_table(view)
        if self._table_model is None or index.model() is not self._table_model:
            return self._cell_content(index)

        # 滚动时重复出现的单元格可以省去多次跨 Qt 读取角色的开销。
        content = self._cell_keys.get(pos)
        if content is not None:
            return content
        content = self._cell_content(index)
        if content is None:
            return None

        # 批量刷新时第一次变更就会清空坐标。单次连接失效后，下次绘制才重新监听。
        if not self._data_watch:
            self._data_watch = self._table_model.dataChanged.connect(
                self._clear_cell_keys, Qt.ConnectionType.SingleShotConnection)
        if len(self._cell_keys) >= _CELL_PM_CACHE_MAX:
            self._cell_keys.popitem(last=False)
        self._cell_keys[pos] = content
        return content

    def _is_dark(self) -> bool:
        if self._dark is None:
            self._dark = bool(isDarkTheme())
        return self._dark

    def _default_font(self):
        """表格默认字体：全表共用一份。"""
        if self._base_font is None:
            self._base_font = getFont(13)
        return self._base_font

    def _metrics(self, font) -> QFontMetrics:
        # 像素字号的 pointSizeF() 恒为 -1，用完整字体区分字号和字形。
        fm = self._fm_cache.get(font)
        if fm is None:
            fm = QFontMetrics(font)
            if len(self._fm_cache) > 64:
                self._fm_cache.clear()
            self._fm_cache[font] = fm
        return fm

    @staticmethod
    def _bg_alpha(selected, pressed, hover, alternate, dark) -> int:
        """行背景 alpha。"""
        if not selected:
            if pressed:
                return 9 if dark else 6
            if hover:
                return 12
            return 5 if alternate else 0
        if pressed:
            # 库原生口径是 15 if dark else 9：浅色下固定写 15 会偏深
            return 15 if dark else 9
        if hover:
            return 25
        return 17

    # 绘制

    def paint(self, painter, option, index):
        if not self._paint_from_cache(painter, option, index):
            self._paint_direct(painter, option, index)

    def _cell_content(self, index):
        """提取决定整格外观的数据，交给库绘制的单元格返回 None。"""
        # 同列同名的纯文本格可能已经缓存，查找前先排除图标。
        if index.data(_R_DECO) is not None:
            return None
        bg = index.data(_R_BG)
        bg_key = None
        if bg is not None:
            # 复杂画刷需要直绘，半透明背景预乘两次会有舍入误差。
            brush = bg if isinstance(bg, QBrush) else QBrush(bg)
            if brush.style() != _SOLID_BRUSH or brush.color().alpha() not in (0, 255):
                return None
            bg_key = brush.color().rgba()

        # 末列背景带圆角，增删列后同一格可能要换用另一张位图。
        check = index.data(_R_CHECK)
        last_col = index.column() == index.model().columnCount(index.parent()) - 1
        return _CellContent(self._text_style(index), bg_key,
                            getattr(check, "value", check), last_col)

    def _text_style(self, index):
        """取一次文本和字形，供缓存查找与首次绘制共用。"""
        text = index.data(_R_DISP)
        if not text:
            return None

        # 默认前景色随主题变化，绘制时再取色。
        font = index.data(_R_FONT) or self._default_font()
        fg = index.data(_R_FG)
        fg_key = None
        if fg is not None:
            color = fg.color() if isinstance(fg, QBrush) else fg
            fg_key = color.rgba() if isinstance(color, QColor) else QColor(color).rgba()
        align = index.data(_R_ALIGN)
        flags = (int(align) if align is not None else _ALIGN_DEFAULT) | _TEXT_WRAP
        return str(text), font, fg_key, flags

    def _paint_from_cache(self, painter, option, index) -> bool:
        """复用整格位图，按当前横向滚动位置单独画选中指示条。"""
        try:
            row, col = index.row(), index.column()
            r = option.rect
            w, h = r.width(), r.height()
            if w <= 0 or h <= 0:
                return False

            view = self.parent()
            content = self._content_at(view, index, (row, col))
            if content is None:
                return False

            # 自定义背景与行状态无关，选中或悬停时仍能复用整格位图。
            selected = row in self.selectedRows
            dark = self._is_dark()
            state = None
            if content.background is None:
                state = (selected, self.pressedRow == row, self.hoverRow == row,
                         (row & 1) == 0 and view.alternatingRowColors())
            dev = painter.device()
            dpr = dev.devicePixelRatioF() if dev is not None else 1.0
            key = (col, w, h, content, dark, dpr, state, self.margin)
            cache = self._cell_pm_cache
            pm = cache.get(key)
            if pm is None:
                alpha = self._bg_alpha(*state, dark) if state else 0
                pm = self._render_cell_pixmap(w, h, index, content, dark, alpha, dpr)
                if len(cache) >= _CELL_PM_CACHE_MAX:
                    cache.popitem(last=False)
                cache[key] = pm
            else:
                cache.move_to_end(key)
        except Exception:
            return False

        # 操作列依赖调整后的内矩形。整数缩放的位图正好铺满单元格，无须额外裁剪。
        fx, fy = r.x(), r.y()
        r.adjust(0, self.margin, 0, -self.margin)
        indicator = selected and col == 0 and view.horizontalScrollBar().value() == 0
        if not indicator and dpr.is_integer():
            painter.drawPixmap(fx, fy, pm)
            return True

        # 分数缩放下物理尺寸向上取整，裁掉多出的像素，避免渗入相邻列。
        painter.save()
        painter.setClipping(True)
        painter.setClipRect(fx, fy, w, h)
        painter.drawPixmap(fx, fy, pm)
        if indicator:
            painter.setPen(_NO_PEN)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._drawIndicator(painter, option, index)
        painter.restore()
        return True

    def _render_cell_pixmap(self, w, h, index, content, dark, alpha, dpr) -> QPixmap:
        """整格渲染进 QPixmap。"""
        # 物理像素向上取整，避免分数缩放下裁掉最右或最下一条边。
        pm = QPixmap(max(1, ceil(w * dpr)), max(1, ceil(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        try:
            # 背景和勾选框按库原生顺序绘制，文本位于最上层。
            opt = QStyleOptionViewItem()
            opt.rect = QRect(0, 0, w, h)
            p.save()
            p.setPen(Qt.NoPen)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setClipping(True)
            p.setClipRect(QRect(0, 0, w, h))
            opt.rect.adjust(0, self.margin, 0, -self.margin)

            if content.background is not None:
                p.setBrush(QColor.fromRgba(content.background))
            else:
                c = 255 if dark else 0
                p.setBrush(QColor(c, c, c, alpha))
            self._drawBackground(p, opt, index)

            if content.check is not None:
                self._drawCheckBox(p, opt, index)
            p.restore()
            self._draw_text(p, opt, content.text_style, dark)
        finally:
            p.end()
        return pm

    def _paint_direct(self, painter, option, index):
        if index.data(_R_DECO) is not None:
            # 与缓存回退保持一致：带图标格直接交库原生绘制
            return TableItemDelegate.paint(self, painter, option, index)
        # 背景 / 勾选框：与库实现逐行对齐
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipping(True)
        painter.setClipRect(option.rect)
        option.rect.adjust(0, self.margin, 0, -self.margin)

        # 与整格渲染共用行状态配色。
        row = index.row()
        selected = row in self.selectedRows
        is_pressed = self.pressedRow == row
        is_hover = self.hoverRow == row
        is_alternate = (row % 2 == 0
                        and self.parent().alternatingRowColors())
        dark = self._is_dark()

        alpha = self._bg_alpha(selected, is_pressed, is_hover,
                               is_alternate, dark)

        # 复杂背景刷直接绘制到视口，保留渐变和透明度。
        brush = index.data(_R_BG)
        painter.setBrush(brush if brush is not None
                         else QColor(255 if dark else 0,
                                     255 if dark else 0,
                                     255 if dark else 0, alpha))
        self._drawBackground(painter, option, index)

        if (selected and index.column() == 0
                and self.parent().horizontalScrollBar().value() == 0):
            self._drawIndicator(painter, option, index)

        if index.data(_R_CHECK) is not None:
            self._drawCheckBox(painter, option, index)
        painter.restore()

        self._draw_text(painter, option, self._text_style(index), dark)

    def _draw_text(self, painter, option, text_style, dark):
        if text_style is None:
            return

        rect = option.rect.adjusted(_TEXT_INSET_L, 0, -_TEXT_INSET_R, 0)
        if rect.width() <= 0 or rect.height() <= 0:
            return

        # 字形相同的文本层可以跨行列和选中状态复用。
        dev = painter.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        key = (rect.width(), rect.height(), text_style, dark, dpr)
        cache = self._text_pm_cache
        pm = cache.get(key)
        if pm is None:
            # 多行文本逐行截断，保留原有换行位置。
            text, font, foreground, flags = text_style
            elide_key = (text, rect.width(), font)
            elided = self._elide_cache.get(elide_key)
            if elided is None:
                fm = self._metrics(font)
                elided = "\n".join(
                    fm.elidedText(seg, Qt.TextElideMode.ElideRight, rect.width())
                    for seg in text.split("\n"))
                if len(self._elide_cache) >= _ELIDE_CACHE_MAX:
                    self._elide_cache.clear()
                self._elide_cache[elide_key] = elided

            if foreground is None:
                color = QColor(255, 255, 255) if dark else QColor(0, 0, 0)
            else:
                color = QColor.fromRgba(foreground)
            pm = self._render_text_pixmap(rect, font, color, flags, elided, dpr)
            if len(cache) >= _TEXT_PM_CACHE_MAX:
                cache.popitem(last=False)
            cache[key] = pm
        else:
            cache.move_to_end(key)
        painter.drawPixmap(rect.topLeft(), pm)

    @staticmethod
    def _render_text_pixmap(rect, font, color, flags, elided, dpr) -> QPixmap:
        """把一段 elided 文本渲染成透明底位图。"""
        # 透明底保留选中、悬停和自定义背景。
        pm = QPixmap(max(1, ceil(rect.width() * dpr)),
                     max(1, ceil(rect.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        try:
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRect(0, 0, rect.width(), rect.height()), flags, elided)
        finally:
            p.end()
        return pm
