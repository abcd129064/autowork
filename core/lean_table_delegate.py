# -*- coding: utf-8 -*-
"""轻量表格委托 LeanTableDelegate。三个必须遵守的回归点。 文本左内边距必须对齐原生 ``SE_ItemViewItemText``，用 4px 会让整行文本左移 13px。"""

from math import ceil

from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import QStyleOptionViewItem

from qfluentwidgets import getFont, isDarkTheme, qconfig
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

# 文本内边距：与原生 SE_ItemViewItemText 对齐
_TEXT_INSET_L = 15
_TEXT_INSET_R = 9

# 省略号缓存上限：超容量整体清空
_ELIDE_CACHE_MAX = 4000

# 文本层 QPixmap 缓存上限。单格 ~120x38x4B ≈ 18KB，2000 项 ≈ 36MB
_TEXT_PM_CACHE_MAX = 2000

# 整格 QPixmap 缓存上限
# 整格 ≈ 120x34x4B ≈ 16KB；滚动帧恒为 base 变体，hover/选中/按压变体只对状态行各渲一次，活跃条目 ≈ 可见格数 + 少量状态行；2000 项 ≈ 32MB 容量超限整体清空自愈
# 键不含行号后重复文案跨行共享条目，命中密度高、全清频率大幅下降；上限保持 3600 约束常驻内存上界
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


class LeanTableDelegate(TableItemDelegate):
    """保留 qfluentwidgets 表格全部视觉，仅替换文本绘制路径的轻量委托。"""

    def __init__(self, parent=None):
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        super().__init__(parent)
        self._base_font = None
        self._fm_cache = {}
        self._elide_cache = {}
        self._text_pm_cache = {}   # 文本层预渲染位图
        self._cell_pm_cache = {}    # 整格预渲染位图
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
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._invalidate()
        super().setCheckedColor(light, dark)

    # 缓存

    def _invalidate(self, *_args):
        """主题/字体变化后清空缓存。"""
        # 按当前数据状态同步这批控件的显隐和可用情况，界面表现保持一致
        self._base_font = None
        self._fm_cache.clear()
        self._elide_cache.clear()
        self._text_pm_cache.clear()
        self._cell_pm_cache.clear()
        self._dark = None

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
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        key = (font.family(), font.pointSizeF(), font.bold(), font.weight())
        fm = self._fm_cache.get(key)
        if fm is None:
            fm = QFontMetrics(font)
            if len(self._fm_cache) > 64:
                self._fm_cache.clear()
            self._fm_cache[key] = fm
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
        # 整格缓存命中 → blit + 每帧指示条；未命中/不适合缓存→ S2 时代的完整直绘路径
        if self._paint_from_cache(painter, option, index):
            return
        self._paint_direct(painter, option, index)

    def _paint_from_cache(self, painter, option, index) -> bool:
        """整格预渲染缓存路径。滚动帧恒命中 base 变体；行状态作为键的一部分各渲一份变体——与直绘共享 ``_bg_alpha`` 算式，全状态逐字节等价。返回 False 表示本格走直绘。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            row, col = index.row(), index.column()
            r = option.rect
            w, h = r.width(), r.height()
            if w <= 0 or h <= 0:
                return False
            fx, fy = r.x(), r.y()

            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            text = index.data(_R_DISP)
            text = str(text) if text else ""
            font = index.data(_R_FONT) or self._default_font()
            fg = index.data(_R_FG)
            dark = self._is_dark()
            if fg is None:
                # 默认前景与显式颜色区分开即可，不必为默认色临时构造 QColor
                fg_key = None
            else:
                # ForegroundRole 返回 QBrush，不能直接 QColor(brush)
                cobj = fg.color() if hasattr(fg, "color") else fg
                fg_key = (cobj.rgba() if hasattr(cobj, "rgba")
                          else QColor(cobj).rgba())

            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            align = index.data(_R_ALIGN)
            flags = (int(align) if align is not None else _ALIGN_DEFAULT) | _TEXT_WRAP

            raw_check = index.data(_R_CHECK)
            if raw_check is None:
                check_key = None
            elif hasattr(raw_check, "value"):
                check_key = raw_check.value  # Qt.CheckState 用 .value
            else:
                check_key = int(raw_check)

            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            view = self.parent()
            selected = row in self.selectedRows
            is_pressed = self.pressedRow == row
            is_hover = self.hoverRow == row

            bg = index.data(_R_BG)
            if bg is None:
                # 奇数行 parity 必为非交替，短电路省掉一次跨 C++ 查询
                is_alternate = (row & 1) == 0 and view.alternatingRowColors()
                bg_key = None
                state_key = (selected, is_pressed, is_hover, is_alternate)
                alpha = self._bg_alpha(selected, is_pressed, is_hover,
                                       is_alternate, dark)
            else:
                qbg = bg if isinstance(bg, QBrush) else QBrush(bg)
                if qbg.style() != _SOLID_BRUSH:
                    return False  # 渐变/纹理刷：直绘保证视觉正确
                qcolor = qbg.color()
                if qcolor.alpha() not in (0, 255):
                    # 半透明自定义底色：预乘两步舍入会引入 ±1，直绘
                    return False
                # 自定义背景刷不受行状态影响，状态不进键防冗余变体
                bg_key = qcolor.rgba()
                state_key = None
                alpha = 0

            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            dev = painter.device()
            dpr = dev.devicePixelRatioF() if dev is not None else 1.0
            # font 本身可按值哈希，比拆成 4 个字段再哈希元组省 3 次跨边界调用
            last_col = (col == index.model().columnCount(index.parent()) - 1)
            key = (col, w, h, text, dark, font, fg_key, flags, dpr,
                   bg_key, check_key, state_key, last_col)
            cache = self._cell_pm_cache
            pm = cache.get(key)
            if pm is None:
                if index.data(_R_DECO) is not None:
                    # 带图标的格子超出本委托绘制范围，回退库原生保证图标与缩进完整
                    return False
                pm = self._render_cell_pixmap(w, h, index, bg, dark,
                                              alpha, dpr)
                if len(cache) > _CELL_PM_CACHE_MAX:
                    cache.clear()
                cache[key] = pm
        except Exception:
            return False

        # 命中：blit + 每帧选中指示条
        # 必须保留满格 clip：分数 dpr 下 QPixmap 物理宽 ceil(w*dpr) 会比逻辑宽多出零点几个逻辑像素，不裁剪会渗到相邻列；setClipRect 四参重载免建 QRect
        # option.rect 的 margin 原地调整与直绘一致
        option.rect.adjust(0, self.margin, 0, -self.margin)
        painter.save()
        painter.setClipping(True)
        painter.setClipRect(fx, fy, w, h)
        painter.drawPixmap(fx, fy, pm)
        if (selected and col == 0
                and view.horizontalScrollBar().value() == 0):
            # 指示条依赖 pressedRow 与横向滚动位置：恒每帧
            painter.setPen(_NO_PEN)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._drawIndicator(painter, option, index)
        painter.restore()
        return True

    def _render_cell_pixmap(self, w, h, index, bg, dark, alpha, dpr) -> QPixmap:
        """整格渲染进 QPixmap。"""
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        pm = QPixmap(max(1, ceil(w * dpr)), max(1, ceil(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            opt = QStyleOptionViewItem()
            opt.rect = QRect(0, 0, w, h)
            p.save()
            p.setPen(Qt.NoPen)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setClipping(True)
            p.setClipRect(QRect(0, 0, w, h))
            opt.rect.adjust(0, self.margin, 0, -self.margin)

            if bg is not None:
                p.setBrush(bg if isinstance(bg, QBrush) else QBrush(bg))
            else:
                # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
                c = 255 if dark else 0
                p.setBrush(QColor(c, c, c, alpha))
            self._drawBackground(p, opt, index)

            state = index.data(Qt.ItemDataRole.CheckStateRole)
            if state is not None:
                self._drawCheckBox(p, opt, index)
            p.restore()

            self._draw_text(p, opt, index, dark, state is not None)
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

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        row = index.row()
        selected = row in self.selectedRows
        is_pressed = self.pressedRow == row
        is_hover = self.hoverRow == row
        is_alternate = (row % 2 == 0
                        and self.parent().alternatingRowColors())
        dark = self._is_dark()

        alpha = self._bg_alpha(selected, is_pressed, is_hover,
                               is_alternate, dark)

        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        brush = index.data(Qt.ItemDataRole.BackgroundRole)
        painter.setBrush(brush if brush is not None
                         else QColor(255 if dark else 0,
                                     255 if dark else 0,
                                     255 if dark else 0, alpha))
        self._drawBackground(painter, option, index)

        if (selected and index.column() == 0
                and self.parent().horizontalScrollBar().value() == 0):
            self._drawIndicator(painter, option, index)

        state = index.data(Qt.ItemDataRole.CheckStateRole)
        if state is not None:
            self._drawCheckBox(painter, option, index)
        painter.restore()

        self._draw_text(painter, option, index, dark, state is not None)

    # 文本回退直绘路径的唯一文本出口

    def _draw_text(self, painter, option, index, dark, has_check):
        text = index.data(Qt.ItemDataRole.DisplayRole)
        if not text:
            return
        text = str(text)

        rect = option.rect.adjusted(_TEXT_INSET_L, 0, -_TEXT_INSET_R, 0)
        if rect.width() <= 0 or rect.height() <= 0:
            return

        # 这一段连着处理中间变量计算和样式外观，前后顺序接起来看更清楚
        font = index.data(Qt.ItemDataRole.FontRole) or self._default_font()
        painter.setFont(font)

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        fm = self._metrics(font)
        key = (text, rect.width(), font.pointSizeF(), font.bold())
        elided = self._elide_cache.get(key)
        if elided is None:
            # 逐行省略：含 '\n' 的文本按行分别 elide，否则两行结构会被截没
            elided = "\n".join(
                fm.elidedText(seg, Qt.TextElideMode.ElideRight, rect.width())
                for seg in text.split("\n"))
            if len(self._elide_cache) > _ELIDE_CACHE_MAX:
                self._elide_cache.clear()
            self._elide_cache[key] = elided

        fg = index.data(Qt.ItemDataRole.ForegroundRole)
        if fg is not None:
            # ForegroundRole 返回 QBrush，不能直接 QColor(brush)
            color = QColor(fg.color() if hasattr(fg, "color") else fg)
        else:
            color = QColor(255, 255, 255) if dark else QColor(0, 0, 0)

        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        align = index.data(_R_ALIGN)
        flags = (int(align) if align is not None else _ALIGN_DEFAULT) | _TEXT_WRAP
        # 必须带 TextWordWrap，否则 '\n' 不换行

        # 文本层预渲染 QPixmap，滚动帧只 blit。键含 dpr：跨屏拖动窗口时物理分辨率变化必须重渲染，否则发糊
        dev = painter.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        key = (index.row(), index.column(), rect.width(), rect.height(),
               text, dark, font.family(), font.pointSizeF(), font.weight(),
               font.bold(), color.rgba(), flags, dpr)
        pm = self._text_pm_cache.get(key)
        if pm is None:
            pm = self._render_text_pixmap(rect, font, color, flags, elided, dpr)
            if len(self._text_pm_cache) > _TEXT_PM_CACHE_MAX:
                self._text_pm_cache.clear()
            self._text_pm_cache[key] = pm
        painter.drawPixmap(rect.topLeft(), pm)

    @staticmethod
    def _render_text_pixmap(rect, font, color, flags, elided, dpr) -> QPixmap:
        """把一段 elided 文本渲染成透明底位图。"""
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        pm = QPixmap(max(1, ceil(rect.width() * dpr)),
                     max(1, ceil(rect.height() * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRect(0, 0, rect.width(), rect.height()), flags, elided)
        finally:
            p.end()
        return pm
