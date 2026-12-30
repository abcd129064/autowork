# -*- coding: utf-8 -*-
"""展示当前主题、颜色、排版和控件的实际渲染效果。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QRadioButton, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)
from qfluentwidgets import (BodyLabel, CardWidget, FluentIcon,
                            IconWidget, PillPushButton, PlainTextEdit, PushButton,
                            SimpleCardWidget, SmoothScrollArea, getFont, isDarkTheme,
                            qconfig, setCustomStyleSheet)

from core.design_tokens import (NEUTRAL, SEMANTIC, SEMANTIC_EXT, TYPE_SCALE_PX,
                                UI_V2, ui_color, ui_self_check)
from core.log_rules import DEFAULT_LOG_RULES, compile_log_rules
from core.theme_qss import current_accent_hex
from core.utils import show_info_bar
from windows.component_gallery.cards import (
    CopyTile, RADIUS, SIZE, SPACE, TYPE, button_height_qss, copy_to_clipboard,
    make_secondary_label, section_title,
)


def _card(title, parent):
    card = SimpleCardWidget(parent)
    card.setBorderRadius(RADIUS["card"])
    box = QVBoxLayout(card)
    pad = SPACE["md"]
    box.setContentsMargins(pad, pad, pad, pad)
    box.setSpacing(SPACE["sm"])
    if title:
        box.addWidget(section_title(title, card))
    return card, box


def _theme_qss_card(parent):
    card, box = _card("", parent)
    row = QHBoxLayout()
    row.setSpacing(SPACE["md"])
    icon = IconWidget(FluentIcon.BRIGHTNESS, card)
    icon.setFixedSize(SIZE["icon"], SIZE["icon"])
    row.addWidget(icon)
    info = QVBoxLayout()
    info.setSpacing(SPACE["2xs"])
    title = section_title("", card)
    source = make_secondary_label("", card)
    source.setWordWrap(True)
    info.addWidget(title)
    info.addWidget(source)
    row.addLayout(info, 1)
    button = PushButton(FluentIcon.SETTING, "前往设置", card)
    button.setFixedHeight(SIZE["control"])
    style = button_height_qss("PushButton[hasIcon=true]")
    setCustomStyleSheet(button, style, style)
    button.clicked.connect(lambda: _goto_settings(button))
    row.addWidget(button)
    box.addLayout(row)

    # 资源路径与界面一起切换，便于定位当前生效的样式表。
    def refresh():
        dark = isDarkTheme()
        title.setText("当前主题：深色模式" if dark else "当前主题：浅色模式")
        icon.setIcon(FluentIcon.CONSTRACT if dark else FluentIcon.BRIGHTNESS)
        sheet = "dark" if dark else "light"
        source.setText(f"styles/{sheet}.qss    主窗口使用 stackedWidget，独立窗口使用 apply_window_qss")

    card._refresh_theme = refresh
    return card


def _goto_settings(anchor):
    win = anchor.window()
    target = None
    containers = getattr(win, "_hub_containers", None)
    if isinstance(containers, dict):
        target = containers.get("settingsHub")
    if target is None:
        try:
            target = getattr(win, "settings_hub", None)
        except Exception:
            target = None
    fn = getattr(win, "switchTo", None)
    if target is not None and callable(fn):
        try:
            fn(target)
            return
        except Exception:
            pass
    show_info_bar("主题设置位于主窗口", "info", parent=win)


class _ColorSwatch(CopyTile):
    """把色样和文字分开，亮色和暗色都沿用当前主题的文字色。"""

    def __init__(self, token, name, note, value, parent):
        super().__init__(parent)
        self.setToolTip(token)
        self.setAccessibleName(f"复制{name}色值")
        layout = QHBoxLayout(self)
        gap = SPACE["sm"]
        layout.setContentsMargins(gap, gap, gap, gap)
        layout.setSpacing(gap)
        self.sample = QFrame(self)
        self.sample.setFixedSize(SIZE["table_row"], SIZE["table_row"])
        layout.addWidget(self.sample)

        # 色值和名称同排，第二行只放用途，整项都可复制。
        details = QVBoxLayout()
        details.setSpacing(SPACE["2xs"])
        heading = QHBoxLayout()
        heading.setSpacing(SPACE["xs"])
        heading.addWidget(BodyLabel(name, self))
        self.value = make_secondary_label("", self)
        heading.addWidget(self.value)
        heading.addStretch(1)
        details.addLayout(heading)
        details.addWidget(make_secondary_label(note, self))
        layout.addLayout(details, 1)
        for child in self.findChildren(QWidget):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.set_hex(value)

    def set_hex(self, value):
        self.copy_text = value.lower()
        self.value.setText(self.copy_text)
        self.sample.setStyleSheet(
            f"background: {self.copy_text}; border-radius: {RADIUS['control']}px;")


def _semantic_card(parent):
    card, box = _card("语义色板", parent)
    grid = QGridLayout()
    grid.setSpacing(SPACE["sm"])
    accent = _ColorSwatch("qconfig.themeColor", "强调色", "主操作、选中、焦点", current_accent_hex(), card)
    grid.addWidget(accent, 0, 0)
    card._refresh_theme = lambda: accent.set_hex(current_accent_hex())

    # 名称只负责说明用途，实际颜色始终取自项目令牌。
    roles = [
        ("success", "成功", "已解决、正常、在线"),
        ("warning", "警告", "校准、精度提醒"),
        ("danger", "危险", "错误、离线告警"),
        ("info", "信息", "提示、普通链接"),
        ("neutral", "中性", "次要、禁用状态"),
        ("violet", "紫色", "文档、写作分类"),
        ("lime", "黄绿", "沟通、协作分类"),
    ]
    for index, (key, name, note) in enumerate(roles, 1):
        namespace, palette = ("SEMANTIC", SEMANTIC) if key in SEMANTIC else ("SEMANTIC_EXT", SEMANTIC_EXT)
        swatch = _ColorSwatch(f"{namespace}.{key}", name, note, palette[key], card)
        grid.addWidget(swatch, *divmod(index, 4))
    for column in range(grid.columnCount()):
        grid.setColumnStretch(column, 1)
    box.addLayout(grid)
    return card


def _color_button(label, color, parent):
    """灰阶与角色色共用带色值提示的复制按钮。"""
    button = QToolButton(parent)
    button.setText(label)
    button.setFont(getFont(TYPE["caption"]["size"]))
    button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    button.setFixedHeight(SIZE["control"])
    button.setCursor(Qt.PointingHandCursor)
    button.setFocusPolicy(Qt.StrongFocus)
    button.setToolTip(color)
    button.setAccessibleName(f"复制 {label} {color}")
    button.clicked.connect(lambda: copy_to_clipboard(color, button))

    # 中性灰三个通道相同，按亮度切换深浅文字，浅灰色块补一道轮廓。
    dark = QColor(color).lightness() <= QColor(NEUTRAL[600]).lightness()
    text = NEUTRAL[50] if dark else NEUTRAL[950]
    line = UI_V2["line"]["width"]
    button.setStyleSheet(
        f"QToolButton {{ background: {color}; color: {text};"
        f" border: {line}px solid {NEUTRAL[300] if color == NEUTRAL[50] else color};"
        f" border-radius: {RADIUS['control']}px; }}"
        f"QToolButton:hover, QToolButton:focus {{ border-color: {text}; }}")
    return button


def _neutral_card(parent):
    card, box = _card("中性灰阶与角色色", parent)
    levels = QHBoxLayout()
    levels.setSpacing(SPACE["2xs"])
    for level, color in sorted(NEUTRAL.items()):
        button = _color_button(str(level), color, card)
        button.setFixedHeight(SPACE["2xl"])
        levels.addWidget(button, 1)
    box.addLayout(levels)

    # 每个角色并排放置亮暗两种取值，便于核对反相后的差异。
    roles = QHBoxLayout()
    roles.setSpacing(SPACE["sm"])
    for role in ("page", "card", "control", "line", "title", "body"):
        column = QVBoxLayout()
        column.setSpacing(SPACE["xs"])
        column.addWidget(make_secondary_label(f"ui_color('{role}')", card))
        pair = QHBoxLayout()
        pair.setSpacing(SPACE["2xs"])
        for dark, tag in ((False, "浅"), (True, "深")):
            pair.addWidget(_color_button(tag, ui_color(role, dark), card), 1)
        column.addLayout(pair)
        roles.addLayout(column, 1)
    box.addLayout(roles)
    return card


def _typography_card(parent):
    card, box = _card("排版刻度与字重", parent)
    samples = {"title": "售后记录", "body": "球房设备已恢复在线", "caption": "上次同步 14:02", "number": "1,284"}
    for key, text in samples.items():
        spec = TYPE[key]
        row = QHBoxLayout()
        row.setSpacing(SPACE["md"])
        role = make_secondary_label(key, card)
        role.setFixedWidth(SIZE["button_min_w"])
        row.addWidget(role)
        sample = BodyLabel(text, card)
        sample.setFont(getFont(spec["size"], QFont.Weight(spec["weight"])))
        sample.setMinimumHeight(spec["line"])
        row.addWidget(sample, 1)
        row.addWidget(make_secondary_label(
            f"字号 {spec['size']}px    行高 {spec['line']}px    字重 {spec['weight']}", card))
        box.addLayout(row)

    # 每档字号共用同一段中英文样本，标签沿底边对齐。
    scale = QHBoxLayout()
    scale.setSpacing(SPACE["xs"])
    for key, px in TYPE_SCALE_PX.items():
        column = QVBoxLayout()
        column.setSpacing(SPACE["2xs"])
        sample = BodyLabel("Aa 球", card)
        sample.setFont(getFont(px))
        column.addWidget(sample, 1, Qt.AlignBottom)
        column.addWidget(make_secondary_label(f"{key}  {px}px", card))
        scale.addLayout(column, 1)
    box.addLayout(scale)
    return card


def _spacing_radius_card(parent):
    card, box = _card("间距标尺与同心圆角", parent)
    columns = QHBoxLayout()
    columns.setSpacing(SPACE["lg"])
    scale = QVBoxLayout()
    scale.setSpacing(SPACE["xs"])
    bars = []
    for name, value in SPACE.items():
        row = QHBoxLayout()
        row.setSpacing(SPACE["sm"])
        label = make_secondary_label(f"{name}  {value}px", card)
        label.setFixedWidth(SIZE["button_min_w"])
        row.addWidget(label)
        bar = QFrame(card)
        bar.setFixedSize(value, SPACE["xs"])
        bars.append(bar)
        row.addWidget(bar)
        row.addStretch(1)
        scale.addLayout(row)
    columns.addLayout(scale, 1)

    # 圆角示例按真实层级嵌套，内边距交给布局计算。
    outer = _rounded_box("dialog", "弹窗", card)
    inner = _rounded_box("card", "卡片", outer)
    outer.layout().addWidget(inner)
    controls = QHBoxLayout()
    controls.setSpacing(SPACE["sm"])
    control = QLabel(f"R{RADIUS['control']} 控件", inner)
    control.setObjectName("galleryControl")
    control.setAlignment(Qt.AlignCenter)
    control.setFixedSize(SIZE["button_min_w"], SIZE["control"])
    controls.addWidget(control)
    pill = PillPushButton("状态标签", inner)
    pill.setFixedHeight(SIZE["control"])
    controls.addWidget(pill)
    controls.addStretch(1)
    inner.layout().addLayout(controls)
    columns.addWidget(outer, 1, Qt.AlignVCenter)
    box.addLayout(columns)

    def refresh():
        dark = isDarkTheme()
        accent = current_accent_hex()
        for bar in bars:
            bar.setStyleSheet(f"background: {accent}; border-radius: {RADIUS['control']}px;")
        for widget, key, role in ((outer, "dialog", "page"), (inner, "card", "card"),
                                  (control, "control", "control")):
            widget.setStyleSheet(
                f"#{widget.objectName()} {{ background: {ui_color(role, dark)};"
                f" color: {ui_color('title', dark)}; border-radius: {RADIUS[key]}px;"
                f" border: {UI_V2['line']['width']}px solid {ui_color('line', dark)}; }}")

    card._refresh_theme = refresh
    return card


def _rounded_box(key, name, parent):
    box = QFrame(parent)
    box.setObjectName(f"gallery_{key}")
    layout = QVBoxLayout(box)
    pad = SPACE["sm"]
    layout.setContentsMargins(pad, pad, pad, pad)
    layout.setSpacing(SPACE["xs"])
    layout.addWidget(make_secondary_label(f"R{RADIUS[key]} {name}", box))
    return box


def _log_highlight_card(parent):
    c, box = _card("日志高亮规则", parent)

    rules = compile_log_rules(DEFAULT_LOG_RULES)
    samples = [
        "2026-12-28 14:02:11 INFO 球桌 9-8 视频帧同步正常",
        "2026-12-28 14:02:12 WARN 摄像头响应超时，准备重连",
        "2026-12-28 14:02:13 ERROR Traceback 连接被远端关闭",
        "2026-12-28 14:02:14 INFO 接口返回成功，本局加分",
        "2026-12-28 14:02:15 INFO add table 9-8 record ok",
    ]
    tv = PlainTextEdit(c)
    tv.setReadOnly(True)
    tv.setFixedHeight(len(samples) * tv.fontMetrics().lineSpacing() + SPACE["lg"])
    cursor = QTextCursor(tv.document())
    # 颜色取自运行时规则，仅在行间插入换行，避免末尾出现空白滚动行。
    for index, line in enumerate(samples):
        if index:
            cursor.insertBlock()
        fmt = QTextCharFormat()
        for r in rules:
            if r["regex"].search(line):
                fmt.setForeground(QColor(r["color"]))
                break
        cursor.insertText(line, fmt)
    tv.setCursorWidth(0)
    box.addWidget(tv)

    legend = QHBoxLayout()
    legend.setSpacing(SPACE["md"])
    for rule in rules[:3]:
        dot = QFrame(c)
        dot.setFixedSize(SPACE["sm"], SPACE["sm"])
        dot.setStyleSheet(f"background: {rule['color']}; border-radius: {RADIUS['control']}px;")
        legend.addWidget(dot)
        legend.addWidget(make_secondary_label(f"{rule['name']}  {rule['color']}", c))
    legend.addStretch(1)
    box.addLayout(legend)
    return c


def _native_widget_card(parent):
    card, box = _card("原生 Qt 控件与样式作用域", parent)
    row = QHBoxLayout()
    row.setSpacing(SPACE["lg"])
    row.addWidget(QCheckBox("原生复选框 QCheckBox", card))
    row.addWidget(QRadioButton("原生单选框 QRadioButton", card))
    checked = QCheckBox("已勾选状态", card)
    checked.setChecked(True)
    row.addWidget(checked)
    row.addStretch(1)
    box.addLayout(row)

    # 普通 Qt 控件不订阅 Fluent 主题信号，随画廊页统一刷新前景色。
    def refresh():
        color = ui_color("title", isDarkTheme())
        card.setStyleSheet(f"QCheckBox, QRadioButton {{ color: {color}; }}")

    card._refresh_theme = refresh
    errors = ui_self_check()
    status = f"令牌自检异常 {len(errors)} 项" if errors else "令牌自检通过"
    box.addWidget(make_secondary_label(status, card))
    return card


class _StylesPage(QWidget):
    """样式页壳：监听深浅主题与强调色变化，原地刷新带主题色值的展示块。"""

    def _on_theme_changed(self, *_args):
        for card in self.findChildren(CardWidget):
            fn = getattr(card, "_refresh_theme", None)
            if callable(fn):
                try:
                    fn()
                except RuntimeError:
                    pass


def build_styles_page(parent=None):
    """构建「样式与令牌」页内容。"""
    page = _StylesPage(parent)
    root = QVBoxLayout(page)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)

    scroll = SmoothScrollArea(page)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.enableTransparentBackground()
    container = QWidget()
    # 透明底仅作用于滚动容器，避免覆盖原生单选框和复选框的指示器。
    container.setObjectName("galleryStyles")
    container.setStyleSheet("QWidget#galleryStyles { background: transparent; }")
    v = QVBoxLayout(container)
    v.setContentsMargins(SPACE["lg"], SPACE["sm"], SPACE["lg"], SPACE["lg"])
    v.setSpacing(SPACE["sm"])

    v.addWidget(_theme_qss_card(container))
    v.addWidget(_semantic_card(container))
    v.addWidget(_neutral_card(container))
    v.addWidget(_typography_card(container))
    v.addWidget(_spacing_radius_card(container))
    v.addWidget(_log_highlight_card(container))
    v.addWidget(_native_widget_card(container))
    v.addStretch(1)
    scroll.setWidget(container)
    root.addWidget(scroll, 1)
    page.style_container = container
    # 绑定方法信号在 page 销毁时由 Qt 自动断开，不会把已关闭页面留在全局信号表上
    qconfig.themeChanged.connect(page._on_theme_changed)
    qconfig.themeColorChanged.connect(page._on_theme_changed)
    page._on_theme_changed()
    return page
