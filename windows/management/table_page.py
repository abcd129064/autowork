# -*- coding: utf-8 -*-
"""球桌管理页：本地库分页浏览 + 服务器同步 + 行级操作入口。

数据链路是「接口 → table_db → 本页表格」：页面不做业务计算，耗时 IO 全部
交给 _DBQueryWorker 与各 FetchWorker 在后台线程跑，GUI 线程只负责把结果
铺进表格。这样 MySQL 闪断时界面仍可翻页，不会整窗冻结。
从 windows/management_panel.py 拆出，原有业务逻辑保持不变。
"""

import difflib
import json
import logging
import math
import os
import re
import shutil
import subprocess
from datetime import datetime

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLabel, QApplication,
    QTextEdit, QDialog, QPushButton, QCheckBox, QTextBrowser, QTreeWidgetItem,
    QFileDialog, QToolTip, QFrame, QListWidget, QListWidgetItem, QAbstractScrollArea,
    QTabWidget)
from PySide6.QtCore import (Qt, QItemSelectionModel, QDate, QPoint, QPropertyAnimation,
    QEasingCurve, QTimer, QEvent, QThread, Signal, QRectF, QSize, QDateTime)
from PySide6.QtGui import (QColor, QShortcut, QKeySequence, QPalette, QCursor,
    QPainter, QPen, QFont, QFontMetrics, QBrush)
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    PrimaryPushButton, ToolButton, FluentIcon, ComboBox, RoundMenu, CheckBox,
    Action, TransparentDropDownPushButton, TransparentTogglePushButton,
    LineEdit, PlainTextEdit,
    FluentWindow, NavigationItemPosition, ProgressBar, TitleLabel,
    BodyLabel, CaptionLabel, CalendarPicker, PasswordLineEdit, ScrollArea,
    CardWidget, setCustomStyleSheet, qconfig, isDarkTheme, MessageBox, TreeWidget,
    MessageBoxBase, MenuAnimationType, SwitchButton)
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC
from core.flow_widgets import make_flow_toolbar
from core.theme_qss import current_accent_hex
from core.frp_remote import get_session_manager, _session_bar_key
from core.frps_admin import get_frps_client
from core.perf import (is_acrylic_enabled, is_animation_enabled,
                       apply_table_smooth_mode)
from core.secrets import decrypt_settings, encrypt_settings
from core.utils import show_info_bar
from workers.table_worker import (TableFetchWorker, DevicesFetchWorker,
                                  SnookerOmFetchWorker, MigrateImageWorker,
                                  LoginTestWorker, get_active_api_source,
                                  TodeskToggleWorker, CATEGORY_DIRS)
from workers.collect_worker import (CollectFilesWorker, ZipUploadWorker,
                                    clip_base_name, date_from_base,
                                    resolve_device_dir,
                                    fuzzy_match_device_dir, norm_device_suffix)
from database import table_db
from windows.mysql_sync_card import MysqlSyncCard
from windows.table_skeleton import TableSkeleton
from windows.management.image_viewer import is_image_file

logger = logging.getLogger(__name__)

from windows.management.common import *  # noqa: F401,F403
from windows.management.dialogs import (
    AddRecordDialog, EditSnkDialog, DeviceDirHealDialog,
    DeviceFilesDialog, UploadListDialog,
)

# ==================== 页面1: 球桌管理 ====================

# ToDesk 列着色唯一口径：query_page 富集后的 todesk_status 取值语义是
# '1'=开启 / '0'=关闭 / ''=未上报（由 todesk_action 20/80 换算，见
# docs/xqzg接口清单.md 第 8 条与 49 号球房真机核对）。这个口径由数据层
# 定义（table_db._norm_todesk_status / TodeskToggleWorker 的期望值 /
# update_todesk_status 的回写映射），UI 侧只能跟随，绝不能自行反转。
_TODESK_ON = "1"
_TODESK_OFF = "0"

# 版本号条件下拉：(文案, 查询层 op)。文案只在这里绑定一次，
# 改 UI 说法不会波及 SQL；首项「包含」保持与旧搜索一致的子串语义。
_VER_MODES = (("包含", "contains"), ("低于", "lt"), ("不高于", "le"),
              ("高于", "gt"), ("不低于", "ge"), ("等于", "eq"),
              ("区间", "between"))

# op → 文案（状态栏摘要用）：文本里写了运算符时下拉文案已不算数，
# 摘要必须报生效的那个口径，否则会出现「低于 >=200074」这种矛盾描述。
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
    """该 todesk_status 是否按「开启」渲染成绿色

    同一个单元格有两个渲染口：同步填充走 _populate、右键开关的即时反馈走
    _set_todesk_cell。两处必须共用这一份判据而不是各写各的，否则一次重查
    就会把刚关掉的设备重新画成绿色（两种颜色来回打架，看着像「关不掉」）。
    """
    return str(status or "") == _TODESK_ON


def _todesk_state_text(status) -> str:
    """todesk_status → 状态文案，与 _is_todesk_on 同一份判据防文案/配色分叉"""
    s = str(status or "")
    if s == _TODESK_ON:
        return "开启"
    return "关闭" if s == _TODESK_OFF else "未上报"


def _write_table_xlsx(path, header, keys, rows):
    """把球桌查询结果写成 xlsx，返回写入行数。

    文本格式与列宽细节见 windows/management/common.write_rows_xlsx：
    球桌号「9-8」「290-00」写字符串 + '@'，不会在 Excel 打开时变日期。
    """
    return write_rows_xlsx(path, header, keys, rows,
                           sheet_title="球桌数据", columns=TABLE_COLUMNS)


class TablePage(QWidget):
    """球桌管理页（复用原 TablePanelWindow 全部功能逻辑）

    右键入口依赖表格里看不见的列数据：ToDesk 开关读 item 的 UserRole 存
    todesk_status，远程会话读 snk_code（缺省时回退解析 remark）。因此填充
    阶段就要把这两项一起写进 item，后续动作无需按行回查数据库。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        # 分页三件套：查询、翻页、导出都读同一份状态，改页码必须走 _load_local
        # 重建 Worker，否则界面显示的页号与实际结果会对不上。
        self._page_no = 1
        self._page_size = 50
        self._total = 0
        # 排序状态与设备状态页同构：空 key = 默认 id DESC；点击表头切换
        self._sort_key = ""
        self._sort_desc = False
        # 每类异步任务单槽位：用 isRunning() 挡重复点击比禁用按钮可靠 ——
        # 异常路径一旦忘了恢复，按钮会永久卡灰。
        self._worker = None
        self._query_worker = None
        self._save_worker = None
        self._export_worker = None
        # ToDesk 开关 Worker 池：按设备编码并发（轮询窗口最长 2 分钟，
        # 单实例引用会把其他设备的点击全部挡住）；同设备反向指令可打断旧轮询
        self._todesk_workers = {}
        self._todesk_ctx_map = {}  # device_code -> {row, old_status, turn_on}
        self._xqzg_sync_worker = None  # xqzg 实时行同步 Worker（同步数据追加）
        self._hidden_cols = {2, 8}  # 在线状态/设备编码 默认隐藏（ToDesk号/向日葵 插列后设备编码 7→8），「筛选」菜单可勾选显示
        self._show_test = False    # 是否显示「公司测试」数据（默认不显示）
        self._show_manual = False  # 是否显示手动版本设备（tableType=2，默认不显示）
        self._show_tuidan = False  # 是否显示退单设备（接口 status=2，默认不显示）
        # 搜索防抖：停止输入 300ms 后才查库重建表格，避免逐字触发同步查询
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_search)
        # 版本号条件非法时的提示文案（空串 = 条件合法或未启用），
        # 由 _version_args 刷新，状态栏据此告知「条件已忽略」
        self._ver_err = ""
        self._init_ui()
        self._load_local()
        # frps 在线感知（二期 P1）：球桌页进入即确保感知启动（幂等单例），
        # 名单刷新只重绘 frps 列，不触发整表重查
        self._frps_client = get_frps_client()
        self._frps_client.start()
        self._frps_client.proxies_changed.connect(
            lambda _d: self.update_frps_column())
        # 先查本地库总行数：为 0 说明是全新安装，直接拉一次全量，
        # 否则用户面对空表格却不知道该点「同步数据」。
        self._meta_worker = _DBQueryWorker(table_db.get_meta)
        self._meta_worker.result_ready.connect(self._on_meta_finished)
        self._meta_worker.start()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置刷新本页表格（管理面板设置页联动）

        平滑模式是全局设置，这里只被动跟随、不缓存，改完设置回来立刻生效。
        """
        apply_table_smooth_mode(self._table, panel="management")

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(8)

        # --- 工具栏（统一流式范式：窄窗自动换行、折行超上限滚动） ---
        toolbar_scroll, toolbar_widget, toolbar = make_flow_toolbar(self)
        # 搜索框只转发输入事件，防抖与查询交给 _on_search_input → _search_timer；
        # 直接在这里连 _load_local 会逐字查库，打一个字卡一次。
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("搜索")
        self._search_edit.setFixedWidth(280)
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)
        # 在线状态筛选：接口中文文案等值匹配（onlineStatusName），
        # 「全部」传空串即不筛选；候选项与 _STATUS_COLORS 的键保持一致
        self._status_combo = ComboBox(self)
        self._status_combo.addItems(["全部状态", "运行中", "空闲", "下线"])
        self._status_combo.setCurrentIndex(0)
        self._status_combo.setFixedWidth(110)
        self._status_combo.setToolTip("按在线状态筛选球桌")
        self._status_combo.currentTextChanged.connect(self._on_status_changed)
        toolbar.addWidget(self._status_combo)

        # 版本号专用筛选：只作用于 deviceVersion 列，与左侧全字段搜索叠加。
        # 数值比较（低于/高于…）才能回答「哪些桌还没升到 200072」，子串做不到。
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
        # 反选：取反整个版本条件。做成常驻 toggle 而不是菜单项，
        # 当前是否取反必须一眼可见，否则很容易把反选结果当成正常结果读。
        self._ver_invert = TransparentTogglePushButton(
            FluentIcon.CANCEL, "反选", self)
        self._ver_invert.setToolTip(
            "反选：显示不满足版本条件的球桌")
        self._ver_invert.toggled.connect(self._on_version_inverted)
        toolbar.addWidget(self._ver_invert)
        self._sync_version_placeholder()

        # 导出的是「当前搜索结果」而非全库：关键词与三个显隐开关都要带上，
        # 与表格里看到的一致才有意义。
        self._btn_export_xlsx = PushButton(FluentIcon.DOWNLOAD, "导出 Excel", self)
        self._btn_export_xlsx.setToolTip(
            "导出当前搜索结果为 Excel")
        self._btn_export_xlsx.clicked.connect(self._export_xlsx)
        toolbar.addWidget(self._btn_export_xlsx)

        # 按钮本身不存状态：列显隐只存在 _hidden_cols 与三个 _show_* 标志里，
        # 每次构建菜单时重新读取，保证勾选态与表格实际情况一致。
        self._col_btn = TransparentDropDownPushButton("筛选", self)
        self._col_btn.setIcon(FluentIcon.FILTER.qicon())
        self._build_col_menu()
        toolbar.addWidget(self._col_btn)

        # 全量同步以十秒计，期间禁用按钮；并发保护另由 _sync_from_api 的
        # isRunning 判断兜底。
        self._refresh_btn = PushButton(FluentIcon.SYNC, "同步数据", self)
        self._refresh_btn.setToolTip("从服务器拉取全量数据")
        self._refresh_btn.clicked.connect(self._sync_from_api)
        toolbar.addWidget(self._refresh_btn)
        root.addWidget(toolbar_scroll)

        # --- 表格 ---
        # 列定义集中在 TABLE_COLUMNS：建列、填充、导出共用同一份元数据，
        # 新增字段只改 common.py 一处；代码里取列索引必须动态定位，不能写死数字。
        # 排序直连 sectionClicked 手写（更新箭头 + SQL 重查），不走 QTableView
        # 内置排序：后者只重排当前页，且 Qt 内部 C++ 路径会绕过 Python 重写
        self._table = _SortableTableWidget(self)
        # 性能（2026-08-26）：管理面板表格接入平滑滚动开关（覆盖→全局）
        apply_table_smooth_mode(self._table, panel="management")
        # 行尾「操作」列（2026-12-21）：把原先只藏在右键菜单里的整行动作
        # （修改 SNK / ToDesk 开关 / SSH / SFTP / 查看售后记录）做成可见入口；
        # 列号取 len(TABLE_COLUMNS)，不进入 TABLE_COLUMNS，导出与隐藏列索引不受影响
        self._ops_col = len(TABLE_COLUMNS)
        self._table.setColumnCount(len(TABLE_COLUMNS) + 1)
        self._table.setHorizontalHeaderLabels(
            [c[1] for c in TABLE_COLUMNS] + ["操作"])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        # 只读委托 + 双击才进入编辑：普通单元格不可改，SNK 列走专用弹窗写入，
        # 避免误触把接口同步下来的字段改脏。
        self._table.setItemDelegate(_ReadOnlySelectDelegate(self._table))
        # 固定行高：行数上百后按内容自适应会让翻页与筛选明显掉帧，
        # 长文本一律交给 tooltip 展示全文。
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_FIXED_ROW_HEIGHT)
        self._table.setAlternatingRowColors(True)
        # 关闭自动换行：长文本由默认省略号截断 + tooltip 展示全文，
        # 换行会显著增加布局成本
        self._table.setWordWrap(False)
        # 右键菜单内容取决于列类型与行数据（SNK 修改、ToDesk 开关、远程入口），
        # 统一在 _show_copy_menu 里按需拼装。
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_copy_menu)
        # 操作列单击打开整行操作菜单（链接样式的文字 + 手型光标，见 _populate）
        self._table.cellClicked.connect(self._on_ops_clicked)
        QShortcut(QKeySequence.StandardKey.Copy, self._table).activated.connect(
            lambda: _copy_table_selection(self._table))

        # 列宽由用户拖动覆盖，最后一列拉伸填满窗口；固定行高让拖动不触发行高重算。
        # 首轮按 TABLE_COLUMNS 的默认宽度铺一遍，只是给用户一个合适的起点。
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        # 表头点击排序：与设备状态页同一交互（更新箭头后由查询层 ORDER BY 重查）
        header.sectionClicked.connect(self._on_header_clicked)
        # 列宽拖动不再触发全表行高重算（固定行高，无需测量）
        for i, (_, _, w) in enumerate(TABLE_COLUMNS):
            self._table.setColumnWidth(i, w)
        for i in self._hidden_cols:
            self._table.setColumnHidden(i, True)
        root.addWidget(self._table, 1)
        # 查询在途骨架屏：无数据行时叠灰行占位，延迟 150ms 避免快查询闪一下
        self._skeleton = TableSkeleton(self._table)

        # --- 分页栏 ---
        # 分页栏控件只负责显示：页码、按钮可用性、计数文本统一由 _update_pager
        # 刷新，翻页逻辑不散落在各个回调里。
        pager = QHBoxLayout()
        pager.setSpacing(4)
        self._lbl_info = QLabel("正在加载中……", self)
        pager.addWidget(self._lbl_info)
        pager.addStretch(1)
        pager.addWidget(QLabel("每页:", self))
        self._size_combo = ComboBox(self)
        # 每页选项 20/50/100/300（已移除 800/1000：大页同步填充/测量开销过大）
        # 先 blockSignals 再设初值：setCurrentText 会触发 currentTextChanged，
        # 不挡就会在构造期白跑一次查询。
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
        """筛选列下拉菜单：逐列勾选显隐 + 公司测试/手动版本数据开关"""
        menu = RoundMenu("筛选列", self)
        for i, (_, title, _) in enumerate(TABLE_COLUMNS):
            cb = CheckBox(title, self)
            cb.setChecked(i not in self._hidden_cols)
            cb.setFixedSize(max(cb.sizeHint().width() + 30, 120), 36)
            cb.checkStateChanged.connect(
                lambda state, idx=i: self._toggle_col(idx, state == Qt.CheckState.Checked))
            menu.addWidget(cb, selectable=False)
        # 「公司测试」数据开关：默认不勾选（不显示），勾选后才展示
        menu.addSeparator()
        self._test_cb = CheckBox("公司测试", self)
        self._test_cb.setChecked(self._show_test)
        self._test_cb.setFixedSize(max(self._test_cb.sizeHint().width() + 30, 120), 36)
        self._test_cb.setToolTip("显示内部测试球房")
        self._test_cb.checkStateChanged.connect(self._toggle_test_data)
        menu.addWidget(self._test_cb, selectable=False)
        # 「手动版本」设备开关：默认不勾选（不显示 tableType=2 的设备），勾选后才展示
        self._manual_cb = CheckBox("手动版本", self)
        self._manual_cb.setChecked(self._show_manual)
        self._manual_cb.setFixedSize(max(self._manual_cb.sizeHint().width() + 30, 120), 36)
        self._manual_cb.setToolTip("显示手动版本设备（主管后台接口 tableType=2）")
        self._manual_cb.checkStateChanged.connect(self._toggle_manual_data)
        menu.addWidget(self._manual_cb, selectable=False)
        # 「退单设备」开关：默认不勾选（不显示接口 status=2 的设备），勾选后才展示
        self._tuidan_cb = CheckBox("退单设备", self)
        self._tuidan_cb.setChecked(self._show_tuidan)
        self._tuidan_cb.setFixedSize(max(self._tuidan_cb.sizeHint().width() + 30, 120), 36)
        self._tuidan_cb.setToolTip("显示退单设备（主管后台接口接口 status=2）")
        self._tuidan_cb.checkStateChanged.connect(self._toggle_tuidan_data)
        menu.addWidget(self._tuidan_cb, selectable=False)
        # 菜单由 ToolButton 代为弹出（库内固定 DROP_DOWN），打实例补丁以跟随动画开关
        _patch_menu_animation(menu)
        self._col_btn.setMenu(menu)

    def _on_meta_finished(self, result):
        """元数据查询完成：若数据库为空则自动触发首次同步

        db_total 只统计球桌表，不含 xqzg 分区，所以这里判定的是「从没同步过」，
        而不是「今天的实时行还没到」。
        """
        db_total, _ = result
        if db_total == 0:
            self._sync_from_api()

    # ---------- 数据加载 ----------

    def _load_local(self):
        """异步分页查询本地数据库，快速切换时取消前一个 Worker

        取消用 requestInterruption 而非 terminate：Worker 在 SQL 间隙检查标志位
        退出，强杀可能留下半开的连接；disconnect 必须带接收者，PySide6 不支持无参写法。
        """
        if self._query_worker and self._query_worker.isRunning():
            self._query_worker.requestInterruption()
            # PySide6 不支持无参 disconnect()：指定接收者断开全部信号
            self._query_worker.disconnect(self)
        keyword = self._search_edit.text().strip()
        ver_kw, ver_op, ver_inv = self._version_args()
        if self._ver_err:
            # 非法条件已被忽略，必须明说：否则用户看到的是全量列表，
            # 却以为筛选已生效。key 合并同一条，逐字输入不会堆提示。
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
        """查询失败：收骨架屏再弹提示——占位行不能留在失败后的空表上"""
        self._skeleton.end()
        show_info_bar(str(msg).split(chr(10))[0], "error",
                      title="查询失败", parent=self, duration=4000)

    def _on_query_finished(self, result, keyword="", ver_tip="", ver_err=""):
        """查询完成回调：更新表格与分页（高频统计已随分页同批返回）

        hf_stats 由 Worker 一并算好，界面线程零同步查询；同步时间另起一个 Worker，
        晚到也不影响表格先把结果画出来。条件文案随查询快照传入，不现读控件：
        结果回抛前用户可能又改了输入，现读会把新条件贴到旧结果上。
        """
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
        """同步时间元数据到手：状态栏展示数据时间

        sync_time 为空说明库从没同步成功过，显示「未同步」而不是留空，
        否则用户无从判断表格里的数据有多旧。
        """
        _, sync_time = result
        self._lbl_time.setText(f"数据时间: {sync_time}" if sync_time else "未同步")

    def _sync_from_api(self):
        """从服务器拉取全量球桌数据并落库（任务运行中忽略重复点击）

        接口返回的是全量快照，落库因此用 save_all 覆盖而非增量合并；
        拉取与保存分成两个 Worker，接口慢也不会连带拖住界面。
        """
        if self._worker and self._worker.isRunning():
            return
        self._refresh_btn.setEnabled(False)
        self._lbl_info.setText("正在从服务器同步...")
        self._worker = TableFetchWorker()
        self._worker.result_ready.connect(self._on_sync_done)
        self._worker.error.connect(self._on_sync_error)
        self._worker.start()

    def _on_sync_done(self, rows):
        """API 同步完成：异步保存数据到本地数据库

        save_all 可能写远程 MySQL，必须离开 GUI 线程；error 也要接上，
        否则保存失败时按钮会一直停在灰色。
        """
        self._save_worker = _DBQueryWorker(table_db.save_all, rows)
        self._save_worker.result_ready.connect(self._on_save_finished)
        # 落库失败也必须恢复按钮（2026-09-25 修复）：此前 error 无人接收，
        # MySQL 闪断窗口内 save_all 在半开连接上写失败抛错 → _on_save_finished
        # 永不执行 →「同步数据」永卡灰色 + 文案永停「正在从服务器同步...」
        self._save_worker.error.connect(self._on_sync_error)
        self._save_worker.start()

    def _on_save_finished(self, count):
        """保存完成：重置页码并重新加载；追加同步 xqzg 实时行（todesk 源）

        回第 1 页是刻意的：新数据的排序以数据库为准，留在旧页会看到错位内容。
        """
        self._page_no = 1
        self._load_local()
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText(f"同步完成，共 {count} 条")
        self._sync_xqzg_live()

    def _sync_xqzg_live(self):
        """追加拉取 xqzg 实时行落当日分区（ToDesk号/状态着色的数据源）

        wechat listext 不含 todesk 字段；不追加这步，ToDesk 列会一直显示
        旧快照状态（设备已关闭仍绿色）。实时行单页 993 条（pagesize 1000
        自动翻页兜底），file_path 传空即实时聚合行。失败静默：账号未配置/
        网络异常只记日志，不影响主同步流程。
        """
        if self._xqzg_sync_worker and self._xqzg_sync_worker.isRunning():
            return
        self._xqzg_sync_worker = SnookerOmFetchWorker(file_path="")
        self._xqzg_sync_worker.result_ready.connect(self._on_xqzg_live_done)
        self._xqzg_sync_worker.error.connect(
            lambda msg: logger.warning("xqzg 实时行同步失败: %s", msg))
        self._xqzg_sync_worker.start()

    def _on_xqzg_live_done(self, rows):
        """xqzg 实时行拉取完成：落今日分区后重查（着色即最新上报状态）

        落库不能在本回调（GUI 线程）里同步做：批量写远程 MySQL 撞上网络
        闪断会挂到超时才返回，整个界面冻结十秒上下。改走 Worker，
        完成后在回调里重查。
        """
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
        """API 同步失败：恢复刷新按钮并展示错误

        这是所有失败路径的汇合点，也是按钮从灰色恢复的唯一入口。
        """
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText(f"同步失败: {msg}")

    def _populate(self, rows, hf_stats=None):
        """行数据 → 表格：高频问题设备状态列标红，填充期关更新防闪烁

        高频统计必须由 Worker 随分页查询一起传入（界面零同步查询）：
        旧版本页在 GUI 线程里同步查 get_submission_stats，MySQL 闪断后
        旧连接半开，每次搜索/翻页都会白挂到 TCP 读超时（~10s）才返回。
        传入为空时降级为不标记（防御，正常链路不会发生）。
        """
        hf_map = (hf_stats or {}).get("by_table") or {}
        # 填充期间关闭界面更新与信号，完成后一次性恢复
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(len(rows))
            for r, item in enumerate(rows):
                # 球桌号（name）即提交台账的 table_id，用它匹配高频统计
                hf = hf_map.get(str(item.get("name") or "").strip(), 0)
                for c, (key, _, _) in enumerate(TABLE_COLUMNS):
                    if key == "frps_online":
                        # frps 在线感知列（二期 P1）：实时查 frps_admin 缓存，
                        # 不落库；感知未启用/不可达显示「—」，绝不误导为离线
                        cell = self._make_frps_cell(item)
                        self._table.setItem(r, c, cell)
                        continue
                    val = item.get(key) or ""
                    val = str(val).replace("\n", " ").strip()
                    cell = QTableWidgetItem(val)
                    tip = str(item.get(key) or "")
                    cell.setToolTip(tip)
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
                        # 右键开关动作据此生成指令参数（无需跨列回查行数据）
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
                                # 开关入口只对非开启态提示：开启态再点就是关闭，
                                # 文案里同样不写死状态，交给 _todesk_state_text
                                cell.setToolTip(
                                    f"{tip}\nToDesk 状态：{state_txt}（右键可开关）")
                    self._table.setItem(r, c, cell)
                # 行尾操作入口：文字链接样式，点击与右键同一套整行菜单
                ops = QTableWidgetItem("操作")
                ops.setForeground(QColor(current_accent_hex()))
                ops.setToolTip(
                    "点击打开操作菜单：修改 SNK 标识、ToDesk 开关、"
                    "SSH 终端、SFTP 文件管理、查看售后记录")
                ops.setTextAlignment(
                    Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
                ops.setFlags(ops.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(r, self._ops_col, ops)
        finally:
            self._table.blockSignals(False)
            self._table.setUpdatesEnabled(True)
        _fit_table_rows(self._table)

    # ---------- frps 在线感知列（二期 P1，实时不落库） ----------

    _FRPS_CELL = {
        "online": ("● online", "success"),
        "offline": ("● offline", "danger"),
        "unregistered": ("○ 未注册", "warning"),
        None: ("—", "info"),
    }

    def _make_frps_cell(self, item):
        """按 snk_code 生成 frps 在线单元格（四态；感知不可用→灰「—」）"""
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
        """frps 名单刷新后仅重绘该列（不重查库，保住当前页/滚动位置）

        N4（2026-09-25）：snk/frps 列索引循环外枚举一次（原每行重复
        O(rows×cols)）；已有 item 只 setText/setForeground，仅空格才新建
        —— 对已有 item 重复 setItem 会触发 Qt「cannot insert an item that
        is already owned」警告，每次刷新数百条掩盖真实日志。
        """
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
        """供 frps proxies_changed 信号驱动的实时刷新入口

        页面不可见时跳过重绘：隐藏页面的行数据没人看，刷了纯属白耗 CPU。
        """
        if self.isVisible():
            self._refresh_frps_column()

    def _update_pager(self, keyword="", ver_tip="", ver_err=""):
        """按总数/页大小重算页码并同步分页控件与状态文本

        总页数用 ceil 现算而不缓存：搜索或筛选一变总数就变，缓存极易失真；
        页码再夹回 1..total_pages，防止删数据后停在空白页。
        """
        total_pages = max(1, math.ceil(self._total / self._page_size))
        self._page_no = min(self._page_no, total_pages)
        self._lbl_page.setText(f"{self._page_no}/{total_pages}")
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < total_pages)
        # 生效中的条件全写进计数文本：反选这种「看不见的取反」尤其要明示，
        # 否则导出/截图出去的数字没人说得清是什么口径。
        tips = []
        if keyword:
            tips.append(f"搜索: {keyword}")
        if ver_tip:
            tips.append(ver_tip)
        if ver_err:
            tips.append("版本号条件无效，已忽略")
        suffix = f"（{'　'.join(tips)}）" if tips else ""
        self._lbl_info.setText(f"共 {self._total} 条{suffix}")

    # ---------- 交互 ----------

    def _on_header_clicked(self, column):
        """表头点击：同列切换升/降序，新列默认升序；更新箭头后重查数据库

        与设备状态页同一套规则：同列再点翻转方向、换列从升序开始、
        箭头先更新且条件未变不重复查库；排序条件变化回第一页。
        实际排序由查询层 ORDER BY 完成（跨页顺序正确），不做客户端排序。
        """
        if not (0 <= column < len(TABLE_COLUMNS)):
            return
        key = TABLE_COLUMNS[column][0]
        if key == self._sort_key:
            desc = not self._sort_desc
        else:
            desc = False
        order = (Qt.SortOrder.DescendingOrder if desc
                 else Qt.SortOrder.AscendingOrder)
        self._table.setSortIndicator(column, order)
        # 箭头先更新；排序条件没变就不必再查库（重复点同方向是空操作）
        if key == self._sort_key and desc == self._sort_desc:
            return
        self._sort_key = key
        self._sort_desc = desc
        self._page_no = 1
        self._load_local()

    def _on_search_input(self, _=""):
        """搜索输入防抖入口：重启 300ms 定时器，连续输入合并为一次查询

        定时器是单次触发且每次输入都重新计时，只有停手 300ms 才真正查库。
        """
        self._search_timer.start()

    def _do_search(self):
        """搜索防抖到期：回到第一页按当前关键词重查

        关键词变了旧页码就没有意义，必须回到第 1 页。
        """
        self._page_no = 1
        self._load_local()

    def _status_filter(self) -> str:
        """当前在线状态筛选值：「全部状态」→ 空串（查询层不筛选）"""
        text = self._status_combo.text()
        return "" if text == "全部状态" else text

    def _on_status_changed(self, _text=""):
        """在线状态切换：行集变了页码必然失效，回第一页重查"""
        self._page_no = 1
        self._load_local()

    # ---------- 版本号筛选 ----------

    def _version_op(self) -> str:
        """下拉文案 → 查询层 op（未知文案退回子串匹配）"""
        return dict(_VER_MODES).get(self._ver_mode.text(), "contains")

    def _sync_version_placeholder(self):
        """按当前比较口径刷新输入框占位文案（区间直接示范分隔符）"""
        op = self._version_op()
        self._ver_edit.setPlaceholderText(
            _VER_PLACEHOLDERS.get(op, _VER_NUM_PLACEHOLDER))

    def _version_args(self) -> tuple:
        """版本筛选参数 (kw, op, invert)，并刷新 _ver_err

        表格与导出共用这一份口径，避免「看到的」和「导出的」不一致。
        非法输入在这里就置空，不把无效条件传给查询层。
        """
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
        """版本条件摘要（状态栏展示）；未启用或非法时返回空串

        报解析后的生效口径而不是下拉文案 + 原始输入：用户写 >=200074 时
        下拉可能还停在「低于」。调用前 _version_args 已验过，此处不会抛错。
        """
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
        """比较口径切换：占位文案跟着变，条件已填则立即重查

        不走防抖：下拉是离散动作，再等 300ms 只会让人觉得没反应。
        """
        self._sync_version_placeholder()
        self._page_no = 1
        self._load_local()

    def _on_version_inverted(self, checked):
        """反选开关：取反版本条件后回第一页重查

        空条件时先给一句引导：否则点了没任何变化，会被当成按钮失灵。
        """
        if checked and not self._ver_edit.text().strip():
            show_info_bar("先填版本号条件，反选即排除命中的球桌", "info",
                          title="反选", parent=self, duration=2500,
                          key=f"ver:{id(self)}")
        self._page_no = 1
        self._load_local()

    def _on_prev_page(self):
        """上一页"""
        if self._page_no > 1:
            self._page_no -= 1
            self._load_local()

    def _on_next_page(self):
        """下一页（末页保护）

        末页判断同样用 ceil 现算，理由与 _update_pager 一致：不缓存总页数。
        """
        if self._page_no < max(1, math.ceil(self._total / self._page_size)):
            self._page_no += 1
            self._load_local()

    def _on_page_size_changed(self, text):
        """每页条数变更：回第一页重查

        text 来自下拉框，理论上都是数字；int 失败直接返回，不弹错也不重查。
        """
        try:
            size = int(text)
        except ValueError:
            return
        if size != self._page_size:
            self._page_size = size
            self._page_no = 1
            self._load_local()

    def _toggle_col(self, col_idx, visible):
        """列显隐切换：维护隐藏集合并同步表头

        _hidden_cols 是唯一事实来源，菜单勾选态与表格可见性都从它派生。
        """
        if visible:
            self._hidden_cols.discard(col_idx)
        else:
            self._hidden_cols.add(col_idx)
        self._table.setColumnHidden(col_idx, not visible)

    def _toggle_test_data(self, state):
        """「公司测试」数据显隐切换：回到第一页重新查询

        三个 _show_* 开关都会改变 SQL 的 WHERE 条件，行集变了页码必然失效。
        """
        self._show_test = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_manual_data(self, state):
        """「手动版本」设备显隐切换：回到第一页重新查询

        判定依据是接口 tableType=2，由查询层实现，本页只负责传标志位。
        """
        self._show_manual = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_tuidan_data(self, state):
        """「退单设备」显隐切换：回到第一页重新查询（接口 status=2）

        退单设备默认隐藏：它们已被回收，混在在用设备里会干扰日常巡检。
        """
        self._show_tuidan = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _show_copy_menu(self, pos):
        """右键菜单：按所点列拼装（SNK 列给修改、ToDesk 号列给开关，其余给整行动作）"""
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        if not self._table.selectedItems():
            self._table.selectionModel().select(
                idx, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        col = idx.column()
        # 操作列（索引 = len(TABLE_COLUMNS)）不是数据列，右键按整行菜单处理
        col_key = (TABLE_COLUMNS[col][0]
                   if 0 <= col < len(TABLE_COLUMNS) else None)
        menu = self._build_row_menu(idx.row(), col_key)
        menu.exec_(self._table.viewport().mapToGlobal(pos),
                   aniType=_popup_ani_type())

    def _on_ops_clicked(self, row, col):
        """点击行尾「操作」列：弹出整行操作菜单（与右键同一套动作）"""
        if col != getattr(self, "_ops_col", -1) or row < 0:
            return
        menu = self._build_row_menu(row, None)
        menu.exec_(QCursor.pos(), aniType=_popup_ani_type())

    def _build_row_menu(self, row, col_key=None):
        """构建指定行的操作菜单（右键与操作列共用）。

        col_key 为右键命中的列键：SNK / ToDesk 项沿用「点哪列出哪项」的旧习惯；
        操作列传 None 表示整行菜单，SNK 修改与 ToDesk 开关都给出。
        """
        menu = RoundMenu(parent=self._table)
        act = Action(FluentIcon.COPY, "复制", self._table)
        act.triggered.connect(lambda: _copy_table_selection(self._table))
        menu.addAction(act)
        # 列索引按 TABLE_COLUMNS 动态定位，避免插列后写死下标漂移
        col_of = {k: i for i, (k, _t, _w) in enumerate(TABLE_COLUMNS)}
        name_item = self._table.item(row, 0)
        table_name = name_item.text().strip() if name_item else ""
        # SNK 标识：无 snk 设备的远程入口依赖此值，支持手动写入/修改
        if col_key in (None, "snk_code") and table_name:
            snk_item = self._table.item(row, col_of.get("snk_code", 7))
            current = snk_item.text().strip() if snk_item else ""
            act_snk = Action(FluentIcon.EDIT, "修改 SNK 标识", self._table)
            act_snk.triggered.connect(
                lambda _=False, n=table_name, c=current: self._edit_snk(n, c))
            menu.addAction(act_snk)
        # ToDesk 开关：实时下发 + 轮询确认
        if col_key in (None, "todesk_id"):
            td_item = self._table.item(row, col_of.get("todesk_id", 5))
            if td_item and td_item.text().strip():
                turn_on = str(td_item.data(Qt.ItemDataRole.UserRole) or "") != "1"
                act_td = Action(
                    FluentIcon.PLAY if turn_on else FluentIcon.PAUSE,
                    "开启 ToDesk" if turn_on else "关闭 ToDesk", self._table)
                if not str(td_item.data(Qt.ItemDataRole.UserRole + 1) or "").strip():
                    # 无设备编码无法下发（datacode 是 value/ 指令的必填定位参数）
                    act_td.setEnabled(False)
                    act_td.setToolTip("该球桌无设备编码，无法下发指令")
                else:
                    act_td.triggered.connect(
                        lambda _=False, r=row: self._toggle_todesk(r))
                menu.addAction(act_td)
        # 远程连接入口（SSH / SFTP），与设备状态页交互一致
        self._add_remote_actions(menu, row)
        # 售后记录入口：按桌号反查售后面板
        if table_name:
            act_as = Action(FluentIcon.PEOPLE, "查看售后记录", self._table)
            act_as.triggered.connect(
                lambda _=False, n=table_name: self._open_aftersale_for_table(n))
            menu.addAction(act_as)
        return menu

    def _open_aftersale_for_table(self, table_name):
        """打开售后记录并按桌号预筛选（球桌 → 售后记录反查）

        优先走主窗口内嵌路由（售后 Hub 记录页，单窗口导航）；
        宿主无内嵌路由时兜底打开独立售后面板（shim 独立进程场景）。
        """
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
        """右键菜单追加远程连接入口（SSH 终端 / SFTP 文件管理）

        snk 优先取行数据 snk_code 列（存储时已从 remark 解析/手动写入），
        兜底再从 remark 正则解析；两者皆无则该球桌不可远程。
        """
        # 列索引按 TABLE_COLUMNS 动态定位（相机密码/SNK 之间插 ToDesk号 列后，
        # 硬编码索引会随插列漂移）；球桌号恒为第 0 列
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
        """后台查设备状态 → 离线确认 → 委托会话中心建立 xtcp 隧道。

        与全应用共享同一 frpc 进程/TOML，同一 snk 已建隧道时直接复用。
        前置检查放后台：MySQL 连接被 RST 时同步查询会占住 GUI 线程直到
        read_timeout(30s)，整窗转圈圈。
        """
        # 与会话中心共用同一个 key：后续「正在建立远程连接」就地更新这条，
        # 全程只有一条提示，不会退回此前反馈过的连续两条 InfoBar。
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
        """B6 导出当前搜索结果（含搜索条件）为 Excel
        导出走查询层 unpaged 全量通道（不带 LIMIT，与分页大小无关）。被 Excel 自动识别成日期。
        """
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
        # 复用异步查询机制：一次拉取当前条件下的全部记录后写文件
        # （遵循当前「公司测试」「手动版本」、在线状态与版本号筛选）
        ver_kw, ver_op, ver_inv = self._version_args()
        if self._ver_err:
            # 与 _load_local 同一提示：导出同样忽略了非法条件，必须明说，
            # 否则用户以为导出了筛选结果，实际拿到的是未筛选口径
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
        """导出查询完成：全量记录写 xlsx，成功后提示并可定位文件

        派生列（frps 实时感知）没有对应 DB 字段，收集表头时直接跳过。
        """
        _total, rows = result
        if getattr(self, "_sort_key", "") == "frps_online":
            # frps 在线是实时感知值，SQL 不含该列：导出前按当前方向补排序
            rows = _sort_rows_by_frps(
                rows, desc=bool(getattr(self, "_sort_desc", False)))
        header = []
        keys = []
        for k, t, _w in TABLE_COLUMNS:
            if k == "frps_online":
                continue  # 派生列（frps 实时感知）无 DB 字段，不参与导出
            header.append(t)
            keys.append(k)
        try:
            _write_table_xlsx(path, header, keys, rows)
        except OSError as e:
            show_info_bar(str(e), "error",
                          title="导出失败", parent=self, duration=4000)
            return
        _show_export_bar(self, path, len(rows))

    def _edit_snk(self, table_name, current):
        """弹窗手动写入/修改指定球桌的 snk 标识，保存后刷新当前页

        受影响行数为 0 说明桌号在最近一次同步里被改了，提示后不刷新表格，
        避免用户误以为已经保存成功。写库放后台：MySQL 闪断时同步 UPDATE
        会让 GUI 线程干等到 read_timeout(30s)。
        """
        dlg = EditSnkDialog(self, table_name, current)
        dlg.yesButton.setText("保存")
        dlg.cancelButton.setText("取消")
        if not dlg.exec():
            return
        new_snk = dlg.edit.text().strip()
        bar_key = f"snk:{id(self)}:{table_name}"
        show_info_bar("正在保存 SNK 标识…", "info", title="SNK",
                      parent=self, duration=15000, key=bar_key)
        w = _DBQueryWorker(table_db.update_snk_by_name, table_name, new_snk)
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

    # ---------- ToDesk 开关（右键指令下发 + 轮询确认） ----------

    def _todesk_col(self) -> int:
        """ToDesk 号列索引（按 TABLE_COLUMNS 动态定位，防插列漂移）

        返回 -1 表示当前列定义里没有这一列，所有调用方都先判 -1 再取值。
        """
        for i, (key, _, _) in enumerate(TABLE_COLUMNS):
            if key == "todesk_id":
                return i
        return -1

    def _todesk_bar_key(self, device_code):
        """带页面实例 id：双宿主下同一设备可能同时出现在 Hub 与弹出窗口。

        _keyed_bars 是模块级字典，不带宿主标识会让两个窗口共用一条提示。
        """
        return f"todesk:{id(self)}:{device_code}"

    def _row_of_todesk(self, target, col):
        """行号直用；字符串按设备编码扫描，避免翻页/同步后旧行号指向别的球桌。

        回调统一传设备编码而不是 row：一次下发要等十几秒，期间用户很可能
        翻页或触发同步，行号会失效甚至指向另一台设备。
        """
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
        """原地刷新 ToDesk 号单元格着色与 tooltip（不重查库，保证实时反馈）

        target 可为行号或设备编码；busy=True 表示指令已受理待设备确认（置灰）；
        status='1' 绿色开启，其余恢复默认色并标注 关闭/未上报。
        """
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
            item.setForeground(QColor(SEMANTIC["neutral"]))
            item.setToolTip(f"{tip}\nToDesk 指令下发中，等待设备确认…")
            return
        item.setData(Qt.ItemDataRole.UserRole, str(status or ""))
        # 判色与文案都走模块级同一口径（见 _is_todesk_on），不在此重写规则
        if _is_todesk_on(status):
            item.setForeground(QColor(SEMANTIC["success"]))
        else:
            item.setForeground(
                self._table.palette().color(QPalette.ColorRole.Text))
        item.setToolTip(
            f"{tip}\nToDesk 状态：{_todesk_state_text(status)}{suffix}")

    def _toggle_todesk(self, row):
        """右键开关 ToDesk：确认 → 受理提示 → 下发 → 轮询确认后刷新着色

        Worker 按设备编码并发；同设备反向指令打断旧轮询立即重发。回调不做
        disconnect（对 Python lambda 无效），改用 seq 代次守卫丢弃 late 信号。
        """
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
        # 非开启态（关闭/未上报）一律按「开启」下发：未上报时设备多半是关的
        turn_on = not _is_todesk_on(old_status)
        bar_key = self._todesk_bar_key(device_code)
        old_worker = self._todesk_workers.get(device_code)
        if old_worker and old_worker.isRunning():
            if old_worker.turn_on == turn_on:
                # 同方向重复点击：指令已受理，拒绝重复下发
                show_info_bar(f"球桌「{table_name}」的开关指令执行中，请稍候",
                              "warning", title="ToDesk", parent=self,
                              key=bar_key)
                return
            # 反向指令：打断旧轮询即可；late 信号由 seq 守卫丢弃。
            # disconnect(self) 对 Python lambda 连接无效，不能依赖它防串扰。
            old_worker.requestInterruption()
        verb = "开启" if turn_on else "关闭"
        box = MessageBox(
            f"确认{verb} ToDesk",
            f"将对球桌「{table_name}」（设备 {device_code}）下发{verb}指令，"
            f"设备确认通常需要数秒。", self)
        box.yesButton.setText(verb)
        box.cancelButton.setText("取消")
        if not box.exec():
            return
        seq = getattr(self, '_todesk_seq', 0) + 1
        self._todesk_seq = seq
        # 上下文按设备编码存取，不存行号：下发到确认之间可能翻页
        self._todesk_ctx_map[device_code] = {
            "device_code": device_code, "old_status": old_status,
            "turn_on": turn_on, "name": table_name, "seq": seq}
        self._set_todesk_cell(device_code, busy=True)
        # 受理即反馈：登录/下发最坏几十秒，此前界面只有置灰，用户会当成卡死。
        # 后续 sent/confirmed/unconfirmed/error 都用同一 key 就地更新这一条。
        show_info_bar(f"球桌「{table_name}」{verb}指令下发中，等待设备确认…",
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
        """worker 收尾：按身份清池、按代次清上下文，并释放已结束的线程对象。

        身份比较防旧 worker 误删后继者；代次比较防旧 ctx 被新操作复用。
        """
        if self._todesk_workers.get(device_code) is worker:
            self._todesk_workers.pop(device_code, None)
        ctx = self._todesk_ctx_map.get(device_code)
        if ctx and ctx.get('seq') == seq:
            self._todesk_ctx_map.pop(device_code, None)
        try:
            worker.deleteLater()
        except RuntimeError:
            pass

    def _todesk_ctx_for(self, worker):
        """按 worker 取上下文；被新指令取代的旧 worker 返回 None，丢弃 late 信号。

        返回 {} 表示确实没有上下文（清理后才到的信号），由 error 回调兜底提示；
        None 与 {} 分开是为了不让旧 worker 再弹一条重复/相反方向的提示。
        """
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
        """指令已被服务端受理（errorcode=0，WebSocket 已推送）

        实测指令秒级生效，但设备状态上报有延迟——立即乐观显示目标状态
        （tooltip 标注待上报），后续 confirmed 再补「已确认」。
        """
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        target = _TODESK_ON if ctx.get("turn_on") else _TODESK_OFF
        self._set_todesk_cell(ctx['device_code'], status=target,
                              note="已下发，待设备上报")
        verb = "开启" if ctx.get("turn_on") else "关闭"
        show_info_bar(f"指令已下发（{verb}），设备状态上报可能有延迟",
                      "success", title="ToDesk", parent=self,
                      key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_confirmed(self, status, worker=None):
        """设备已上报新状态：回写本地最新分区并原地刷新着色

        回写失败只记日志：界面着色优先，下一次同步会以服务端数据纠正。
        """
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        # 回写只是辅助记账，失败不该影响界面；更不能在 GUI 线程同步等 MySQL。
        # 确认往往在指令下发十几秒之后，这期间 thread-local 连接可能已被
        # 服务端/中间设备 RST，同步查询会干等到 read_timeout(30s)，整窗转圈圈。
        dev = str(getattr(worker, "device_code", "") or "")
        w = _DBQueryWorker(table_db.update_todesk_status, dev, status)
        # worker 自带模块级保活集合，无需额外强引用；两个信号都要有落点
        w.result_ready.connect(lambda _n: None)
        w.error.connect(
            lambda m: logger.warning("回写 todesk_status 失败: %s", m))
        w.start()
        self._set_todesk_cell(ctx['device_code'], status=str(status or ""))
        verb = "开启" if _is_todesk_on(status) else "关闭"
        show_info_bar(f"球桌「{ctx.get('name', '')}」ToDesk 已确认{verb}",
                      "success", title="ToDesk", parent=self,
                      key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_unconfirmed(self, last_status, worker=None):
        """轮询期内设备未上报新状态（2026-09-20 真机实测：上报有延迟且
        可能超过轮询窗口）。指令已受理且大概率生效，**不回滚**界面状态，
        仅提示。"""
        ctx = self._todesk_ctx_for(worker)
        if not ctx:
            return
        show_info_bar(
            "指令已生效，但设备状态上报有延迟，稍后「同步数据」后以最新上报为准",
            "warning", title="ToDesk", parent=self,
            key=self._todesk_bar_key(ctx['device_code']))

    def _on_todesk_error(self, msg, worker=None):
        """下发失败：恢复原状态显示并提示错误

        回滚到指令前的 old_status，而不是回滚成「未上报」：用户需要看到的是
        操作无效，而不是数据缺失。
        """
        ctx = self._todesk_ctx_for(worker)
        if ctx is None:
            return  # 已被新指令取代的旧 worker，late error 不再弹提示
        key = None
        if ctx:
            self._set_todesk_cell(ctx['device_code'],
                                  status=ctx.get("old_status") or "")
            key = self._todesk_bar_key(ctx['device_code'])
        show_info_bar(str(msg).split("\n")[0], "error",
                      title="ToDesk 指令失败", parent=self, duration=4000,
                      key=key)
