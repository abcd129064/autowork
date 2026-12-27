# -*- coding: utf-8 -*-
"""画廊通用卡片、懒构建页签与可检索的目录容器。"""

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QApplication)
from qfluentwidgets import (CardWidget, StrongBodyLabel, CaptionLabel,
                            ToolButton, ComboBox, SearchLineEdit, SmoothScrollArea,
                            FluentIcon, getFont, BodyLabel)

from core.theme_qss import set_transparent_bg
from core.utils import show_info_bar

CARD_WIDTH = 296
CARD_HEIGHT = 208

_SECONDARY_LIGHT = QColor(0, 0, 0, 170)
_SECONDARY_DARK = QColor(255, 255, 255, 170)


def entry(name, desc, factory, source="qfluentwidgets", width=CARD_WIDTH,
          height=CARD_HEIGHT, wide=False):
    """构造一条目录项规格：factory(parent) 返回可直接交互的预览控件。"""
    return {
        "name": str(name),
        "desc": str(desc),
        "factory": factory,
        "source": str(source),
        "width": int(width),
        "height": int(height),
        "wide": bool(wide),
    }


def make_secondary_label(text, parent=None, px=12):
    """次级灰说明标签：双槽颜色跟随深浅主题，不写内联 color 盖掉主题色。"""
    lbl = CaptionLabel(text, parent)
    lbl.setFont(getFont(px))
    lbl.setTextColor(_SECONDARY_LIGHT, _SECONDARY_DARK)
    return lbl


def copy_to_clipboard(text, anchor, title="复制成功"):
    """复制文本并弹窗口级提示；挂在 window() 上避免被卡片边界裁掉。"""
    QApplication.clipboard().setText(str(text))
    win = anchor.window() if anchor is not None else None
    show_info_bar(f"{text} 已复制", "success", title=title, parent=win,
                  duration=1500)


class ComponentCard(CardWidget):
    """单张组件展示卡：名称、来源、用途说明与居中实时预览。"""

    def __init__(self, spec, category="", parent=None):
        super().__init__(parent)
        self.spec = spec
        self.category = category
        self.entry_name = spec["name"]

        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(4)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        name = spec["name"]
        avail = spec["width"] - 64
        shown = QFontMetrics(QApplication.font()).elidedText(
            name, Qt.TextElideMode.ElideRight, avail)
        self.name_label = StrongBodyLabel(shown, self)
        if shown != name:
            self.name_label.setToolTip(name)
        head.addWidget(self.name_label, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)

        copy_text = spec.get("copy_text", name)
        btn = ToolButton(FluentIcon.COPY, self)
        btn.setFixedSize(26, 26)
        btn.setIconSize(QSize(14, 14))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("点击复制组件名称")
        btn.clicked.connect(
            lambda _=False, t=copy_text, self_ref=self: copy_to_clipboard(
                t, self_ref))
        head.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(head)

        src = make_secondary_label(spec["source"], self, px=11)
        src.setFixedHeight(16)
        box.addWidget(src)

        self.desc_label = make_secondary_label(spec["desc"], self, px=12)
        self.desc_label.setWordWrap(True)
        self.desc_label.setFixedHeight(34)
        box.addWidget(self.desc_label)

        preview_host = QWidget(self)
        p_lay = QHBoxLayout(preview_host)
        p_lay.setContentsMargins(2, 4, 2, 2)
        p_lay.setSpacing(8)
        w = spec["factory"](preview_host)
        self.preview_widget = w
        if spec.get("wide"):
            p_lay.addWidget(w, 1)
        else:
            p_lay.addStretch(1)
            p_lay.addWidget(w, 0, Qt.AlignmentFlag.AlignHCenter)
            p_lay.addStretch(1)
        box.addWidget(preview_host, 1)

        # 高度按真实预览件的尺寸提示兜底，避免表单卡、表格或内嵌 Pivot 被声明高度压扁
        lay_h = box.sizeHint().height()
        min_h = box.minimumSize().height()
        self.setFixedSize(spec["width"], max(spec["height"], lay_h, min_h))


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
    """带类别下拉与关键词搜索的分组组件墙：每组一张卡，组内流式排列。"""

    def __init__(self, groups, parent=None):
        super().__init__(parent)
        self._groups = list(groups)
        self._sections = []
        self.cards = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        bar = QHBoxLayout()
        bar.setContentsMargins(24, 14, 24, 6)
        bar.setSpacing(8)
        self.count_label = CaptionLabel("", self)
        bar.addWidget(self.count_label)
        bar.addStretch(1)

        self.category_combo = ComboBox(self)
        self.category_combo.setFixedWidth(156)
        self.category_combo.addItem("全部类别", userData="")
        for g in self._groups:
            self.category_combo.addItem(g["title"], userData=g["key"])
        self.category_combo.currentIndexChanged.connect(
            lambda *_: self._refilter())
        bar.addWidget(self.category_combo)

        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("搜索名称或用途")
        self.search_edit.setFixedWidth(220)
        self.search_edit.textChanged.connect(self._refilter)
        bar.addWidget(self.search_edit)
        root.addLayout(bar)

        self.scroll = SmoothScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.enableTransparentBackground()
        self.container = QWidget()
        set_transparent_bg(self.container)
        self._vbox = QVBoxLayout(self.container)
        self._vbox.setContentsMargins(24, 8, 24, 20)
        self._vbox.setSpacing(12)

        for g in self._groups:
            card = CardWidget(self.container)
            box = QVBoxLayout(card)
            box.setContentsMargins(16, 14, 16, 14)
            box.setSpacing(8)
            box.addWidget(StrongBodyLabel(g["title"], card))
            if g.get("desc"):
                gd = make_secondary_label(g["desc"], card, px=12)
                gd.setWordWrap(True)
                box.addWidget(gd)
            flow = self._make_flow()
            box.addLayout(flow)
            items = []
            for spec in g["entries"]:
                c = ComponentCard(spec, category=g["key"], parent=card)
                flow.addWidget(c)
                items.append((c, spec))
                self.cards.append(c)
            self._sections.append({
                "group": g, "widget": card, "flow": flow, "items": items,
            })
            self._vbox.addWidget(card)

        self.empty_label = BodyLabel(
            "没有匹配的组件，请调整关键词或类别", self.container)
        self.empty_label.setContentsMargins(8, 24, 8, 8)
        self.empty_label.hide()
        self._vbox.addWidget(self.empty_label)
        self._vbox.addStretch(1)

        self.scroll.setWidget(self.container)
        root.addWidget(self.scroll, 1)
        self._refilter()

    @staticmethod
    def _make_flow():
        from qfluentwidgets.components.layout.flow_layout import FlowLayout
        flow = FlowLayout()
        flow.setSpacing(10)
        flow.setContentsMargins(0, 4, 0, 0)
        return flow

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
            if sec_shown > 0:
                # FlowLayout 只在条目增删时自动重排，切可见性后必须手动失效并重算组卡高度
                sec["flow"].invalidate()
                sec["widget"].layout().invalidate()
                sec["widget"].layout().activate()
                sec["widget"].updateGeometry()
            shown += sec_shown

        self.container.layout().invalidate()
        self.empty_label.setVisible(shown == 0)
        if shown == total and not kw and not cat_key:
            self.count_label.setText(f"共 {total} 项组件")
        else:
            self.count_label.setText(f"匹配 {shown} / {total} 项组件")
        return shown
