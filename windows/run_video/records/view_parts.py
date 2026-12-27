# -*- coding: utf-8 -*-
"""跑视频记录页纯展示部件：指标卡构建/选中态与四态占位面板（零 cellWidget）。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, PushButton,
                            isDarkTheme, setCustomStyleSheet)

from core.design_tokens import UI_V2, ui_color
from core.theme_qss import current_accent_hex

_CARD_SPECS = (("total", "总记录"), ("问题", "问题"), ("未复现", "未复现"),
               ("精度", "精度"), ("使用", "使用"))


def build_stats_cards(page, parent, root_layout) -> None:
    """构建 5 张等宽概览卡并挂到 page._cards / page._card_widgets。"""
    s, sz = UI_V2["space"], UI_V2["size"]
    row = QHBoxLayout()
    row.setSpacing(s["sm"])
    page._cards, page._card_widgets = {}, {}
    for key, title in _CARD_SPECS:
        card = CardWidget(parent)
        card.setFixedHeight(int(sz["overview_card"]))
        vbox = QVBoxLayout(card)
        vbox.setContentsMargins(s["md"], s["xs"], s["md"], s["xs"])
        vbox.setSpacing(s["2xs"])
        vbox.addWidget(CaptionLabel(title, card))
        vbox.addStretch(1)
        num = QLabel("0", card)
        font = QFont()
        font.setPixelSize(UI_V2["type"]["number"]["size"])
        font.setWeight(QFont.Weight.DemiBold)  # 600
        num.setFont(font)
        vbox.addWidget(num)
        row.addWidget(card, 1)
        page._cards[key], page._card_widgets[key] = num, card
        card.setCursor(Qt.CursorShape.PointingHandCursor)
        if key == "total":
            card.setToolTip("全部记录合计，随日期范围联动")
            card.clicked.connect(page._on_total_card_clicked)
        else:
            card.setToolTip("该分类计数随日期范围联动")
            card.clicked.connect(lambda _=False, k=key: page._on_category_card_clicked(k))
    root_layout.addLayout(row)


def update_card_selection(page) -> None:
    """当前分类筛选命中的卡片给品牌色边框。"""
    if not hasattr(page, "_cat_combo"):
        return
    cur_cat = page._cat_combo.currentText().strip()
    accent, normal_line = current_accent_hex(), ui_color("line", isDarkTheme())
    r = UI_V2["radius"]["card"]
    from windows.run_video.common import _hex_rgba
    for key, card in page._card_widgets.items():
        active = key != "total" and key == cur_cat and cur_cat != "全部分类"
        bg_css = (" background-color: %s;" % _hex_rgba(accent, 22)) if active else ""
        qss = "CardWidget { border: 1px solid %s; border-radius: %dpx;%s }" % (
            accent if active else normal_line, r, bg_css)
        try:
            setCustomStyleSheet(card, qss, qss)
        except Exception:
            pass


class RecordsStatePanel(QWidget):
    """空态 / 错误态占位面板；有旧数据行时绝不切入（保留用户正在看的表）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ledgerRecordsStatePanel")
        # 裸 QWidget 子类需显式开启 WA_StyledBackground 才会由 QSS 绘制自身背景与边框
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 与表格卡一致的 R8 细边框容器（仅作用于自身 objectName，不级联到内部按钮/标签）
        self.setStyleSheet(
            "#ledgerRecordsStatePanel { border: 1px solid %s; border-radius: %dpx;"
            " background-color: %s; }" % (
                ui_color("line", isDarkTheme()), UI_V2["radius"]["card"],
                ui_color("card", isDarkTheme())))
        s, sz = UI_V2["space"], UI_V2["size"]
        lay = QVBoxLayout(self)
        lay.setContentsMargins(s["lg"], s["lg"], s["lg"], s["lg"])
        lay.setSpacing(s["xs"])
        lay.addStretch(1)
        self.title = BodyLabel("", self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        self.desc = CaptionLabel("", self)
        self.desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.desc.setWordWrap(True)
        lay.addWidget(self.title)
        lay.addWidget(self.desc)
        row = QHBoxLayout()
        row.setSpacing(s["sm"])
        row.addStretch(1)
        self.btn_primary = PushButton("", self)
        self.btn_secondary = PushButton("", self)
        for b in (self.btn_primary, self.btn_secondary):
            b.setFixedHeight(int(sz["control"]))
            b.setMinimumWidth(int(sz["button_min_w"]))
        self.btn_primary.clicked.connect(lambda: self._fire("_on_primary"))
        self.btn_secondary.clicked.connect(lambda: self._fire("_on_secondary"))
        row.addWidget(self.btn_primary)
        row.addWidget(self.btn_secondary)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        self._on_primary = self._on_secondary = None
        self._set_actions_visible(False, False)

    def _set_actions_visible(self, primary, secondary):
        for b, vis in ((self.btn_primary, primary), (self.btn_secondary, secondary)):
            b.setVisible(bool(vis))
            b.setEnabled(bool(vis))

    def show_state(self, title, desc="", primary=None, secondary=None):
        self.title.setText(str(title or ""))
        self.desc.setText(str(desc or ""))
        self.desc.setVisible(bool(desc))
        self._on_primary = primary[1] if primary else None
        self._on_secondary = secondary[1] if secondary else None
        if primary:
            self.btn_primary.setText(primary[0])
        if secondary:
            self.btn_secondary.setText(secondary[0])
        self._set_actions_visible(primary, secondary)

    def _fire(self, attr):
        cb = getattr(self, attr, None)
        if callable(cb):
            cb()


def build_records_footer(page, parent, root_layout) -> None:
    """构建页脚：左「共 N 条」+ 列显隐按钮 + 后台任务提示，右侧数据源与翻页。"""
    from qfluentwidgets import FluentIcon, ToolButton
    s, h = UI_V2["space"], int(UI_V2["size"]["control"])
    bottom = QHBoxLayout()
    bottom.setSpacing(s["xs"])
    page._lbl_stats = CaptionLabel("", parent)
    page._btn_columns = ToolButton(FluentIcon.VIEW, parent)
    page._btn_columns.setFixedSize(h, h)
    page._btn_columns.clicked.connect(page._open_column_menu_from_button)
    page._lbl_task = CaptionLabel("", parent)
    page._lbl_task.setVisible(False)
    page._lbl_source = CaptionLabel("", parent)
    page._lbl_source.setToolTip("数据源与 MySQL 自动降级口径")
    for w in (page._lbl_stats, page._btn_columns, page._lbl_task):
        bottom.addWidget(w)
    bottom.addStretch(1)
    bottom.addWidget(page._lbl_source)
    page._btn_prev = ToolButton(FluentIcon.LEFT_ARROW, parent)
    page._btn_prev.setToolTip("上一页")
    page._btn_prev.clicked.connect(lambda _=False: page._step_page(-1))
    page._lbl_page = CaptionLabel("1/1", parent)
    page._btn_next = ToolButton(FluentIcon.RIGHT_ARROW, parent)
    page._btn_next.setToolTip("下一页")
    page._btn_next.clicked.connect(lambda _=False: page._step_page(1))
    for w in (page._btn_prev, page._lbl_page, page._btn_next):
        bottom.addWidget(w)
    root_layout.addLayout(bottom)


__all__ = ["RecordsStatePanel", "build_stats_cards", "update_card_selection",
           "build_records_footer"]
