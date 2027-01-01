# -*- coding: utf-8 -*-
"""思维导图画布图元：根、分组、任务叶子、贝塞尔连线与样式缓存。"""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QPainter,
                           QPainterPath, QPen)
from PySide6.QtWidgets import QApplication, QGraphicsObject
from qfluentwidgets import FluentIcon, isDarkTheme

from core.design_tokens import (FONT_WEIGHTS, GRAY_DARK, GRAY_LIGHT,
                                MINDMAP_TOKENS, TYPE_SCALE_PX)
from windows.worklog.common import color_hex, fmt_hours, px_font, track_hex

# 三列布局几何：分组加宽给「+」和折叠钮留位，叶子右侧留给悬浮操作按钮
_ROOT_X, _ROOT_W, _ROOT_H = 24, 178, 48
_GROUP_X, _GROUP_W, _GROUP_H = 330, 252, 48
_LEAF_X, _LEAF_W, _LEAF_H = 682, 330, 38
_TOP = 30
_LEAF_GAP = 24
_BLOCK_GAP = 32
_NODE_R = 9
_MARGIN = 24
_BAR_W, _BAR_H = 24, 6
_EMPTY_H = 400
_MAX_NODES = 500
_LEAF_ACTION_W = 56
_ACTION = 20

_BRANCH_KEYS = ("accent_dark", "info", "success", "warning", "violet", "lime")

_ROOT_TEXT_LEFT = 20
_GROUP_TEXT_LEFT = 18


def branch_color(seed) -> str:
    """无既有色映射的分支转稳定轮转色。"""
    text = str(seed or "")
    if not text:
        return color_hex("neutral")
    return color_hex(_BRANCH_KEYS[sum(ord(c) for c in text)
                                  % len(_BRANCH_KEYS)])


@lru_cache(maxsize=8)
def _theme_tokens(dark: bool):
    return (GRAY_DARK if dark else GRAY_LIGHT,
            MINDMAP_TOKENS["dark" if dark else "light"])


def theme_tokens():
    return _theme_tokens(bool(isDarkTheme()))


_FONT_CACHE: dict = {}
_METRIC_CACHE: dict = {}
_ICON_CACHE: dict = {}


def _font(px, weight=None) -> QFont:
    """按字号取字体并缓存，主题字体变化时自动换 key。"""
    app_font = QApplication.font()
    key = (round(float(px), 1), int(weight or FONT_WEIGHTS["regular"]),
           app_font.family(), app_font.pointSizeF())
    font = _FONT_CACHE.get(key)
    if font is None:
        if len(_FONT_CACHE) > 128:
            _FONT_CACHE.clear()
        font = px_font(px, weight)
        _FONT_CACHE[key] = font
    return font


def _metrics(font: QFont) -> QFontMetrics:
    key = font.key()
    metrics = _METRIC_CACHE.get(key)
    if metrics is None:
        if len(_METRIC_CACHE) > 128:
            _METRIC_CACHE.clear()
        metrics = QFontMetrics(font)
        _METRIC_CACHE[key] = metrics
    return metrics


def _icon_pixmap(icon, color: str, size: int = 12):
    """FluentIcon 渲染成指定色小图标，按 图标/颜色/尺寸 缓存。"""
    key = (icon, color, size)
    pix = _ICON_CACHE.get(key)
    if pix is None:
        if len(_ICON_CACHE) > 160:
            _ICON_CACHE.clear()
        from qfluentwidgets import Theme
        pix = icon.icon(Theme.AUTO, QColor(color)).pixmap(size, size)
        _ICON_CACHE[key] = pix
    return pix


def _pen(color: QColor, width: float, cosmetic: bool = True) -> QPen:
    pen = QPen(color, width)
    pen.setCosmetic(cosmetic)
    return pen


class _NodeItem(QGraphicsObject):
    """节点基类：圆角卡片、悬浮/选中态、操作热点与左键点击/双击/拖拽信号。"""

    clicked = Signal(object)
    doubleClicked = Signal(object)
    actionRequested = Signal(object, str)
    dragStarted = Signal(object, QPointF)
    dragMoved = Signal(object, QPointF)
    dragEnded = Signal(object, QPointF)
    hoverChanged = Signal(object, bool)

    _draggable = False

    def __init__(self, w, h, parent=None):
        super().__init__(parent)
        self._w = float(w)
        self._h = float(h)
        self._hovered = False
        self._selected = False
        self._dimmed = False
        self._match = False
        self._drop_target = False
        self._hover_action = ""
        self._pressed_action = ""
        self._press_scene = None
        self._dragging = False
        self.setAcceptHoverEvents(True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)

    # 状态

    def set_selected(self, value: bool):
        value = bool(value)
        if self._selected != value:
            self._selected = value
            self.update()

    def set_dimmed(self, value: bool):
        value = bool(value)
        if self._dimmed != value:
            self._dimmed = value
            self.setOpacity(0.32 if value else 1.0)

    def set_match(self, value: bool):
        value = bool(value)
        if self._match != value:
            self._match = value
            self.update()

    def set_drop_target(self, value: bool):
        value = bool(value)
        if self._drop_target != value:
            self._drop_target = value
            self.update()

    def _actions_visible(self) -> bool:
        return True

    def _action_rects(self) -> dict:
        return {}

    def _action_at(self, pos) -> str:
        if not self._actions_visible():
            return ""
        for name, rect in self._action_rects().items():
            if rect.contains(pos):
                return name
        return ""

    # 几何

    def boundingRect(self):
        return QRectF(-2, -2, self._w + 4, self._h + 4)

    def shape(self):
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self._w, self._h), _NODE_R, _NODE_R)
        return path

    def _round_path(self, inset=0.0):
        path = QPainterPath()
        r = QRectF(inset, inset, self._w - 2 * inset, self._h - 2 * inset)
        path.addRoundedRect(r, _NODE_R, _NODE_R)
        return path

    # 事件

    def hoverEnterEvent(self, event):
        self._hovered = True
        self._hover_action = self._action_at(event.pos())
        self.hoverChanged.emit(self, True)
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self._hover_action = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor
                       if self._uses_pointer_cursor() else
                       Qt.CursorShape.ArrowCursor)
        self.hoverChanged.emit(self, False)
        self.update()
        super().hoverLeaveEvent(event)

    def hoverMoveEvent(self, event):
        action = self._action_at(event.pos())
        if action != self._hover_action:
            self._hover_action = action
            self.update()
        self.setCursor(Qt.CursorShape.PointingHandCursor
                       if action or self._uses_pointer_cursor() else
                       Qt.CursorShape.ArrowCursor)
        super().hoverMoveEvent(event)

    def _uses_pointer_cursor(self) -> bool:
        return True

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        action = self._action_at(event.pos())
        if action:
            self._pressed_action = action
            self.actionRequested.emit(self, action)
            event.accept()
            return
        self._press_scene = QPointF(event.scenePos())
        self._dragging = False
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press_scene is None or not self._draggable \
                or not (event.buttons() & Qt.MouseButton.LeftButton):
            event.ignore()
            return
        if not self._dragging:
            delta = event.scenePos() - self._press_scene
            if delta.manhattanLength() < QApplication.startDragDistance():
                event.accept()
                return
            self._dragging = True
            self.dragStarted.emit(self, self._press_scene)
        self.dragMoved.emit(self, event.scenePos())
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        if self._pressed_action:
            self._pressed_action = ""
            event.accept()
            return
        if self._dragging:
            self._dragging = False
            self._press_scene = None
            self.dragEnded.emit(self, event.scenePos())
            event.accept()
            return
        had_press = self._press_scene is not None
        self._press_scene = None
        if had_press:
            self.clicked.emit(self)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_scene = None
            self.doubleClicked.emit(self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    # 公共绘制

    def _paint_selection_ring(self, painter, color: QColor, width: float = 2.0):
        if not self._selected:
            return
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_pen(color, width, cosmetic=False))
        painter.drawRoundedRect(QRectF(-2.5, -2.5, self._w + 5, self._h + 5),
                                _NODE_R + 2, _NODE_R + 2)

    def _paint_match_ring(self, painter):
        if not self._match:
            return
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = _pen(QColor(color_hex("warning")), 2.0, cosmetic=False)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(QRectF(-4.5, -4.5, self._w + 9, self._h + 9),
                                _NODE_R + 3, _NODE_R + 3)

    def _paint_drop_ring(self, painter):
        if not self._drop_target:
            return
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_pen(QColor(color_hex("accent")), 2.6, cosmetic=False))
        painter.drawRoundedRect(QRectF(-3.5, -3.5, self._w + 7, self._h + 7),
                                _NODE_R + 3, _NODE_R + 3)


class _RootNode(_NodeItem):
    """根节点：主色实底，标题与汇总，右侧悬浮新增按钮。"""

    def __init__(self, title, sub, selected=False):
        super().__init__(_ROOT_W, _ROOT_H)
        self._title = title
        self._sub = sub
        self._selected = bool(selected)
        self._paint_path = self._round_path()

    def _action_rects(self):
        return {"add": QRectF(self._w - 36, self._h / 2 - 10,
                              _ACTION, _ACTION)}

    def paint(self, painter, _option, _widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color_hex("accent")))
        painter.drawPath(self._paint_path)
        gray, _mm = theme_tokens()
        text_w = self._w - _ROOT_TEXT_LEFT - 50
        fm = _metrics(_font(13, FONT_WEIGHTS["semibold"]))
        painter.setPen(QColor("#ffffff"))
        painter.setFont(_font(13, FONT_WEIGHTS["semibold"]))
        painter.drawText(QRectF(_ROOT_TEXT_LEFT, 6, text_w, 18),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(str(self._title),
                                       Qt.TextElideMode.ElideRight, int(text_w)))
        painter.setPen(QColor(255, 255, 255, 204))
        painter.setFont(_font(11))
        painter.drawText(QRectF(_ROOT_TEXT_LEFT, 26, text_w, 15),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter, self._sub)
        self._paint_plus(painter, self._w - 26, self._h / 2.0, "add")
        self._paint_selection_ring(painter, QColor(gray["text_primary"]))
        self._paint_drop_ring(painter)

    def _paint_plus(self, painter, cx, cy, action):
        hot = self._hover_action == action
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 90 if hot else 46))
        painter.drawEllipse(QPointF(cx, cy), 9, 9)
        pix = _icon_pixmap(FluentIcon.ADD, "#ffffff", 11)
        painter.drawPixmap(int(cx - 5.5), int(cy - 5.5), pix)


class _GroupNode(_NodeItem):
    """二级分支：分组色实底、名称与统计、悬浮新增钮与折叠钮。"""

    def __init__(self, key, label, sub, hex_color, collapsed=False,
                 selected=False):
        super().__init__(_GROUP_W, _GROUP_H)
        self.key = key
        self.color = hex_color
        self.collapsed = bool(collapsed)
        self._label = label
        self._sub = sub
        self._color = QColor(hex_color)
        self._selected = bool(selected)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击折叠/展开；右侧 + 在本组新增记录；可把任务拖到本组改组")
        self._drop_target = False
        self._paint_path = self._round_path()

    def setCollapsed(self, value):
        self.collapsed = bool(value)
        self.update()

    def _action_rects(self):
        return {
            "add": QRectF(self._w - 80, self._h / 2 - 10, _ACTION, _ACTION),
            "toggle": QRectF(self._w - 48, self._h / 2 - 12, 26, 24),
        }

    def paint(self, painter, _option, _widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawPath(self._paint_path)
        gray, _mm = theme_tokens()
        text_w = self._w - _GROUP_TEXT_LEFT - 74
        fm = _metrics(_font(12.5))
        label = fm.elidedText(self._label, Qt.TextElideMode.ElideRight,
                              int(text_w))
        painter.setPen(QColor("#ffffff"))
        painter.setFont(_font(12.5, FONT_WEIGHTS["semibold"]))
        painter.drawText(QRectF(_GROUP_TEXT_LEFT, 6, text_w, 18),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter, label)
        painter.setPen(QColor(255, 255, 255, 170))
        painter.setFont(_font(11))
        painter.drawText(QRectF(_GROUP_TEXT_LEFT, 26, text_w, 15),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter, self._sub)

        add_cx, add_cy = self._w - 70, self._h / 2.0
        hot_add = self._hover_action == "add"
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 96 if hot_add else 42))
        painter.drawEllipse(QPointF(add_cx, add_cy), 9, 9)
        pix = _icon_pixmap(FluentIcon.ADD, "#ffffff", 11)
        painter.drawPixmap(int(add_cx - 5.5), int(add_cy - 5.5), pix)

        hot_toggle = self._hover_action == "toggle"
        if hot_toggle:
            painter.setBrush(QColor(255, 255, 255, 70))
            painter.drawRoundedRect(QRectF(self._w - 46, self._h / 2 - 11,
                                           22, 22), 5, 5)
        painter.setPen(QColor(255, 255, 255, 230))
        painter.setFont(_font(TYPE_SCALE_PX["sm"], FONT_WEIGHTS["bold"]))
        painter.drawText(QRectF(self._w - 46, self._h / 2 - 12, 22, 24),
                         Qt.AlignmentFlag.AlignCenter,
                         "+" if self.collapsed else "−")
        self._paint_selection_ring(painter, QColor(gray["text_primary"]))
        self._paint_drop_ring(painter)


class _LeafNode(_NodeItem):
    """任务叶子：白底卡片、分组色描边、标题/工时进度与悬浮编辑删除钮。"""

    _draggable = True

    def __init__(self, rec, hex_color, selected=False):
        super().__init__(_LEAF_W, _LEAF_H)
        self.rec = rec
        self._stroke = QColor(hex_color)
        self._fill = QColor(hex_color)
        self._selected = bool(selected)
        self._paint_path = self._round_path(0.8)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_tooltip()

    def _refresh_tooltip(self):
        rec = self.rec or {}
        lines = [
            str(rec.get("title") or "（无标题）"),
            "成员：%s　项目：%s　分类：%s" % (
                rec.get("member_alias") or rec.get("member_name") or "未指派",
                rec.get("project") or "无项目",
                rec.get("category") or "未分类"),
            "工时 %sh　进度 %d%%　状态 %s" % (
                fmt_hours(rec.get("hours")), int(rec.get("progress") or 0),
                rec.get("status") or "未开始"),
        ]
        note = str(rec.get("note") or "").strip()
        if note:
            lines.append("备注：%s" % note)
        lines.append("双击重命名，拖动可改组，右键更多操作")
        self.setToolTip("\n".join(lines))

    def set_title(self, title: str):
        self.rec = dict(self.rec or {})
        self.rec["title"] = title
        self._refresh_tooltip()
        self.update()

    def _action_rects(self):
        top = self._h / 2 - 10
        return {
            "rename": QRectF(self._w + 8, top, _ACTION, _ACTION),
            "delete": QRectF(self._w + 32, top, _ACTION, _ACTION),
        }

    def _actions_visible(self) -> bool:
        return self._hovered or self._selected

    def boundingRect(self):
        return QRectF(-2, -2, self._w + _LEAF_ACTION_W + 4, self._h + 4)

    def shape(self):
        path = QPainterPath()
        # 卡片、连接带与圆形按钮彼此重叠，必须用 WindingFill，OddEven 会把重叠区挖成洞导致点不中
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addRoundedRect(QRectF(0, 0, self._w, self._h), _NODE_R, _NODE_R)
        path.addRect(QRectF(self._w - 1, self._h / 2 - 12,
                            _LEAF_ACTION_W, 24))
        for rect in self._action_rects().values():
            path.addEllipse(rect)
        return path

    def _uses_pointer_cursor(self) -> bool:
        return True

    def paint(self, painter, _option, _widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gray, mm = theme_tokens()
        painter.setBrush(QColor(gray["surface"]))
        if self._selected:
            border = _pen(QColor(color_hex("accent")), 2.0, cosmetic=False)
        elif self._hovered:
            border = _pen(QColor(self._fill.red(), self._fill.green(),
                                 self._fill.blue()), 1.5, cosmetic=False)
        else:
            c = QColor(self._fill)
            c.setAlphaF(0.55)
            border = _pen(c, 1.2, cosmetic=False)
        painter.setPen(border)
        painter.drawPath(self._paint_path)

        text_w = _LEAF_W - 34 - 8 - 14
        title = (self.rec or {}).get("title") or "（无标题）"
        fm = _metrics(_font(TYPE_SCALE_PX["sm"]))
        painter.setPen(QColor(gray["text_primary"]))
        painter.setFont(_font(TYPE_SCALE_PX["sm"]))
        painter.drawText(QRectF(14, 3, text_w, 16),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter,
                         fm.elidedText(title, Qt.TextElideMode.ElideRight,
                                       int(text_w)))
        progress = int((self.rec or {}).get("progress") or 0)
        sub = "%sh　%d%%" % (fmt_hours((self.rec or {}).get("hours")), progress)
        painter.setPen(QColor(mm["leaf_sub"]))
        painter.setFont(_font(10.5))
        painter.drawText(QRectF(14, 19, text_w, 14),
                         Qt.AlignmentFlag.AlignLeft
                         | Qt.AlignmentFlag.AlignVCenter, sub)

        bar_x = _LEAF_W - 34
        bar_y = (_LEAF_H - _BAR_H) / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(track_hex()))
        painter.drawRoundedRect(QRectF(bar_x, bar_y, _BAR_W, _BAR_H), 3, 3)
        fill_w = _BAR_W * max(0, min(100, progress)) / 100.0
        if fill_w > 0:
            painter.setBrush(self._fill)
            painter.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, _BAR_H),
                                    3, 3)

        if self._actions_visible():
            self._paint_leaf_actions(painter)
        self._paint_selection_ring(painter, QColor(color_hex("accent")), 2.2)
        self._paint_match_ring(painter)

    def _paint_leaf_actions(self, painter):
        gray, _mm = theme_tokens()
        specs = (("rename", FluentIcon.EDIT, "accent"),
                 ("delete", FluentIcon.DELETE, "danger"))
        for action, icon, key in specs:
            rect = self._action_rects()[action]
            cx, cy = rect.center().x(), rect.center().y()
            hot = self._hover_action == action
            painter.setPen(_pen(QColor(gray["border"]), 1.0,
                                cosmetic=False))
            if hot:
                bg = color_hex(key)
                painter.setBrush(QColor(bg))
                fg = "#ffffff"
            else:
                painter.setBrush(QColor(gray["surface"]))
                fg = gray["text_secondary"]
            painter.drawEllipse(QPointF(cx, cy), 9, 9)
            pix = _icon_pixmap(icon, fg, 11)
            painter.drawPixmap(int(cx - 5.5), int(cy - 5.5), pix)


class _LinkItem(QGraphicsObject):
    """贝塞尔连线：控制点取两端 x 中点；支持拖拽时实时改终点与高亮。"""

    def __init__(self, p1, p2, hex_color, width, alpha=1.0):
        super().__init__()
        self._p1 = QPointF(p1)
        self._p2 = QPointF(p2)
        self._path = QPainterPath()
        self._color = QColor(hex_color)
        self._alpha = float(alpha)
        self._width = float(width)
        self._highlight = False
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(-1)
        self._rebuild()

    def _rebuild(self):
        self._path = QPainterPath()
        mid = (self._p1.x() + self._p2.x()) / 2.0
        self._path.moveTo(self._p1)
        self._path.cubicTo(QPointF(mid, self._p1.y()),
                           QPointF(mid, self._p2.y()), self._p2)

    def set_end(self, p2: QPointF):
        if p2 == self._p2:
            return
        self.prepareGeometryChange()
        self._p2 = QPointF(p2)
        self._rebuild()
        self.update()

    def set_highlight(self, value: bool):
        value = bool(value)
        if self._highlight != value:
            self._highlight = value
            self.update()

    def boundingRect(self):
        return self._path.boundingRect().adjusted(-4, -4, 4, 4)

    def paint(self, painter, _option, _widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._highlight:
            color = QColor(color_hex("accent"))
            color.setAlphaF(0.95)
            pen = _pen(color, max(self._width + 0.6, 2.0))
        else:
            color = QColor(self._color)
            color.setAlphaF(self._alpha)
            pen = _pen(color, self._width)
        painter.setPen(pen)
        painter.drawPath(self._path)


class _RelationItem(QGraphicsObject):
    """记录间的手动关联线：从卡片右侧绕出的虚线弧，不计入层级连线统计。"""

    def __init__(self, p1, p2, hex_color=None):
        super().__init__()
        self._p1 = QPointF(p1)
        self._p2 = QPointF(p2)
        self._color = QColor(hex_color or color_hex("warning"))
        self._path = QPainterPath()
        self._build()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(-0.5)
        self.setToolTip("记录关联线")

    def _build(self):
        dy = abs(self._p2.y() - self._p1.y())
        bulge = max(36.0, min(64.0, dy * 0.22 + 28.0))
        self._path = QPainterPath()
        self._path.moveTo(self._p1)
        self._path.cubicTo(QPointF(self._p1.x() + bulge, self._p1.y()),
                           QPointF(self._p2.x() + bulge, self._p2.y()),
                           self._p2)

    def boundingRect(self):
        return self._path.boundingRect().adjusted(-6, -6, 6, 6)

    def paint(self, painter, _option, _widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        color = QColor(self._color)
        pen = _pen(color, 1.4)
        pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawPath(self._path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        for point in (self._p1, self._p2):
            painter.drawEllipse(point, 2.6, 2.6)


__all__ = [
    "_RootNode", "_GroupNode", "_LeafNode", "_LinkItem", "_RelationItem",
    "branch_color",
    "theme_tokens", "_ROOT_X", "_ROOT_W", "_ROOT_H", "_GROUP_X", "_GROUP_W",
    "_GROUP_H", "_LEAF_X", "_LEAF_W", "_LEAF_H", "_TOP", "_LEAF_GAP",
    "_BLOCK_GAP", "_NODE_R", "_MARGIN", "_BAR_W", "_BAR_H", "_EMPTY_H",
    "_MAX_NODES", "_LEAF_ACTION_W",
]
