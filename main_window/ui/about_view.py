# -*- coding: utf-8 -*-
"""与设置页同款 UI 的「关于」视图：标题/副标题 + 概要卡 + 分组卡片网格。"""

from __future__ import annotations

import os
import platform

import PySide6
import qfluentwidgets as _qfw
from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout,
                              QLabel, QPushButton, QSizePolicy, QVBoxLayout,
                              QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, FluentIcon,
                            PrimaryPushButton, PushButton,
                            SingleDirectionScrollArea, Theme, TitleLabel,
                            TransparentToolButton, isDarkTheme, qconfig,
                            setCustomStyleSheet,
                            themeColor as _qfw_theme_color)
from qfluentwidgets.common.smooth_scroll import SmoothMode

from core import app_paths, version as _version
from core.design_tokens import UI_V2, ui_color, ui_qss
from core.theme_qss import set_transparent_bg

from .about_data import (ABOUT_LINKS, ABOUT_OSS_LIBS, ABOUT_OSS_LICENSES,
                         GITHUB_REPO, GPLV3_URL)

_S = UI_V2["space"]


def _apply_font_kind(label, kind: str, weight_kind: str | None = None):
    """只按 token 恢复字号与字重：保留用户自选字体族，不动高度策略与文字色。"""
    spec = UI_V2["type"][kind]
    wspec = UI_V2["type"][weight_kind] if weight_kind else spec
    font = QFont(label.font())
    font.setPixelSize(spec["size"])
    font.setWeight(QFont.Weight(wspec["weight"]))
    label.setFont(font)


def _style_label(label, kind: str = "body", role: str = "body",
                 weight_kind: str | None = None):
    """按 UI_V2 排版 token 设置字号/字重/行高与双主题文字色。水平保持 Preferred：HBox 分配 sizeHint 宽度；不能用 Ignored 也不能用 Maximum+wordWrap。"""
    _apply_font_kind(label, kind, weight_kind)
    spec = UI_V2["type"][kind]
    label.setMinimumWidth(0)
    label.setWordWrap(False)
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    label.setFixedHeight(spec["line"])
    label.setTextColor(QColor(ui_color(role, False)), QColor(ui_color(role, True)))
    return label


class _AutoHeightLabel(CaptionLabel):
    """可换行标签：sizeHint/heightForWidth 始终按当前宽度实时测量行数。"""

    def __init__(self, text: str, parent=None):
        # 只走基础 overload (parent)：避免 qfw singledispatch 回调 self.__init__(parent)
        super().__init__(parent)
        self._wrap_line_h = UI_V2["type"]["caption"]["line"]
        self._measure_cache = {}
        self.setText(text)

    def set_wrapped(self, line_h: int):
        # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
        self._wrap_line_h = line_h
        self._measure_cache.clear()
        self.setWordWrap(True)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setMinimumHeight(line_h)
        self.setMaximumHeight(2 ** 31 - 1)
        self.setMinimumWidth(0)
        self.updateGeometry()

    def _measured_height(self, width: int) -> int:
        # 同一布局轮次会按相近宽度反复询问 sizeHint/heightForWidth，按 (宽,文,字体) 缓存去重
        w = max(1, int(width))
        font = self.font()
        key = (w, self.text(), font.family(), font.pixelSize(), int(font.weight()))
        cache = getattr(self, "_measure_cache", None)
        if cache is None:
            cache = self._measure_cache = {}
        cached = cache.get(key)
        if cached is not None:
            return cached
        # 先把界面控件准备好，再接着处理业务方法调用，几步连着做完
        probe = QLabel()
        probe.setWordWrap(True)
        probe.setFont(font)
        probe.setText(key[1])
        measured = probe.heightForWidth(w)
        # 无父临时控件随引用计数立即析构；不走 deleteLater，避免模态拖拽缩放期堆积事件
        del probe
        result = max(self._wrap_line_h, measured)
        if len(cache) >= 16:
            cache.clear()
        cache[key] = result
        return result

    def heightForWidth(self, width: int) -> int:
        if not self.wordWrap():
            return super().heightForWidth(width)
        return self._measured_height(width)

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        if self.wordWrap() and self.width() > 0:
            return QSize(base.width(), self._measured_height(self.width()))
        return QSize(base.width(), max(self._wrap_line_h, base.height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()

    def setText(self, text):
        cache = getattr(self, "_measure_cache", None)
        if cache is not None:
            cache.clear()
        # 先把显示文案准备好，再接着处理业务方法调用，几步连着做完
        super().setText(text)
        self.updateGeometry()

    def setFont(self, font):
        cache = getattr(self, "_measure_cache", None)
        if cache is not None:
            cache.clear()
        # 把样式外观和业务方法调用放在一起做，处理完的结果直接给后面用
        super().setFont(font)
        self.updateGeometry()


def _wrap_label(label, kind: str = "caption"):
    """把 _AutoHeightLabel 配置为按 token 最小行高自适应换行。"""
    label.set_wrapped(UI_V2["type"][kind]["line"])
    return label


def _make_group_title(text: str, parent=None) -> CaptionLabel:
    """与设置页 SettingGroup 分组标题同款：CaptionLabel 600 字重 + 双主题次级灰。"""
    # 连续完成业务方法调用以及界面控件，每一步都在为下一句做铺垫
    label = CaptionLabel(text, parent)
    font = QFont(label.font())
    font.setWeight(QFont.Weight.DemiBold)
    label.setFont(font)
    label.setTextColor(QColor(0, 0, 0, 200), QColor(255, 255, 255, 200))
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return label


_MIN_LINK_CONTRAST = 4.5  # WCAG AA 正文最小对比度


def _relative_luminance(color: QColor) -> float:
    """WCAG 2.x 相对亮度（sRGB 通道线性化后加权）。"""
    lin = []
    for channel in (color.redF(), color.greenF(), color.blueF()):
        lin.append(channel / 12.92 if channel <= 0.04045
                   else ((channel + 0.055) / 1.055) ** 2.4)
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(a: QColor, b: QColor) -> float:
    la, lb = _relative_luminance(a), _relative_luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def _accessible_link_color(dark: bool) -> QColor:
    """保留主题色色相调整明暗，直到在卡片底色上对比度 ≥4.5，解决浅色下亮青看不清。"""
    color = QColor(_qfw_theme_color())
    # 浅色卡片接近纯白，拿纯白底计算对比度更严格；深色卡片取 token card 底色
    bg = QColor(ui_color("control" if not dark else "card", dark))
    for _ in range(40):
        if _contrast_ratio(color, bg) >= _MIN_LINK_CONTRAST:
            break
        if dark:
            # 深色向白色插值：纯深蓝单拉 HSV 的 v 到 1.0 亮度仍不足，必须同时降饱和
            color = QColor(
                int(round(color.red() + (255 - color.red()) * 0.12)),
                int(round(color.green() + (255 - color.green()) * 0.12)),
                int(round(color.blue() + (255 - color.blue()) * 0.12)),
            )
        else:
            h, s, v, alpha = color.getHsvF()
            color.setHsvF(h, s, max(0.0, v * 0.88), alpha)
    return color


def _grid_link_qss(compact: bool, dark: bool) -> str:
    """左对齐纯文本链接样式：R4、透明底、hover 下划线，不铺整列 hover 色块。"""
    normal = _accessible_link_color(dark)
    hover = normal.lighter(115) if dark else normal.darker(115)
    disabled = ui_color("disabled", dark)
    radius = UI_V2["radius"]["control"]
    pad_h = _S["xs"] if compact else 0
    pad_rule = f"padding: 0 {pad_h}px;" if pad_h else "padding: 0;"
    return f"""
QPushButton[aboutLink="true"] {{
    {ui_qss("body")}
    {pad_rule}
    text-align: left;
    color: {normal.name()};
    background-color: transparent;
    border: none;
    border-radius: {radius}px;
}}
QPushButton[aboutLink="true"]:hover {{
    color: {hover.name()};
    background-color: transparent;
    text-decoration: underline;
}}
QPushButton[aboutLink="true"]:pressed {{
    color: {hover.name()};
    background-color: transparent;
    text-decoration: underline;
}}
QPushButton[aboutLink="true"]:disabled {{
    color: {disabled};
    background-color: transparent;
    text-decoration: none;
}}
"""


class _LinkStyleMixin:
    """链接样式走 qfw CustomStyleSheet 通道，切主题/换主题色后不被默认按钮 QSS 覆盖。"""

    def _refresh_link_style(self, *_args):
        # 裸 setStyleSheet 不进 styleSheetManager 合并源，apply_stylesheet_once 会在
        # themeChanged 之后把它冲回默认灰底 PushButton；CustomStyleSheet 随主题自动选 light/dark。
        setCustomStyleSheet(self, _grid_link_qss(self._link_compact, False),
                            _grid_link_qss(self._link_compact, True))


def _apply_link_font(widget):
    font = QFont(widget.font())
    body_spec = UI_V2["type"]["body"]
    font.setPixelSize(body_spec["size"])
    font.setWeight(QFont.Weight(body_spec["weight"]))
    widget.setFont(font)


def _init_grid_link(widget, compact: bool = False):
    # 把布局和间距和业务方法调用放在一起做，处理完的结果直接给后面用
    widget.setProperty("aboutLink", "true")
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setFixedHeight(UI_V2["size"]["control"])
    widget.setMinimumWidth(0)
    # 网格内用 Ignored 防长库名撑出横向滚动条；行内 compact 链接用 Preferred 保住自然宽
    hpolicy = QSizePolicy.Policy.Preferred if compact else QSizePolicy.Policy.Ignored
    widget.setSizePolicy(hpolicy, QSizePolicy.Policy.Fixed)
    _apply_link_font(widget)
    widget._link_compact = compact
    widget._refresh_link_style()
    # light/dark 两套字符串已由 CustomStyleSheet 托管，切深浅主题由 qfw 自动选用；
    # 强调色变化时需重新拼入新色值，故只订阅 themeColorChanged。
    qconfig.themeColorChanged.connect(widget._refresh_link_style)


class AboutUrlLink(_LinkStyleMixin, PushButton):
    """打开外部 URL 的文本链接按钮。"""

    def __init__(self, url: str, text: str, parent=None, compact: bool = False):
        # 必须调基础 overload (parent)：qfw singledispatch 的其他 overload 内部会回调 self.__init__(parent)，子类签名不同时会误把 parent 当 url 再缺 text
        super().__init__(parent)
        self.setText(text)
        self._url = QUrl(url)
        self.clicked.connect(self._open_url)
        _init_grid_link(self, compact=compact)

    def getUrl(self) -> QUrl:
        return self._url

    def setUrl(self, url) -> None:
        self._url = QUrl(url)

    url = property(getUrl, setUrl)

    def _open_url(self, *_args) -> None:
        if self._url.isValid():
            QDesktopServices.openUrl(self._url)


class AboutActionLink(_LinkStyleMixin, PushButton):
    """链接区里的本地动作项。"""

    def __init__(self, text: str, callback, parent=None, feedback_text: str = ""):
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self.setText(text)
        _init_grid_link(self, compact=False)
        self._callback = callback
        self._base_text = str(text)
        self._feedback_text = feedback_text
        self.clicked.connect(self._run_action)

    def _run_action(self, *_args):
        self._callback()
        if self._feedback_text:
            self.setText(self._feedback_text)


class _AboutCard(CardWidget):
    """R8 非点击卡片：主题切换直落终点色，避免隐藏状态下动画跳过后停在旧底色。"""

    def __init__(self, parent=None):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        super().__init__(parent)
        self.setBorderRadius(UI_V2["radius"]["card"])
        self.setClickEnabled(False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        qconfig.themeChanged.connect(self._snap_theme_background)

    def _snap_theme_background(self, *_args):
        # 连续完成生命周期状态以及中间变量计算，每一步都在为下一句做铺垫
        self.backgroundColorAni.stop()
        color = self._normalBackgroundColor() if self.isEnabled() else self._disabledBackgroundColor()
        self.setBackgroundColor(color)


class _ResponsiveGrid(QWidget):
    """等宽多列网格：按当前实际宽度与最小列宽计算列数，列数变化才重排。"""

    def __init__(self, items, max_cols: int, min_col_width: int, parent=None):
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        super().__init__(parent)
        self._items = list(items)
        self._max_cols = max(1, int(max_cols))
        self._min_col_width = max(1, int(min_col_width))
        self._cols = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_S["md"])
        self._grid.setVerticalSpacing(_S["2xs"])
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._apply_columns(self.columns_for_width(self.width()))

    @property
    def current_columns(self) -> int:
        return self._cols

    def columns_for_width(self, width: int) -> int:
        """按可用宽度返回列数：上下限 [1, min(max_cols, 条目数)]，空列表返回 1。"""
        if not self._items:
            return 1
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        usable = max(0, int(width))
        fit = max(1, usable // self._min_col_width)
        return max(1, min(self._max_cols, fit, len(self._items)))

    def _apply_columns(self, cols: int) -> None:
        for item in self._items:
            self._grid.removeWidget(item)
        # 列数缩小后必须清掉尾部列的 stretch，否则空列会分走一半宽度
        for col in range(self._max_cols):
            self._grid.setColumnStretch(col, 0)
        for col in range(cols):
            self._grid.setColumnStretch(col, 1)
        for index, item in enumerate(self._items):
            # 连续完成中间变量计算以及布局和间距，每一步都在为下一句做铺垫
            row, col = divmod(index, cols)
            self._grid.addWidget(item, row, col)
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._cols = cols
        self._grid.invalidate()
        self.updateGeometry()

    def _check_columns(self) -> None:
        cols = self.columns_for_width(self.width())
        if cols != self._cols:
            self._apply_columns(cols)

    def resizeEvent(self, event):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._check_columns()
        super().resizeEvent(event)

    def showEvent(self, event):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._check_columns()
        super().showEvent(event)


def _make_divider(parent=None) -> QFrame:
    # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
    line = QFrame(parent)
    line.setFrameShape(QFrame.Shape.NoFrame)
    line.setFixedHeight(UI_V2["line"]["width"])
    line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    return line


def _app_icon_pixmap(px: int) -> QPixmap:
    """读取随包分发的应用图标，缺失回退 Fluent 图标。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    resource_dir = app_paths.get_resource_dir()
    candidates = (
        os.path.join(resource_dir, "app_icon.ico"),
        os.path.join(resource_dir, "app_icon.png"),
        os.path.join(resource_dir, "resource", "logo.png"),
    )
    for path in candidates:
        if os.path.isfile(path):
            pm = QIcon(path).pixmap(px, px)
            if not pm.isNull():
                return pm
    icon = FluentIcon.INFO.icon(Theme.DARK if isDarkTheme() else Theme.LIGHT)
    return icon.pixmap(px, px)


def _runtime_component_texts() -> tuple:
    """返回 (python, pyside, qfluentwidgets) 三个运行时版本字符串。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    qt_ver = getattr(PySide6, "__version__", "") or _metadata_version(
        ("PySide6", "PySide6_Essentials", "PySide6-Essentials"))
    qfw_ver = getattr(_qfw, "__version__", "") or _metadata_version(
        ("PySide6-Fluent-Widgets",))
    return platform.python_version(), qt_ver or "未知", qfw_ver or "未知"


def _metadata_version(names) -> str:
    from importlib import metadata

    for name in names:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return ""


class AboutView(QWidget):
    """完整「关于」内容视图。检查更新仅转发外部注入的 on_check_update 回调，不在 UI 层持有 worker 或发请求。"""

    versionInfoCopied = Signal(str)

    def __init__(self, parent=None, compact: bool = False, show_update: bool = True):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self.setObjectName("aboutView")
        self.setAutoFillBackground(False)
        self.on_check_update = None
        self._compact = bool(compact)
        self._details_expanded = True
        self._version_text = self._read_version()
        self._py_ver, self._qt_ver, self._qfw_ver = _runtime_component_texts()
        self._dividers = []

        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.scroll_area = SingleDirectionScrollArea(self)
        self.scroll_area.setObjectName("aboutScrollArea")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # 遵循界面默认无过渡：保留 Fluent 细滚动条但关闭滚轮平滑动画
        self.scroll_area.smoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        self.scroll_area.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.body = QWidget(self.scroll_area)
        self.body.setObjectName("aboutBody")
        self.body.setAutoFillBackground(False)
        self.body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.scroll_area.setWidget(self.body)
        # setWidget 会重建 viewport 子级关系，透明设置必须放在其后
        set_transparent_bg(self.scroll_area.viewport())

        # 把布局和间距和中间变量计算放在一起做，处理完的结果直接给后面用
        lay = QVBoxLayout(self.body)
        margin = _S["md"] if compact else _S["lg"]
        self._body_margin = margin
        lay.setContentsMargins(margin, margin, margin, margin)
        # 与 SettingsHubPage 分组间距一致，分组优先靠间距而非色块
        lay.setSpacing(_S["sm"])

        outer.addWidget(self.scroll_area)
        # 滚动条出现/消失会改变 viewport 宽度但不触发 AboutView.resizeEvent，需监听视口尺寸
        self.scroll_area.viewport().installEventFilter(self)

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._build_header(lay)
        self._build_summary_card(lay, show_update)
        self._build_link_groups(lay)

        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        self.copy_timer = QTimer(self)
        self.copy_timer.setSingleShot(True)
        self.copy_timer.setInterval(UI_V2["motion"]["duration_ms"] * 8)
        self.copy_timer.timeout.connect(self._reset_copy_feedback)

        # 把这几个信号和对应的处理函数接上，触发时各自走自己的回调
        self.btn_toggle_details.clicked.connect(self._toggle_details)
        qconfig.themeChanged.connect(self._apply_theme_styles)
        qconfig.themeColorChanged.connect(self._apply_theme_styles)
        # apply_theme 先跑 apply_stylesheet_once 再跑全局 _apply_global_font，最后才发
        # themeChangedFinished：必须在末尾恢复本页字排层级，否则标题/标签被压成统一字号。
        qconfig.themeChangedFinished.connect(self._reapply_typography)
        self._apply_theme_styles()
        self._reapply_typography()

    # 构建

    def _build_header(self, lay: QVBoxLayout) -> None:
        """与 SettingsHubPage 头部完全一致：左大标题 + 一行灰色副标题，无图标块与背景卡。"""
        # 先把布局和间距准备好，再接着处理界面控件，几步连着做完
        header = QWidget(self.body)
        header.setAutoFillBackground(False)
        self.header_widget = header
        header_lay = QVBoxLayout(header)
        header_lay.setContentsMargins(0, 0, 0, 0)
        header_lay.setSpacing(_S["2xs"])

        # 这一段连着处理界面控件和业务方法调用，前后顺序接起来看更清楚
        self.title_label = TitleLabel("关于", header)
        self.title_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        header_lay.addWidget(self.title_label)

        self.subtitle_label = CaptionLabel(
            "版本信息、项目链接与开放源代码许可", header)
        # 副标题色值与 SettingsHubPage 的「修改后立即生效并自动保存」保持同源
        self.subtitle_label.setTextColor(
            QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
        self.subtitle_label.setWordWrap(False)
        header_lay.addWidget(self.subtitle_label)

        lay.addWidget(header)

    def _build_summary_card(self, lay: QVBoxLayout, show_update: bool) -> None:
        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        card = _AboutCard(self.body)
        self.summary_card = card
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        top_box = QWidget(card)
        top_box.setAutoFillBackground(False)
        top_lay = QVBoxLayout(top_box)
        top_lay.setContentsMargins(_S["lg"], _S["md"], _S["lg"], _S["md"])
        top_lay.setSpacing(_S["xs"])

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_S["md"])
        icon_px = UI_V2["size"]["icon"]
        self.card_icon_label = QLabel(top_box)
        self.card_icon_label.setFixedSize(icon_px, icon_px)
        self.card_icon_label.setPixmap(_app_icon_pixmap(icon_px))
        row.addWidget(self.card_icon_label, 0, Qt.AlignmentFlag.AlignTop)

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        text_col = QVBoxLayout()
        text_col.setSpacing(_S["2xs"])
        self.app_name_label = BodyLabel("AutoWork", top_box)
        _style_label(self.app_name_label, kind="title", role="title")
        text_col.addWidget(self.app_name_label)

        # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
        self.copyright_label = _AutoHeightLabel(
            "© 2026 沈喆　原作：石睿轩　All Rights Reserved.", top_box)
        _style_label(self.copyright_label, kind="caption", role="secondary")
        _wrap_label(self.copyright_label)
        self.copyright_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        text_col.addWidget(self.copyright_label)
        text_col.addStretch(1)
        row.addLayout(text_col, 1)

        # 这一段连着处理布局和间距和业务方法调用，前后顺序接起来看更清楚
        right_col = QVBoxLayout()
        right_col.setSpacing(_S["2xs"])
        self.version_label = _AutoHeightLabel(
            f"版本 {self._version_text} for Windows (x64)", top_box)
        _style_label(self.version_label, kind="caption", role="body")
        _wrap_label(self.version_label)
        self.version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        right_col.addWidget(self.version_label, 0, Qt.AlignmentFlag.AlignRight)

        # 连续完成布局和间距以及业务方法调用，每一步都在为下一句做铺垫
        self.edition_label = CaptionLabel("单窗口导航版", top_box)
        _style_label(self.edition_label, kind="caption", role="secondary")
        self.edition_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        right_col.addWidget(self.edition_label, 0, Qt.AlignmentFlag.AlignRight)
        right_col.addStretch(1)
        row.addLayout(right_col, 0)

        # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
        self.btn_toggle_details = TransparentToolButton(FluentIcon.UP, top_box)
        self.btn_toggle_details.setObjectName("aboutToggleDetailsButton")
        control = UI_V2["size"]["control"]
        self.btn_toggle_details.setFixedSize(control, control)
        self.btn_toggle_details.setToolTip("收起详情")
        row.addWidget(self.btn_toggle_details, 0, Qt.AlignmentFlag.AlignTop)
        top_lay.addLayout(row)

        # 功能简介与更新状态独占整行宽度：不参与头部左右分栏争抢，窄屏只纵向换行不横向裁切
        self.desc_label = _AutoHeightLabel(
            "台球追踪视频控制　日志采集　球桌设备数据　"
            "运维管理　售后　跑视频　P2P 远程　MySQL 双后端", top_box)
        _style_label(self.desc_label, kind="caption", role="secondary")
        _wrap_label(self.desc_label)
        self.desc_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        top_lay.addWidget(self.desc_label, 0, Qt.AlignmentFlag.AlignTop)

        # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
        upd_widget = QWidget(top_box)
        upd_widget.setAutoFillBackground(False)
        upd_row = QHBoxLayout(upd_widget)
        upd_row.setSpacing(_S["sm"])
        upd_row.setContentsMargins(0, 0, 0, 0)
        self.update_widget = upd_widget
        self.btn_check_update = PrimaryPushButton(FluentIcon.SYNC, "检查更新", upd_widget)
        self.btn_check_update.setObjectName("aboutCheckUpdateButton")
        self.btn_check_update.setFixedHeight(control)
        self.btn_check_update.setMinimumWidth(UI_V2["size"]["button_min_w"])
        self.btn_check_update.setToolTip("连接更新服务器检查新版本")
        self.btn_check_update.clicked.connect(self._on_check_update)
        upd_row.addWidget(self.btn_check_update)

        # 连续完成业务方法调用以及布局和间距，每一步都在为下一句做铺垫
        self.update_status = _AutoHeightLabel("尚未检查", upd_widget)
        self.update_status.setObjectName("aboutUpdateStatus")
        _style_label(self.update_status, kind="caption", role="secondary")
        _wrap_label(self.update_status)
        self.update_status.setMinimumWidth(UI_V2["size"]["button_min_w"])
        self.update_status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        upd_row.addWidget(self.update_status, 1)
        top_lay.addWidget(upd_widget)

        if not show_update:
            self.update_widget.setVisible(False)

        card_lay.addWidget(top_box)

        # 把布局和间距和实例字段赋值放在一起做，处理完的结果直接给后面用
        details = QWidget(card)
        details.setAutoFillBackground(False)
        details_lay = QVBoxLayout(details)
        details_lay.setContentsMargins(0, 0, 0, 0)
        details_lay.setSpacing(0)
        self.details_widget = details
        self._details_divider = self._add_divider(details_lay, details)

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        band = QWidget(details)
        band.setAutoFillBackground(False)
        band_lay = QVBoxLayout(band)
        band_lay.setContentsMargins(_S["lg"], _S["sm"], _S["lg"], _S["sm"])
        band_lay.setSpacing(_S["xs"])
        band_row = QHBoxLayout()
        band_row.setContentsMargins(0, 0, 0, 0)
        band_row.setSpacing(_S["sm"])
        band_lay.addLayout(band_row)
        self._band_row = band_row

        # 先把业务方法调用准备好，再接着处理界面控件，几步连着做完
        self.license_label = _AutoHeightLabel(
            "AutoWork 依据 GNU GPL v3 许可证授权分发；完整对应源码见 GitHub 仓库，"
            "第三方许可证原文见 licenses/。", band)
        _style_label(self.license_label, kind="body", role="body")
        _wrap_label(self.license_label, kind="body")
        band_row.addWidget(self.license_label, 3)

        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self.btn_license = AboutUrlLink(GPLV3_URL, "许可证", band, compact=True)
        self.btn_license.setObjectName("aboutLicenseLink")
        self.btn_license.setToolTip("查看 GPLv3 许可证全文")
        band_row.addWidget(self.btn_license, 0, Qt.AlignmentFlag.AlignVCenter)

        # 把布局和间距和实例字段赋值放在一起做，处理完的结果直接给后面用
        powered_box = QWidget(band)
        powered_box.setAutoFillBackground(False)
        powered_row = QHBoxLayout(powered_box)
        powered_row.setContentsMargins(0, 0, 0, 0)
        powered_row.setSpacing(_S["sm"])
        self._powered_box = powered_box
        self._powered_row = powered_row
        band_lay.addWidget(powered_box)

        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self.powered_label = _AutoHeightLabel(
            f"Powered by Python {self._py_ver}　PySide6 {self._qt_ver}　"
            f"qfluentwidgets {self._qfw_ver}", band)
        _style_label(self.powered_label, kind="caption", role="secondary")
        _wrap_label(self.powered_label)
        self.powered_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        details_lay.addWidget(band)

        # 这一段连着处理布局和间距和实例字段赋值，前后顺序接起来看更清楚
        card_lay.addWidget(details)
        lay.addWidget(card)
        self._band_narrow = None
        self._reflow_license_band()

    def _build_link_groups(self, lay: QVBoxLayout) -> None:
        """链接、开放源代码库两组均用 SettingGroup 式外置标题 + 独立卡片。"""
        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        links_group = QWidget(self.body)
        links_group.setAutoFillBackground(False)
        links_group_lay = QVBoxLayout(links_group)
        links_group_lay.setContentsMargins(0, 0, 0, 0)
        links_group_lay.setSpacing(_S["xs"])

        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self.links_title = _make_group_title("链接", links_group)
        links_group_lay.addWidget(self.links_title)

        # 连续完成布局和间距以及中间变量计算，每一步都在为下一句做铺垫
        card = _AboutCard(links_group)
        self.links_card = card
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(_S["lg"], _S["sm"], _S["lg"], _S["md"])

        url_items = []
        self.url_link_buttons = []
        for title, url in ABOUT_LINKS:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            btn = AboutUrlLink(url, title, card)
            url_items.append(btn)
            self.url_link_buttons.append(btn)

        # 构造时把文件路径和运行字段存到 self 上，整个对象生命周期都能用
        self.btn_license_dir = AboutActionLink(
            "许可证目录", self._open_local_licenses, card)
        self.btn_license_dir.setToolTip("第三方许可证原文目录")
        self.btn_copy_version = AboutActionLink(
            "复制版本信息", self.copy_version_info, card, feedback_text="已复制")
        self.btn_copy_version.setToolTip("复制版本与运行库版本")
        self.link_buttons = url_items + [self.btn_license_dir, self.btn_copy_version]

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        self.links_grid = _ResponsiveGrid(
            self.link_buttons, max_cols=4,
            min_col_width=UI_V2["size"]["field_mid"], parent=card)
        card_lay.addWidget(self.links_grid)
        links_group_lay.addWidget(card)
        lay.addWidget(links_group)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        oss_group = QWidget(self.body)
        oss_group.setAutoFillBackground(False)
        oss_group_lay = QVBoxLayout(oss_group)
        oss_group_lay.setContentsMargins(0, 0, 0, 0)
        oss_group_lay.setSpacing(_S["xs"])

        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self.oss_title = _make_group_title("开放源代码库", oss_group)
        oss_group_lay.addWidget(self.oss_title)

        # 这一段连着处理布局和间距和中间变量计算，前后顺序接起来看更清楚
        oss_card = _AboutCard(oss_group)
        self.oss_card = oss_card
        oss_card_lay = QVBoxLayout(oss_card)
        oss_card_lay.setContentsMargins(_S["lg"], _S["sm"], _S["lg"], _S["md"])

        self.oss_buttons = []
        for title, url in ABOUT_OSS_LIBS:
            # 连续完成中间变量计算以及显示文案，每一步都在为下一句做铺垫
            btn = AboutUrlLink(url, title, oss_card)
            btn.setToolTip(f"许可证：{ABOUT_OSS_LICENSES[title]}")
            self.oss_buttons.append(btn)
        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        self.oss_grid = _ResponsiveGrid(
            self.oss_buttons, max_cols=3,
            min_col_width=UI_V2["size"]["date"], parent=oss_card)
        oss_card_lay.addWidget(self.oss_grid)
        oss_group_lay.addWidget(oss_card)
        lay.addWidget(oss_group)
        lay.addStretch(1)

    def _add_divider(self, target_lay: QVBoxLayout, parent: QWidget) -> QFrame:
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        divider = _make_divider(parent)
        self._dividers.append(divider)
        target_lay.addWidget(divider)
        return divider

    # 主题与样式

    def _apply_theme_styles(self, *_args) -> None:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        dark = isDarkTheme()
        accent = QColor(_qfw_theme_color())
        signature = (dark, accent.name())
        if getattr(self, "_style_signature", None) == signature:
            return
        self._style_signature = signature
        for divider in self._dividers:
            divider.setStyleSheet(
                f"QFrame {{ background-color: {ui_color('line', dark)}; border: none; }}")

    def _reapply_typography(self, *_args):
        """恢复关于页 token 字排（字号/字重），与全局字体大小覆盖共存时保留层级。"""
        _apply_font_kind(self.title_label, "number")
        self.title_label.setMinimumHeight(UI_V2["type"]["number"]["line"])
        _apply_font_kind(self.subtitle_label, "caption")
        for label, kind, weight_kind in (
                (self.app_name_label, "title", None),
                (self.copyright_label, "caption", None),
                (self.desc_label, "caption", None),
                (self.version_label, "caption", None),
                (self.edition_label, "caption", None),
                (self.update_status, "caption", None),
                (self.license_label, "body", None),
                (self.powered_label, "caption", None)):
            _apply_font_kind(label, kind, weight_kind)

        group_px = UI_V2["type"]["caption"]["size"]
        for title_label in (self.links_title, self.oss_title):
            font = QFont(title_label.font())
            font.setPixelSize(group_px)
            font.setWeight(QFont.Weight.DemiBold)
            title_label.setFont(font)

        for link_widget in (self.btn_license, *self.link_buttons, *self.oss_buttons):
            _apply_link_font(link_widget)

    def showEvent(self, event):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._reflow_license_band()
        self._apply_theme_styles()
        self._reapply_typography()
        super().showEvent(event)

    def resizeEvent(self, event):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._reflow_license_band()
        super().resizeEvent(event)

    def eventFilter(self, obj, event):
        if (obj is self.scroll_area.viewport()
                and event.type() == QEvent.Type.Resize):
            self._reflow_license_band()
        return super().eventFilter(obj, event)

    def _reflow_license_band(self) -> None:
        """宽屏单行许可证带；窄屏把 Powered by 独立成整行防挤压。"""
        vp_w = self.scroll_area.viewport().width() or self.width()
        # 不用 details_widget.width()：本函数在子布局重排前执行，子控件宽度是旧值
        width = max(0, vp_w - 2 * self._body_margin)
        narrow = width < UI_V2["size"]["field_wide"] * 3
        if narrow == getattr(self, "_band_narrow", None):
            return
        self._band_narrow = narrow
        if narrow:
            # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
            self.powered_label.setMinimumWidth(0)
            self._powered_row.addWidget(self.powered_label, 1)
            self._powered_box.setVisible(True)
        else:
            # 与 license_label(3) 按 2:3 比例分配剩余宽度，不依赖抛光前的 sizeHint 宽度
            self._band_row.addWidget(self.powered_label, 2)
            self._powered_box.setVisible(False)
        self.details_widget.updateGeometry()

    # 数据与交互

    @staticmethod
    def _read_version() -> str:
        """读取版本号；版本模块异常时回退 {BASE_VERSION}.0，保证页面可用。"""
        try:
            return str(_version.APP_VERSION)
        except Exception:
            return f"{getattr(_version, 'BASE_VERSION', '3.14')}.0"

    def _toggle_details(self) -> None:
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._details_expanded = not self._details_expanded
        self.details_widget.setVisible(self._details_expanded)
        icon = FluentIcon.UP if self._details_expanded else FluentIcon.DOWN
        self.btn_toggle_details.setIcon(icon)
        self.btn_toggle_details.setToolTip(
            "收起详情" if self._details_expanded else "展开详情")

    def _local_licenses_dir(self) -> str:
        path = os.path.join(app_paths.get_app_dir(), "licenses")
        return path if os.path.isdir(path) else ""

    def _open_local_licenses(self) -> None:
        """优先打开 exe 旁的 licenses/，缺失回退 GitHub 仓库。"""
        local_dir = self._local_licenses_dir()
        if local_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(local_dir))
        else:
            QDesktopServices.openUrl(QUrl(GITHUB_REPO))

    def build_version_summary(self) -> str:
        """生成报障可直接粘贴的版本摘要文本。"""
        return (f"AutoWork {self._version_text} for Windows (x64)\n"
                f"Python {self._py_ver}\n"
                f"PySide6 {self._qt_ver}\n"
                f"qfluentwidgets {self._qfw_ver}")

    def copy_version_info(self) -> str:
        # 这一段连着处理显示文案和中间变量计算，前后顺序接起来看更清楚
        text = self.build_version_summary()
        QApplication.clipboard().setText(text)
        self.btn_copy_version.setText("已复制")
        self.copy_timer.start()
        self.versionInfoCopied.emit(text)
        return text

    def _reset_copy_feedback(self) -> None:
        self.btn_copy_version.setText(self.btn_copy_version._base_text)

    # 检查更新接线

    def _on_check_update(self):
        """转发到主窗口注入的回调；未注入时静默无操作。"""
        if self.on_check_update is not None:
            self.on_check_update()

    def set_checking(self, checking: bool):
        """检查中禁用按钮并写状态文案，防止重复点击发起并发检查。"""
        self.btn_check_update.setEnabled(not checking)
        if checking:
            self.update_status.setText("正在检查更新…")

    def show_check_result(self, text: str, kind: str = "info"):
        """回写检查结果文案；保持中性文本色，不覆盖用户自选主题色。"""
        self.update_status.setText(str(text))

    @property
    def version_text(self) -> str:
        return self._version_text
