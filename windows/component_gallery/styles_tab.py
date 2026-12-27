# -*- coding: utf-8 -*-
"""样式与令牌页：色板、灰阶、字排、间距圆角、日志高亮与 QSS 机制展示。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame,
                              QLabel, QCheckBox, QRadioButton)

from qfluentwidgets import (CardWidget, BodyLabel, CaptionLabel,
                            SubtitleLabel, PushButton, PillPushButton,
                            PlainTextEdit, SmoothScrollArea, FluentIcon,
                            isDarkTheme, getFont, qconfig)

from core.design_tokens import (SEMANTIC, SEMANTIC_EXT, NEUTRAL, UI_V2,
                                TYPE_SCALE_PX, ui_color, ui_self_check,
                                with_alpha)
from core.log_rules import DEFAULT_LOG_RULES, compile_log_rules
from core.theme_qss import current_accent_hex, set_transparent_bg
from core.utils import show_info_bar
from windows.component_gallery.cards import make_secondary_label, copy_to_clipboard

_SEMANTIC_NOTES = {
    "success": "已解决、正常、在线、使用",
    "warning": "警告、校准、精度提醒",
    "danger": "错误、问题、离线告警",
    "info": "信息、空闲、普通链接",
    "neutral": "次要、禁用、废弃状态",
}
_SEMANTIC_EXT_NOTES = {
    "violet": "文档、写作类分类标识",
    "lime": "沟通、协作类分类标识",
}


def _card(title, desc, parent=None):
    c = CardWidget(parent)
    box = QVBoxLayout(c)
    box.setContentsMargins(18, 14, 18, 16)
    box.setSpacing(10)
    box.addWidget(SubtitleLabel(title, c))
    if desc:
        d = make_secondary_label(desc, c, px=12)
        d.setWordWrap(True)
        box.addWidget(d)
    return c, box


def _flow():
    from qfluentwidgets.components.layout.flow_layout import FlowLayout
    f = FlowLayout()
    f.setSpacing(10)
    f.setContentsMargins(0, 2, 0, 0)
    return f


class _ColorSwatch(QFrame):
    """语义色或灰阶色块：点击复制 hex，底部叠名称与色值。"""

    def __init__(self, title, hex_color, note, parent=None, width=164):
        super().__init__(parent)
        self.hex_color = hex_color.lower()
        self.setFixedSize(width, 124 if note else 86)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("点击复制色值")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)
        self._t = QLabel(title, self)
        self._t.setFont(getFont(13, QFont.Weight.DemiBold))
        self._h = QLabel(self.hex_color, self)
        self._h.setFont(getFont(11))
        lay.addWidget(self._t)
        lay.addWidget(self._h)
        self._n = None
        if note:
            self._n = QLabel(note, self)
            self._n.setWordWrap(True)
            self._n.setFont(getFont(11))
            lay.addStretch(1)
            lay.addWidget(self._n)
        self.set_hex(hex_color)

    def set_hex(self, hex_color):
        self.hex_color = str(hex_color).lower()
        self._h.setText(self.hex_color)
        dark_text = QColor(self.hex_color).lightness() > 150
        self._t.setStyleSheet("color: %s;" % ("#171717" if dark_text else "#ffffff"))
        self._h.setStyleSheet(
            "color: %s;" % ("rgba(0,0,0,190)" if dark_text else "rgba(255,255,255,210)"))
        if self._n is not None:
            self._n.setStyleSheet(
                "color: %s;" % ("rgba(0,0,0,210)" if dark_text else "rgba(255,255,255,220)"))
        self.setStyleSheet(
            f"QFrame {{ background: {self.hex_color}; border-radius: 6px; "
            f"border: 1px solid rgba(128,128,128,60); }}")

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            copy_to_clipboard(self.hex_color, self)
        super().mouseReleaseEvent(event)


def _theme_qss_card(parent):
    c, box = _card("主题与 QSS 链路", "", parent)
    top = QHBoxLayout()
    top.setContentsMargins(0, 0, 0, 0)
    top.setSpacing(12)
    accent = current_accent_hex()
    chip = QFrame(c)
    chip.setFixedSize(56, 40)
    chip.setStyleSheet(
        f"QFrame {{ background: {accent}; border-radius: 8px; }}")
    top.addWidget(chip)
    info_col = QVBoxLayout()
    info_col.setSpacing(4)
    mode_text = "当前主题：深色模式" if isDarkTheme() else "当前主题：浅色模式"
    info_col.addWidget(BodyLabel(mode_text, c))
    info_col.addWidget(CaptionLabel(f"当前强调色：{accent}（跟随 qconfig.themeColor）", c))
    top.addLayout(info_col, 1)

    btn = PushButton("前往设置", c)
    btn.setIcon(FluentIcon.SETTING.qicon())
    btn.setFixedWidth(112)
    btn.clicked.connect(lambda: _goto_settings(btn))
    top.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
    box.addLayout(top)

    def _refresh(c=c, ml=info_col.itemAt(0).widget(),
                 al=info_col.itemAt(1).widget(), chip_ref=chip):
        mode = "当前主题：深色模式" if isDarkTheme() else "当前主题：浅色模式"
        ml.setText(mode)
        hx = current_accent_hex()
        al.setText(f"当前强调色：{hx}（跟随 qconfig.themeColor）")
        chip_ref.setStyleSheet(
            f"QFrame {{ background: {hx}; border-radius: 8px; }}")

    c._refresh_theme = _refresh
    _refresh()

    lb = make_secondary_label(
        "样式表按当前深浅主题读 styles/light.qss 或 styles/dark.qss，"
        "再把里面的锚点色换成现在的主题色；主窗口挂在 stackedWidget 上，"
        "普通弹窗走 apply_window_qss，透明底统一用 set_transparent_bg，"
        "不要直接给 FluentWindow 设样式，不然 Mica 就没了。",
        c, px=12)
    lb.setWordWrap(True)
    box.addWidget(lb)
    return c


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
    show_info_bar("请点击左侧导航底部的「设置」调整主题", "info", parent=win)


def _semantic_card(parent):
    c, box = _card("语义色板", "全项目统一的状态颜色，换深浅主题也不变；复制色值点一下色块就可以了", parent)
    flow = _flow()
    accent = current_accent_hex()
    accent_sw = _ColorSwatch("themeColor 强调色", accent, "主按钮、选中态、焦点指示", c, 188)
    flow.addWidget(accent_sw)
    c._refresh_theme = lambda sw=accent_sw: sw.set_hex(current_accent_hex())
    for key, hx in SEMANTIC.items():
        flow.addWidget(_ColorSwatch(f"SEMANTIC.{key}", hx, _SEMANTIC_NOTES[key], c))
    for key, hx in SEMANTIC_EXT.items():
        flow.addWidget(_ColorSwatch(f"SEMANTIC_EXT.{key}", hx, _SEMANTIC_EXT_NOTES[key], c))
    box.addLayout(flow)
    return c


def _neutral_card(parent):
    c, box = _card("中性灰阶与角色色", "NEUTRAL 11 级中性灰与 ui_color 角色在深浅主题下的色值", parent)

    levels = QWidget(c)
    hl = QHBoxLayout(levels)
    hl.setContentsMargins(0, 0, 0, 0)
    hl.setSpacing(4)
    for lv, hx in sorted(NEUTRAL.items()):
        cell = QFrame(levels)
        cell.setFixedHeight(54)
        cell.setToolTip(f"Gray-{lv} 点击复制色值")
        cell.setCursor(Qt.CursorShape.PointingHandCursor)
        cell.setStyleSheet(
            f"QFrame {{ background: {hx}; border-radius: 4px; }}")
        vl = QVBoxLayout(cell)
        vl.setContentsMargins(2, 4, 2, 4)
        t = QLabel(str(lv), cell)
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        t.setFont(getFont(11))
        t.setStyleSheet("color: %s;" % ("#ffffff" if lv >= 600 else "#171717"))
        vl.addStretch(1)
        vl.addWidget(t)
        cell.mouseReleaseEvent = (
            lambda ev, hx=hx, ref=cell: copy_to_clipboard(hx, ref))
        hl.addWidget(cell, 1)
    box.addWidget(levels)

    grid = _flow()
    dark_now = isDarkTheme()
    for role in ("page", "card", "control", "line", "title", "body"):
        hex_l = ui_color(role, False)
        hex_d = ui_color(role, True)
        chip_box = QWidget(c)
        vb = QVBoxLayout(chip_box)
        vb.setContentsMargins(0, 0, 0, 0)
        vb.setSpacing(4)
        vb.addWidget(make_secondary_label(f"ui_color('{role}')", chip_box, px=11))
        pair = QHBoxLayout()
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(6)
        for hx, tag in ((hex_l, "浅"), (hex_d, "深")):
            b = QFrame(chip_box)
            b.setFixedSize(74, 36)
            b.setToolTip("点击复制色值")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(
                f"QFrame {{ background: {hx}; border-radius: 4px; "
                f"border: 1px solid rgba(128,128,128,90); }}")
            l = QLabel(tag, b)
            l.setGeometry(0, 0, 74, 36)
            l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            l.setFont(getFont(11))
            l.setStyleSheet(
                "color: %s;" % ("#ffffff" if QColor(hx).lightness() < 128 else "#171717"))
            b.mouseReleaseEvent = (
                lambda ev, hx=hx, ref=b: copy_to_clipboard(hx, ref))
            pair.addWidget(b)
        vb.addLayout(pair)
        grid.addWidget(chip_box)
    box.addLayout(grid)
    return c


def _typography_card(parent):
    c, box = _card("排版刻度与字重", "取自 UI_V2 与 TYPE_SCALE_PX 的字号规格，字重限 400、500、600", parent)
    for key in ("title", "body", "caption", "number"):
        spec = UI_V2["type"][key]
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(16)
        sample = QLabel(f"{key}  斯诺克 9-8 桌号", c)
        f = getFont(spec["size"], QFont.Weight(spec["weight"]))
        sample.setFont(f)
        sample.setMinimumHeight(spec["line"])
        row.addWidget(sample, 1)
        meta = make_secondary_label(
            f"字号 {spec['size']}px，行高 {spec['line']}px，字重 {spec['weight']}", c, px=12)
        row.addWidget(meta, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(row)

    sep = QFrame(c)
    sep.setFixedHeight(1)
    sep.setStyleSheet("background: rgba(128,128,128,60);")
    box.addWidget(sep)

    scale_flow = _flow()
    for key, px in TYPE_SCALE_PX.items():
        w = QWidget(c)
        vb = QVBoxLayout(w)
        vb.setContentsMargins(4, 2, 4, 2)
        vb.setSpacing(2)
        s = QLabel("Aa 球", w)
        s.setFont(getFont(px, QFont.Weight.Normal))
        s.setAlignment(Qt.AlignmentFlag.AlignCenter)
        m = make_secondary_label(f"{key} {px}px", w, px=11)
        m.setAlignment(Qt.AlignmentFlag.AlignCenter)
        vb.addWidget(s)
        vb.addWidget(m)
        scale_flow.addWidget(w)
    box.addLayout(scale_flow)
    return c


def _spacing_radius_card(parent):
    c = CardWidget(parent)
    outer = QVBoxLayout(c)
    outer.setContentsMargins(18, 14, 18, 16)
    outer.setSpacing(10)
    outer.addWidget(SubtitleLabel("间距标尺与同心圆角", c))
    d = make_secondary_label("4px 间距标尺与「内圆角 = 外圆角 - 4px」规则的嵌套效果", c, px=12)
    outer.addWidget(d)

    cols = QHBoxLayout()
    cols.setContentsMargins(0, 0, 0, 0)
    cols.setSpacing(28)

    sp_col = QVBoxLayout()
    sp_col.setSpacing(6)
    accent = current_accent_hex()
    for name, val in UI_V2["space"].items():
        sp_col.addLayout(_simple_bar_row(name, val, accent))
    cols.addLayout(sp_col, 1)

    r_col = QVBoxLayout()
    r_col.setSpacing(8)
    r_col.addWidget(make_secondary_label("R12 弹窗内嵌 R8 卡片与 R4 控件", None, px=12))
    outer_box = _rounded_box(12, "R12 弹窗", c)
    mid_box = _rounded_box(8, "R8 卡片", outer_box)
    inner_row = QHBoxLayout()
    inner_row.setContentsMargins(12, 10, 12, 12)
    inner_row.setSpacing(10)
    ctrl = QFrame(mid_box)
    ctrl.setFixedSize(96, 30)
    ctrl.setStyleSheet(
        f"QFrame {{ background: {accent}; border-radius: 4px; }}"
        "QLabel { color: #ffffff; }")
    cl = QLabel("R4 控件", ctrl)
    cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    cl.setStyleSheet("background: transparent; color: #ffffff;")
    inner_row.addWidget(ctrl)
    pill = PillPushButton("胶囊 pill", mid_box)
    pill.setFixedHeight(28)
    inner_row.addWidget(pill)
    inner_row.addStretch(1)
    mid_box.layout().addLayout(inner_row)
    outer_box.layout().addWidget(mid_box)
    r_col.addWidget(outer_box)
    r_col.addStretch(1)
    cols.addLayout(r_col, 1)
    outer.addLayout(cols)

    c._rounded_items = [
        (outer_box, outer_box.layout().itemAt(0).widget(), 12),
        (mid_box, mid_box.layout().itemAt(0).widget(), 8),
    ]
    c._refresh_theme = lambda c=c: _repaint_rounded_card(c)
    return c


def _simple_bar_row(name, val, accent):
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)
    lb = make_secondary_label(f"{name} {val}px", None, px=11)
    lb.setFixedWidth(68)
    row.addWidget(lb)
    track = QFrame()
    track.setFixedHeight(14)
    track.setStyleSheet("QFrame { background: rgba(128,128,128,28); border-radius: 3px; }")
    tl = QHBoxLayout(track)
    tl.setContentsMargins(1, 1, 1, 1)
    bar = QFrame(track)
    bar.setFixedSize(max(4, val), 12)
    bar.setStyleSheet(f"QFrame {{ background: {accent}; border-radius: 3px; }}")
    tl.addWidget(bar)
    tl.addStretch(1)
    row.addWidget(track, 1)
    return row


def _rounded_box(radius, label_text, parent):
    dark = isDarkTheme()
    box = QFrame(parent)
    box.setStyleSheet(
        f"QFrame {{ background: {ui_color('card', dark)}; "
        f"border: 1px solid {ui_color('line', dark)}; border-radius: {radius}px; }}")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(12, 8, 12, 8)
    lay.setSpacing(4)
    lb = QLabel(label_text, box)
    lb.setFont(getFont(11))
    lb.setStyleSheet(
        f"background: transparent; border: none; color: {ui_color('caption', dark)};")
    lay.addWidget(lb)
    return box


def _repaint_rounded_card(c):
    dark = isDarkTheme()
    for box, lbl, radius in getattr(c, "_rounded_items", ()):
        box.setStyleSheet(
            f"QFrame {{ background: {ui_color('card', dark)}; "
            f"border: 1px solid {ui_color('line', dark)}; border-radius: {radius}px; }}")
        lbl.setStyleSheet(
            f"background: transparent; border: none; color: {ui_color('caption', dark)};")


def _log_highlight_card(parent):
    c, box = _card("日志高亮规则", "拿默认的几条规则匹配日志文字", parent)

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
    tv.setFixedHeight(132)
    cursor = QTextCursor(tv.document())
    for line in samples:
        fmt = QTextCharFormat()
        for r in rules:
            if r["regex"].search(line):
                fmt.setForeground(QColor(r["color"]))
                break
        cursor.insertText(line + "\n", fmt)
    tv.setCursorWidth(0)
    box.addWidget(tv)

    legend = _flow()
    for r in rules[:3]:
        chip = QFrame(c)
        chip.setFixedHeight(24)
        chip.setStyleSheet(
            f"QFrame {{ background: {with_alpha(r['color'], 0.12)}; border-radius: 12px; }}")
        hl = QHBoxLayout(chip)
        hl.setContentsMargins(10, 0, 10, 0)
        txt = QLabel(f"{r['name']} {r['color']}", chip)
        txt.setFont(getFont(11))
        txt.setStyleSheet(f"color: {r['color']}; background: transparent; border: none;")
        hl.addWidget(txt)
        legend.addWidget(chip)
    box.addLayout(legend)
    return c


def _native_widget_card(parent):
    c, box = _card("原生 Qt 控件与样式作用域", "下面这三个是普通 Qt 自带控件，放进普通弹窗里也会跟着主题换皮肤", parent)
    row = QHBoxLayout()
    row.setContentsMargins(4, 6, 4, 6)
    row.setSpacing(24)
    row.addWidget(QCheckBox("原生复选框 QCheckBox", c))
    row.addWidget(QRadioButton("原生单选框 QRadioButton", c))
    chk = QCheckBox("已勾选状态", c)
    chk.setChecked(True)
    row.addWidget(chk)
    row.addStretch(1)
    box.addLayout(row)

    self_check = ui_self_check()
    status_text = ("ui_self_check() 返回空列表：令牌自检通过" if not self_check
                   else f"令牌自检异常：{len(self_check)} 项")
    box.addWidget(make_secondary_label(status_text, c, px=11))
    return c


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
    set_transparent_bg(container)
    v = QVBoxLayout(container)
    v.setContentsMargins(24, 12, 24, 20)
    v.setSpacing(12)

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
