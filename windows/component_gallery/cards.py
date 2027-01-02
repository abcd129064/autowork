# -*- coding: utf-8 -*-
"""画廊通用卡片、懒构建页签与可检索的目录容器。"""

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout,
                               QSizePolicy, QVBoxLayout, QWidget)
from qfluentwidgets import (AdaptiveFlowLayout, BodyLabel, CaptionLabel, ComboBox,
                            FluentIcon, SearchLineEdit, SimpleCardWidget,
                            SmoothScrollArea, TransparentToolButton, getFont,
                            isDarkTheme, qconfig, setCustomStyleSheet)

from core.design_tokens import FONT_WEIGHTS, UI_V2, ui_color, ui_hover_colors
from core.theme_qss import current_accent_hex
from core.utils import show_info_bar

SPACE = UI_V2["space"]
SIZE = UI_V2["size"]
TYPE = UI_V2["type"]
RADIUS = UI_V2["radius"]
CARD_WIDTH = 296
CARD_HEIGHT = 208


def entry(name, desc, factory, source="qfluentwidgets", width=CARD_WIDTH,
          height=CARD_HEIGHT, wide=False, show_desc=False):
    """构造一条目录项规格：factory(parent) 返回可直接交互的预览控件。"""
    return {
        "name": str(name),
        "desc": str(desc),
        "show_desc": bool(show_desc),
        "factory": factory,
        "source": str(source),
        "width": int(width),
        "height": int(height),
        "wide": bool(wide),
    }


def make_secondary_label(text, parent=None, px=TYPE["caption"]["size"]):
    """浅色卡面上用正文灰，深色卡面上用次级灰。"""
    label = CaptionLabel(text, parent)
    label.setFont(getFont(px))
    label.setTextColor(ui_color("body"), ui_color("secondary", True))
    return label


def section_title(text, parent):
    spec = TYPE["title"]
    label = BodyLabel(text, parent)
    label.setFont(getFont(spec["size"], QFont.Weight(spec["weight"])))
    label.setMinimumHeight(spec["line"])
    return label


def gallery_grid(min_width):
    """同组平分可用宽度，过滤掉的项不占列。"""
    flow = AdaptiveFlowLayout(isTight=True)
    flow.setWidgetMinimumWidth(min_width)
    flow.setHorizontalSpacing(SPACE["sm"])
    flow.setVerticalSpacing(SPACE["sm"])
    flow.setContentsMargins(0, 0, 0, 0)
    return flow


def button_height_qss(selector):
    # 主窗口的 QPushButton 设了最小内容高度，Qt 会额外加上边框和上下留白。
    inner = SIZE["control"] - UI_V2["line"]["width"] * 2
    return f"{selector} {{ min-height: {inner}px; padding-top: 0; padding-bottom: 0; }}"


def search_bar(parent, placeholder, category=None):
    """图标库和两类组件共用搜索栏，结果数靠右。"""
    bar = QHBoxLayout()
    bar.setContentsMargins(SPACE["lg"], SPACE["md"], SPACE["lg"], SPACE["xs"])
    bar.setSpacing(SPACE["sm"])
    if category is not None:
        category.setFixedSize(SIZE["field_mid"], SIZE["control"])
        style = button_height_qss("ComboBox")
        setCustomStyleSheet(category, style, style)
        bar.addWidget(category)
    search = SearchLineEdit(parent)
    search.setPlaceholderText(placeholder)
    search.setFixedSize(SIZE["date"], SIZE["control"])
    bar.addWidget(search)
    bar.addStretch(1)
    count = make_secondary_label("", parent)
    bar.addWidget(count)
    return bar, search, count


def copy_to_clipboard(text, anchor, title="复制成功"):
    """复制文本并弹窗口级提示；挂在 window() 上避免被卡片边界裁掉。"""
    QApplication.clipboard().setText(str(text))
    win = anchor.window() if anchor is not None else None
    show_info_bar(f"{text} 已复制", "success", title=title, parent=win,
                  duration=1500)


class CopyTile(QAbstractButton):
    """图标或色样的整块复制按钮，支持 Tab 聚焦和空格触发。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._copy)

    def paintEvent(self, event):
        # 焦点描边与悬停底色独立，键盘浏览时也能看清当前项。
        dark = isDarkTheme()
        hover = ui_hover_colors(dark)
        active = self.underMouse() or self.isDown()
        background = hover["bg"] if active else ui_color("card" if dark else "control", dark)
        border = hover["line"] if active else ui_color("line", dark)
        if self.hasFocus():
            border = current_accent_hex()

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            line = UI_V2["line"]["width"]
            painter.setPen(QPen(QColor(border), line))
            painter.setBrush(QColor(background))
            radius = RADIUS["card"]
            painter.drawRoundedRect(self.rect().adjusted(line, line, -line, -line), radius, radius)

    def _copy(self):
        copy_to_clipboard(self.copy_text, self)


class ComponentCard(SimpleCardWidget):
    """组件名称、来源与必要说明在上，实物预览占满余下空间。"""

    def __init__(self, spec, category="", parent=None):
        super().__init__(parent)
        self.spec = spec
        self.category = category
        self.entry_name = spec["name"]
        self.setBorderRadius(RADIUS["card"])
        box = QVBoxLayout(self)
        pad = SPACE["md"]
        box.setContentsMargins(pad, SPACE["sm"], pad, pad)
        box.setSpacing(SPACE["2xs"])

        # 标题留出复制按钮的位置，列宽变化时按实际字宽重新省略。
        head = QHBoxLayout()
        head.setSpacing(SPACE["xs"])
        self.name_label = BodyLabel(self.entry_name, self)
        self.name_label.setFont(getFont(TYPE["body"]["size"], QFont.Weight(FONT_WEIGHTS["semibold"])))
        self.name_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        head.addWidget(self.name_label, 1)
        btn = TransparentToolButton(FluentIcon.COPY, self)
        btn.setFixedSize(SIZE["icon"], SIZE["icon"])
        btn.setIconSize(QSize(SPACE["md"], SPACE["md"]))
        btn.setAccessibleName("复制 " + self.entry_name)
        btn.setToolTip("复制组件名")
        btn.clicked.connect(self._copy)
        head.addWidget(btn)
        box.addLayout(head)

        # qfw 组件在分组标题处统一标明来源，自研组件逐项列出模块。
        if spec["source"] != "qfluentwidgets":
            box.addWidget(make_secondary_label(spec["source"], self))
        self.desc_label = None
        if spec.get("show_desc") and spec["desc"]:
            self.desc_label = make_secondary_label(spec["desc"], self)
            self.desc_label.setWordWrap(True)
            self.desc_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            line = max(TYPE["caption"]["line"], self.desc_label.fontMetrics().lineSpacing())
            desc_width = spec["width"] - pad * 2
            fits = self.desc_label.fontMetrics().horizontalAdvance(spec["desc"]) <= desc_width
            self.desc_label.setFixedHeight(line if spec["wide"] and fits else line * 2)
            box.addWidget(self.desc_label)
            box.addSpacing(SPACE["2xs"])

        # 交互示例使用真实控件。表格和设置行直接铺开，普通控件在预览区居中。
        preview = QFrame(self)
        layout = QHBoxLayout(preview)
        self.preview_widget = spec["factory"](preview)
        if spec["wide"]:
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.preview_widget, 0, Qt.AlignTop)
        else:
            preview.setObjectName("galleryPreview")
            gap = SPACE["xs"]
            layout.setContentsMargins(SPACE["2xs"], gap, SPACE["2xs"], gap)
            layout.addWidget(self.preview_widget, 0, Qt.AlignCenter)
        box.addWidget(preview, 1)
        self.setMinimumWidth(max(spec["width"], box.minimumSize().width()))
        self.setFixedHeight(max(spec["height"], box.sizeHint().height(), box.minimumSize().height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        metrics = self.name_label.fontMetrics()
        shown = metrics.elidedText(self.entry_name, Qt.ElideRight, self.name_label.width())
        self.name_label.setText(shown)
        self.name_label.setToolTip(self.entry_name if shown != self.entry_name else "")

    def _copy(self):
        copy_to_clipboard(self.spec.get("copy_text", self.entry_name), self)


class LazyTab(QWidget):
    """首次显示才执行 builder 的子页壳，避免一次建全所有重目录。"""

    def __init__(self, builder, parent=None, object_name=""):
        super().__init__(parent)
        if object_name:
            self.setObjectName(object_name)
        self._builder = builder
        self._built = False
        self.content = None
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(0)

    @property
    def built(self):
        return self._built

    def ensure_built(self):
        """幂等构建内部页内容并返回该控件。"""
        if not self._built:
            self._built = True
            self.content = self._builder(self)
            self._box.addWidget(self.content)
        return self.content

    def showEvent(self, event):
        self.ensure_built()
        super().showEvent(event)


class CatalogTab(QWidget):
    """按分类和关键词过滤，组内卡片随窗口宽度换列。"""

    def __init__(self, groups, parent=None):
        super().__init__(parent)
        self._groups = list(groups)
        self._sections = []
        self.cards = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.category_combo = ComboBox(self)
        self.category_combo.addItem("全部类别", userData="")
        for group in self._groups:
            self.category_combo.addItem(group["title"], userData=group["key"])
        bar, self.search_edit, self.count_label = search_bar(
            self, "搜索名称或用途", self.category_combo)
        self.category_combo.currentIndexChanged.connect(self._refilter)
        self.search_edit.textChanged.connect(self._refilter)
        root.addLayout(bar)

        self.scroll = SmoothScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.enableTransparentBackground()
        self.container = QWidget()
        self.container.setObjectName("galleryCatalog")
        self._vbox = QVBoxLayout(self.container)
        self._vbox.setContentsMargins(SPACE["lg"], SPACE["xs"], SPACE["lg"], SPACE["lg"])
        self._vbox.setSpacing(SPACE["lg"])
        self._update_previews()
        qconfig.themeChanged.connect(self._update_previews)

        for group in self._groups:
            self._add_group(group)

        self.empty_label = BodyLabel("没有匹配的组件", self.container)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setContentsMargins(0, SPACE["lg"], 0, 0)
        self.empty_label.hide()
        self._vbox.addWidget(self.empty_label)
        self._vbox.addStretch(1)

        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)
        self._refilter()

    def _update_previews(self):
        # 只给预览底板着色，示例内部仍由 Fluent 控件处理主题切换。
        color = ui_color("card", isDarkTheme())
        self.container.setStyleSheet(
            "QWidget#galleryCatalog { background: transparent; }"
            f"QFrame#galleryPreview {{ background: {color}; border-radius: {RADIUS['control']}px; }}")

    def _add_group(self, group):
        section = QWidget(self.container)
        box = QVBoxLayout(section)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(SPACE["sm"])
        header = QHBoxLayout()
        header.setSpacing(SPACE["sm"])
        header.addWidget(section_title(group["title"], section))
        header.addStretch(1)
        if all(spec["source"] == "qfluentwidgets" for spec in group["entries"]):
            header.addWidget(make_secondary_label("qfluentwidgets", section))
        box.addLayout(header)

        # 按本组最宽的预览件决定列数，窄窗口下表格和设置卡能独占一行。
        items = []
        heights = {}
        for spec in group["entries"]:
            card = ComponentCard(spec, category=group["key"], parent=section)
            heights[spec["height"]] = max(heights.get(spec["height"], 0), card.height())
            items.append((card, spec))
            self.cards.append(card)
        width = max((card.minimumWidth() for card, _ in items), default=CARD_WIDTH)
        flow = gallery_grid(width)
        # 同档卡片按内容最高的一项对齐，表格行数不同也能保持底边齐平。
        for card, spec in items:
            card.setFixedHeight(heights[spec["height"]])
            flow.addWidget(card)
        box.addLayout(flow)
        self._sections.append({
            "group": group, "widget": section, "flow": flow, "items": items,
        })
        self._vbox.addWidget(section)

    def showEvent(self, event):
        super().showEvent(event)
        self._relayout()

    def _relayout(self):
        # 紧凑流式布局会跳过不可见的卡片。后台页签改变宽度后，重新显示时要重算组高。
        for sec in self._sections:
            widget = sec["widget"]
            if widget.isHidden():
                continue
            sec["flow"].invalidate()
            widget.layout().invalidate()
            widget.layout().activate()
            widget.updateGeometry()
        self._vbox.invalidate()

    def set_filter(self, keyword="", category=None):
        """外部设置过滤条件并立即刷新，返回匹配条数（测试与联动入口共用）。"""
        idx = 0
        if category:
            for i in range(self.category_combo.count()):
                if self.category_combo.itemData(i) == category:
                    idx = i
                    break
        if self.category_combo.currentIndex() != idx:
            self.category_combo.setCurrentIndex(idx)
        if self.search_edit.text() != str(keyword or ""):
            self.search_edit.setText(str(keyword or ""))
        return self._refilter()

    def _refilter(self):
        kw = self.search_edit.text().strip().lower()
        cat_key = self.category_combo.currentData() or ""
        total = len(self.cards)
        shown = 0
        for sec in self._sections:
            in_cat = (not cat_key) or sec["group"]["key"] == cat_key
            sec_shown = 0
            if in_cat:
                hay_group = sec["group"]["title"].lower()
                for card, spec in sec["items"]:
                    hay = (spec["name"] + " " + spec["desc"] + " "
                           + spec["source"] + " " + hay_group).lower()
                    ok = (not kw) or kw in hay
                    card.setVisible(ok)
                    if ok:
                        sec_shown += 1
            sec["widget"].setVisible(sec_shown > 0)
            shown += sec_shown

        self._relayout()
        self.scroll.verticalScrollBar().setValue(0)
        self.empty_label.setVisible(shown == 0)
        if shown == total and not kw and not cat_key:
            self.count_label.setText(f"共 {total} 项组件")
        else:
            self.count_label.setText(f"匹配 {shown} / {total} 项组件")
        return shown
