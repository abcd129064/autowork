# -*- coding: utf-8 -*-
"""跑视频筛选工具栏构建与筛选条件逻辑（统一 make_flow_toolbar，is_tight=True）。"""

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QCompleter

from qfluentwidgets import (Action, CaptionLabel, ComboBox, DropDownPushButton,
                            EditableComboBox, FluentIcon, PushButton,
                            PrimaryPushButton, RoundMenu, SearchLineEdit,
                            ToolButton, CalendarPicker)

from core.design_tokens import UI_V2
from core.flow_widgets import make_flow_toolbar
from windows.run_video.common import YesNoSegment
from windows.run_video.motion import menu_ani_type
from windows.run_video.records.query_state import current_filters, date_range
from windows.run_video.records.view_parts import update_card_selection

_COMPACT_COMBO_W = 104
_REPRO_SEG_W = 144
_TOOLBAR_MAX_H = 132


def _lock(w, width=None):
    if width is not None:
        w.setFixedWidth(int(width))
    w.setFixedHeight(int(UI_V2["size"]["control"]))
    return w


def _labeled_group(parent, text: str, ctl):
    """把 CaptionLabel 与控件绑成一个整体小组件再进 FlowLayout。

    原因：FlowLayout 按 item.sizeHint 分行，裸 CaptionLabel 单独进 FlowLayout 会被
    行高压缩成半截文字并叠到下一行控件上；成组后由组内 QHBoxLayout 垂直居中对齐。
    """
    from PySide6.QtWidgets import QHBoxLayout, QWidget, QSizePolicy, QLayout
    box = QWidget(parent)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(UI_V2["space"]["2xs"])  # 4
    lay.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
    lbl = CaptionLabel(text, box)
    h = int(UI_V2["size"]["control"])
    lbl.setFixedHeight(h)
    lbl.setFixedWidth(max(lbl.sizeHint().width(), lbl.minimumSizeHint().width()))
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    lay.addWidget(lbl)
    lay.addWidget(ctl)
    # 锁定组容器最小宽，保证外层 FlowLayout 给足 label+控件宽度不互相挤压
    box.setMinimumWidth(lbl.minimumWidth() + UI_V2["space"]["2xs"] + ctl.sizeHint().width())
    return box


def build_filter_bar(page, parent) -> None:
    """构建筛选与动作控件并挂到 page 同名属性（保持外部/测试属性契约）。"""
    from database import ledger_db
    from PySide6.QtWidgets import QWidget
    scroll, widget, toolbar = make_flow_toolbar(
        parent, max_height=_TOOLBAR_MAX_H, is_tight=True)
    toolbar.setHorizontalSpacing(UI_V2["space"]["sm"])  # 12 组间距
    toolbar.setVerticalSpacing(UI_V2["space"]["xs"])    # 8 行间距
    toolbar.setContentsMargins(0, UI_V2["space"]["2xs"], 0, UI_V2["space"]["2xs"])
    sz = UI_V2["size"]
    narrow, step, min_w = int(sz["field_narrow"]), int(sz["step_btn"]), int(sz["button_min_w"])
    h = int(sz["control"])

    def add_group(text, ctl):
        toolbar.addWidget(_labeled_group(widget, text, ctl))

    page._date_mode_combo = _lock(ComboBox(widget), _COMPACT_COMBO_W)
    page._date_mode_combo.addItems(["全部", "今天", "近7天", "近30天", "本月", "自定义"])
    page._date_mode_combo.setCurrentIndex(1)
    page._date_mode_combo.currentIndexChanged.connect(lambda _i: page._on_date_mode_changed())
    add_group("日期", page._date_mode_combo)

    # 基准日期日历 + 步进按钮成一组；结束日期保持裸控件直接进 FlowLayout 保证 _date_to.isHidden 语义不变
    date_base_box = QWidget(widget)
    from PySide6.QtWidgets import QHBoxLayout
    db_lay = QHBoxLayout(date_base_box)
    db_lay.setContentsMargins(0, 0, 0, 0)
    db_lay.setSpacing(UI_V2["space"]["2xs"])
    for attr, w, tip in (
            ("_date_from", CalendarPicker(widget), ""),
            ("_date_prev", ToolButton(FluentIcon.LEFT_ARROW, widget), "前一天"),
            ("_date_next", ToolButton(FluentIcon.RIGHT_ARROW, widget), "后一天")):
        obj = w
        obj.setFixedHeight(h)
        if isinstance(obj, CalendarPicker):
            obj.setMinimumWidth(narrow)
            obj.setDate(QDate.currentDate())
            obj.dateChanged.connect(lambda _d: page._on_filter_changed())
        else:
            obj.setFixedSize(step, step)
            obj.setToolTip(tip)
            obj.clicked.connect(lambda _=False, d=(1 if attr == "_date_next" else -1): page._step_base_date(d))
        setattr(page, attr, obj)
        db_lay.addWidget(obj)
    toolbar.addWidget(date_base_box)

    page._date_to = CalendarPicker(widget)
    page._date_to.setFixedHeight(h)
    page._date_to.setMinimumWidth(narrow)
    page._date_to.setDate(QDate.currentDate())
    page._date_to.dateChanged.connect(lambda _d: page._on_filter_changed())
    page._date_to.setVisible(False)
    toolbar.addWidget(page._date_to)

    page._cat_combo = _lock(ComboBox(widget), _COMPACT_COMBO_W)
    page._cat_combo.addItem("全部分类")
    page._cat_combo.addItems(ledger_db.CATEGORIES)
    page._cat_combo.currentIndexChanged.connect(lambda _i: page._on_cat_changed())
    add_group("分类", page._cat_combo)

    page._kind_combo = _lock(EditableComboBox(widget), narrow)
    page._kind_combo.addItem("全部类别")
    page._kind_combo.setCurrentIndex(0)
    page._kind_combo.currentIndexChanged.connect(lambda _i: page._on_kind_index_changed())
    page._kind_combo.textEdited.connect(page._on_search_input)
    add_group("类别", page._kind_combo)

    page._signer_combo = _lock(ComboBox(widget), _COMPACT_COMBO_W)
    page._signer_combo.addItem("全部署名")
    page._signer_combo.currentIndexChanged.connect(lambda _i: page._on_filter_changed())
    add_group("署名", page._signer_combo)

    page._repro_seg = _lock(YesNoSegment("", widget, include_all=True), _REPRO_SEG_W)
    page._repro_seg.setToolTip("复现")
    page._repro_seg.currentItemChanged.connect(lambda _k: page._on_filter_changed())
    add_group("复现", page._repro_seg)

    page._search_edit = _lock(SearchLineEdit(widget), narrow)
    page._search_edit.setPlaceholderText("搜索")
    page._search_edit.textChanged.connect(page._on_search_input)
    toolbar.addWidget(page._search_edit)

    # 动作组作为一个流式单元整体换行，避免部分按钮落单错位
    actions_box = QWidget(widget)
    a_lay = QHBoxLayout(actions_box)
    a_lay.setContentsMargins(0, 0, 0, 0)
    a_lay.setSpacing(UI_V2["space"]["xs"])  # 8
    page._btn_add = _lock(PrimaryPushButton(FluentIcon.ADD, "新增", actions_box))
    page._btn_add.setMinimumWidth(min_w)
    page._btn_add.setToolTip("新增跑视频记录")
    page._btn_add.clicked.connect(page._on_add)
    a_lay.addWidget(page._btn_add)

    _build_stats_dropdown(page, actions_box)
    a_lay.addWidget(page._stats_menu_btn)

    for attr, icon, text, tip, slot in (
            ("_btn_export", FluentIcon.DOWNLOAD, "导出", "按分类分 sheet 导出全部记录", page._on_export),
            ("_btn_refresh", FluentIcon.SYNC, "刷新", "重新查询数据库", page._on_refresh)):
        btn = _lock(PushButton(icon, text, actions_box))
        btn.setMinimumWidth(min_w)
        btn.setToolTip(tip)
        btn.clicked.connect(slot)
        setattr(page, attr, btn)
        a_lay.addWidget(btn)
    toolbar.addWidget(actions_box)
    page._toolbar_scroll = scroll


def _build_stats_dropdown(page, parent):
    """「统计 ▾」下拉：原 _btn_stats / _btn_stats_chart 保留为菜单 Action（支持 setEnabled）。"""
    btn = _lock(DropDownPushButton(FluentIcon.PIE_SINGLE, "统计", parent))
    btn.setMinimumWidth(int(UI_V2["size"]["button_min_w"]))
    menu = RoundMenu(parent=btn)
    act_stats, act_chart = Action("署名统计", menu), Action("统计图表", menu)
    act_stats.setToolTip("按署名汇总四分类计数")
    act_chart.setToolTip("在浏览器打开自助分析")
    act_stats.triggered.connect(lambda _=False: page._on_show_stats())
    act_chart.triggered.connect(lambda _=False: page._on_open_stats_chart())
    menu.addAction(act_stats)
    menu.addAction(act_chart)

    def _menu_exec(pos, ani=True, aniType=None, _m=menu):
        RoundMenu.exec(_m, pos, ani=True, aniType=menu_ani_type("video"))
    menu.exec = _menu_exec
    btn.setMenu(menu)
    page._stats_menu_btn, page._stats_menu = btn, menu
    page._btn_stats, page._btn_stats_chart = act_stats, act_chart


class FilterLogicMixin:
    """筛选信号、候选联动与统一清筛选预设（合并旧代码 3 份重复重置实现）。"""

    def _current_filters(self) -> dict:
        df, dt = self._date_range()
        return current_filters(
            self._cat_combo.currentText(), self._kind_combo.currentText(),
            self._signer_combo.currentText(), self._search_edit.text(),
            df, dt, self._repro_seg.value())

    def _date_range(self) -> tuple:
        return date_range(self._date_mode_combo.currentText(),
                          self._date_from.date.toPython(), self._date_to.date.toPython())

    def _on_date_mode_changed(self):
        self._date_to.setVisible(self._date_mode_combo.currentText() == "自定义")
        self._toolbar_scroll.refreshHeight()
        self._on_filter_changed()

    def _step_base_date(self, delta_days: int):
        self._date_from.setDate(self._date_from.date.addDays(delta_days))

    def _on_search_input(self, _text):
        if not self._resetting_filters:
            self._search_timer.start()

    def _on_kind_index_changed(self):
        if not self._resetting_filters and not self._search_timer.isActive():
            self._on_filter_changed()

    def _on_filter_changed(self):
        if self._resetting_filters:
            return
        self._page_no = 1
        update_card_selection(self)
        self._load()

    def _on_category_card_clicked(self, category: str):
        idx = self._cat_combo.findText(category)
        if idx >= 0:
            self._cat_combo.setCurrentIndex(0 if self._cat_combo.currentIndex() == idx else idx)

    def _on_cat_changed(self):
        if self._resetting_filters:
            return
        # 切分类先归位类别筛选，防残留不属于新分类的旧类别导致查询必空
        self._set_kind_combo("", [])
        cat = self._cat_combo.currentText().strip()
        self._load_kind_options("" if cat == "全部分类" else cat)

    def _set_kind_combo(self, text: str, options: list):
        w = self._kind_combo
        w.blockSignals(True)
        w.clear()
        w.addItem("全部类别")
        w.addItems(list(options or ()))
        if text and text != "全部类别":
            w.setText(text)
        else:
            w.setCurrentIndex(0)
        w.blockSignals(False)
        try:
            w.setCompleter(QCompleter(["全部类别"] + list(options or ()), w))
        except Exception:
            pass

    def _load_kind_options(self, category: str):
        self._controller.load_kind_options(category)

    def _on_candidates_ready(self, cands, category):
        cur_cat = self._cat_combo.currentText().strip()
        cur_cat = "" if cur_cat == "全部分类" else cur_cat
        if str(category or "").strip() != cur_cat:
            return
        cur = self._kind_combo.currentText().strip()
        self._set_kind_combo(cur if cur != "全部类别" else "", list(cands or ()))
        if not self._resetting_filters:
            self._on_filter_changed()

    def _on_total_card_clicked(self):
        self._apply_filter_preset("全部")

    def _apply_filter_preset(self, date_mode: str) -> None:
        """统一清筛选：屏蔽子控件回调期间重置全部筛选，最后合并成一次 _load。"""
        mode_idx = max(0, self._date_mode_combo.findText(date_mode))
        widgets = (self._date_mode_combo, self._date_from, self._date_to,
                   self._cat_combo, self._kind_combo, self._signer_combo,
                   self._search_edit, self._repro_seg)
        self._resetting_filters = True
        self._search_timer.stop()
        for w in widgets:
            w.blockSignals(True)
        try:
            today = QDate.currentDate()
            self._date_mode_combo.setCurrentIndex(mode_idx)
            for d in (self._date_from, self._date_to):
                d.setDate(today)
            self._date_to.setVisible(False)
            for cb in (self._cat_combo, self._signer_combo):
                cb.setCurrentIndex(0)
            self._search_edit.clear()
            self._repro_seg.setValue("")
            self._kind_combo.clear()
            self._kind_combo.addItem("全部类别")
            self._kind_combo.setCurrentIndex(0)
            # 同步刷新空分类的类别候选列表，但回调因守卫只填下拉不重查
            self._controller.load_kind_options("")
        finally:
            for w in widgets:
                w.blockSignals(False)
            self._resetting_filters = False
        self._toolbar_scroll.refreshHeight()
        self._on_filter_changed()
