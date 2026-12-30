# -*- coding: utf-8 -*-
"""组件画廊 Hub：一级导航「组件画廊」的内嵌 Pivot 容器。"""

from qfluentwidgets import FluentIcon, setCustomStyleSheet

from core.design_tokens import UI_V2
from windows.pivot_page import PivotPage
from windows.component_gallery.cards import LazyTab, SIZE, SPACE, TYPE


class ComponentGalleryHub(PivotPage):
    """组件画廊：样式与令牌、图标库、qfw 组件、自定义控件四个分类页，按需懒构建。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("componentGalleryHub")

        # 构建器内部延迟 import 重目录模块，进入一级页时只装配当前显示的页签
        self.tokens_page = LazyTab(self._build_tokens, self, "galleryTokensPage")
        self.icon_page = LazyTab(self._build_icons, self, "galleryIconsPage")
        self.qfw_page = LazyTab(self._build_qfw, self, "galleryQfwPage")
        self.custom_page = LazyTab(self._build_custom, self, "galleryCustomPage")

        self.addPage(self.tokens_page, "样式与令牌", FluentIcon.PALETTE)
        self.addPage(self.icon_page, "图标库", FluentIcon.BRUSH)
        self.addPage(self.qfw_page, "qfw 组件", FluentIcon.VIEW)
        self.addPage(self.custom_page, "自定义控件", FluentIcon.DEVELOPER_TOOLS)
        self._style_tabs()

    def _style_tabs(self):
        # 画廊页签与右侧弹出按钮等高，滚动区为窄窗口预留横向滚动条。
        height = SIZE["control"]
        self.pivot_row.setContentsMargins(SPACE["sm"], SPACE["sm"], SPACE["lg"], 0)
        self._pivot_scroll.setFixedHeight(height + UI_V2["base"])
        self.btn_popout.setFixedSize(height, height)
        self.pivot.setItemFontSize(TYPE["body"]["size"])
        self.pivot.setIndicatorLength(SIZE["chip"])
        style = (
            f"PivotItem {{ padding: 0 {SPACE['sm']}px; }}"
            f"PivotItem[isSelected=true] {{ font-weight: {TYPE['number']['weight']}; }}")
        for item in self.pivot.items.values():
            setCustomStyleSheet(item, style, style)
            item.setFixedHeight(height)
        self.pivot.setFixedHeight(height)
        self.pivot.setFixedWidth(self.pivot.sizeHint().width())

    @staticmethod
    def _build_tokens(parent):
        from windows.component_gallery.styles_tab import build_styles_page
        return build_styles_page(parent)

    @staticmethod
    def _build_icons(parent):
        from windows.component_gallery.qfw_catalog import build_icon_page
        return build_icon_page(parent)

    @staticmethod
    def _build_qfw(parent):
        from windows.component_gallery.cards import CatalogTab
        from windows.component_gallery.qfw_catalog import build_qfw_groups
        return CatalogTab(build_qfw_groups(), parent)

    @staticmethod
    def _build_custom(parent):
        from windows.component_gallery.cards import CatalogTab
        from windows.component_gallery.custom_catalog import build_custom_groups
        return CatalogTab(build_custom_groups(), parent)
