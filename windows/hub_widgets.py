# -*- coding: utf-8 -*-
"""Hub 页面通用控件助手：语义色、终端输出区、滚动容器、分隔条。"""
from PySide6.QtCore import Qt, QEvent, QObject
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QFrame, QLayout, QScrollArea, QSizePolicy,
                              QSplitter, QVBoxLayout, QWidget)
from qfluentwidgets import TextEdit

from core.theme_qss import set_transparent_bg

# 语义色对齐 core/design_tokens.py：success/warning/danger/info
_C_SUCCESS = QColor(0x1a, 0x9e, 0x6c)
_C_DANGER = QColor(0xcf, 0x44, 0x52)
_C_ACCENT = QColor(0x00, 0x83, 0x8f)
_C_MUTED = QColor(0x6b, 0x72, 0x80)
# 单元格着色统一走 setForeground(QColor)，不走 QSS：qfw 主题切换会周期性重合并样式表，只有逐单元格设置的前景色不会被下一次轮询冲掉


def _term_font():
    """等宽字体，供日志视图与端口、大小这类需要按位对齐的列使用。Consolas 没有中文字形，实际显示时中文会回退到系统字体；这里设 Monospace 风格提示，回退时优先挑等宽中文字体，否则日志里的中文会把整列宽度顶歪。"""
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    mono = QFont("Consolas")
    mono.setStyleHint(QFont.Monospace)
    return mono


def _make_terminal(parent, height=200):
    """黑底终端风格输出区。height=None → 不设固定高度、垂直 Expanding。"""
    # 把界面控件和业务方法调用放在一起做，处理完的结果直接给后面用
    tv = TextEdit(parent)
    tv.setReadOnly(True)
    if height is not None:
        tv.setFixedHeight(height)
    else:
        # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
        tv.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tv.setMinimumHeight(180)
    # 统一调整这组控件的样式外观，颜色、字体和边框在这里配好
    tv.setFont(_term_font())
    tv.setStyleSheet(
        "TextEdit{background:#1b1e23;color:#d4d8de;border:1px solid #2b2f36;"
        "border-radius:6px;padding:6px 8px;}")
    return tv


def _make_vsplitter(parent, top_widget, bottom_widget):
    """上下两块之间插入可拖动分隔条，拖动改上下高度。"""
    # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
    sp = QSplitter(Qt.Orientation.Vertical, parent)
    sp.setChildrenCollapsible(False)
    sp.setHandleWidth(2)
    sp.addWidget(top_widget)
    sp.addWidget(bottom_widget)
    sp.setStretchFactor(0, 0)
    sp.setStretchFactor(1, 1)
    return sp


def _fmt_size(n: float) -> str:
    """字节数 → 人类可读。"""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def _make_scroll(body_widget, parent, hscroll=False, fit_content=False):
    """工作区通用滚动容器。"""
    # 下面几步连续调用方法把这段流程走完，顺序有先后
    scroll = QScrollArea(parent)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(
        Qt.ScrollBarAsNeeded if hscroll else Qt.ScrollBarAlwaysOff)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.viewport().setAutoFillBackground(False)
    scroll.setStyleSheet("QScrollArea { background: transparent; }")
    if fit_content and body_widget.layout() is not None:
        body_widget.layout().setSizeConstraint(
            QLayout.SizeConstraint.SetMinimumSize)
    scroll.setWidget(body_widget)
    # setWidget() 会重建视口，透明设置必须在其后补
    set_transparent_bg(scroll.viewport())
    return scroll


def _transparent(page_widget):
    """工作区页面本体透明：普通 QWidget 未注册进 styleSheetManager，widget 级 setStyleSheet 合法且不会被 qfw 主题轮询/合并源重置。"""
    # QWidget 只有开着 WA_StyledBackground 才会绘制自身样式表背景，关掉之后 setStyleSheet 的 transparent 才真正透出父级卡片底色
    page_widget.setAttribute(Qt.WA_StyledBackground, False)
    page_widget.setAutoFillBackground(False)
    set_transparent_bg(page_widget)


class _DialogFormHeightKeeper(QObject):
    """盯住弹窗外框尺寸，保证内层卡片 widget 始终留在遮罩可视区内。"""

    def __init__(self, dlg):
        # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
        super().__init__(dlg)
        self._dlg = dlg

    def eventFilter(self, obj, event):
        if obj is self._dlg and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Show):
            self.fit_now()
        return False

    def fit_now(self):
        """卡片高度最多比弹窗外框矮 32px，给上下圆角和阴影留边。"""
        # 先把中间变量计算准备好，再接着处理布局和间距，几步连着做完
        dlg = self._dlg
        w = dlg.widget
        max_h = max(w.minimumHeight(), 240, dlg.height() - 32)
        max_w = max(w.minimumWidth(), 320, dlg.width() - 24)
        w.setMaximumHeight(max_h)
        w.setMaximumWidth(max_w)
        w.updateGeometry()


def wrap_dialog_form_in_scroll(dlg, form, min_view_w: int):
    """把 MessageBoxBase 弹窗里的大表单装进滚动区，底部按钮保持固定可见。"""
    # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
    view = QWidget(dlg.widget)
    set_transparent_bg(view)
    view.setMinimumWidth(min_view_w)
    lay = QVBoxLayout(view)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(dlg.viewLayout.spacing())
    lay.addWidget(form)
    lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

    # 这一段按顺序调用相关方法，把数据一步步处理到位
    scroll = QScrollArea(dlg.widget)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    # 不抢 Tab 焦点，键盘仍在表单字段之间顺序切换
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    scroll.viewport().setAutoFillBackground(False)
    scroll.setWidget(view)
    set_transparent_bg(scroll.viewport())
    # 外层最小宽要比内容最小宽多出约 20px：右侧纵向滚动条占位后，视口净宽仍够装下表单
    scroll.setMinimumWidth(min_view_w + 20)
    scroll.setMinimumHeight(240)

    # 先把业务方法调用准备好，再接着处理布局和间距，几步连着做完
    dlg.viewLayout.removeWidget(form)
    dlg.viewLayout.addWidget(scroll, 1)

    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    keeper = _DialogFormHeightKeeper(dlg)
    dlg.installEventFilter(keeper)
    # 引用挂在弹窗上防 GC；弹窗销毁时随 parent 链一起回收
    dlg._form_scroll_keeper = keeper
    dlg._form_scroll = scroll
    keeper.fit_now()
    return scroll


def _direct_layout_of(widget, root_lay):
    """递归找到直接管理 widget 的那个布局。"""
    if root_lay is None:
        return None
    if root_lay.indexOf(widget) >= 0:
        return root_lay
    for i in range(root_lay.count()):
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        sub = root_lay.itemAt(i).layout()
        found = _direct_layout_of(widget, sub)
        if found is not None:
            return found
    return None


def wrap_panel_in_scroll(panel, parent_layout, host_width: int):
    """给固定宽侧边面板套一层纵向滚动包装，不改变面板自身的 layout 接口。"""
    parent_widget = panel.parentWidget()
    # 传入根布局时自动下钻到真正装着 panel 的子布局，否则 indexOf 返回 -1 会误插到根布局开头
    lay = _direct_layout_of(panel, parent_layout) or parent_layout
    idx = lay.indexOf(panel)
    idx = idx if idx >= 0 else lay.count()
    scroll = QScrollArea(parent_widget)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    scroll.viewport().setAutoFillBackground(False)

    if panel.layout() is not None:
        panel.layout().setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
    lay.removeWidget(panel)
    # 在移除前读初始显隐状态
    vis = not panel.testAttribute(Qt.WidgetAttribute.WA_WState_Hidden)
    scroll.setWidget(panel)
    panel.setVisible(True)
    set_transparent_bg(scroll.viewport())
    scroll.setFixedWidth(host_width)
    lay.insertWidget(idx, scroll, 0)
    scroll.setVisible(vis)

    panel._panel_scroll_area = scroll
    return scroll
