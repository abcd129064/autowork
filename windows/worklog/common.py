# -*- coding: utf-8 -*-
"""工作留痕面板的共享词汇：配色、日期口径与页签外壳控件。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QDate, QEvent, QRectF, QTimer, Signal
from PySide6.QtGui import (QColor, QPainter, QPainterPath, QPen, QFont,
                           QFontMetrics)
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QScrollArea,
                               QFrame, QSizePolicy, QLabel)

from core.design_tokens import (SEMANTIC, SEMANTIC_EXT, GRAY_LIGHT, GRAY_DARK,
                                NEUTRAL_TRACK, DEFAULT_GAP, RADIUS, SPACE,
                                TYPE_SCALE_PX, FONT_WEIGHTS, darken, with_alpha)
from database.worklog_db import CATEGORIES, STATUSES  # noqa: F401

CATEGORY_COLOR = {
    "开发": "accent",
    "运维": "warning",
    "文档": "violet",
    "测试": "info",
    "沟通": "lime",
    "学习": "neutral",
    "其他": "neutral",
}

# 自定义分类配色轮转板不含 accent；按字符码点求和取模，不能用 hash()，否则每次启动换色
_CUSTOM_COLOR_KEYS = ("violet", "lime", "info", "warning", "success",
                      "neutral")

STATUS_COLOR = {
    "已完成": "success",
    "进行中": "info",
    "未开始": "neutral",
    "异常": "danger",
}

TAG_SOFT_ALPHA = 0.12

# 成员配色按 member_id 取模，新增成员不会把旧成员的颜色整体挤位
_MEMBER_KEYS = ("accent_dark", "info", "success", "warning",
                "violet", "lime", "neutral")


def color_hex(key: str) -> str:
    """色键转 hex，accent 跟随运行时主题色；qfw 延迟导入，保证无 qfw 解释器也能导入本模块。"""
    if key in ("accent", "accent_dark"):
        from core.theme_qss import current_accent_hex
        accent = current_accent_hex()
        return accent if key == "accent" else darken(accent, 0.20)
    return SEMANTIC_EXT.get(key) or SEMANTIC.get(key) or SEMANTIC["neutral"]


def color_q(key: str, alpha: float = 1.0) -> QColor:
    c = QColor(color_hex(key))
    if alpha < 1.0:
        c.setAlphaF(alpha)
    return c


ACCENT_SOFT_ALPHA = 0.15
ICON_BLOCK_RADIUS = 10


def accent_press() -> str:
    """主色压暗三成；主题色在设置页可改，写死 hex 会和主色脱钩。"""
    from core.theme_qss import current_accent_hex
    return darken(current_accent_hex(), 0.30)


def accent_soft(alpha: float = ACCENT_SOFT_ALPHA) -> str:
    from core.theme_qss import current_accent_hex
    return with_alpha(current_accent_hex(), alpha)


def soft_q(hex_color: str, alpha: float = TAG_SOFT_ALPHA) -> QColor:
    """半透明软底 QColor；with_alpha 产出的 rgba() 串只给 QSS，QColor 不认。"""
    c = QColor(hex_color)
    c.setAlphaF(alpha)
    return c


def accent_soft_q(alpha: float = ACCENT_SOFT_ALPHA) -> QColor:
    from core.theme_qss import current_accent_hex
    return soft_q(current_accent_hex(), alpha)


def track_hex() -> str:
    from qfluentwidgets import isDarkTheme
    return NEUTRAL_TRACK["dark" if isDarkTheme() else "light"]


def px_font(px, weight: int = None) -> QFont:
    """按令牌刻度取字体；走 qfw getFont，统一设置页换字体族时能跟着变。"""
    from qfluentwidgets import getFont
    return getFont(int(float(px) + 0.5),
                   QFont.Weight(int(weight or FONT_WEIGHTS["regular"])))


def tabular(font: QFont) -> QFont:
    """等宽数字，Qt 6.7 以下没有该特性时静默跳过。"""
    try:
        font.setFeature(QFont.Feature.TabularFigures)
    except Exception:
        pass
    return font


def icon_pixmap(icon, hex_color: str, size: int):
    """FluentIcon 转指定色 QPixmap，不依赖系统 emoji 字体。"""
    from qfluentwidgets import Theme
    return icon.icon(Theme.AUTO, QColor(hex_color)).pixmap(size, size)


def category_color_key(name) -> str:
    """分类名转色键；内置项查表，自定义项按名字稳定轮转。"""
    key = CATEGORY_COLOR.get((name or "").strip())
    if key:
        return key
    if not name:
        return "neutral"
    return _CUSTOM_COLOR_KEYS[sum(ord(c) for c in str(name))
                              % len(_CUSTOM_COLOR_KEYS)]


def category_color(name) -> str:
    return color_hex(category_color_key(name))


def status_color(name) -> str:
    return color_hex(STATUS_COLOR.get(name or "", "neutral"))


def member_color(member_id) -> str:
    return color_hex(_MEMBER_KEYS[int(member_id or 0) % len(_MEMBER_KEYS)])


def tag_colors(color_key: str):
    """语义标签的前景色与软底色一对 QColor。"""
    if color_key in ("accent", "accent_dark"):
        return QColor(accent_press()), accent_soft_q()
    hexv = color_hex(color_key)
    return QColor(hexv), soft_q(hexv)


def category_tag(name):
    return tag_colors(category_color_key(name))


def status_tag(name):
    """未登记的状态按中性灰，不猜语义。"""
    return tag_colors(STATUS_COLOR.get((name or "").strip(), "neutral"))


def apply_dialog_surface(dialog):
    """原生 QDialog 的窗口底色不跟 qfw 主题切换，按当前主题给调色板铺 surface 色。"""
    from PySide6.QtGui import QPalette
    from qfluentwidgets import isDarkTheme, qconfig

    def _apply():
        try:
            tokens = GRAY_DARK if isDarkTheme() else GRAY_LIGHT
            pal = dialog.palette()
            pal.setColor(QPalette.ColorRole.Window, QColor(tokens["surface"]))
            dialog.setPalette(pal)
            dialog.setAutoFillBackground(True)
        except RuntimeError:
            pass

    qconfig.themeChanged.connect(_apply)
    _apply()


def text_color_tier(tier: int = 1):
    """正文三级文字色，返回 (浅色, 深色) 两份，供 setTextColor 跟着主题切换。"""
    key = {1: "text_primary", 2: "text_secondary",
           3: "text_disabled"}[tier]
    return QColor(GRAY_LIGHT[key]), QColor(GRAY_DARK[key])


def tier_color(tier: int = 1) -> QColor:
    """自绘时用的单份文字色，按当前主题取。"""
    from qfluentwidgets import isDarkTheme
    light, dark = text_color_tier(tier)
    return dark if isDarkTheme() else light


# 日期口径

WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def iso(d: QDate) -> str:
    """库内日期统一存 'YYYY-MM-DD'，字典序即时间序。"""
    return d.toString("yyyy-MM-dd")


def parse_iso(text: str) -> QDate:
    return QDate.fromString(str(text or "")[:10], "yyyy-MM-dd")


def weekday_zh(d: QDate) -> str:
    """QDate.dayOfWeek() 周一为 1，周日为 7。"""
    return WEEKDAY_ZH[max(0, min(6, d.dayOfWeek() - 1))]


def day_label(d: QDate) -> str:
    return f"{d.month()}月{d.day()}日"


def fmt_hours(value) -> str:
    """工时展示，整数不带小数点。"""
    try:
        num = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    return str(int(num)) if num == int(num) else ("%.1f" % num)


def week_scope_zh(d: QDate) -> str:
    """锚点日的周归属：本周、上周或「X月X日 那周」，更早的周不再谎称本周。"""
    monday = d.addDays(-(d.dayOfWeek() - 1))
    now = QDate.currentDate()
    offset = now.addDays(-(now.dayOfWeek() - 1)).daysTo(monday)
    if offset == 0:
        return "本周"
    if offset == -7:
        return "上周"
    return "%s 那周" % day_label(monday)


# 页签外壳

class WorklogPage(QWidget):
    """页签通用外壳：上下留白加独立纵向滚动。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.viewport().setAutoFillBackground(False)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; }")
        outer.addWidget(self.scroll)

        self.body = QWidget(self.scroll)
        self.scroll.setWidget(self.body)
        from core.theme_qss import set_transparent_bg
        # setWidget() 会重建 viewport，透明设置必须在之后补一次，否则深色主题下露出一块黑底
        set_transparent_bg(self.scroll.viewport())

        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(28, 16, 28, 24)
        self.lay.setSpacing(DEFAULT_GAP)


class Hairline(QWidget):
    """1px 分隔线，颜色取当前主题的 border 令牌。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(1)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self.update)

    def paintEvent(self, _event):
        from qfluentwidgets import isDarkTheme
        tokens = GRAY_DARK if isDarkTheme() else GRAY_LIGHT
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(tokens["border"]))


# 共享控件

CARD_PADDING = (SPACE[5], SPACE[4], SPACE[5], SPACE[4])
# 汇总卡数值按设计稿用 22px，不在常规字号刻度上
SCARD_VALUE_PX = 22


class CardBox(QWidget):
    """令牌驱动的卡片外壳：surface 底、1px border、圆角 R8。"""

    def __init__(self, padding=CARD_PADDING, gap=DEFAULT_GAP, parent=None,
                 vertical=True):
        super().__init__(parent)
        lay_cls = QVBoxLayout if vertical else QHBoxLayout
        self.lay = lay_cls(self)
        if isinstance(padding, int):
            padding = (padding,) * 4
        elif len(padding) == 2:
            padding = (padding[1], padding[0], padding[1], padding[0])
        self.lay.setContentsMargins(*padding)
        self.lay.setSpacing(gap)
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self.update)

    def paintEvent(self, _event):
        from qfluentwidgets import isDarkTheme
        tokens = GRAY_DARK if isDarkTheme() else GRAY_LIGHT
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5),
                            float(RADIUS["lg"]), float(RADIUS["lg"]))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(path, QColor(tokens["surface"]))
        painter.setPen(QPen(QColor(tokens["border"]), 1.0))
        painter.drawPath(path)


class IconBlock(QLabel):
    """汇总卡左侧图标块：软底圆角加彩色图标，fg/bg 可传回调跟随主题色重取。"""

    def __init__(self, icon, fg, bg=None, size=38, icon_size=17, parent=None):
        super().__init__(parent)
        self._icon = icon
        self._fg = fg
        self._bg = bg
        self._icon_size = icon_size
        self.setFixedSize(size, size)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self.refresh)
        qconfig.themeColorChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        fg = self._fg() if callable(self._fg) else self._fg
        bg = self._bg() if callable(self._bg) else self._bg
        if bg is None:
            bg = with_alpha(fg, TAG_SOFT_ALPHA)
        self.setPixmap(icon_pixmap(self._icon, fg, self._icon_size))
        self.setStyleSheet("QLabel { background: %s; border-radius: %dpx; }"
                           % (bg, ICON_BLOCK_RADIUS))


class RateRing(QWidget):
    """完成率环：ProgressRing 加环心百分比。"""

    def __init__(self, size=44, color_key="success", parent=None):
        super().__init__(parent)
        self._key = color_key
        self.setFixedSize(size, size)
        from qfluentwidgets import CaptionLabel, ProgressRing, qconfig
        self.ring = ProgressRing(self)
        self.ring.setFixedSize(size, size)
        self.ring.move(0, 0)
        self.label = CaptionLabel("", self)
        self.label.setGeometry(0, 0, size, size)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setFont(tabular(px_font(TYPE_SCALE_PX["xs"],
                                           FONT_WEIGHTS["bold"])))
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        qconfig.themeChanged.connect(self._recolor)
        self._recolor()
        self.setValue(0)

    def _colors(self):
        c = QColor(color_hex(self._key))
        return c, c

    def _recolor(self):
        track = QColor(track_hex())
        self.ring.setCustomBackgroundColor(track, track)
        self.ring.setCustomBarColor(*self._colors())
        self.label.setTextColor(*self._colors())

    def setValue(self, pct):
        pct = max(0, min(100, int(round(float(pct or 0)))))
        self.ring.setValue(pct)
        self.label.setText("%d%%" % pct)


class SummaryCard(CardBox):
    """汇总卡：图标或圆环加小标题与数值，页签 1 和页签 4 共用一套规格。"""

    def __init__(self, title, lead=None, parent=None):
        super().__init__(padding=(SPACE[4], 14, SPACE[4], 14), gap=SPACE[4],
                         parent=parent, vertical=False)
        self.lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        if lead is not None:
            self.lay.addWidget(lead, 0, Qt.AlignmentFlag.AlignVCenter)

        from qfluentwidgets import CaptionLabel, StrongBodyLabel
        col = QWidget(self)
        col_lay = QVBoxLayout(col)
        col_lay.setContentsMargins(0, 0, 0, 0)
        col_lay.setSpacing(4)
        self.k_label = CaptionLabel(title, col)
        self.k_label.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self.k_label.setTextColor(*text_color_tier(2))
        self.k_label.setWordWrap(False)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.v_label = StrongBodyLabel("", col)
        self.v_label.setFont(tabular(px_font(SCARD_VALUE_PX,
                                             FONT_WEIGHTS["bold"])))
        self.u_label = CaptionLabel("", col)
        self.u_label.setFont(px_font(TYPE_SCALE_PX["xs"]))
        self.u_label.setTextColor(*text_color_tier(3))
        row.addWidget(self.v_label, 0, Qt.AlignmentFlag.AlignBaseline)
        row.addWidget(self.u_label, 0, Qt.AlignmentFlag.AlignBaseline)
        row.addStretch(1)
        col_lay.addWidget(self.k_label)
        col_lay.addLayout(row)
        self.lay.addWidget(col, 1)

    def setValue(self, value, unit="", value_color=None):
        self.v_label.setText("" if value is None else str(value))
        self.u_label.setText(unit)
        if value_color is not None:
            c = QColor(value_color)
            self.v_label.setTextColor(c, c)
        else:
            self.v_label.setTextColor(*text_color_tier(1))


class _GoalTrack(QWidget):
    """周目标细进度条，高度固定 8px。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pct = 0.0
        self._color = QColor(color_hex("accent"))
        self.setFixedHeight(8)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, pct, hex_color):
        self._pct = min(1.0, max(0.0, float(pct)))
        self._color = QColor(hex_color)
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(track_hex()))
        p.drawRoundedRect(r, 4, 4)
        fill_w = r.width() * self._pct
        if fill_w > 0:
            p.setBrush(self._color)
            p.drawRoundedRect(QRectF(r.left(), r.top(), max(4.0, fill_w),
                                     r.height()), 4, 4)


class WeekGoalBar(CardBox):
    """周工时目标进度条：标题、进度条、已完成值与差距或超额反馈；目标为 0 时整条隐藏。"""

    def __init__(self, parent=None):
        super().__init__(padding=(SPACE[5], 12, SPACE[5], 12), gap=SPACE[3],
                         parent=parent, vertical=False)
        from qfluentwidgets import CaptionLabel, StrongBodyLabel
        self.lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self._title = StrongBodyLabel("", self)
        self._title.setFont(px_font(TYPE_SCALE_PX["sm"],
                                    FONT_WEIGHTS["semibold"]))
        self._title.setTextColor(*text_color_tier(1))
        self.lay.addWidget(self._title)
        self.track = _GoalTrack(self)
        self.lay.addWidget(self.track, 1)
        self._value = CaptionLabel("", self)
        self._value.setFont(tabular(px_font(TYPE_SCALE_PX["sm"])))
        self._value.setTextColor(*text_color_tier(2))
        self.lay.addWidget(self._value)
        self._state = CaptionLabel("", self)
        self._state.setFont(px_font(TYPE_SCALE_PX["sm"],
                                    FONT_WEIGHTS["semibold"]))
        self._state.setTextColor(*text_color_tier(3))
        self.lay.addWidget(self._state)
        self.setVisible(False)

    def set_data(self, hours, goal, scope="本周"):
        hours = float(hours or 0)
        goal = float(goal or 0)
        if goal <= 0:
            self.setVisible(False)
            return
        self.setVisible(True)
        ratio = hours / goal
        done = ratio >= 1.0
        color = color_hex("success") if done else color_hex("accent")
        self._title.setText("%s目标 %sh" % (scope, fmt_hours(goal)))
        self.track.set_value(min(1.0, ratio), color)
        self._value.setText("已完成 %sh，%d%%"
                            % (fmt_hours(round(hours, 1)),
                               int(round(ratio * 100))))
        if done:
            extra = round(hours - goal, 1)
            self._state.setText("已达成" if extra <= 0
                                else "超出 %sh" % fmt_hours(extra))
            c = QColor(color)
            self._state.setTextColor(c, c)
        else:
            self._state.setText("还差 %sh" % fmt_hours(round(goal - hours, 1)))
            self._state.setTextColor(*text_color_tier(3))


class TagPill(QWidget):
    """语义标签胶囊：软底、6px 圆点、12px/600 文字。"""

    PAD_X = 9
    DOT = 6
    GAP = 5

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._text = str(text or "")
        self._fg = QColor(color_hex("neutral"))
        self._bg = soft_q(color_hex("neutral"))
        self._font = px_font(TYPE_SCALE_PX["sm"], FONT_WEIGHTS["semibold"])
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)
        self._fit()

    def set_tag(self, text, fg: QColor, bg: QColor):
        self._text = str(text or "")
        self._fg = QColor(fg)
        self._bg = QColor(bg)
        self._fit()

    def _fit(self):
        fm = QFontMetrics(self._font)
        w = (self.PAD_X * 2 + self.DOT + self.GAP
             + fm.horizontalAdvance(self._text))
        self.setFixedSize(w, fm.height() + 4)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._bg)
        painter.drawRoundedRect(QRectF(self.rect()),
                                self.height() / 2.0, self.height() / 2.0)
        cy = self.height() / 2.0
        painter.setBrush(self._fg)
        painter.drawEllipse(QRectF(self.PAD_X, cy - self.DOT / 2.0,
                                   self.DOT, self.DOT))
        painter.setPen(QPen(self._fg))
        painter.setFont(self._font)
        painter.drawText(QRectF(self.PAD_X + self.DOT + self.GAP, 0,
                                self.width(), self.height()),
                         Qt.AlignmentFlag.AlignVCenter
                         | Qt.AlignmentFlag.AlignLeft, self._text)


class ColorLabel(QLabel):
    """文字色跟随令牌的标签，主题切换或改主题色时重刷。"""

    def __init__(self, text, color_provider, px=TYPE_SCALE_PX["sm"],
                 weight=None, parent=None):
        super().__init__(text, parent)
        self._px = px
        self._weight = weight
        self._provider = color_provider
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self._refresh)
        qconfig.themeColorChanged.connect(self._refresh)
        self._refresh()

    def _refresh(self):
        self.setFont(px_font(self._px, self._weight))
        self.setStyleSheet("color: %s;" % self._provider())


class AvatarDot(QLabel):
    """圆形成员头像：成员色底加白色姓氏首字，底色随主题色变化时重刷。"""

    SIZE = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self._char = ""
        self._member_id = 0
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFont(px_font(10.5, FONT_WEIGHTS["semibold"]))
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self._refresh)
        qconfig.themeColorChanged.connect(self._refresh)
        self._refresh()

    def set_member(self, char, member_id):
        self._char = str(char or "")[:1]
        self._member_id = int(member_id or 0)
        self._refresh()

    def _refresh(self):
        self.setText(self._char)
        self.setStyleSheet(
            "background: %s; color: #ffffff; border-radius: %dpx;"
            % (member_color(self._member_id), self.SIZE // 2))


class DateBox(QWidget):
    """日期选择组：CalendarPicker 或 ZhDatePicker，加前后步进键；星期浮层只给带下拉箭头的日历按钮。"""

    dateChanged = Signal(QDate)

    _ARROW_ZONE = 30

    def __init__(self, parent=None, steps: bool = True, picker_cls=None,
                 caption=None):
        super().__init__(parent)
        self._caption = caption or weekday_zh
        from qfluentwidgets import (CalendarPicker, CaptionLabel, FluentIcon,
                                    ToolButton)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        cls = picker_cls or CalendarPicker
        self.picker = cls(self)
        self.picker.setMinimumWidth(150)
        self.picker.setFixedHeight(33)
        self.picker.setDate(QDate.currentDate())
        self.picker.dateChanged.connect(self._on_date)
        self.picker.installEventFilter(self)
        row.addWidget(self.picker)

        # ZhDatePicker 自身是三列滚轮，没有右侧箭头位，星期浮层会压住「日」列，故只在步进式日历按钮上启用
        self._show_weekday = bool(steps)
        self.weekday = CaptionLabel("", self.picker)
        self.weekday.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self.weekday.setTextColor(*text_color_tier(3))
        self.weekday.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        from core.theme_qss import set_transparent_bg
        set_transparent_bg(self.weekday)

        self.btn_prev = self.btn_next = None
        if steps:
            self.btn_prev = ToolButton(FluentIcon.CARE_UP_SOLID, self)
            self.btn_next = ToolButton(FluentIcon.CARE_DOWN_SOLID, self)
            for btn in (self.btn_prev, self.btn_next):
                btn.setFixedSize(24, 33)
                row.addWidget(btn)
            self.btn_prev.setToolTip("前一天")
            self.btn_next.setToolTip("后一天")
            self.btn_prev.clicked.connect(lambda _=False: self.step(-1))
            self.btn_next.clicked.connect(lambda _=False: self.step(1))
        self._on_date(self.picker.getDate())

    def _on_date(self, d):
        self.weekday.setText(self._caption(d))
        if self._show_weekday:
            self._place_weekday()
            self.weekday.show()
        else:
            self.weekday.hide()
        self.dateChanged.emit(d)

    def _place_weekday(self):
        fm = self.weekday.fontMetrics()
        w = fm.horizontalAdvance(self.weekday.text()) + 2
        h = fm.height()
        self.weekday.setGeometry(self.picker.width() - self._ARROW_ZONE - w,
                                 (self.picker.height() - h) // 2, w, h)

    def eventFilter(self, obj, ev):
        if obj is self.picker and ev.type() == QEvent.Type.Resize \
                and self._show_weekday:
            self._place_weekday()
        return super().eventFilter(obj, ev)

    def step(self, days):
        self.setDate(self.date().addDays(int(days)))

    def date(self) -> QDate:
        return self.picker.getDate()

    def setDate(self, d):
        self.picker.setDate(d)


class FlowSpacer(QWidget):
    """FlowLayout 里把右侧按钮顶到行末的弹性占位。"""

    MIN_SLACK = SPACE[2]

    def __init__(self, layout, parent=None):
        super().__init__(parent)
        self._layout = layout
        self._busy = False
        self._again = False
        self.setFixedSize(0, 1)

    def reflow(self):
        """量一次本行剩余空间，把右侧控件推到右缘。"""
        host = self._layout.parentWidget()
        if host is None or host.width() <= 0:
            return
        if self._busy:
            # 嵌套宽度变化不能丢，否则会用外层那次的旧宽度定稿
            self._again = True
            return
        self._busy = True
        try:
            for _ in range(6):
                self._again = False
                if host.width() > 0:
                    self._measure(self._layout, host)
                if not self._again:
                    break
        finally:
            self._busy = False

    def _measure(self, lay, host):
        m = lay.contentsMargins()
        space = lay.horizontalSpacing()
        # FlowLayout 换行判据是 item 右缘超过 rect.right()-margin.right()，这里再让 1px 防取整把末项挤到下一行
        limit = host.rect().right() - m.right() - 1
        self.setFixedWidth(0)
        lay.setGeometry(host.rect())
        idx = self._index()
        if idx < 0:
            return
        x = lay.itemAt(idx).geometry().x()
        # 按布局序取右侧控件，它们可能正被上一轮过宽的占位挤在下一行
        trail = [lay.itemAt(i).widget().width()
                 for i in range(idx + 1, lay.count())
                 if lay.itemAt(i).widget() is not None]
        need = sum(trail) + space * len(trail)
        want = max(0, limit - x - need)
        if want < self.MIN_SLACK:
            want = 0
        if want != self.minimumWidth():
            self.setFixedWidth(want)
        lay.setGeometry(host.rect())

    def _index(self) -> int:
        lay = self._layout
        for i in range(lay.count()):
            if lay.itemAt(i).widget() is self:
                return i
        return -1


class FlowToolbar(QWidget):
    """工具栏：FlowLayout 加可滚动区域和右侧弹性占位。"""

    def __init__(self, parent=None, height_cap=132, spacing=None):
        super().__init__(parent)
        from core.flow_widgets import FlowToolbarScrollArea
        from qfluentwidgets import FlowLayout

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.scroll = FlowToolbarScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.scroll.setMaximumHeight(height_cap)
        outer.addWidget(self.scroll)

        self.body = QWidget(self.scroll)
        self.scroll.setWidget(self.body)
        self.flow = FlowLayout(self.body, needAni=False)
        self.flow.setContentsMargins(2, 4, 2, 4)
        self.flow.setVerticalSpacing(4)
        if spacing:
            self.flow.setHorizontalSpacing(spacing)
        self.spacer = FlowSpacer(self.flow, self.body)
        self.body.installEventFilter(self)
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(0)
        self._settle_timer.timeout.connect(self._relayout)

    def eventFilter(self, obj, ev):
        # 挂在 body 上而不是自身：reflow 要用 body 的实时宽度，自身 Resize 时 body 还没重排完
        if obj is self.body and ev.type() == QEvent.Type.Resize:
            self._settle()
        return super().eventFilter(obj, ev)

    def _settle(self):
        """让占位宽度、折行数和滚动条这条回路收敛：一次 resize 里走不完，事件循环空下来后再复核一次。"""
        self._relayout()
        self._settle_timer.start()

    def _relayout(self):
        if self.body.width() <= 0:
            return
        self.spacer.reflow()
        h = self.flow.heightForWidth(self.body.width())
        if h > 0 and self.body.height() != h:
            # 折行数变化时 body 收不到高度通知，旧高度会多弹一条滚动条
            self.body.setFixedHeight(h)
        self.scroll.refreshHeight()

    def addWidget(self, widget):
        self.flow.addWidget(widget)

    def addRight(self):
        """此后添加的控件靠右。"""
        self.flow.addWidget(self.spacer)
