# -*- coding: utf-8 -*-
"""球桌管理页：本地库分页浏览 + 服务器同步 + 行级操作入口。"""

import json
import logging
import math
import os
from datetime import datetime

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QLabel, QApplication, QFileDialog, QFrame,
)
from PySide6.QtCore import Qt, QItemSelectionModel, QTimer
from PySide6.QtGui import QColor, QShortcut, QKeySequence, QPalette, QCursor
from qfluentwidgets import (
    TableWidget, SearchLineEdit, PushButton, PrimaryPushButton, ToolButton,
    FluentIcon, ComboBox, RoundMenu, CheckBox, Action,
    TransparentDropDownPushButton, TransparentTogglePushButton, LineEdit,
    PlainTextEdit, FluentWindow, ProgressBar, TitleLabel, BodyLabel,
    CaptionLabel, CalendarPicker, PasswordLineEdit, CardWidget,
    setCustomStyleSheet, qconfig, MessageBox, TreeWidget, MessageBoxBase,
    SwitchButton,
)

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC
from core.flow_widgets import make_flow_toolbar
from core.theme_qss import current_accent_hex
from core.frp_remote import get_session_manager, _session_bar_key
from core.frps_admin import get_frps_client
from core.perf import apply_table_smooth_mode
from core.utils import show_info_bar
from workers.table_worker import (
    TableFetchWorker, DevicesFetchWorker, SnookerOmFetchWorker,
    TodeskToggleWorker,
)
from workers.collect_worker import CollectFilesWorker, resolve_device_dir
from database import table_db
from windows.table_skeleton import TableSkeleton

logger = logging.getLogger(__name__)

from windows.management.common import *  # noqa: F401,F403
from windows.management.dialogs import (
    AddRecordDialog, EditSnkDialog, DeviceDirHealDialog,
    DeviceFilesDialog, UploadListDialog,
)

# 页面 1: 球桌管理

# ToDesk 列着色唯一口径：query_page 富集后的 todesk_status 取值语义是'1'=开启 / '0'=关闭 / ''=未上报。这个口径由数据层定义，UI 侧只能跟随，绝不能自行反转
_TODESK_ON = "1"
_TODESK_OFF = "0"

# 版本号条件下拉：(文案, 查询层 op)。文案只在这里绑定一次，改 UI 说法不会波及 SQL；首项「包含」保持与旧搜索一致的子串语义
_VER_MODES = (("包含", "contains"), ("低于", "lt"), ("不高于", "le"),
              ("高于", "gt"), ("不低于", "ge"), ("等于", "eq"),
              ("区间", "between"))

# op → 文案：文本里写了运算符时下拉文案已不算数，摘要必须报生效的那个口径，否则会出现「低于 >=200074」这种矛盾描述
_VER_OP_LABELS = {op: label for label, op in _VER_MODES}
_VER_OP_LABELS["ne"] = "不等于"

# 占位文案随比较口径变：选「区间」时直接示范分隔符，省得用户去猜写法
_VER_PLACEHOLDERS = {
    "contains": "输入版本号搜索",
    "between": "200070~200078",
}
_VER_NUM_PLACEHOLDER = "主版本号 200072"

# 版本筛选组与左侧全字段搜索之间的竖线：半透明灰，深浅主题通用
_VER_SEP_QSS = "QFrame{background-color: rgba(128, 128, 128, 90); border: none;}"


def _is_todesk_on(status) -> bool:
    """该 todesk_status 是否按「开启」渲染成绿色。_populate 与 _set_todesk_cell 共用这一份判据。右键下发打开指令时不在受理阶段传入 '1'，只有收到设备开启回报才置绿。"""
    return str(status or "") == _TODESK_ON


def _todesk_state_text(status) -> str:
    """todesk_status → 状态文案，与 _is_todesk_on 同一份判据防文案/配色分叉。"""
    s = str(status or "")
    if s == _TODESK_ON:
        return "开启"
    return "关闭" if s == _TODESK_OFF else "未上报"


def _write_table_xlsx(path, header, keys, rows):
    """把球桌查询结果写成 xlsx，返回写入行数。"""
    return write_rows_xlsx(path, header, keys, rows,
                           sheet_title="球桌数据", columns=TABLE_COLUMNS)


# 批量 ToDesk 下发采用队列限流：不限单次总台数，但每次最多并发跑 N 个 worker。
# 每个 worker 会独立登录接口1 再轮询（最长约 2 分钟），不限并发会在大批量时形成登录风暴。
_BATCH_TODESK_CONCURRENCY = 4
# 可下发台数超过该值时确认框给醒目警示并列出前几个球桌号，专门防 Ctrl+A 误全选
_BATCH_TODESK_WARN = 20


def _selection_summary_tip(selected_count: int, page_row_count: int) -> str:
    """底部计数附加的选中短语：未选中返回空串，部分选中与本页全选分开表述。"""
    k = int(selected_count or 0)
    if k <= 0 or page_row_count <= 0:
        return ""
    if k >= page_row_count:
        return f"本页全选 {k} 条"
    return f"已选 {k} 条"


class TablePage(QWidget):
    """球桌管理页。右键入口依赖表格里看不见的列数据：ToDesk 打开读 item 的 UserRole+1 存设备编码，远程会话读 snk_code。因此填充阶段就要把这两项一起写进 item，后续动作无需按行回查数据库。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        # 分页三件套：查询、翻页、导出都读同一份状态，改页码必须走 _load_local 重建 Worker，否则界面显示的页号与实际结果会对不上
        self._page_no = 1
        self._page_size = 50
        self._total = 0
        # 排序状态与设备状态页同构：空 key = 默认 id DESC；表头三态切换
        self._sort_key = ""
        self._sort_desc = False
        # 每类异步任务单槽位：用 isRunning() 挡重复点击比禁用按钮可靠异常路径一旦忘了恢复，按钮会永久卡灰
        self._worker = None
        self._query_worker = None
        self._save_worker = None
        self._export_worker = None
        # ToDesk 打开 Worker 池：按设备编码并发；同设备再次打开会打断旧轮询并重新下发，seq 代次防旧回调覆盖新状态
        self._todesk_workers = {}
        self._todesk_ctx_map = {}  # device_code -> {device_code, old_status, turn_on, name, seq}
        # 批量下发排队队列（FIFO）与当前批次总台数（用于汇总提示同 key 更新）
        self._todesk_queue = []
        self._todesk_queue_total = 0
        self._xqzg_sync_worker = None  # xqzg 实时行同步 Worker
        self._hidden_cols = {2, 8}  # 在线状态/设备编码默认隐藏，「筛选」菜单可勾选显示
        self._show_test = False    # 是否显示「公司测试」数据
        self._show_manual = False  # 是否显示手动版本设备
        self._show_tuidan = False  # 是否显示退单设备
        # 当前页原始 dict 行与底部筛选提示快照：
        # 批量导出按选中行取 dict，计数文本重绘时复用查询时的筛选口径快照
        self._current_rows = []
        self._pager_tips = []
        self._batch_chk_prev = Qt.CheckState.Unchecked
        # 搜索防抖：停止输入 300ms 后才查库重建表格，避免逐字触发同步查询
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_search)
        # 版本号条件非法时的提示文案，由 _version_args 刷新，状态栏据此告知「条件已忽略」
        self._ver_err = ""
        self._init_ui()
        self._load_local()
        # frps 在线感知：球桌页进入即确保感知启动，名单刷新只重绘 frps 列，不触发整表重查
        self._frps_client = get_frps_client()
        self._frps_client.start()
        self._frps_client.proxies_changed.connect(
            lambda _d: self.update_frps_column())
        # 先查本地库总行数：为 0 说明是全新安装，直接拉一次全量，否则用户面对空表格却不知道该点「同步数据」
        self._meta_worker = _DBQueryWorker(table_db.get_meta)
        self._meta_worker.result_ready.connect(self._on_meta_finished)
        self._meta_worker.start()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置刷新本页表格。平滑模式是全局设置，这里只被动跟随、不缓存，改完设置回来立刻生效。"""
        apply_table_smooth_mode(self._table, panel="management")

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(8)

        # 工具栏统一流式范式：窄窗自动换行、折行超上限滚动
        toolbar_scroll, toolbar_widget, toolbar = make_flow_toolbar(self)
        # 搜索框只转发输入事件，防抖与查询交给 _on_search_input → _search_timer；直接在这里连 _load_local 会逐字查库，打一个字卡一次
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("搜索")
        self._search_edit.setFixedWidth(280)
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)
        # 在线状态筛选：接口中文文案等值匹配，「全部」传空串即不筛选；候选项与 _STATUS_COLORS 的键保持一致
        self._status_combo = ComboBox(self)
        self._status_combo.addItems(["全部状态", "运行中", "空闲", "下线"])
        self._status_combo.setCurrentIndex(0)
        self._status_combo.setFixedWidth(110)
        self._status_combo.setToolTip("按在线状态筛选球桌")
        self._status_combo.currentTextChanged.connect(self._on_status_changed)
        toolbar.addWidget(self._status_combo)

        # 版本号专用筛选：只作用于 deviceVersion 列，与左侧全字段搜索叠加。数值比较才能回答「哪些桌还没升到 200072」，子串做不到
        sep = QFrame(self)
        sep.setFixedSize(1, 20)
        setCustomStyleSheet(sep, _VER_SEP_QSS, _VER_SEP_QSS)
        toolbar.addWidget(sep)
        self._ver_edit = SearchLineEdit(self)
        self._ver_edit.setFixedWidth(170)
        self._ver_edit.setToolTip(
            "只搜版本号列，与左侧搜索框同时生效。\n"
            "可直接写运算符覆盖右侧下拉：<200072、>=200078、!=200072。\n"
            "数值比较按主版本号（如200072-20063-100836 的首段 200072），\n"
            "仅固件格式如 200072-20063-100836 的版本参与，手动版123456这种不做搜索。")
        self._ver_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._ver_edit)
        self._ver_mode = ComboBox(self)
        self._ver_mode.addItems([t for t, _ in _VER_MODES])
        self._ver_mode.setCurrentIndex(0)
        self._ver_mode.setFixedWidth(92)
        self._ver_mode.setToolTip(
            "包含 = 版本号子串匹配；其余按主版本号数值比较。\n"
            "区间含两端，写作 200070~200078。\n"
            "没上报版本或手动版（如 123456）的设备不参与比较\n"
            "可用反选把它们括回来")
        self._ver_mode.currentTextChanged.connect(self._on_version_mode_changed)
        toolbar.addWidget(self._ver_mode)
        # 反选：取反整个版本条件。做成常驻 toggle 而不是菜单项，当前是否取反必须一眼可见，否则很容易把反选结果当成正常结果读
        self._ver_invert = TransparentTogglePushButton(
            FluentIcon.CANCEL, "反选", self)
        self._ver_invert.setToolTip(
            "反选：显示不满足版本条件的球桌")
        self._ver_invert.toggled.connect(self._on_version_inverted)
        toolbar.addWidget(self._ver_invert)
        self._sync_version_placeholder()

        # 导出的是「当前搜索结果」而非全库：关键词与三个显隐开关都要带上，与表格里看到的一致才有意义
        self._btn_export_xlsx = PushButton(FluentIcon.DOWNLOAD, "导出 Excel", self)
        self._btn_export_xlsx.setToolTip(
            "导出当前搜索结果为 Excel")
        self._btn_export_xlsx.clicked.connect(self._export_xlsx)
        toolbar.addWidget(self._btn_export_xlsx)

        # 按钮本身不存状态：列显隐只存在 _hidden_cols 与三个 _show_* 标志里，每次构建菜单时重新读取，保证勾选态与表格实际情况一致
        self._col_btn = TransparentDropDownPushButton("筛选", self)
        self._col_btn.setIcon(FluentIcon.FILTER.qicon())
        self._build_col_menu()
        toolbar.addWidget(self._col_btn)

        # 全量同步以十秒计，期间禁用按钮；并发保护另由 _sync_from_api 的 isRunning 判断兜底
        self._refresh_btn = PushButton(FluentIcon.SYNC, "同步数据", self)
        self._refresh_btn.setToolTip("从服务器拉取全量数据")
        self._refresh_btn.clicked.connect(self._sync_from_api)
        toolbar.addWidget(self._refresh_btn)
        root.addWidget(toolbar_scroll)

        # 表格
        # 列定义集中在 TABLE_COLUMNS：建列、填充、导出共用同一份元数据，新增字段只改 common.py 一处；代码里取列索引必须动态定位，不能写死数字
        # 排序直连 sectionClicked 手写，不走 QTableView 内置排序：后者只重排当前页，且 Qt 内部 C++ 路径会绕过 Python 重写
        self._table = _SortableTableWidget(self)
        # 性能：管理面板表格接入平滑滚动开关
        apply_table_smooth_mode(self._table, panel="management")
        # 行尾「操作」列：把原先只藏在右键菜单里的整行动作做成可见入口；列号取 len(TABLE_COLUMNS)，不进入 TABLE_COLUMNS，导出与隐藏列索引不受影响
        self._ops_col = len(TABLE_COLUMNS)
        self._table.setColumnCount(len(TABLE_COLUMNS) + 1)
        self._table.setHorizontalHeaderLabels(
            [c[1] for c in TABLE_COLUMNS] + ["操作"])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        # 只读委托 + 双击才进入编辑：普通单元格不可改，SNK 列走专用弹窗写入，避免误触把接口同步下来的字段改脏
        self._table.setItemDelegate(_ReadOnlySelectDelegate(self._table))
        # 固定行高：行数上百后按内容自适应会让翻页与筛选明显掉帧，长文本一律交给 tooltip 展示全文
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_FIXED_ROW_HEIGHT)
        self._table.setAlternatingRowColors(True)
        # 关闭自动换行：长文本由默认省略号截断 + tooltip 展示全文，换行会显著增加布局成本
        self._table.setWordWrap(False)
        # 右键菜单内容取决于列类型与行数据，统一在 _show_copy_menu 里按需拼装
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_copy_menu)
        # 操作列单击打开整行操作菜单
        self._table.cellClicked.connect(self._on_ops_clicked)
        QShortcut(QKeySequence.StandardKey.Copy, self._table).activated.connect(
            lambda: _copy_table_selection(self._table))
        # 多选唯一同步入口：任何选区变化都汇聚到 _on_selection_changed，底部计数、批量条显隐、全选三态、按钮可用性只在这一处刷新
        self._table.itemSelectionChanged.connect(self._on_selection_changed)

        # 列宽由用户拖动覆盖，最后一列拉伸填满窗口；固定行高让拖动不触发行高重算。首轮按 TABLE_COLUMNS 的默认宽度铺一遍，只是给用户一个合适的起点
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        # 表头点击排序：与设备状态页同一交互
        header.sectionClicked.connect(self._on_header_clicked)
        # 列宽拖动不再触发全表行高重算
        for i, (_, _, w) in enumerate(TABLE_COLUMNS):
            self._table.setColumnWidth(i, w)
        for i in self._hidden_cols:
            self._table.setColumnHidden(i, True)
        root.addWidget(self._table, 1)
        # 查询在途骨架屏：无数据行时叠灰行占位，延迟 150ms 避免快查询闪一下
        self._skeleton = TableSkeleton(self._table)

        # 多选批量操作条
        # 默认隐藏，选中 ≥1 行才浮现；放在表格下方、分页栏上方，不占分页栏右侧空间
        self._batch_bar = self._build_batch_bar()
        root.addWidget(self._batch_bar)

        # 分页栏
        # 分页栏控件只负责显示：页码、按钮可用性、计数文本统一由 _update_pager 刷新，翻页逻辑不散落在各个回调里
        pager = QHBoxLayout()
        pager.setSpacing(4)
        self._lbl_info = QLabel("正在加载中……", self)
        pager.addWidget(self._lbl_info)
        pager.addStretch(1)
        pager.addWidget(QLabel("每页:", self))
        self._size_combo = ComboBox(self)
        # 每页选项 20/50/100/300 先 blockSignals 再设初值：setCurrentText 会触发 currentTextChanged，不挡就会在构造期白跑一次查询
        self._size_combo.blockSignals(True)
        self._size_combo.addItems(["20", "50", "100", "300"])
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
        self._lbl_page.setMinimumWidth(50)
        self._lbl_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pager.addWidget(self._lbl_page)
        self._btn_next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self._btn_next.setToolTip("下一页")
        self._btn_next.clicked.connect(self._on_next_page)
        pager.addWidget(self._btn_next)
        pager.addStretch(1)
        self._lbl_time = QLabel("", self)
        pager.addWidget(self._lbl_time)
        root.addLayout(pager)

    def _build_col_menu(self):
        """筛选列下拉菜单：逐列勾选显隐 + 公司测试/手动版本数据开关。"""
        menu = RoundMenu("筛选列", self)
        for i, (_, title, _) in enumerate(TABLE_COLUMNS):
            cb = CheckBox(title, self)
            cb.setChecked(i not in self._hidden_cols)
            cb.setFixedSize(max(cb.sizeHint().width() + 30, 120), 36)
            cb.checkStateChanged.connect(
                lambda state, idx=i: self._toggle_col(idx, state == Qt.CheckState.Checked))
            menu.addWidget(cb, selectable=False)
        # 「公司测试」数据开关：默认不勾选，勾选后才展示
        menu.addSeparator()
        self._test_cb = CheckBox("公司测试", self)
        self._test_cb.setChecked(self._show_test)
        self._test_cb.setFixedSize(max(self._test_cb.sizeHint().width() + 30, 120), 36)
        self._test_cb.setToolTip("显示内部测试球房")
        self._test_cb.checkStateChanged.connect(self._toggle_test_data)
        menu.addWidget(self._test_cb, selectable=False)
        # 「手动版本」设备开关：默认不勾选，勾选后才展示
        self._manual_cb = CheckBox("手动版本", self)
        self._manual_cb.setChecked(self._show_manual)
        self._manual_cb.setFixedSize(max(self._manual_cb.sizeHint().width() + 30, 120), 36)
        self._manual_cb.setToolTip("显示手动版本设备（主管后台接口 tableType=2）")
        self._manual_cb.checkStateChanged.connect(self._toggle_manual_data)
        menu.addWidget(self._manual_cb, selectable=False)
        # 「退单设备」开关：默认不勾选，勾选后才展示
        self._tuidan_cb = CheckBox("退单设备", self)
        self._tuidan_cb.setChecked(self._show_tuidan)
        self._tuidan_cb.setFixedSize(max(self._tuidan_cb.sizeHint().width() + 30, 120), 36)
        self._tuidan_cb.setToolTip("显示退单设备（主管后台接口接口 status=2）")
        self._tuidan_cb.checkStateChanged.connect(self._toggle_tuidan_data)
        menu.addWidget(self._tuidan_cb, selectable=False)
        # 菜单由 ToolButton 代为弹出，打实例补丁以跟随动画开关
        _patch_menu_animation(menu)
        self._col_btn.setMenu(menu)

    def _on_meta_finished(self, result):
        """元数据查询完成：若数据库为空则自动触发首次同步。db_total 只统计球桌表，不含 xqzg 分区，所以这里判定的是「从没同步过」，而不是「今天的实时行还没到」。"""
        db_total, _ = result
        if db_total == 0:
            self._sync_from_api()

    # 数据加载

    def _load_local(self):
        """异步分页查询本地数据库，快速切换时取消前一个 Worker。"""
        if self._query_worker and self._query_worker.isRunning():
            self._query_worker.requestInterruption()
            # PySide6 不支持无参 disconnect()：指定接收者断开全部信号
            self._query_worker.disconnect(self)
        keyword = self._search_edit.text().strip()
        ver_kw, ver_op, ver_inv = self._version_args()
        if self._ver_err:
            # 非法条件已被忽略，必须明说：否则用户看到的是全量列表，却以为筛选已生效。key 合并同一条，逐字输入不会堆提示
            show_info_bar(self._ver_err, "warning", title="版本号条件无效",
                          parent=self, duration=3000, key=f"ver:{id(self)}")
        self._query_worker = _DBQueryWorker(
            _query_tables_page_with_stats,
            self._page_no, self._page_size, keyword, _HF_DAYS,
            self._show_test, self._show_manual, self._show_tuidan,
            self._status_filter(), version_kw=ver_kw, version_mode=ver_op,
            version_invert=ver_inv,
            order_by=self._sort_key, desc=self._sort_desc)
        self._query_worker.result_ready.connect(
            lambda result, kw=keyword, vt=self._version_tip(), ve=self._ver_err:
            self._on_query_finished(result, kw, vt, ve))
        self._query_worker.error.connect(self._on_query_error)
        # 骨架屏随查询发起进入延迟计时；结果/错误回调负责收起
        self._skeleton.begin()
        self._query_worker.start()

    def _on_query_error(self, msg):
        """查询失败：收骨架屏再弹提示——占位行不能留在失败后的空表上。"""
        self._skeleton.end()
        show_info_bar(str(msg).split(chr(10))[0], "error",
                      title="查询失败", parent=self, duration=4000)

    def _on_query_finished(self, result, keyword="", ver_tip="", ver_err=""):
        """查询完成回调：更新表格与分页。"""
        self._skeleton.end()
        total, rows, hf_stats = result
        self._total = total
        self._populate(rows, hf_stats)
        self._update_pager(keyword, ver_tip, ver_err)
        # 异步获取同步时间
        self._time_worker = _DBQueryWorker(table_db.get_meta)
        self._time_worker.result_ready.connect(self._on_time_meta)
        self._time_worker.start()

    def _on_time_meta(self, result):
        """同步时间元数据到手：状态栏展示数据时间。sync_time 为空说明库从没同步成功过，显示「未同步」而不是留空，否则用户无从判断表格里的数据有多旧。"""
        _, sync_time = result
        self._lbl_time.setText(f"数据时间: {sync_time}" if sync_time else "未同步")

    def _sync_from_api(self):
        """从服务器拉取全量球桌数据并落库。接口返回的是全量快照，落库因此用 save_all 覆盖而非增量合并；拉取与保存分成两个 Worker，接口慢也不会连带拖住界面。"""
        if self._worker and self._worker.isRunning():
            return
        self._refresh_btn.setEnabled(False)
        self._lbl_info.setText("正在从服务器同步...")
        self._worker = TableFetchWorker()
        self._worker.result_ready.connect(self._on_sync_done)
        self._worker.error.connect(self._on_sync_error)
        self._worker.start()

    def _on_sync_done(self, rows):
        """API 同步完成：异步保存数据到本地数据库。save_all 可能写远程 MySQL，必须离开 GUI 线程；error 也要接上，否则保存失败时按钮会一直停在灰色。"""
        self._save_worker = _DBQueryWorker(table_db.save_all, rows)
        self._save_worker.result_ready.connect(self._on_save_finished)
        # 落库失败也必须恢复按钮：此前 error 无人接收，MySQL 闪断窗口内 save_all 在半开连接上写失败抛错 → _on_save_finished 永不执行 →「同步数据」永卡灰色 + 文案永停「正在从服务器同步...」
        self._save_worker.error.connect(self._on_sync_error)
        self._save_worker.start()

    def _on_save_finished(self, count):
        """保存完成：重置页码并重新加载；追加同步 xqzg 实时行。回第 1 页是刻意的：新数据的排序以数据库为准，留在旧页会看到错位内容。"""
        self._page_no = 1
        self._load_local()
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText(f"同步完成，共 {count} 条")
        self._sync_xqzg_live()

    def _sync_xqzg_live(self):
        """追加拉取 xqzg 实时行落当日分区。"""
        if self._xqzg_sync_worker and self._xqzg_sync_worker.isRunning():
            return
        self._xqzg_sync_worker = SnookerOmFetchWorker(file_path="")
        self._xqzg_sync_worker.result_ready.connect(self._on_xqzg_live_done)
        self._xqzg_sync_worker.error.connect(
            lambda msg: logger.warning("xqzg 实时行同步失败: %s", msg))
        self._xqzg_sync_worker.start()

    def _on_xqzg_live_done(self, rows):
        """xqzg 实时行拉取完成：落今日分区后重查。落库不能在本回调里同步做：批量写远程 MySQL 撞上网络闪断会挂到超时才返回，整个界面冻结十秒上下。改走 Worker，完成后在回调里重查。"""
        if not rows:
            return
        today = datetime.now().strftime("%Y/%m/%d")
        self._save_worker = _DBQueryWorker(table_db.save_xqzg, rows, today)
        self._save_worker.result_ready.connect(
            lambda _count: self._load_local())
        self._save_worker.error.connect(
            lambda msg: logger.warning("xqzg 实时行落库失败: %s", msg))
        self._save_worker.start()

    def _on_sync_error(self, msg):
        """API 同步失败：恢复刷新按钮并展示错误。这是所有失败路径的汇合点，也是按钮从灰色恢复的唯一入口。"""
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText(f"同步失败: {msg}")

    def _populate(self, rows, hf_stats=None):
        """行数据 → 表格：高频问题设备状态列标红，填充期关更新防闪烁。"""
        hf_map = (hf_stats or {}).get("by_table") or {}
        self._current_rows = list(rows or [])
        # 填充期间关闭界面更新与信号，完成后一次性恢复
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            # 显式清空旧选区：行数不变时 setRowCount 不会清选区，残留行号会指向新行
            self._table.clearSelection()
            self._table.setRowCount(len(rows))
            for r, item in enumerate(rows):
                # 球桌号即提交台账的 table_id，用它匹配高频统计
                hf = hf_map.get(str(item.get("name") or "").strip(), 0)
                for c, (key, _, _) in enumerate(TABLE_COLUMNS):
                    if key == "frps_online":
                        # frps 在线感知列：实时查 frps_admin 缓存，不落库；感知未启用/不可达显示「—」，绝不误导为离线
                        cell = self._make_frps_cell(item)
                        self._table.setItem(r, c, cell)
                        continue
                    val = item.get(key) or ""
                    val = str(val).replace("\n", " ").strip()
                    cell = QTableWidgetItem(val)
                    tip = str(item.get(key) or "")
                    cell.setToolTip(tip)
                    if key == "name":
                        # 存主表行 id 供 SNK 修改按 id 精确定位，重名桌号不误伤他行
                        cell.setData(Qt.ItemDataRole.UserRole, item.get("id"))
                    if key == "onlineStatusName":
                        color = _STATUS_COLORS.get(val)
                        if color:
                            cell.setForeground(color)
                        if hf >= _HF_THRESHOLD:
                            # 高频问题设备：状态列标红 + tooltip 显示提交次数
                            cell.setText(f"{val}　高频问题")
                            cell.setForeground(_HF_COLOR)
                            cell.setToolTip(
                                f"{tip}\n近 {_HF_DAYS} 天提交 {hf} 次（精度/问题）")
                    elif key == "todesk_id":
                        # UserRole 存 todesk_status、UserRole+1 存设备编码：
                        # 右键开关动作据此生成指令参数
                        todesk_status = str(item.get("todesk_status") or "")
                        cell.setData(Qt.ItemDataRole.UserRole, todesk_status)
                        cell.setData(Qt.ItemDataRole.UserRole + 1,
                                     str(item.get("code") or "").strip())
                        if val:
                            # ToDesk 号着色：上报开启→绿色；关闭/未上报→默认色
                            state_txt = _todesk_state_text(todesk_status)
                            if _is_todesk_on(todesk_status):
                                cell.setForeground(QColor(SEMANTIC["success"]))
                                cell.setToolTip(f"{tip}\nToDesk 状态：{state_txt}")
                            else:
                                cell.setToolTip(
                                    f"{tip}\nToDesk 状态：{state_txt}")
                    self._table.setItem(r, c, cell)
                # 行尾操作入口：文字链接样式，点击与右键同一套整行菜单
                ops = QTableWidgetItem("操作")
                ops.setForeground(QColor(current_accent_hex()))
                ops.setToolTip(
                    "点击打开操作菜单：修改 SNK 标识、打开 ToDesk、"
                    "SSH 终端、SFTP 文件管理、查看售后记录")
                ops.setTextAlignment(
                    Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
                ops.setFlags(ops.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(r, self._ops_col, ops)
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
        _fit_table_rows(self._table)
        # blockSignals 期间清空选区不发信号，这里手动补同步一次防底部残留「已选」
        self._sync_selection_ui()

    # frps 在线感知列

    _FRPS_CELL = {
        "online": ("● online", "success"),
        "offline": ("● offline", "danger"),
        "unregistered": ("○ 未注册", "warning"),
        None: ("—", "info"),
    }

    def _make_frps_cell(self, item):
        """按 snk_code 生成 frps 在线单元格。"""
        snk = str(item.get("snk_code") or "").strip()
        state = get_frps_client().online(snk) if snk else None
        text, color_key = self._FRPS_CELL.get(state, self._FRPS_CELL[None])
        cell = QTableWidgetItem(text if snk else "—")
        cell.setToolTip(("感知未启用/不可达" if state is None and snk
                         else ("该球桌无 SNK 标识" if not snk else
                               f"frps xtcp proxy 状态：{state}")))
        if snk and state is not None:
            cell.setForeground(QColor(SEMANTIC[color_key]))
        return cell

    def _refresh_frps_column(self):
        """frps 名单刷新后仅重绘该列。"""
        col = next((i for i, (k, _, _) in enumerate(TABLE_COLUMNS)
                    if k == "frps_online"), -1)
        if col < 0:
            return
        snk_col = next((i for i, (k, _, _) in enumerate(TABLE_COLUMNS)
                        if k == "snk_code"), col)
        info_fg = QColor(SEMANTIC["info"])
        tbl = self._table
        for r in range(tbl.rowCount()):
            snk_item = tbl.item(r, snk_col)
            snk = snk_item.text().strip() if snk_item else ""
            state = get_frps_client().online(snk) if snk else None
            text, color_key = self._FRPS_CELL.get(state, self._FRPS_CELL[None])
            cell = tbl.item(r, col)
            if cell is None:
                cell = QTableWidgetItem(text if snk else "—")
                tbl.setItem(r, col, cell)
            else:
                cell.setText(text if snk else "—")
            if snk and state is not None:
                cell.setForeground(QColor(SEMANTIC[color_key]))
            else:
                cell.setForeground(info_fg)

    def update_frps_column(self):
        """供 frps proxies_changed 信号驱动的实时刷新入口。页面不可见时跳过重绘：隐藏页面的行数据没人看，刷了纯属白耗 CPU。"""
        if self.isVisible():
            self._refresh_frps_column()

    def _update_pager(self, keyword="", ver_tip="", ver_err=""):
        """按总数/页大小重算页码并同步分页控件与状态文本。总页数用 ceil 现算而不缓存：搜索或筛选一变总数就变，缓存极易失真；页码再夹回 1..total_pages，防止删数据后停在空白页。"""
        total_pages = max(1, math.ceil(self._total / self._page_size))
        self._page_no = min(self._page_no, total_pages)
        self._lbl_page.setText(f"{self._page_no}/{total_pages}")
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < total_pages)
        # 生效中的条件全写进计数文本：反选这种「看不见的取反」尤其要明示，否则导出/截图出去的数字没人说得清是什么口径
        tips = []
        if keyword:
            tips.append(f"搜索: {keyword}")
        if ver_tip:
            tips.append(ver_tip)
        if ver_err:
            tips.append("版本号条件无效，已忽略")
        self._pager_tips = tips
        self._refresh_count_label()

    # 多选与批量操作
    # 同步规则：
    # - 进入/退出/增减选中：全部由 itemSelectionChanged → _on_selection_changed→ _sync_selection_ui 一次刷新
    # - 重查/翻页/搜索/筛选/排序/同步落库刷新：显式 clearSelection 清空本页选区——不跨页保留看不见的选中行，避免对非当前页数据误执行批量操作
    # - 选中口径：表格是单元格选区，「已选 k 条」按有选中单元格的行去重计数，一条 = 一行球桌记录，与底部「共 N 条」单位一致

    def _build_batch_bar(self):
        """构建多选批量操作条：全选本页+ 已选计数 + 批量动作 + 取消选择。"""
        bar = QWidget(self)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(0, 0, 0, 4)
        lay.setSpacing(8)
        self._batch_chk_all = CheckBox("全选本页", bar)
        self._batch_chk_all.setToolTip("未选/半选时点击全选本页；已全选时点击清空选择")
        self._batch_chk_all.checkStateChanged.connect(self._on_batch_toggle_all)
        lay.addWidget(self._batch_chk_all)

        self._batch_lbl = BodyLabel("已选 0 条", bar)
        lay.addWidget(self._batch_lbl)

        self._btn_batch_copy_names = PushButton(FluentIcon.COPY, "复制桌号", bar)
        self._btn_batch_copy_names.setToolTip("复制选中行的球桌号，每行一个")
        self._btn_batch_copy_names.clicked.connect(
            lambda: self._copy_selected_text("names"))
        lay.addWidget(self._btn_batch_copy_names)

        self._btn_batch_export = PushButton(FluentIcon.DOWNLOAD, "导出选中", bar)
        self._btn_batch_export.setToolTip("把选中的行导出为 Excel（只含选中行）")
        self._btn_batch_export.clicked.connect(self._export_selected)
        lay.addWidget(self._btn_batch_export)

        self._btn_batch_todesk = PushButton(FluentIcon.PLAY, "批量打开 ToDesk", bar)
        self._btn_batch_todesk.setToolTip(
            f"对选中行中有 ToDesk 号且有设备编码的球桌下发打开指令"
            f"（队列限流：同时最多 {_BATCH_TODESK_CONCURRENCY} 台，其余自动排队）")
        self._btn_batch_todesk.clicked.connect(self._batch_open_todesk)
        lay.addWidget(self._btn_batch_todesk)

        # 「更多复制」收低频复制口径，避免一排塞六七个按钮在窄窗口换行/挤压
        self._btn_batch_more = TransparentDropDownPushButton("更多复制", bar)
        menu = RoundMenu("更多复制", self._btn_batch_more)
        for text, kind in (
                ("复制选中内容", "cells"),
                ("复制选中整行", "rows"),
                ("复制 ToDesk 号", "todesk"),
                ("复制 SNK 标识", "snk")):
            act = Action(FluentIcon.COPY, text, bar)
            act.triggered.connect(
                lambda _=False, k=kind: self._copy_selected_text(k))
            menu.addAction(act)
        _patch_menu_animation(menu)
        self._btn_batch_more.setMenu(menu)
        lay.addWidget(self._btn_batch_more)

        self._btn_batch_clear = PushButton(FluentIcon.CANCEL, "取消选择", bar)
        self._btn_batch_clear.setToolTip("清空当前页全部选中项")
        self._btn_batch_clear.clicked.connect(self._clear_selection)
        lay.addWidget(self._btn_batch_clear)
        lay.addStretch(1)
        bar.setVisible(False)
        return bar

    def _selected_row_indices(self):
        """当前有选中单元格的行号——所有批量动作与计数的唯一口径。"""
        return sorted({it.row() for it in self._table.selectedItems()})

    def _refresh_count_label(self):
        """刷新底部计数文本：未选中保持原「共 N 条」，有选中追加选中摘要。"""
        tips = list(self._pager_tips)
        sel_tip = _selection_summary_tip(
            len(self._selected_row_indices()), self._table.rowCount())
        if sel_tip:
            tips.append(sel_tip)
        suffix = f"（{'　'.join(tips)}）" if tips else ""
        self._lbl_info.setText(f"共 {self._total} 条{suffix}")

    def _on_selection_changed(self):
        """表格选区变化入口。"""
        self._sync_selection_ui()

    def _sync_selection_ui(self):
        """按当前选区统一同步底部计数、批量条、全选三态与按钮可用态。"""
        rows = self._selected_row_indices()
        k = len(rows)
        total_rows = self._table.rowCount()
        self._refresh_count_label()
        self._batch_bar.setVisible(k > 0)
        self._batch_lbl.setText(f"已选 {k} 条")
        if k == 0 or total_rows == 0:
            chk = Qt.CheckState.Unchecked
        elif k >= total_rows:
            chk = Qt.CheckState.Checked
        else:
            chk = Qt.CheckState.PartiallyChecked
        self._batch_chk_all.blockSignals(True)
        self._batch_chk_all.setCheckState(chk)
        self._batch_chk_all.blockSignals(False)
        self._batch_chk_prev = chk
        # 按钮可用态：无选中全部禁用；ToDesk 看候选数
        for btn in (self._btn_batch_copy_names, self._btn_batch_export,
                    self._btn_batch_more, self._btn_batch_clear):
            btn.setEnabled(k > 0)
        targets = self._selected_todesk_targets()
        self._btn_batch_todesk.setEnabled(bool(targets))
        if targets:
            self._btn_batch_todesk.setToolTip(
                f"对 {len(targets)} 台可下发的球桌下发打开指令"
                f"（同时最多 {_BATCH_TODESK_CONCURRENCY} 台并发，其余自动排队；"
                f"已自动跳过无 ToDesk 号/设备编码的行）")
        else:
            self._btn_batch_todesk.setToolTip("选中行均缺少 ToDesk 号或设备编码，无法下发")

    def _on_batch_toggle_all(self, _state=None):
        """全选框点击：未选或半选 → 全选本页；已全选 → 清空选择。不靠 Qt 自带 tristate 的点击顺序，用上一次同步保存的 _batch_chk_prev 决定方向，块信号防中途多次触发同步。"""
        want_all = (self._batch_chk_prev != Qt.CheckState.Checked)
        self._table.blockSignals(True)
        try:
            if want_all:
                self._table.selectAll()
            else:
                self._table.clearSelection()
        finally:
            self._table.blockSignals(False)
        self._sync_selection_ui()

    def _clear_selection(self):
        """清空选择并立即同步。"""
        self._table.clearSelection()
        self._sync_selection_ui()

    def _selected_row_dicts(self):
        """选中行对应的查询 dict 行。"""
        out = []
        for r in self._selected_row_indices():
            if 0 <= r < len(self._current_rows):
                out.append(self._current_rows[r])
        return out

    def _copy_selected_text(self, kind):
        """批量复制：cells=选中单元格，rows=选中整行，names=桌号，todesk/snk=去空去重。"""
        rows = self._selected_row_indices()
        if not rows:
            return
        if kind == "cells":
            _copy_table_selection(self._table)
            return
        col_of = {k: i for i, (k, _t, _w) in enumerate(TABLE_COLUMNS)}
        if kind == "rows":
            lines = []
            for r in rows:
                vals = []
                for c in range(len(TABLE_COLUMNS)):
                    it = self._table.item(r, c)
                    vals.append((it.text() if it else "").replace("\n", " "))
                lines.append("\t".join(vals))
            if lines:
                QApplication.clipboard().setText("\n".join(lines))
                show_info_bar(f"已复制 {len(lines)} 行记录到剪贴板", "success",
                              parent=self, duration=2000)
            return
        # 单列提取：names / todesk / snk
        key_map = {"names": "name", "todesk": "todesk_id", "snk": "snk_code"}
        label_map = {"names": "球桌号", "todesk": "ToDesk 号", "snk": "SNK 标识"}
        col = col_of[key_map[kind]]
        vals = []
        for r in rows:
            it = self._table.item(r, col)
            v = (it.text() if it else "").strip()
            if v and (kind == "names" or v not in vals):
                vals.append(v)
        if not vals:
            show_info_bar(f"选中行没有可复制的{label_map[kind]}", "warning",
                          parent=self, duration=2500)
            return
        QApplication.clipboard().setText("\n".join(vals))
        show_info_bar(f"已复制 {len(vals)} 个{label_map[kind]}", "success",
                      parent=self, duration=2000)

    def _export_selected(self):
        """导出选中行为 Excel。"""
        dicts = self._selected_row_dicts()
        if not dicts:
            return
        default = (f"球桌选中_{len(dicts)}条_"
                   f"{datetime.now().strftime('%Y-%m-%d')}.xlsx")
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出选中", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = [t for k, t, _w in TABLE_COLUMNS if k != "frps_online"]
        keys = [k for k, _t, _w in TABLE_COLUMNS if k != "frps_online"]
        try:
            n = _write_table_xlsx(path, header, keys, dicts)
        except OSError as e:
            show_info_bar(str(e), "error", title="导出失败",
                          parent=self, duration=4000)
            return
        show_info_bar(f"已导出 {n} 条选中记录", "success",
                      parent=self, duration=2500)
        _show_export_bar(self, path, n)

    def _selected_todesk_targets(self):
        """选中行里可下发 ToDesk 打开的设备。"""
        col = self._todesk_col()
        name_col = next((i for i, (k, _t, _w) in enumerate(TABLE_COLUMNS)
                         if k == "name"), 0)
        out, seen = [], set()
        if col < 0:
            return out
        for r in self._selected_row_indices():
            it = self._table.item(r, col)
            if it is None or not it.text().strip():
                continue
            dev = str(it.data(Qt.ItemDataRole.UserRole + 1) or "").strip()
            if not dev or dev in seen:
                continue
            seen.add(dev)
            name_it = self._table.item(r, name_col)
            out.append((dev, name_it.text().strip() if name_it else "",
                        str(it.data(Qt.ItemDataRole.UserRole) or "")))
        return out

    def _batch_open_todesk(self):
        """批量下发 ToDesk 打开：过滤可下发目标 → 确认 → 队列限流下发。

        不限单次总台数：同时最多并发 _BATCH_TODESK_CONCURRENCY 个 worker，
        其余入 FIFO 队列由 worker 完成回调依次补位；超过 _BATCH_TODESK_WARN 台
        给强提示并列出前 5 个桌号，防 Ctrl+A 误全选批量拉起。
        """
        targets = self._selected_todesk_targets()
        if not targets:
            show_info_bar("选中行没有可下发的 ToDesk 设备（需有 ToDesk 号和设备编码）",
                          "warning", title="无法操作", parent=self, duration=3000)
            return
        n = len(targets)
        skip = len(self._selected_row_indices()) - n
        text = (f"将对选中的 {n} 台球桌下发 ToDesk 打开指令。\n"
                f"队列限流下发：同时最多 {_BATCH_TODESK_CONCURRENCY} 台，其余自动排队依次下发。\n"
                "收到设备开启回报后，对应球桌的 ToDesk 字体变绿。")
        if skip > 0:
            text += f"\n另有 {skip} 行缺少 ToDesk 号或设备编码，已自动跳过。"
        if n > _BATCH_TODESK_WARN:
            preview = "、".join(name for _d, name, _s in targets[:5])
            text += (f"\n\n【请核对】本次下发数量较多（共 {n} 台），将拉起大量球房远程通道：\n"
                     f"前 5 个球桌：{preview} 等。\n"
                     "请确认不是误全选（如 Ctrl+A 全选后误点）。")
        box = MessageBox("批量打开 ToDesk", text, self)
        box.yesButton.setText("批量打开" if n <= _BATCH_TODESK_WARN
                              else f"确认下发 {n} 台")
        box.cancelButton.setText("取消")
        if not box.exec():
            return
        self._enqueue_todesk_batch(targets)

    def _enqueue_todesk_batch(self, targets):
        """把目标并入待下发队列并按并发上限启动（按 device_code 去重防重复入队）"""
        queued_devs = {t[0] for t in self._todesk_queue}
        fresh = [t for t in targets if t[0] not in queued_devs]
        if not fresh:
            return 0
        if not self._todesk_queue and self._todesk_queue_total == 0:
            self._todesk_queue_total = 0
        self._todesk_queue.extend(fresh)
        self._todesk_queue_total += len(fresh)
        self._pump_todesk_queue()
        return len(fresh)

    def _pump_todesk_queue(self):
        """从队列补位启动 worker，把并发数维持在 _BATCH_TODESK_CONCURRENCY 以内"""
        try:
            while (self._todesk_queue
                   and len(self._todesk_workers) < _BATCH_TODESK_CONCURRENCY):
                dev, name, old_status = self._todesk_queue.pop(0)
                self._start_todesk_worker(dev, name, old_status, quiet=True)
        except RuntimeError:
            # 页面 C++ 对象在窗口关闭销毁途中：丢弃剩余队列，不再启动新线程
            self._todesk_queue.clear()
            self._todesk_queue_total = 0
            return
        # 批次汇总提示用同 key 就地覆盖：有剩余报排队数，清空报全部启动完
        total = self._todesk_queue_total
        if not total:
            return
        bar_key = f"todesk-batch:{id(self)}"
        if self._todesk_queue:
            show_info_bar(
                f"批量 ToDesk：已启动 {total - len(self._todesk_queue)}/{total} 台，"
                f"其余 {len(self._todesk_queue)} 台排队中（并发上限 {_BATCH_TODESK_CONCURRENCY}）",
                "info", title="批量 ToDesk", parent=self, duration=30000,
                key=bar_key)
        else:
            self._todesk_queue_total = 0
            show_info_bar(
                f"批量 ToDesk：{total} 台指令已全部启动下发，收到开启回报后字体变绿",
                "success", title="批量 ToDesk", parent=self, duration=8000,
                key=bar_key)

    # 交互

    def _on_header_clicked(self, column):
        """表头三态循环：升序 → 降序 → 还原默认排序。换列一律从升序开始，避免继承上一列降序出现「点了升序箭头却按降序排」；还原时清空排序字段并藏箭头，查询层回默认 id DESC；每次状态都变，排序变化回第一页重查。"""
        if not (0 <= column < len(TABLE_COLUMNS)):
            return
        key = TABLE_COLUMNS[column][0]
        if key == self._sort_key and self._sort_desc:
            self._sort_key = ""
            self._sort_desc = False
            self._table.horizontalHeader().setSortIndicatorShown(False)
        else:
            desc = (not self._sort_desc) if key == self._sort_key else False
            order = (Qt.SortOrder.DescendingOrder if desc
                     else Qt.SortOrder.AscendingOrder)
            self._table.setSortIndicator(column, order)
            self._sort_key = key
            self._sort_desc = desc
        self._page_no = 1
        self._load_local()

    def _on_search_input(self, _=""):
        """搜索输入防抖入口：重启 300ms 定时器，连续输入合并为一次查询。定时器是单次触发且每次输入都重新计时，只有停手 300ms 才真正查库。"""
        self._search_timer.start()

    def _do_search(self):
        """搜索防抖到期：回到第一页按当前关键词重查。关键词变了旧页码就没有意义，必须回到第 1 页。"""
        self._page_no = 1
        self._load_local()

    def _status_filter(self) -> str:
        """当前在线状态筛选值：「全部状态」→ 空串。"""
        text = self._status_combo.text()
        return "" if text == "全部状态" else text

    def _on_status_changed(self, _text=""):
        """在线状态切换：行集变了页码必然失效，回第一页重查。"""
        self._page_no = 1
        self._load_local()

    # 版本号筛选

    def _version_op(self) -> str:
        """下拉文案 → 查询层 op。"""
        return dict(_VER_MODES).get(self._ver_mode.text(), "contains")

    def _sync_version_placeholder(self):
        """按当前比较口径刷新输入框占位文案。"""
        op = self._version_op()
        self._ver_edit.setPlaceholderText(
            _VER_PLACEHOLDERS.get(op, _VER_NUM_PLACEHOLDER))

    def _version_args(self) -> tuple:
        """版本筛选参数 (kw, op, invert)，并刷新 _ver_err。表格与导出共用这一份口径，避免「看到的」和「导出的」不一致。非法输入在这里就置空，不把无效条件传给查询层。"""
        text = self._ver_edit.text().strip()
        op, invert = self._version_op(), self._ver_invert.isChecked()
        self._ver_err = ""
        if not text:
            return "", op, invert
        try:
            table_db.parse_version_filter(text, op)
        except ValueError as e:
            self._ver_err = str(e)
            return "", op, invert
        return text, op, invert

    def _version_tip(self) -> str:
        """版本条件摘要；未启用或非法时返回空串。报解析后的生效口径而不是下拉文案 + 原始输入：用户写 >=200074 时下拉可能还停在「低于」。调用前 _version_args 已验过，此处不会抛错。"""
        text = self._ver_edit.text().strip()
        if not text or self._ver_err:
            return ""
        op, values = table_db.parse_version_filter(text, self._version_op())
        invert = self._ver_invert.isChecked()
        if op == "ne":
            # 与 build_version_cond 同口径归一，否则 != 叠加反选会报成双重否定
            op, invert = "eq", not invert
        shown = "~".join(str(v) for v in values) if op == "between" else str(values[0])
        inv = "（反选）" if invert else ""
        return f"版本 {_VER_OP_LABELS.get(op, op)} {shown}{inv}"

    def _on_version_mode_changed(self, _text=""):
        """比较口径切换：占位文案跟着变，条件已填则立即重查。不走防抖：下拉是离散动作，再等 300ms 只会让人觉得没反应。"""
        self._sync_version_placeholder()
        self._page_no = 1
        self._load_local()

    def _on_version_inverted(self, checked):
        """反选开关：取反版本条件后回第一页重查。空条件时先给一句引导：否则点了没任何变化，会被当成按钮失灵。"""
        if checked and not self._ver_edit.text().strip():
            show_info_bar("先填版本号条件，反选即排除命中的球桌", "info",
                          title="反选", parent=self, duration=2500,
                          key=f"ver:{id(self)}")
        self._page_no = 1
        self._load_local()

    def _on_prev_page(self):
        """上一页。"""
        if self._page_no > 1:
            self._page_no -= 1
            self._load_local()

    def _on_next_page(self):
        """下一页末页保护。末页判断同样用 ceil 现算，理由与 _update_pager 一致：不缓存总页数。"""
        if self._page_no < max(1, math.ceil(self._total / self._page_size)):
            self._page_no += 1
            self._load_local()

    def _on_page_size_changed(self, text):
        """每页条数变更：回第一页重查。text 来自下拉框，理论上都是数字；int 失败直接返回，不弹错也不重查。"""
        try:
            size = int(text)
        except ValueError:
            return
        if size != self._page_size:
            self._page_size = size
            self._page_no = 1
            self._load_local()

    def _toggle_col(self, col_idx, visible):
        """列显隐切换：维护隐藏集合并同步表头。_hidden_cols 是唯一事实来源，菜单勾选态与表格可见性都从它派生。"""
        if visible:
            self._hidden_cols.discard(col_idx)
        else:
            self._hidden_cols.add(col_idx)
        self._table.setColumnHidden(col_idx, not visible)

    def _toggle_test_data(self, state):
        """「公司测试」数据显隐切换：回到第一页重新查询。三个 _show_* 开关都会改变 SQL 的 WHERE 条件，行集变了页码必然失效。"""
        self._show_test = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_manual_data(self, state):
        """「手动版本」设备显隐切换：回到第一页重新查询。判定依据是接口 tableType=2，由查询层实现，本页只负责传标志位。"""
        self._show_manual = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_tuidan_data(self, state):
        """「退单设备」显隐切换：回到第一页重新查询。退单设备默认隐藏：它们已被回收，混在在用设备里会干扰日常巡检。"""
        self._show_tuidan = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _show_copy_menu(self, pos):
        """右键菜单：单选给原整行菜单；多选且右键在选区内给批量菜单。右键点在未选中的行上：把选中切到该行，避免菜单作用行与用户点的不一致。"""
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        row = idx.row()
        if row not in self._selected_row_indices():
            self._table.selectRow(row)
            self._sync_selection_ui()
        sel_rows = self._selected_row_indices()
        if len(sel_rows) > 1:
            menu = self._build_batch_menu(len(sel_rows))
            menu.exec_(self._table.viewport().mapToGlobal(pos),
                       aniType=_popup_ani_type())
            return
        col = idx.column()
        # 操作列不是数据列，右键按整行菜单处理
        col_key = (TABLE_COLUMNS[col][0]
                   if 0 <= col < len(TABLE_COLUMNS) else None)
        menu = self._build_row_menu(row, col_key)
        menu.exec_(self._table.viewport().mapToGlobal(pos),
                   aniType=_popup_ani_type())

    def _build_batch_menu(self, count):
        """多选右键批量菜单：只放对选中集合整体生效的动作，避免误改最后一行。"""
        menu = RoundMenu(parent=self._table)
        tip = Action(FluentIcon.INFO, f"已选 {count} 条记录", self._table)
        tip.setEnabled(False)
        menu.addAction(tip)
        for text, kind in (
                ("复制选中内容", "cells"),
                ("复制选中整行", "rows"),
                ("复制球桌号", "names"),
                ("复制 ToDesk 号", "todesk"),
                ("复制 SNK 标识", "snk")):
            act = Action(FluentIcon.COPY, text, self._table)
            act.triggered.connect(
                lambda _=False, k=kind: self._copy_selected_text(k))
            menu.addAction(act)
        menu.addSeparator()
        act_export = Action(FluentIcon.DOWNLOAD,
                            f"导出选中为 Excel（{count} 条）", self._table)
        act_export.triggered.connect(self._export_selected)
        menu.addAction(act_export)
        targets = self._selected_todesk_targets()
        act_td = Action(FluentIcon.PLAY,
                        f"批量打开 ToDesk（{len(targets)} 台）", self._table)
        act_td.setEnabled(bool(targets))
        act_td.triggered.connect(self._batch_open_todesk)
        menu.addAction(act_td)
        menu.addSeparator()
        act_all = Action(FluentIcon.CHECKBOX, "全选本页", self._table)
        act_all.triggered.connect(lambda: self._select_all_page())
        menu.addAction(act_all)
        act_clear = Action(FluentIcon.CANCEL, "取消选择", self._table)
        act_clear.triggered.connect(self._clear_selection)
        menu.addAction(act_clear)
        return menu

    def _select_all_page(self):
        """选中本页全部行。"""
        self._table.blockSignals(True)
        try:
            self._table.selectAll()
        finally:
            self._table.blockSignals(False)
        self._sync_selection_ui()

    def _on_ops_clicked(self, row, col):
        """点击行尾「操作」列：弹出整行操作菜单。"""
        if col != getattr(self, "_ops_col", -1) or row < 0:
            return
        menu = self._build_row_menu(row, None)
        menu.exec_(QCursor.pos(), aniType=_popup_ani_type())

    def _build_row_menu(self, row, col_key=None):
        """构建指定行的操作菜单。col_key 为右键命中的列键：SNK / ToDesk 项沿用「点哪列出哪项」的旧习惯；操作列传 None 表示整行菜单，SNK 修改与打开 ToDesk 都给出。"""
        menu = RoundMenu(parent=self._table)
        act = Action(FluentIcon.COPY, "复制", self._table)
        act.triggered.connect(lambda: _copy_table_selection(self._table))
        menu.addAction(act)
        # 列索引按 TABLE_COLUMNS 动态定位，避免插列后写死下标漂移
        col_of = {k: i for i, (k, _t, _w) in enumerate(TABLE_COLUMNS)}
        name_item = self._table.item(row, 0)
        table_name = name_item.text().strip() if name_item else ""
        table_id = name_item.data(Qt.ItemDataRole.UserRole) if name_item else None
        # SNK 标识：无 snk 设备的远程入口依赖此值，支持手动写入/修改
        if col_key in (None, "snk_code") and table_name:
            snk_item = self._table.item(row, col_of.get("snk_code", 7))
            current = snk_item.text().strip() if snk_item else ""
            act_snk = Action(FluentIcon.EDIT, "修改 SNK 标识", self._table)
            act_snk.triggered.connect(
                lambda _=False, n=table_name, c=current, tid=table_id: self._edit_snk(n, c, table_id=tid))
            menu.addAction(act_snk)
        # 打开 ToDesk：菜单固定只保留打开入口，不随字体颜色或历史状态变成关闭
        if col_key in (None, "todesk_id"):
            td_item = self._table.item(row, col_of.get("todesk_id", 5))
            if td_item and td_item.text().strip():
                act_td = Action(FluentIcon.PLAY, "打开 ToDesk", self._table)
                act_td.setToolTip("下发打开指令，收到设备回报后字体变绿")
                if not str(td_item.data(Qt.ItemDataRole.UserRole + 1) or "").strip():
                    # 无设备编码无法下发
                    act_td.setEnabled(False)
                    act_td.setToolTip("该球桌无设备编码，无法下发指令")
                else:
                    act_td.triggered.connect(
                        lambda _=False, r=row: self._toggle_todesk(r))
                menu.addAction(act_td)
        # 远程连接入口，与设备状态页交互一致
        self._add_remote_actions(menu, row)
        # 售后记录入口：按桌号反查售后面板
        if table_name:
            act_as = Action(FluentIcon.PEOPLE, "查看售后记录", self._table)
            act_as.triggered.connect(
                lambda _=False, n=table_name: self._open_aftersale_for_table(n))
            menu.addAction(act_as)
        return menu

    def _open_aftersale_for_table(self, table_name):
        """打开售后记录并按桌号预筛选。优先走主窗口内嵌路由；宿主无内嵌路由时兜底打开独立售后面板。"""
        win = self.window()
        router = getattr(win, "open_aftersale_records_for", None)
        if router is not None:
            router(table_name)
            return
        from windows.aftersale_panel import AftersalePanelWindow
        panel = getattr(win, "_aftersale_panel_ref", None)
        if panel is None:
            panel = AftersalePanelWindow()
            panel.destroyed.connect(
                lambda: setattr(win, "_aftersale_panel_ref", None))
            win._aftersale_panel_ref = panel
        panel.open_records_for_table(table_name)
        panel.show()
        panel.raise_()

    def _add_remote_actions(self, menu, row_idx):
        """右键菜单追加远程连接入口。snk 优先取行数据 snk_code 列，兜底再从 remark 正则解析；两者皆无则该球桌不可远程。"""
        # 列索引按 TABLE_COLUMNS 动态定位；球桌号恒为第 0 列
        col_of = {k: i for i, (k, _, _) in enumerate(TABLE_COLUMNS)}
        snk_item = self._table.item(row_idx, col_of.get("snk_code", 6))
        remark_item = self._table.item(row_idx, col_of.get("remark", 3))
        table_item = self._table.item(row_idx, 0)
        table_id = table_item.text().strip() if table_item else ""
        snk = (snk_item.text().strip() if snk_item else "") or \
            table_db.parse_snk_code(remark_item.text() if remark_item else "")
        menu.addSeparator()
        remote_items = [
            ("ssh", FluentIcon.COMMAND_PROMPT, "SSH 终端"),
            ("sftp", FluentIcon.FOLDER, "SFTP 文件管理"),
        ]
        if not snk:
            # 置灰但可见：提示功能存在，仅该球桌缺 snk 配置不可用
            tip = Action(FluentIcon.INFO, "该球桌无 snk 标识，无法远程", self._table)
            tip.setEnabled(False)
            menu.addAction(tip)
        for kind, icon, label in remote_items:
            act = Action(icon, label if snk else f"{label}（无 snk）", self._table)
            act.setEnabled(bool(snk))
            if snk:
                act.triggered.connect(
                    lambda _=False, k=kind: self._open_remote_session(k, snk, table_id))
            menu.addAction(act)

    def _open_remote_session(self, kind, snk, table_id):
        """后台查设备状态 → 离线确认 → 委托会话中心建立 xtcp 隧道。"""
        # 与会话中心共用同一个 key：后续「正在建立远程连接」就地更新这条，全程只有一条提示，不会退回此前反馈过的连续两条 InfoBar
        bar_key = _session_bar_key(kind, snk, self)
        # 检查放后台后用户可能等不及连点；不防重会叠出多个离线确认框
        pending = getattr(self, '_remote_check_worker', None)
        if pending is not None and pending.isRunning():
            show_info_bar("正在检查设备状态，请稍候", "warning",
                          title="远程连接", parent=self, key=bar_key)
            return
        show_info_bar("正在检查设备状态…", "info", title="远程连接",
                      parent=self, duration=15000, key=bar_key)
        w = _DBQueryWorker(table_db.get_latest_kd_status, table_id)
        self._remote_check_worker = w
        w.result_ready.connect(
            lambda latest, k=kind, s=snk, t=table_id, b=bar_key:
            self._open_remote_after_check(k, s, t, latest, b))
        # 查询失败沿用原语义：静默跳过前置检查，照常尝试连接
        w.error.connect(
            lambda _m, k=kind, s=snk, t=table_id, b=bar_key:
            self._open_remote_after_check(k, s, t, {}, b))
        w.start()

    def _open_remote_after_check(self, kind, snk, table_id, latest, bar_key):
        """前置检查回执：离线时先确认，再统一交给远程会话中心。"""
        try:
            if latest and latest.get("status") == "0":
                if not _confirm_offline_connect(
                        self, latest.get("file_path") or "未知"):
                    show_info_bar("已取消连接", "info", title="远程连接",
                                  parent=self, key=bar_key)
                    return
        except Exception:
            pass
        bridge = getattr(self.window(), "_remote_bridge", None)
        if bridge is None:
            show_info_bar("远程桥接未初始化", "error",
                          title="无法远程", parent=self, key=bar_key)
            return
        bridge.open_session(kind, snk, table_id, notifier=self, source="球桌管理")

    def _export_xlsx(self):
        """B6 导出当前搜索结果为 Excel 导出走查询层 unpaged 全量通道。被 Excel 自动识别成日期。"""
        keyword = self._search_edit.text().strip()
        default = f"球桌数据_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出 Excel", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        if self._export_worker and self._export_worker.isRunning():
            show_info_bar("已有导出进行中，请稍候", "warning",
                          title="提示", parent=self, duration=2000)
            return
        # 复用异步查询机制：一次拉取当前条件下的全部记录后写文件遵循当前「公司测试」「手动版本」、在线状态与版本号筛选
        ver_kw, ver_op, ver_inv = self._version_args()
        if self._ver_err:
            # 与 _load_local 同一提示：导出同样忽略了非法条件，必须明说，否则用户以为导出了筛选结果，实际拿到的是未筛选口径
            show_info_bar(self._ver_err, "warning", title="版本号条件无效",
                          parent=self, duration=3000, key=f"ver:{id(self)}")
        sort_key = getattr(self, "_sort_key", "")
        self._export_worker = _DBQueryWorker(
            table_db.query_page, 1, 0, keyword,
            include_test=self._show_test, include_manual=self._show_manual,
            include_tuidan=self._show_tuidan,
            online_status=self._status_filter(), version_kw=ver_kw,
            version_mode=ver_op, version_invert=ver_inv,
            order_by=(sort_key
                      if sort_key in table_db.TABLE_SORTABLE_COLUMNS else ""),
            desc=bool(getattr(self, "_sort_desc", False)), unpaged=True)
        self._export_worker.result_ready.connect(
            lambda result, p=path: self._on_export_query(result, p))
        self._export_worker.error.connect(
            lambda msg: show_info_bar(str(msg).split(chr(10))[0], "error",
                                      title="导出失败", parent=self, duration=4000))
        self._export_worker.start()

    def _on_export_query(self, result, path):
        """导出查询完成：全量记录写 xlsx，成功后提示并可定位文件。派生列没有对应 DB 字段，收集表头时直接跳过。"""
        _total, rows = result
        if getattr(self, "_sort_key", "") == "frps_online":
            # frps 在线是实时感知值，SQL 不含该列：导出前按当前方向补排序
            rows = _sort_rows_by_frps(
                rows, desc=bool(getattr(self, "_sort_desc", False)))
        header = []
        keys = []
        for k, t, _w in TABLE_COLUMNS:
            if k == "frps_online":
                continue  # 派生列无 DB 字段，不参与导出
            header.append(t)
            keys.append(k)
        try:
            _write_table_xlsx(path, header, keys, rows)
        except OSError as e:
            show_info_bar(str(e), "error",
                          title="导出失败", parent=self, duration=4000)
            return
        _show_export_bar(self, path, len(rows))

    def _edit_snk(self, table_name, current, table_id=None):
        """弹窗手动写入/修改指定球桌的 snk 标识，保存后刷新当前页。"""
        dlg = EditSnkDialog(self, table_name, current)
        dlg.yesButton.setText("保存")
        dlg.cancelButton.setText("取消")
        if not dlg.exec():
            return
        new_snk = dlg.edit.text().strip()
        bar_key = f"snk:{id(self)}:{table_name}"
        show_info_bar("正在保存 SNK 标识…", "info", title="SNK",
                      parent=self, duration=15000, key=bar_key)
        # 统一按行 id 精确写 SNK；缺 id 的旧调用路径才回退按名称
        fn = table_db.update_snk_by_id if table_id else table_db.update_snk_by_name
        arg1 = int(table_id) if table_id else table_name
        w = _DBQueryWorker(fn, arg1, new_snk)
        w.result_ready.connect(
            lambda affected, t=table_name, v=new_snk, b=bar_key:
            self._on_snk_saved(t, v, affected, b))
        w.error.connect(
            lambda msg, b=bar_key: self._on_snk_save_error(msg, b))
        w.start()

    def _on_snk_saved(self, table_name, new_snk, affected, bar_key):
        """保存回执：成功才重查当前页，0 行说明桌号已被同步改掉。"""
        if affected:
            self._load_local()
            show_info_bar(f"球桌「{table_name}」SNK 标识已更新为「{new_snk or '空'}」",
                          "success", title="已保存", parent=self, key=bar_key)
        else:
            show_info_bar("未找到匹配的球桌记录", "warning",
                          title="未修改", parent=self, key=bar_key)

    def _on_snk_save_error(self, msg, bar_key):
        """写库失败就地更新那一条提示，不再往日志里打整段 traceback。"""
        show_info_bar(f"保存失败：{str(msg).split(chr(10))[0]}", "error",
                      title="SNK 保存失败", parent=self, key=bar_key)

    # ToDesk 打开

    def _todesk_col(self) -> int:
        """ToDesk 号列索引。返回 -1 表示当前列定义里没有这一列，所有调用方都先判 -1 再取值。"""
        for i, (key, _, _) in enumerate(TABLE_COLUMNS):
            if key == "todesk_id":
                return i
        return -1

    def _todesk_bar_key(self, device_code):
        """带页面实例 id：双宿主下同一设备可能同时出现在 Hub 与弹出窗口。_keyed_bars 是模块级字典，不带宿主标识会让两个窗口共用一条提示。"""
        return f"todesk:{id(self)}:{device_code}"

    def _row_of_todesk(self, target, col):
        """行号直用；字符串按设备编码扫描，避免翻页/同步后旧行号指向别的球桌。回调统一传设备编码而不是 row：一次下发要等十几秒，期间用户很可能翻页或触发同步，行号会失效甚至指向另一台设备。"""
        if isinstance(target, int):
            return target
        code = str(target or "").strip()
        if not code:
            return -1
        for r in range(self._table.rowCount()):
            it = self._table.item(r, col)
            if it and str(it.data(Qt.ItemDataRole.UserRole + 1) or "").strip() == code:
                return r
        return -1

    def _set_todesk_cell(self, target, status="", busy=False, note=""):
        """原地刷新 ToDesk 号单元格着色与 tooltip。busy=True 只改 tooltip、保留原前景色与 UserRole：下发中、服务端受理、超时未回报和失败都不改颜色；仅收到开启回报后走非 busy 分支置绿。"""
        col = self._todesk_col()
        if col < 0:
            return
        row = self._row_of_todesk(target, col)
        if row < 0:
            return
        item = self._table.item(row, col)
        if item is None:
            return
        tip = item.text().strip()
        suffix = f"（{note}）" if note else ""
        if busy:
            item.setToolTip(f"{tip}\n{note or 'ToDesk 指令下发中，等待设备回报…'}")
            return
        item.setData(Qt.ItemDataRole.UserRole, str(status or ""))
        # 判色与文案都走模块级同一口径，不在此重写规则
        if _is_todesk_on(status):
            item.setForeground(QColor(SEMANTIC["success"]))
        else:
            item.setForeground(
                self._table.palette().color(QPalette.ColorRole.Text))
        item.setToolTip(
            f"{tip}\nToDesk 状态：{_todesk_state_text(status)}{suffix}")

    def _toggle_todesk(self, row):
        """右键打开 ToDesk：确认 → 后台异步下发开启指令 → 收到设备回报才置绿。"""
        col = self._todesk_col()
        if col < 0:
            return
        item = self._table.item(row, col)
        if item is None or not item.text().strip():
            return
        device_code = str(item.data(Qt.ItemDataRole.UserRole + 1) or "").strip()
        if not device_code:
            show_info_bar("该球桌无设备编码，无法下发指令", "warning",
                          title="无法操作", parent=self, duration=2500)
            return
        name_item = self._table.item(row, 0)
        table_name = name_item.text().strip() if name_item else ""
        old_status = str(item.data(Qt.ItemDataRole.UserRole) or "")
        turn_on = True
        box = MessageBox(
            "确认打开 ToDesk",
            f"将对球桌「{table_name}」（设备 {device_code}）下发打开指令，"
            "收到设备开启回报后字体变绿。", self)
        box.yesButton.setText("打开")
        box.cancelButton.setText("取消")
        if not box.exec():
            return
        self._start_todesk_worker(device_code, table_name, old_status, quiet=False)

    def _start_todesk_worker(self, device_code, table_name, old_status,
                             quiet=False):
        """下发打开并启动后台轮询 worker。quiet=True 供批量模式：不逐台弹 InfoBar，仍照常更新单元格 tooltip/着色与回报回写；批量入口自己弹一条汇总提示。"""
        turn_on = True
        bar_key = self._todesk_bar_key(device_code)
        old_worker = self._todesk_workers.get(device_code)
        if old_worker and old_worker.isRunning():
            # 确认重发后才打断旧轮询，取消确认框不影响在途任务；旧 worker 若正在 POST，也只会再发一次同为 20 的打开指令
            old_worker.requestInterruption()
        seq = getattr(self, '_todesk_seq', 0) + 1
        self._todesk_seq = seq
        # 上下文按设备编码存取，不存行号：下发到确认之间可能翻页
        self._todesk_ctx_map[device_code] = {
            "device_code": device_code, "old_status": old_status,
            "turn_on": turn_on, "name": table_name, "seq": seq, "quiet": quiet}
        self._set_todesk_cell(device_code, busy=True)
        # 下发到设备回报最长轮询窗口约 2 分钟，先给受理前提示避免用户以为没点上
        if not quiet:
            show_info_bar(
                f"球桌「{table_name}」打开指令下发中，等待设备回报…",
                "info", title="ToDesk", parent=self, duration=20000,
                key=bar_key)
        worker = TodeskToggleWorker(device_code, table_name, turn_on)
        worker._todesk_seq = seq
        # 不能用 self.sender() 归属回调：PySide6 中 Python 侧 emit 时 sender() 恒为 None，连接时闭包捕获 worker 才可靠
        worker.sent_ok.connect(lambda w=worker: self._on_todesk_sent(w))
        worker.confirmed.connect(lambda s, w=worker: self._on_todesk_confirmed(s, w))
        worker.unconfirmed.connect(
            lambda s, w=worker: self._on_todesk_unconfirmed(s, w))
        worker.error.connect(lambda m, w=worker: self._on_todesk_error(m, w))
        # 线程结束后按代次清理池与上下文，避免只增不减的泄漏
        worker.finished.connect(
            lambda w=worker, d=device_code, s=seq:
            self._cleanup_todesk_worker(w, d, s))
        self._todesk_workers[device_code] = worker
        worker.start()

    def _cleanup_todesk_worker(self, worker, device_code, seq):
        """worker 收尾：按身份清池、按代次清上下文，并释放已结束的线程对象。身份比较防旧 worker 误删后继者；代次比较防旧 ctx 被新操作复用。"""
        if self._todesk_workers.get(device_code) is worker:
            self._todesk_workers.pop(device_code, None)
        ctx = self._todesk_ctx_map.get(device_code)
        if ctx and ctx.get('seq') == seq:
            self._todesk_ctx_map.pop(device_code, None)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass
        # 有 worker 退出即释放一个并发槽位，从批量队列里补位下一个
        self._pump_todesk_queue()

    def _todesk_ctx_for(self, worker):
        """按 worker 取上下文；被新指令取代的旧 worker 返回 None，丢弃 late 信号。"""
        dev = str(getattr(worker, "device_code", "") or "").strip()
        if not dev:
            return {}
        ctx = self._todesk_ctx_map.get(dev)
        if not ctx:
            return {}
        if getattr(worker, '_todesk_seq', None) != ctx.get('seq'):
            return None
        return ctx

    def _on_todesk_sent(self, worker=None):
        """服务端已受理打开指令。只代表指令发出去，不代表设备已执行回报：字体颜色保持原样不变绿，等 confirmed 才置绿。"""
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        self._set_todesk_cell(ctx['device_code'], busy=True,
                              note="ToDesk 指令已下发，等待设备回报…")
        if not ctx.get("quiet"):
            show_info_bar("打开指令已下发，收到设备回报后字体变绿",
                          "info", title="ToDesk", parent=self, duration=8000,
                          key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_confirmed(self, status, worker=None):
        """收到设备开启回报：此时才置绿并后台异步回写本地库。回写失败只记日志，不影响已确认的界面着色，更不能在 GUI 线程同步等 MySQL。"""
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        if not _is_todesk_on(status):
            self._set_todesk_cell(ctx['device_code'], busy=True,
                                  note="设备回报非开启状态，字体未变")
            return
        dev = str(getattr(worker, "device_code", "") or "")
        w = _DBQueryWorker(table_db.update_todesk_status, dev, status)
        # worker 自带模块级保活集合，两个信号都要有落点
        w.result_ready.connect(lambda _n: None)
        w.error.connect(
            lambda m: logger.warning("回写 todesk_status 失败: %s", m))
        w.start()
        self._set_todesk_cell(ctx['device_code'], status=_TODESK_ON,
                              note="已收到回报")
        if not ctx.get("quiet"):
            show_info_bar(f"球桌「{ctx.get('name', '')}」已收到 ToDesk 开启回报",
                          "success", title="ToDesk", parent=self,
                          key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_unconfirmed(self, last_status, worker=None):
        """轮询窗口内未收到设备开启回报：字体颜色保持不变，仅提示。"""
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        self._set_todesk_cell(ctx['device_code'], busy=True,
                              note="暂未收到设备开启回报，字体未变")
        if not ctx.get("quiet"):
            show_info_bar(
                "暂未收到设备开启回报，字体颜色保持不变",
                "warning", title="ToDesk", parent=self,
                key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_error(self, msg, worker=None):
        """下发/登录失败：字体颜色保持不变并提示错误。已被新指令取代的旧 worker 静默丢弃，不弹过期错误。"""
        ctx = self._todesk_ctx_for(worker)
        if ctx is None:
            return
        key = None
        if ctx:
            self._set_todesk_cell(ctx['device_code'], busy=True,
                                  note="打开指令未成功，字体颜色未变")
            key = self._todesk_bar_key(ctx['device_code'])
        show_info_bar(str(msg).split("\n")[0], "error",
                      title="ToDesk 指令失败", parent=self, duration=4000,
                      key=key)
