# -*- coding: utf-8 -*-
"""球房管理页：复用球桌 listext 接口聚合球房档案，本地内存筛选分页。"""

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QHeaderView, QAbstractItemView,
    QTableWidgetItem, QFileDialog,
)
from qfluentwidgets import (
    SearchLineEdit, PushButton, ToolButton, FluentIcon, ComboBox, RoundMenu, Action,
    TransparentDropDownPushButton, CheckBox,
)

from core.flow_widgets import make_flow_toolbar
from core.perf import apply_table_smooth_mode
from core.utils import show_info_bar
from workers.table_worker import TableFetchWorker
from database.table_db import TEST_ROOM_NAMES, TUIDAN_STATUS, natural_sort_key
from windows.table_skeleton import TableSkeleton

from windows.management.common import (
    _FIXED_ROW_HEIGHT, _ReadOnlySelectDelegate, _SortableTableWidget,
    _copy_table_selection, _show_export_bar, _patch_menu_animation, write_rows_xlsx,
    _popup_ani_type,
)
from windows.batch_select import RowBatchController

# 球房档案列定义：创建时间不做，因为 billiardroom/list 要 token，listext 里的 createTime 是球桌安装时间
ROOM_COLUMNS = [
    ("roomCode", "球房号", 100),
    ("roomName", "球房名", 240),
    ("roomAddress", "地址", 380),
    ("roomCity", "地区（城市）", 120),
    ("sales", "销售", 130),
]

_CITY_ALL = "全部城市"
_SALES_ALL = "全部销售"

# 进程内共享缓存，让 Hub 与弹出面板切换时先看到上次的列表，再后台拉新数据；raw_rows 留着给筛选开关重聚合
_ROOM_CACHE = {"rooms": [], "raw_rows": [], "synced_at": ""}

# 过滤与搜索都匹配的列；接口那边 name/address 是分开参数，页面上合成一个关键词框更好用
_SEARCH_KEYS = ("roomCode", "roomName", "roomAddress")


def aggregate_rooms(rows, include_test: bool = True, include_tuidan: bool = True) -> list:
    """把 listext 球桌行按球房聚合去重，先按测试球房/退单开关筛掉不合条件的球桌。"""
    groups = {}
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        # 与球桌管理同口径：测试球房按 roomName 精确匹配，退单按 status='2' 排除
        rname = str(item.get("roomName") or "").strip()
        status = str(item.get("status") if item.get("status") is not None else "")
        if not include_test and rname in TEST_ROOM_NAMES:
            continue
        if not include_tuidan and status == TUIDAN_STATUS:
            continue
        rid = item.get("roomId")
        rcode = str(item.get("roomCode") or "").strip()
        # roomId 在 listext 里与 roomCode 一一对应，缺 roomId 时退回用球房号或球房名分组
        key = ("id", rid) if rid not in (None, "") else ("code", rcode or str(item.get("roomName") or ""))
        rec = groups.setdefault(key, {"roomCode": "", "roomName": "", "roomAddress": "",
                                      "roomCity": "", "sales": ""})
        # 同一球房各行的字段实测一致，但有的台子字段留空，挑每组首个非空值兜底
        for col in ("roomCode", "roomName", "roomAddress", "roomCity", "sales"):
            val = str(item.get(col) or "").strip()
            if val and not rec[col]:
                rec[col] = val
    result = list(groups.values())
    result.sort(key=lambda r: natural_sort_key(r["roomCode"]))
    return result


def filter_rooms(rooms, keyword: str = "", city: str = "", sales: str = "") -> list:
    """按关键词加城市加销售做内存过滤，city/sales 传空串或全部项表示不限。"""
    kw = str(keyword or "").strip().lower()
    c = str(city or "").strip()
    s = str(sales or "").strip()
    out = []
    for r in rooms:
        if c and c != _CITY_ALL and r.get("roomCity") != c:
            continue
        if s and s != _SALES_ALL and r.get("sales") != s:
            continue
        if kw and not any(kw in str(r.get(k) or "").lower() for k in _SEARCH_KEYS):
            continue
        out.append(r)
    return out


def _distinct_sorted(rooms, key: str) -> list:
    """取某列非空去重值并排序，用于下拉候选。"""
    return sorted({str(r.get(key) or "").strip() for r in rooms
                   if str(r.get(key) or "").strip()})


class RoomPage(QWidget):
    """球房管理子页：五列球房档案，支持关键词/城市/销售筛选与导出。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page_no = 1
        self._page_size = 50
        self._total = 0
        self._all_rooms = []
        self._raw_rows = []
        self._filtered = []
        self._current_rows = []
        self._worker = None
        self._auto_requested = False
        # 与球桌管理默认值一致：公司测试和退单设备默认不勾选
        self._show_test = False
        self._show_tuidan = False
        # 空 key 表示默认球房号自然升序，三态循环第三下回到它
        self._sort_key = ""
        self._sort_desc = False
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(lambda: self._apply_filter(True))
        self._init_ui()

        # 有缓存先摆上免得切换时白屏；首次真正切到本页可见时由 showEvent 触发后台拉新，不在构造里发网络
        cached_raw = _ROOM_CACHE.get("raw_rows") or []
        cached = _ROOM_CACHE.get("rooms") or []
        if cached_raw:
            self._raw_rows = list(cached_raw)
            self._all_rooms = aggregate_rooms(self._raw_rows, self._show_test, self._show_tuidan)
            self._apply_filter(True)
            self._lbl_time.setText(f"数据时间: {_ROOM_CACHE.get('synced_at')}")
        elif cached:
            self._all_rooms = list(cached)
            self._apply_filter(True)
            self._lbl_time.setText(f"数据时间: {_ROOM_CACHE.get('synced_at')}")

    def showEvent(self, event):
        """第一次切到球房管理页时自动拉一次最新数据。"""
        super().showEvent(event)
        if not self._auto_requested:
            self._auto_requested = True
            self._sync_from_api()

    def _apply_smooth_mode(self):
        """刷新本页表格平滑滚动模式，供管理设置开关联动调用。"""
        apply_table_smooth_mode(self._table, panel="management")

    def _init_ui(self):
        """搭工具栏、表格、分页栏三段式布局。"""
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(8)

        toolbar_scroll, _toolbar_widget, toolbar = make_flow_toolbar(self)
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("搜索球房号/名称/地址")
        self._search_edit.setFixedWidth(260)
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)

        # 城市和销售下拉第一项固定「全部」，筛选项直接内存过滤不发请求
        self._city_combo = ComboBox(self)
        self._city_combo.addItem(_CITY_ALL)
        self._city_combo.setFixedWidth(120)
        self._city_combo.currentTextChanged.connect(self._on_combo_changed)
        self._city_combo.setToolTip("按地区（城市）筛选")
        toolbar.addWidget(self._city_combo)

        self._sales_combo = ComboBox(self)
        self._sales_combo.addItem(_SALES_ALL)
        self._sales_combo.setFixedWidth(130)
        self._sales_combo.currentTextChanged.connect(self._on_combo_changed)
        self._sales_combo.setToolTip("按销售筛选")
        toolbar.addWidget(self._sales_combo)

        self._btn_export = PushButton(FluentIcon.DOWNLOAD, "导出 Excel", self)
        self._btn_export.setToolTip("按当前筛选导出全部匹配球房为 xlsx")
        self._btn_export.clicked.connect(self._export_xlsx)
        toolbar.addWidget(self._btn_export)

        # 与球桌管理同款的「筛选」下拉，勾选后菜单不自动收起，可连续切换
        self._filter_btn = TransparentDropDownPushButton("筛选", self)
        self._filter_btn.setIcon(FluentIcon.FILTER.qicon())
        self._build_filter_menu()
        toolbar.addWidget(self._filter_btn)

        self._refresh_btn = PushButton(FluentIcon.SYNC, "同步数据", self)
        self._refresh_btn.setToolTip("从服务器拉取最新球房数据")
        self._refresh_btn.clicked.connect(self._sync_from_api)
        toolbar.addWidget(self._refresh_btn)
        root.addWidget(toolbar_scroll)

        self._table = _SortableTableWidget(self)
        apply_table_smooth_mode(self._table, panel="management")
        self._table.setColumnCount(len(ROOM_COLUMNS))
        self._table.setHorizontalHeaderLabels([c[1] for c in ROOM_COLUMNS])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        # 台账只读，双击只进只读选择复制，不让用户改了不落库
        self._table.setItemDelegate(_ReadOnlySelectDelegate(self._table))
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_FIXED_ROW_HEIGHT)
        self._table.setAlternatingRowColors(True)
        self._table.setWordWrap(False)
        self._table.customContextMenuRequested.connect(self._show_copy_menu)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        sc_copy = QShortcut(QKeySequence.StandardKey.Copy, self._table)
        sc_copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_copy.activated.connect(lambda: _copy_table_selection(self._table))

        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        header.sectionClicked.connect(self._on_header_clicked)
        for i, (_k, _t, w) in enumerate(ROOM_COLUMNS):
            self._table.setColumnWidth(i, w)
        root.addWidget(self._table, 1)

        self._skeleton = TableSkeleton(self._table)

        pager = QHBoxLayout()
        pager.setSpacing(4)
        self._lbl_info = QLabel("正在加载球房数据…", self)
        pager.addWidget(self._lbl_info)
        pager.addStretch(1)
        pager.addWidget(QLabel("每页:", self))
        self._size_combo = ComboBox(self)
        self._size_combo.addItems(["20", "50", "100", "300"])
        self._size_combo.blockSignals(True)
        self._size_combo.setCurrentText(str(self._page_size))
        self._size_combo.blockSignals(False)
        self._size_combo.setFixedWidth(70)
        self._size_combo.currentTextChanged.connect(self._on_page_size_changed)
        pager.addWidget(self._size_combo)
        self._btn_prev = ToolButton(FluentIcon.LEFT_ARROW, self)
        self._btn_prev.setToolTip("上一页")
        self._btn_prev.clicked.connect(self._on_prev_page)
        pager.addWidget(self._btn_prev)
        self._lbl_page = QLabel("1/1", self)
        pager.addWidget(self._lbl_page)
        self._btn_next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self._btn_next.setToolTip("下一页")
        self._btn_next.clicked.connect(self._on_next_page)
        pager.addWidget(self._btn_next)
        pager.addSpacing(8)
        self._lbl_time = QLabel("", self)
        pager.addWidget(self._lbl_time)
        root.addLayout(pager)

        # 批量选中能力与球桌管理共用同一控制器：底部已选计数、悬浮卡片、右键批量菜单
        self._batch_ctl = RowBatchController(
            self, self._table, columns=ROOM_COLUMNS,
            sheet_title="球房数据", export_prefix="球房选中",
            primary_copy=("room_code", "复制球房号", "复制球房号", "roomCode", False),
            extra_copy=(("room_name", "复制球房名", "roomName", True),),
            base_count_fn=self._count_base_and_tips,
            count_label=self._lbl_info,
            rows_provider=lambda: self._current_rows,
        )

    def _build_filter_menu(self):
        """搭筛选下拉菜单，放公司测试和退单设备两个开关。"""
        menu = RoundMenu("筛选", self)
        self._test_cb = CheckBox("公司测试", self)
        self._test_cb.setChecked(self._show_test)
        self._test_cb.setFixedSize(max(self._test_cb.sizeHint().width() + 30, 120), 36)
        self._test_cb.setToolTip("显示内部测试球房：公司测试/公司球房测试/办公室测试/外借测试")
        self._test_cb.checkStateChanged.connect(self._toggle_test_data)
        menu.addWidget(self._test_cb, selectable=False)

        self._tuidan_cb = CheckBox("退单设备", self)
        self._tuidan_cb.setChecked(self._show_tuidan)
        self._tuidan_cb.setFixedSize(max(self._tuidan_cb.sizeHint().width() + 30, 120), 36)
        self._tuidan_cb.setToolTip("把退单球桌计入聚合；只有退单球桌的球房也会显示出来")
        self._tuidan_cb.checkStateChanged.connect(self._toggle_tuidan_data)
        menu.addWidget(self._tuidan_cb, selectable=False)

        _patch_menu_animation(menu)
        self._filter_btn.setMenu(menu)

    def _toggle_test_data(self, state):
        """公司测试开关切换：从缓存的原始球桌行重聚合，不发网络。"""
        self._show_test = (getattr(state, "value", state) == Qt.CheckState.Checked.value)
        self._rebuild_rooms()

    def _toggle_tuidan_data(self, state):
        """退单设备开关切换：从缓存的原始球桌行重聚合，不发网络。"""
        self._show_tuidan = (getattr(state, "value", state) == Qt.CheckState.Checked.value)
        self._rebuild_rooms()

    def _rebuild_rooms(self):
        """按两个开关重新聚合球房，并同步城市和销售下拉候选。"""
        if self._raw_rows:
            rooms = aggregate_rooms(self._raw_rows, self._show_test, self._show_tuidan)
            self._all_rooms = rooms
            self._reload_combo(self._city_combo, _CITY_ALL, _distinct_sorted(rooms, "roomCity"))
            self._reload_combo(self._sales_combo, _SALES_ALL, _distinct_sorted(rooms, "sales"))
        elif not self._show_test:
            # 没有原始行兜底时至少把测试球房滤掉
            self._all_rooms = [r for r in self._all_rooms
                               if str(r.get("roomName") or "").strip() not in TEST_ROOM_NAMES]
        self._apply_filter(True)

    def _sync_from_api(self):
        """后台拉全量 listext 聚合球房，拉取中重复点击直接忽略。"""
        if self._worker and self._worker.isRunning():
            return
        self._refresh_btn.setEnabled(False)
        if not self._all_rooms:
            self._skeleton.begin()
            self._lbl_info.setText("正在加载球房数据…")
        w = TableFetchWorker()
        self._worker = w
        w.result_ready.connect(self._on_fetch_done)
        w.error.connect(self._on_fetch_error)
        w.start()

    def _on_fetch_done(self, rows):
        """全量球桌行到手后聚合成球房，刷新筛选候选并重画表格。"""
        # 被取消的旧 worker 吐出的半截数据直接丢掉
        if self._worker and self._worker.isInterruptionRequested():
            return
        self._skeleton.end()
        self._refresh_btn.setEnabled(True)
        self._raw_rows = list(rows or [])
        rooms = aggregate_rooms(self._raw_rows, self._show_test, self._show_tuidan)
        self._all_rooms = rooms
        synced_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _ROOM_CACHE["raw_rows"] = list(self._raw_rows)
        _ROOM_CACHE["rooms"] = list(rooms)
        _ROOM_CACHE["synced_at"] = synced_at
        self._reload_combo(self._city_combo, _CITY_ALL, _distinct_sorted(rooms, "roomCity"))
        self._reload_combo(self._sales_combo, _SALES_ALL, _distinct_sorted(rooms, "sales"))
        self._lbl_time.setText(f"数据时间: {synced_at}")
        self._apply_filter(True)

    def _on_fetch_error(self, msg):
        """拉取失败时收起骨架并恢复按钮；已有旧数据就保留旧列表继续看。"""
        self._skeleton.end()
        self._refresh_btn.setEnabled(True)
        first_line = str(msg or "").split("\n")[0]
        if self._all_rooms:
            self._apply_filter(False)
            show_info_bar(f"球房刷新失败，仍显示上次数据：{first_line}", "warning",
                          title="同步失败", parent=self, duration=5000)
        else:
            self._lbl_info.setText("球房数据加载失败，请点同步数据重试")
            show_info_bar(first_line, "error", title="球房数据加载失败",
                          parent=self, duration=5000)

    def _reload_combo(self, combo, all_label, options):
        """重填下拉候选并保留原选中项，不在重填中途触发筛选。"""
        cur = combo.currentText()
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem(all_label)
            for opt in options:
                if opt != all_label:
                    combo.addItem(opt)
            idx = combo.findText(cur)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            combo.blockSignals(False)

    def _on_search_input(self, _text=""):
        self._search_timer.start()

    def _on_combo_changed(self, _text=""):
        self._apply_filter(True)

    def _apply_filter(self, reset_page: bool):
        """按当前筛选条件过滤排序，需要时把页码归 1 再重画。"""
        filtered = filter_rooms(
            self._all_rooms,
            self._search_edit.text(),
            self._city_combo.currentText(),
            self._sales_combo.currentText(),
        )
        self._filtered = self._sort_rows(filtered)
        self._total = len(self._filtered)
        if reset_page:
            self._page_no = 1
        self._render_page()

    def _sort_rows(self, rows):
        """按当前排序键返回新列表，默认球房号自然升序。"""
        key = self._sort_key
        if not key:
            return sorted(rows, key=lambda r: natural_sort_key(r.get("roomCode")))
        if key == "roomCode":
            fn = lambda r: natural_sort_key(r.get(key))
        else:
            fn = lambda r: str(r.get(key) or "").lower()
        out = sorted(rows, key=lambda r: natural_sort_key(r.get("roomCode")))
        out.sort(key=fn, reverse=self._sort_desc)
        return out

    def _render_page(self):
        """把当前页切片填进表格并刷新分页栏。"""
        total_pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        self._page_no = max(1, min(self._page_no, total_pages))
        start = (self._page_no - 1) * self._page_size
        page_rows = self._filtered[start:start + self._page_size]
        self._current_rows = list(page_rows)

        tbl = self._table
        tbl.setUpdatesEnabled(False)
        tbl.blockSignals(True)
        try:
            tbl.clearSelection()
            tbl.setRowCount(len(page_rows))
            for r, item in enumerate(page_rows):
                for c, (k, _t, _w) in enumerate(ROOM_COLUMNS):
                    val = str(item.get(k) or "")
                    cell = QTableWidgetItem(val)
                    cell.setToolTip(val)
                    tbl.setItem(r, c, cell)
        finally:
            tbl.blockSignals(False)
            tbl.setUpdatesEnabled(True)

        self._lbl_page.setText(f"{self._page_no}/{total_pages}")
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < total_pages)
        self._batch_ctl.after_populate()
        if self._all_rooms:
            self._batch_ctl.refresh_count_label(force=True)
        elif not (self._worker and self._worker.isRunning()):
            self._lbl_info.setText("暂无球房数据，请点同步数据")

    def _count_base_and_tips(self):
        """底部计数主体与筛选提示，选中提示由批量控制器追加。"""
        tips = []
        kw = self._search_edit.text().strip()
        if kw:
            tips.append(f"搜索: {kw}")
        city = self._city_combo.currentText()
        sales = self._sales_combo.currentText()
        if city and city != _CITY_ALL:
            tips.append(city)
        if sales and sales != _SALES_ALL:
            tips.append(f"销售: {sales}")
        if self._show_test:
            tips.append("含测试球房")
        if self._show_tuidan:
            tips.append("含退单设备")
        return f"共 {self._total} 个球房", tips

    def _on_header_clicked(self, column):
        """表头三态：升序、降序、还原默认球房号排序。"""
        if not (0 <= column < len(ROOM_COLUMNS)):
            return
        key = ROOM_COLUMNS[column][0]
        if key == self._sort_key and self._sort_desc:
            self._sort_key = ""
            self._sort_desc = False
            self._table.horizontalHeader().setSortIndicatorShown(False)
        else:
            desc = (not self._sort_desc) if key == self._sort_key else False
            order = (Qt.SortOrder.DescendingOrder if desc else Qt.SortOrder.AscendingOrder)
            self._table.setSortIndicator(column, order)
            self._sort_key = key
            self._sort_desc = desc
        self._apply_filter(False)

    def _on_prev_page(self):
        if self._page_no > 1:
            self._page_no -= 1
            self._render_page()

    def _on_next_page(self):
        total_pages = max(1, (self._total + self._page_size - 1) // self._page_size)
        if self._page_no < total_pages:
            self._page_no += 1
            self._render_page()

    def _on_page_size_changed(self, text):
        try:
            size = int(text)
        except ValueError:
            return
        if size > 0 and size != self._page_size:
            self._page_size = size
            self._page_no = 1
            self._render_page()

    def _selected_row_indices(self):
        """当前选中行号列表，与球桌管理同名便于统一调用。"""
        return self._batch_ctl.selected_row_indices()

    def _sync_selection_ui(self):
        """手动刷新选中计数与批量条。"""
        self._batch_ctl.sync_selection_ui()

    def _copy_selected_text(self, kind):
        """按口径复制选中行。"""
        self._batch_ctl.copy_selected_text(kind)

    def _export_selected(self):
        """导出当前页选中行为 Excel。"""
        self._batch_ctl.export_selected()

    def _clear_selection(self):
        """清空本页选中。"""
        self._batch_ctl.clear_selection()

    def _show_copy_menu(self, pos):
        """多选点在选区内弹批量菜单，点选区外切到该行再弹单行菜单。"""
        idx, sel_rows = self._batch_ctl.prepare_context_menu_rows(pos)
        if idx is None:
            return
        if len(sel_rows) >= 2:
            menu = self._batch_ctl.build_batch_menu(len(sel_rows))
        else:
            menu = self._build_single_row_menu()
        menu.exec_(self._table.viewport().mapToGlobal(pos),
                   aniType=_popup_ani_type())

    def _build_single_row_menu(self):
        """单行右键菜单：保留原「复制」并补球房号/球房名单列复制。"""
        menu = RoundMenu(parent=self._table)
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制",
            lambda: _copy_table_selection(self._table))
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制球房号",
            lambda: self._copy_selected_text("room_code"))
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制球房名",
            lambda: self._copy_selected_text("room_name"))
        return menu

    def _export_xlsx(self):
        """导出当前筛选的全部匹配球房为 Excel。"""
        if not self._filtered:
            show_info_bar("当前筛选没有可导出的球房", "warning",
                          parent=self, duration=2500)
            return
        default = f"球房数据_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出 Excel", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = [t for _k, t, _w in ROOM_COLUMNS]
        keys = [k for k, _t, _w in ROOM_COLUMNS]
        try:
            n = write_rows_xlsx(path, header, keys, self._filtered,
                                sheet_title="球房数据", columns=ROOM_COLUMNS)
        except OSError as e:
            show_info_bar(str(e), "error", title="导出失败", parent=self, duration=4000)
            return
        _show_export_bar(self, path, n)
