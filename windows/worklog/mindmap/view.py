# -*- coding: utf-8 -*-
"""思维导图画布视图与缩放/平移/空白区交互；背景点阵走缓存贴图。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QPainter, QPainterPath, QPixmap,
                           QTransform)
from PySide6.QtWidgets import (QFrame, QGraphicsScene, QGraphicsView, QLabel,
                               QRubberBand, QSizePolicy, QVBoxLayout, QWidget)
from qfluentwidgets import FluentIcon, ToolButton, qconfig

from core.design_tokens import FONT_WEIGHTS, RADIUS
from windows.worklog.common import CardBox, px_font, tier_color
from windows.worklog.mindmap.items import (_EMPTY_H, _LEAF_ACTION_W,
                                           _LEAF_W, _LEAF_X, _MARGIN,
                                           _NodeItem, theme_tokens)

_DEFAULT_SCENE_W = _LEAF_X + _LEAF_W + _LEAF_ACTION_W + _MARGIN


class _ZoomLabel(QLabel):
    clicked = Signal()

    def __init__(self, text="100%", parent=None):
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedWidth(44)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击恢复 100%（Ctrl+1）")
        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)

    def _apply_theme(self):
        self.setFont(px_font(12, FONT_WEIGHTS["semibold"]))
        self.setStyleSheet("color: %s;" % tier_color(1).name())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class _MindView(QGraphicsView):
    """点阵画布：滚轮滚动、Ctrl+滚轮锚点缩放、中键或空白左键拖拽平移。"""

    MIN_ZOOM = 0.15
    MAX_ZOOM = 2.5
    zoomChanged = Signal(float)
    blankClicked = Signal()
    blankDoubleClicked = Signal(QPointF)
    rubberBandSelected = Signal(QRectF, bool)
    contextMenuRequested = Signal(QPointF, object)
    keyCommand = Signal(str)

    _DOT_STEP = 18

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setCacheMode(QGraphicsView.CacheModeFlag.CacheBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self._zoom = 1.0
        self._bounds = QRectF(0, 0, _DEFAULT_SCENE_W, _EMPTY_H)
        self._scene.setSceneRect(self._bounds)
        self._grid_cache: dict = {}
        self._panning = False
        self._pan_button = Qt.MouseButton.NoButton
        self._pan_candidate = False
        self._pan_moved = False
        self._pan_origin = None
        self._pan_scroll = (0, 0)
        self._band_origin = None
        self._band = None
        qconfig.themeChanged.connect(self._repaint_all)
        qconfig.themeColorChanged.connect(self._repaint_all)

    # 场景

    @property
    def zoom_level(self) -> float:
        return self._zoom

    @property
    def content_bounds(self) -> QRectF:
        return QRectF(self._bounds)

    def reset(self, items, bounds):
        """整场景重建：clear() 会 delete 图元，信号随之自动断开。"""
        self._scene.clear()
        for item in items:
            self._scene.addItem(item)
        self._bounds = QRectF(bounds) if not bounds.isNull() else QRectF(
            0, 0, _DEFAULT_SCENE_W, _EMPTY_H)
        self.setSceneRect(self._bounds)
        self.resetCachedContent()
        self.viewport().update()

    def ensure_scene_contains(self, rect: QRectF):
        """临时图元超出内容边界时扩 sceneRect，保证滚轮/平移能到达。"""
        cur = self.sceneRect()
        if not cur.contains(rect):
            self.setSceneRect(cur.united(rect))
            self.resetCachedContent()

    def node_at_scene(self, scene_pos: QPointF):
        for item in self._scene.items(scene_pos):
            if isinstance(item, _NodeItem):
                return item
        return None

    def group_at_scene(self, scene_pos: QPointF):
        from windows.worklog.mindmap.items import _GroupNode
        for item in self._scene.items(scene_pos):
            if isinstance(item, _GroupNode):
                return item
        return None

    def _repaint_all(self):
        self._grid_cache.clear()
        self._scene.update()
        self.viewport().update()
        self.resetCachedContent()

    def drawBackground(self, painter, rect):
        gray, mm = theme_tokens()
        view = QRectF(self.mapToScene(self.viewport().rect()).boundingRect())
        path = QPainterPath()
        inner = float(RADIUS["md"] - 1)
        path.addRoundedRect(view.adjusted(0.5, 0.5, -0.5, -0.5), inner, inner)
        painter.save()
        painter.setClipPath(path)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(gray["surface"]))
        painter.drawRect(rect)
        brush = self._grid_brush(mm["grid"])
        if brush is not None:
            painter.fillRect(rect, QBrush(brush))
        painter.restore()

    def _grid_brush(self, color: str):
        """按当前缩放取点阵贴图：屏幕上保持约 18px 间距与 1px 圆点。"""
        z = self._zoom
        if z >= 1.0:
            step, radius = float(self._DOT_STEP), 1.0
        else:
            step = float(max(self._DOT_STEP, int(round(self._DOT_STEP / z))))
            radius = max(0.5, 1.0 / z)
        key = (color, round(step, 2), round(radius, 2))
        pix = self._grid_cache.get(key)
        if pix is None:
            if len(self._grid_cache) > 24:
                self._grid_cache.clear()
            size = max(4, int(math.ceil(step)))
            pix = QPixmap(size, size)
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(radius + 0.5, radius + 0.5), radius, radius)
            p.end()
            self._grid_cache[key] = pix
        return pix

    # 缩放

    def set_zoom(self, value, anchor=None):
        value = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(value)))
        if abs(value - self._zoom) < 1e-4:
            return
        if anchor is None:
            anchor = self.viewport().rect().center()
        old_scene = self.mapToScene(anchor)
        self._zoom = value
        self.setTransform(QTransform.fromScale(value, value))
        new_scene = self.mapToScene(anchor)
        center = self.mapToScene(self.viewport().rect().center())
        target_center = center + (old_scene - new_scene)
        half_w = self.viewport().width() / (2.0 * value)
        half_h = self.viewport().height() / (2.0 * value)
        needed = QRectF(target_center.x() - half_w, target_center.y() - half_h,
                        half_w * 2.0, half_h * 2.0)
        cur = self.sceneRect()
        if not cur.contains(needed):
            self.setSceneRect(cur.united(needed))
        self.centerOn(target_center)
        self.zoomChanged.emit(self._zoom)

    def zoom_in(self):
        self.set_zoom(self._zoom * 1.2)

    def zoom_out(self):
        self.set_zoom(self._zoom / 1.2)

    def reset_zoom(self):
        self.setSceneRect(self._bounds)
        self.set_zoom(1.0)
        self.resetCachedContent()

    def fit_to_view(self):
        rect = self._bounds
        if rect.width() <= 0 or rect.height() <= 0:
            return
        vw = max(1, self.viewport().width() - 32)
        vh = max(1, self.viewport().height() - 32)
        scale = min(vw / rect.width(), vh / rect.height(), 1.0)
        scale = max(self.MIN_ZOOM, scale)
        self.setSceneRect(rect)
        self.setTransform(QTransform.fromScale(scale, scale))
        self._zoom = scale
        self.centerOn(rect.center())
        self.resetCachedContent()
        self.zoomChanged.emit(self._zoom)

    # 平移与空白区

    def _begin_pan(self, pos, button):
        self._panning = True
        self._pan_button = button
        self._pan_origin = pos
        self._pan_moved = False
        self._pan_scroll = (self.horizontalScrollBar().value(),
                            self.verticalScrollBar().value())
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def _finish_pan(self):
        if self._pan_button == Qt.MouseButton.LeftButton \
                and self._pan_candidate and not self._pan_moved:
            self.blankClicked.emit()
        self._panning = False
        self._pan_button = Qt.MouseButton.NoButton
        self._pan_candidate = False
        self._pan_moved = False
        self._pan_origin = None
        self.viewport().unsetCursor()

    def _node_under(self, view_pos):
        scene_pos = self.mapToScene(view_pos)
        return self.node_at_scene(scene_pos)

    def mousePressEvent(self, event):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._begin_pan(pos, Qt.MouseButton.MiddleButton)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton \
                and self._node_under(pos) is None:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._begin_band(pos)
                event.accept()
                return
            self._begin_pan(pos, Qt.MouseButton.LeftButton)
            self._pan_candidate = True
            event.accept()
            return
        super().mousePressEvent(event)

    def _begin_band(self, pos):
        if self._band is None:
            self._band = QRubberBand(QRubberBand.Shape.Rectangle,
                                     self.viewport())
        self._band_origin = pos
        self._band.setGeometry(0, 0, 0, 0)
        self._band.show()

    def _finish_band(self, pos):
        origin = self._band_origin
        self._band_origin = None
        if self._band is not None:
            self._band.hide()
        if origin is None:
            return
        rect = QRect(origin, pos).normalized()
        if rect.width() < 3 and rect.height() < 3:
            return
        scene_rect = self.mapToScene(rect).boundingRect()
        self.rubberBandSelected.emit(scene_rect, True)

    def mouseMoveEvent(self, event):
        if self._band_origin is not None:
            pos = event.position().toPoint()
            if self._band is not None:
                self._band.setGeometry(
                    QRect(self._band_origin, pos).normalized())
            event.accept()
            return
        if self._panning and self._pan_origin is not None:
            pos = event.position().toPoint()
            delta = pos - self._pan_origin
            if abs(delta.x()) >= 3 or abs(delta.y()) >= 3:
                self._pan_candidate = False
                self._pan_moved = True
            if not self._pan_moved:
                event.accept()
                return
            self.horizontalScrollBar().setValue(
                self._pan_scroll[0] - delta.x())
            self.verticalScrollBar().setValue(
                self._pan_scroll[1] - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton \
                and self._band_origin is not None:
            self._finish_band(event.position().toPoint())
            event.accept()
            return
        if self._panning and event.button() == self._pan_button:
            self._finish_pan()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            if self._node_under(pos) is None:
                self.blankDoubleClicked.emit(self.mapToScene(pos))
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        mods = event.modifiers()
        delta = event.angleDelta().y() or event.angleDelta().x()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if delta:
                self.set_zoom(self._zoom * (1.15 ** (delta / 120.0)),
                              anchor=event.position().toPoint())
            event.accept()
            return
        if delta == 0:
            super().wheelEvent(event)
            return
        if mods & Qt.KeyboardModifier.ShiftModifier:
            hbar = self.horizontalScrollBar()
            hbar.setValue(hbar.value() - delta)
            event.accept()
            return
        super().wheelEvent(event)

    def focusNextPrevChild(self, _next):
        return False

    def contextMenuEvent(self, event):
        pos = event.pos()
        scene_pos = self.mapToScene(pos)
        self.contextMenuRequested.emit(scene_pos, event.globalPos())
        event.accept()

    def keyPressEvent(self, event):
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        cmd = ""
        if not ctrl and key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            cmd = "delete"
        elif not ctrl and key == Qt.Key.Key_F2:
            cmd = "rename"
        elif not ctrl and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cmd = "add_quick"
        elif not ctrl and key == Qt.Key.Key_Insert:
            cmd = "add_full"
        elif key == Qt.Key.Key_Escape:
            cmd = "escape"
        elif not ctrl and key == Qt.Key.Key_Left:
            cmd = "nav_left"
        elif not ctrl and key == Qt.Key.Key_Right:
            cmd = "nav_right"
        elif not ctrl and key == Qt.Key.Key_Up:
            cmd = "nav_up"
        elif not ctrl and key == Qt.Key.Key_Down:
            cmd = "nav_down"
        elif ctrl and key == Qt.Key.Key_Z:
            cmd = "redo" if shift else "undo"
        elif ctrl and key == Qt.Key.Key_Y:
            cmd = "redo"
        elif ctrl and key == Qt.Key.Key_A:
            cmd = "select_all"
        elif ctrl and key == Qt.Key.Key_0:
            cmd = "zoom_fit"
        elif ctrl and key == Qt.Key.Key_1:
            cmd = "zoom_reset"
        elif ctrl and key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            cmd = "zoom_in"
        elif ctrl and key == Qt.Key.Key_Minus:
            cmd = "zoom_out"
        if cmd:
            self.keyCommand.emit(cmd)
            event.accept()
            return
        super().keyPressEvent(event)


class _CanvasBox(QWidget):
    """画布外框：自适应高度、圆角描边，右下角悬浮缩放控件。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(430)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        lay.setSpacing(0)
        self.view = _MindView(self)
        lay.addWidget(self.view)
        self._build_controls()
        qconfig.themeChanged.connect(self.update)
        self.view.zoomChanged.connect(self._on_zoom_changed)

    def _build_controls(self):
        self.controls = CardBox(padding=(6, 4, 6, 4), gap=2, parent=self,
                                vertical=False)
        self.controls.setAttribute(
            Qt.WidgetAttribute.WA_StyledBackground, False)
        self.btn_zoom_out = ToolButton(FluentIcon.ZOOM_OUT, self.controls)
        self.btn_zoom_out.setFixedSize(26, 26)
        self.btn_zoom_out.setToolTip("缩小（Ctrl+-）")
        self.btn_zoom_out.clicked.connect(self.view.zoom_out)
        self.lbl_zoom = _ZoomLabel("100%", self.controls)
        self.lbl_zoom.clicked.connect(self.view.reset_zoom)
        self.btn_zoom_in = ToolButton(FluentIcon.ZOOM_IN, self.controls)
        self.btn_zoom_in.setFixedSize(26, 26)
        self.btn_zoom_in.setToolTip("放大（Ctrl+=）")
        self.btn_zoom_in.clicked.connect(self.view.zoom_in)
        self.btn_fit = ToolButton(FluentIcon.FIT_PAGE, self.controls)
        self.btn_fit.setFixedSize(26, 26)
        self.btn_fit.setToolTip("适应画布（Ctrl+0）")
        self.btn_fit.clicked.connect(self.view.fit_to_view)
        for widget in (self.btn_zoom_out, self.lbl_zoom, self.btn_zoom_in,
                       self.btn_fit):
            self.controls.lay.addWidget(widget)
        self.controls.adjustSize()
        self.controls.raise_()

    def _on_zoom_changed(self, zoom):
        self.lbl_zoom.setText("%d%%" % int(round(float(zoom) * 100)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.controls.adjustSize()
        x = self.width() - self.controls.width() - 12
        y = self.height() - self.controls.height() - 12
        self.controls.move(max(4, x), max(4, y))
        self.controls.raise_()

    def paintEvent(self, _event):
        gray, _mm = theme_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(_pen_border(QColor(gray["border"]), 1.0))
        r = float(RADIUS["md"])
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)


def _pen_border(color, width):
    from PySide6.QtGui import QPen
    pen = QPen(color, width)
    pen.setCosmetic(True)
    return pen


__all__ = ["_MindView", "_CanvasBox"]
