# -*- coding: utf-8 -*-
"""Hub 页面通用控件助手：语义色、终端输出区、滚动容器、分隔条

这些助手原先在 main_window/tool_hub.py，remote_hub 与 video_enhance_hub 两个
windows 面板也在用，只能反向 import 主窗口层。放到 windows 层后依赖方向恢复
为自上而下；tool_hub 按原名 re-import，内部调用点与测试的 patch 点都不用改。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QFrame, QLayout, QScrollArea, QSizePolicy, QSplitter
from qfluentwidgets import TextEdit

from core.theme_qss import set_transparent_bg

# 语义色（对齐 core/design_tokens.py：success/warning/danger/info）
_C_SUCCESS = QColor(0x1a, 0x9e, 0x6c)
_C_DANGER = QColor(0xcf, 0x44, 0x52)
_C_ACCENT = QColor(0x00, 0x83, 0x8f)
_C_MUTED = QColor(0x6b, 0x72, 0x80)
# 单元格着色统一走 setForeground(QColor)，不走 QSS：qfw 主题切换会周期性重合并
# 样式表，只有逐单元格设置的前景色不会被下一次轮询冲掉。


def _term_font():
    """等宽字体，供日志视图与端口、大小这类需要按位对齐的列使用

    Consolas 没有中文字形，实际显示时中文会回退到系统字体；这里设 Monospace
    风格提示，回退时优先挑等宽中文字体，否则日志里的中文会把整列宽度顶歪。
    """
    mono = QFont("Consolas")
    mono.setStyleHint(QFont.Monospace)
    return mono


def _make_terminal(parent, height=200):
    """黑底终端风格输出区（设计稿：TextEdit 黑底，等宽字体）

    height=None → 不设固定高度、垂直 Expanding（占满剩余空间）。
    """
    tv = TextEdit(parent)
    tv.setReadOnly(True)
    if height is not None:
        tv.setFixedHeight(height)
    else:
        tv.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tv.setMinimumHeight(180)
    tv.setFont(_term_font())
    tv.setStyleSheet(
        "TextEdit{background:#1b1e23;color:#d4d8de;border:1px solid #2b2f36;"
        "border-radius:6px;padding:6px 8px;}")
    return tv


def _make_vsplitter(parent, top_widget, bottom_widget):
    """上下两块之间插入可拖动分隔条，拖动改上下高度

    外观**对齐主界面列表之间的间隔**：工作台 4 列的 splitter 就是默认 QSplitter
    + handleWidth=2（渲染出来约 4px 的细缝，不做任何配色），这里照抄同一套，
    不再自造粗色条；鼠标移到缝上会变成上下调整光标。
    - 上块保持自身高度，下块（输出区）吃掉窗口多余高度，不改原有比例；
    - childrenCollapsible=False：两块都不会被拖没，最短高度各自的最小尺寸兜底。
    """
    sp = QSplitter(Qt.Orientation.Vertical, parent)
    sp.setChildrenCollapsible(False)
    sp.setHandleWidth(2)
    sp.addWidget(top_widget)
    sp.addWidget(bottom_widget)
    sp.setStretchFactor(0, 0)
    sp.setStretchFactor(1, 1)
    return sp


def _fmt_size(n: float) -> str:
    """字节数 → 人类可读（与运维面板 common._fmt_size 同规则）"""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024


def _make_scroll(body_widget, parent, hscroll=False, fit_content=False):
    """工作区通用滚动容器（透明背景，与 SettingsHubPage._make_page 同模式）

    hscroll=True 开启横向按需滚动，窄窗口可左右滑动查看完整内容；fit_content=True
    把内容布局约束设为 SetMinimumSize，使 body_widget.minimumSize 等于内容最小宽高。
    QScrollArea 只按 widget.minimumSize 属性撑内容，不设这两项时高度不足会把内容
    直接压成视口大小，导致多行固定高度输入框互相重叠。
    """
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
    # setWidget() 会重建视口，透明设置必须在其后补（否则深色主题下视口呈黑块）
    set_transparent_bg(scroll.viewport())
    return scroll


def _transparent(page_widget):
    """工作区页面本体透明（消除卡片外直角底色块，2026-09-07 反馈）：
    普通 QWidget 未注册进 styleSheetManager，widget 级 setStyleSheet 合法
    且不会被 qfw 主题轮询/合并源重置。"""
    # QWidget 只有开着 WA_StyledBackground 才会绘制自身样式表背景，关掉之后
    # setStyleSheet 的 transparent 才真正透出父级卡片底色
    page_widget.setAttribute(Qt.WA_StyledBackground, False)
    page_widget.setAutoFillBackground(False)
    set_transparent_bg(page_widget)
