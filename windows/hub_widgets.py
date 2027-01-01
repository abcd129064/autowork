# -*- coding: utf-8 -*-
"""Hub 页面通用控件助手：语义色、终端输出区、滚动容器、分隔条。"""
from PySide6.QtCore import Qt, QEvent, QObject, QRect, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout, QScrollArea, QSizePolicy,
                              QSplitter, QVBoxLayout, QWidget)
from qfluentwidgets import BodyLabel, CardWidget, TextEdit, isDarkTheme, qconfig

from core.theme_qss import set_label_tone, set_transparent_bg, set_theme_style
from core.design_tokens import UI_V2, text_color, ui_color, ui_hover_colors, ui_qss

CAND_LIST_QSS_TMPL = """
QListWidget {{
    background-color: {popup_bg};
    border: {line_w}px solid {border};
    border-radius: {card_radius}px;
    color: {text};
    outline: none;
    padding: {pad}px;
    font-size: {font}px;
}}
QListWidget::item {{ padding: {pad}px {pad2}px; border-radius: {ctl_radius}px; }}
QListWidget::item:hover {{ background-color: {item_hover}; }}
QListWidget::item:selected {{ background-color: {accent}; color: #ffffff; }}
QListWidget::item:disabled {{ color: {disabled}; padding: {pad}px {pad2}px; }}
QScrollBar:vertical {{
    background: transparent;
    width: {scroll_w}px;
    margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {border};
    border-radius: {ctl_radius}px;
    min-height: {chip_h}px;
}}
QScrollBar::handle:vertical:hover {{ background: {item_hover}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
"""


def _candidate_qss(dark):
    hov = ui_hover_colors(dark)
    c = dict(popup_bg=ui_color("control", dark),
             border=ui_color("line", dark),
             text=ui_color("body", dark),
             item_hover=hov["bg"],
             disabled=ui_color("disabled", dark),
             accent="--ThemeColorPrimary",
             line_w=UI_V2["line"]["width"],
             card_radius=UI_V2["radius"]["card"],
             ctl_radius=UI_V2["radius"]["control"],
             pad=UI_V2["space"]["xs"],
             pad2=UI_V2["space"]["md"],
             font=UI_V2["type"]["caption"]["size"],
             scroll_w=UI_V2["space"]["xs"],
             chip_h=UI_V2["size"]["chip"])
    return CAND_LIST_QSS_TMPL.format(**c)


def style_candidate_list(widget):
    """候选列表的背景、选中态和滚动条由 Fluent 统一换色。"""
    set_theme_style(widget, _candidate_qss(False), _candidate_qss(True))


_C_SUCCESS = QColor(text_color("success", False))
_C_DANGER = QColor(text_color("danger", False))
_C_ACCENT = QColor(text_color("info", False))
_C_MUTED = QColor(text_color("secondary", False))


class FormSectionCard(CardWidget):
    """售后和跑视频表单共用的分组标题与内容区。"""

    def __init__(self, title, parent=None):
        super().__init__(parent)
        space = UI_V2["space"]
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(*[space["md"]] * 4)
        self.content_layout.setSpacing(space["sm"])
        card = f"CardWidget {{ border-radius: {UI_V2['radius']['card']}px; }}"
        set_theme_style(self, card, card)

        # 竖条跟随强调色，控件销毁后无需保留刷新回调。
        head = QHBoxLayout()
        head.setSpacing(space["xs"])
        bar = QLabel(self)
        bar.setFixedSize(UI_V2["base"], space["md"])
        accent = f"background: --ThemeColorPrimary; border-radius: {bar.width() // 2}px;"
        set_theme_style(bar, accent, accent)
        head.addWidget(bar)
        label = BodyLabel(title, self)
        label.pixelFontSize = UI_V2["type"]["title"]["size"]
        head.addWidget(label)
        head.addStretch(1)
        self.content_layout.addLayout(head)


class FormFieldLabel(QLabel):
    """必填标记在富文本中单独着色，信号随标签销毁自动断开。"""

    def __init__(self, text, required=False, parent=None):
        super().__init__(text, parent)
        set_label_tone(self, "secondary", ui_qss("caption") + "background: transparent;")
        if required:
            self._title = text
            self._mark_required()
            qconfig.themeChanged.connect(self._mark_required)

    def _mark_required(self):
        color = text_color("danger", isDarkTheme())
        self.setText(f'{self._title} <span style="color:{color};">*</span>')


def style_batch_bar(bar):
    """批量栏悬浮在表格上，使用实底遮住下面的行文字。"""
    def style(dark):
        return (
            f"QWidget#batchBar {{ background-color: {ui_color('control', dark)};"
            f" border: {UI_V2['line']['width']}px solid {ui_color('line', dark)};"
            f" border-radius: {UI_V2['radius']['card']}px; }}"
            f"QFrame#batchSep {{ background-color: {ui_color('line', dark)}; }}"
        )

    set_theme_style(bar, style(False), style(True))


def _term_font():
    """等宽字体，供日志视图与端口、大小这类需要按位对齐的列使用。Consolas 没有中文字形，实际显示时中文会回退到系统字体；这里设 Monospace 风格提示，回退时优先挑等宽中文字体，否则日志里的中文会把整列宽度顶歪。"""
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    mono = QFont("Consolas")
    mono.setStyleHint(QFont.Monospace)
    return mono


def _preview_qss(dark, image):
    """日志与抽帧预览共用底色和边框，图片保留完整绘制区域。"""
    frame = (
        f"background: {ui_color('control', dark)};"
        f"border: {UI_V2['line']['width']}px solid {ui_color('line', dark)};"
        f"border-radius: {UI_V2['radius']['control']}px;"
    )
    hint = ui_color("secondary", dark)
    if image:
        return f"QLabel {{ {frame} color: {hint}; }}"

    # 悬停和聚焦时也用输出区底色，保留 Fluent 的文本选中色。
    return (
        f"QTextEdit, QTextEdit:hover, QTextEdit:focus {{ {frame}"
        f"color: {ui_color('body', dark)}; placeholder-text-color: {hint};"
        f"padding: {UI_V2['space']['2xs']}px {UI_V2['space']['xs']}px; }}"
    )


def style_preview(view):
    """让只读文本框与图片预览跟随应用主题。"""
    image = isinstance(view, QLabel)
    set_theme_style(view, _preview_qss(False, image), _preview_qss(True, image))


def _make_terminal(parent, height=200):
    """创建随主题切换的只读日志框，height 为 None 时填满剩余高度。"""
    tv = TextEdit(parent)
    tv.setReadOnly(True)
    tv.setFont(_term_font())
    style_preview(tv)

    # 弹窗固定高度，分栏里的输出区随分隔条伸缩。
    if height is not None:
        tv.setFixedHeight(height)
    else:
        tv.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        tv.setMinimumHeight(180)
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
    """弹窗遮罩与卡片的主动几何布局：遮罩跟父页面走，卡片高度在最小高度和内容全高之间伸缩并居中。"""

    def __init__(self, dlg, scroll, form, view_min_w: int):
        super().__init__(dlg)
        self._dlg = dlg
        self._scroll = scroll
        self._form = form
        self._view_min_w = view_min_w
        self._in_fit = False

    def eventFilter(self, obj, event):
        etype = event.type()
        if not self._in_fit and (
                etype in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show)
                or (etype == QEvent.Type.LayoutRequest and obj is self._form)):
            self.fit_now()
        return False

    def fit_now(self):
        """遮罩铺满父页面当前区域；大窗口按表单自然高度放下不滚动，小窗口收缩滚动区保住底部按钮。"""
        if self._in_fit:
            return
        self._in_fit = True
        try:
            dlg, w, scroll = self._dlg, self._dlg.widget, self._scroll
            host = dlg.parentWidget()
            # 折叠导航栏只改父页面宽高而不改主窗口尺寸，必须直接跟 host 走才不会留缺口
            if host is not None:
                if (dlg.x() != 0 or dlg.y() != 0
                        or dlg.width() != host.width() or dlg.height() != host.height()):
                    dlg.setGeometry(0, 0, host.width(), host.height())

            # 子类构造函数会在 wrap 之后再设 widget 最小宽、scroll 最小高；收回这些下限，
            # 让 QLayout 收缩滚动区而不是把底部按钮挤出卡片或让卡片宽过遮罩。
            if w.minimumWidth() or w.minimumHeight():
                w.setMinimumSize(0, 0)
            if w.maximumWidth() < 16777215 or w.maximumHeight() < 16777215:
                w.setMaximumSize(16777215, 16777215)
            if scroll.minimumHeight() > 140:
                scroll.setMinimumHeight(140)
            w.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)

            avail_w, avail_h = dlg.width(), dlg.height()
            margins = dlg.viewLayout.contentsMargins()
            bg_h = dlg.buttonGroup.minimumHeight() or dlg.buttonGroup.height() or 81
            chrome_h = margins.top() + margins.bottom() + bg_h
            others = 0
            for i in range(dlg.viewLayout.count()):
                it = dlg.viewLayout.itemAt(i)
                sub = it.widget()
                if sub is not None and sub is not scroll and not sub.isHidden():
                    chrome_h += it.sizeHint().height()
                    others += 1
            chrome_h += others * dlg.viewLayout.spacing()

            # 表单最小高按当前实际宽度测量（LedgerForm 会按宽度切 2/3 列，不能缓存建窗初期单列高度）
            form_h = self._form.minimumSizeHint().height() if self._form is not None else 0
            natural_h = form_h + 8 + chrome_h
            max_card_h = max(200, avail_h - 32)
            min_card_h = min(max_card_h, chrome_h + scroll.minimumHeight())
            target_h = max(min_card_h, min(natural_h, max_card_h))

            # 宽度比内容最小宽多留 24px，盖住纵向滚动条占位，避免误出横向滚动条
            margins_w = margins.left() + margins.right()
            natural_w = self._view_min_w + margins_w + 24
            target_w = min(natural_w, max(240, avail_w - 32))

            x = max(0, (avail_w - target_w) // 2)
            y = max(0, (avail_h - target_h) // 2)
            if w.geometry() != QRect(x, y, target_w, target_h):
                w.setGeometry(x, y, target_w, target_h)
            w.raise_()
        finally:
            self._in_fit = False


def wrap_dialog_form_in_scroll(dlg, form, min_view_w: int):
    """把 MessageBoxBase 弹窗里的大表单装进滚动区，底部按钮固定可见、卡片随窗口伸缩。"""
    view = QWidget(dlg.widget)
    set_transparent_bg(view)
    view.setMinimumWidth(min_view_w)
    lay = QVBoxLayout(view)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(dlg.viewLayout.spacing())
    lay.addWidget(form)
    # 内部 view 始终保住表单完整高度，由外层 QScrollArea 出滚动条，避免表单自己被布局压扁重叠
    lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

    scroll = QScrollArea(dlg.widget)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
    scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
    scroll.viewport().setAutoFillBackground(False)
    scroll.setWidget(view)
    set_transparent_bg(scroll.viewport())
    scroll.setMinimumWidth(240)
    scroll.setMinimumHeight(140)

    dlg.viewLayout.removeWidget(form)
    dlg.viewLayout.addWidget(scroll, 1)

    # 摘出固定 sizeHint 的居中布局，交给 keeper 直接摆几何，否则全屏也只有一小块固定尺寸
    dlg._hBoxLayout.removeWidget(dlg.widget)
    w = dlg.widget
    w.setMinimumSize(0, 0)
    w.setMaximumSize(16777215, 16777215)
    w.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
    w.raise_()

    keeper = _DialogFormHeightKeeper(dlg, scroll, form, min_view_w)
    watch = [dlg, dlg.parentWidget(), dlg.window(), form]
    for obj in watch:
        if obj is not None:
            try:
                obj.installEventFilter(keeper)
            except RuntimeError:
                pass
    keeper._watched = [o for o in watch if o is not None]
    dlg._form_scroll_keeper = keeper
    dlg._form_scroll = scroll
    keeper.fit_now()
    # 子类构造函数随后还会插标题、改按钮样式，下一轮事件循环再对齐一次确保首帧就正确
    QTimer.singleShot(0, keeper.fit_now)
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
