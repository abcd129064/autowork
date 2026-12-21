# -*- coding: utf-8 -*-
"""记录与统计页（视图层）

分层（P1 架构试点，2026-10）：
    query_state.py    纯查询/文案逻辑，无 Qt，可直接 pytest
    table_adapter.py  一条记录 → 单元格呈现（CellSpec），页面只负责套用
    controller.py     全部 QThread 的归属地，只发信号不回摸控件
    page.py           ← 本文件：建控件、翻译用户意图、把结果贴到界面

页面不再 new QThread、不再持有 worker 属性；关窗前由 detach_workers()
统一转交 controller.stop_all()。对外入口（set_keyword/refresh_async/
_apply_smooth_mode/_load_cycles_then_data 等）保持不变。
"""

import os
import subprocess
from datetime import datetime, timedelta

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLabel, QListWidget,
    QListWidgetItem, QFileDialog, QApplication, QStackedWidget,
    QDialog, QPushButton as _QPushButton, QGridLayout)
from PySide6.QtCore import (Qt, QTimer, QPointF, QDate, Signal, QEvent, QUrl)
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QDesktopServices
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    PrimaryPushButton, ToolButton, FluentIcon, RoundMenu, Action,
    LineEdit, PlainTextEdit, BodyLabel, CaptionLabel, TitleLabel,
    ScrollArea, CardWidget, MessageBox, MessageBoxBase, CheckBox,
    FluentWindow, NavigationItemPosition, MenuAnimationType,
    setCustomStyleSheet, qconfig, isDarkTheme, ZhDatePicker, RadioButton,
    SpinBox, SegmentedWidget, ProgressBar, FlowLayout, ComboBox,
    EditableComboBox)

import json

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC, lighten, darken
from core.flow_widgets import make_flow_toolbar
from core.ops_link_delegate import LINKS_ROLE, install_ops_links
from core.perf import is_acrylic_enabled, apply_table_smooth_mode
from core.theme_qss import current_accent_hex
from core.utils import show_info_bar
from database import aftersale_db, table_db
from windows.mysql_sync_card import MysqlSyncCard
from windows.table_skeleton import TableSkeleton

from windows.aftersale.common import *  # noqa: F401,F403
from windows.aftersale.records import query_state as qs
from windows.aftersale.records.controller import RecordsController
from windows.aftersale.records.task_feedback import TaskFeedback
from windows.aftersale.records.table_adapter import (
    data_cells, row_background,
    FONT_BOLD, FONT_SMALL, OPS_LINKS_RESOLVED, OPS_LINKS_UNRESOLVED)
from windows.aftersale.dialogs import EditRecordDialog, ImportPreviewDialog
from windows.aftersale.stats_dialog import AfterSaleStatsDialog
from windows.stat_charts import StatsOpener, _aftersale_options

# 重要标记行底色与操作列链接清单下沉到 table_adapter.py，
# 排序键则直接交给 database/aftersale_db.py 的 ORDER BY 白名单。

# S5（2026-09-06）填充微优化：只读 item flags 循环外预计算一次
# （原每格 cell.flags() & ~ItemIsEditable，720 次/页跨边界枚举运算 → 1 次；
# 惰性初始化，避免模块导入期依赖 QApplication 环境）
_RO_FLAGS = None

# 线上售后面板兜底地址（本地 Web 服务未启用时超链接指向此处）
_WEB_FALLBACK_URL = "http://49.235.34.253/"


def _web_entry_url():
    """售后面板网页入口：本地 Web 服务（core.local_web_server）启用时指向
    http://localhost:<port>，否则回退线上站点。读配置门面 local_web 键
    （未登记键归 misc 域），与 local_web_server 的默认值保持一致
    （缺省 enabled=True, port=8787）。"""
    try:
        from core import app_settings
        cfg = (app_settings.get("local_web") or {})
        if bool(cfg.get("enabled", True)):
            return f"http://localhost:{int(cfg.get('port') or 8787)}/"
    except Exception:
        pass
    return _WEB_FALLBACK_URL


def _web_link_html():
    """超链接富文本：显示主机:端口，主题色无下划线，点击由
    QLabel.openExternalLinks 用系统浏览器打开。"""
    url = _web_entry_url().rstrip("/")
    host = url.split("//", 1)[-1]
    return (f'<a href="{url}" style="color: {current_accent_hex()}; '
            f'text-decoration: none;">{host}</a>')

# ==================== 板块二：记录与统计页 ====================

class _RecordsStatePanel(QWidget):
    """表格区的状态占位：首次加载中 / 空结果 / 失败且无旧数据时替换表格。

    只在表格没有任何可展示行时出现；已有旧数据的加载与失败走顶部提示条，
    不把用户正在看的行突然藏掉，避免「一刷新表格就空了」的错觉。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("recordsStatePanel")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(8)
        lay.addStretch(1)
        self.title = BodyLabel("", self)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        lay.addWidget(self.title)
        self.desc = CaptionLabel("", self)
        self.desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.desc.setWordWrap(True)
        lay.addWidget(self.desc)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(8)
        self._actions.addStretch(1)
        self.btn_primary = PrimaryPushButton("", self)
        self.btn_secondary = PushButton("", self)
        self._actions.addWidget(self.btn_primary)
        self._actions.addWidget(self.btn_secondary)
        self._actions.addStretch(1)
        lay.addLayout(self._actions)
        lay.addStretch(1)
        self._on_primary = None
        self._on_secondary = None
        self.btn_primary.clicked.connect(self._fire_primary)
        self.btn_secondary.clicked.connect(self._fire_secondary)
        self._set_actions_visible(False, False)

    def _set_actions_visible(self, primary, secondary):
        self.btn_primary.setVisible(bool(primary))
        self.btn_secondary.setVisible(bool(secondary))

    def _fire_primary(self):
        if callable(self._on_primary):
            self._on_primary()

    def _fire_secondary(self):
        if callable(self._on_secondary):
            self._on_secondary()

    def show_state(self, title, desc="", primary=None, secondary=None):
        """设置占位文案与动作按钮；primary/secondary 为 (文案, 回调) 或 None"""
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


class RecordsPage(QWidget):
    """记录与统计页：周期概览指标卡 + 筛选/分页/批量操作/一键解决/编辑/删除/导出/导入

    表格列经过信息整合（球房+地区+桌号合入「位置」，填写人并入填写时间，
    解决人并入响应时间）；发生原因/解决方案/三个是否判定直接成列展示
    （是/否徽章），完整信息保留在行 tooltip；未解决行提供行内
    一键「标记已解决」。
    """

    # 面板标识：供 core.perf 面板级覆盖取值与全局刷新发现使用
    _PERF_PANEL_KEY = "aftersale"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page_no = 1
        self._page_size = 60
        self._total = 0
        self._rows = []
        # 行 id → 记录：表格行被排序/重建后，仍按锚定位原记录
        self._rec_by_id = {}
        # 后台任务全部交给 controller（页面不再持有任何 QThread）。
        # worker 属性、重入保护、seq 闭包都在 controller 内部；页面只连信号。
        self._controller = RecordsController(self)
        self._connect_controller()
        self._cycles_loaded = False
        self._manual_refresh = False  # 手动刷新标志：完成/失败时弹 infobar 反馈
        self._stats_dialog = None  # 售后统计弹窗（非模态，复用实例）
        # 工具栏异步任务反馈的上下文：导出成功后要定位刚写入的文件，
        # 导入预览确认后要继续用同一路径提交，统计成功要回报分析行数
        self._export_path = ""
        self._preview_path = ""
        self._stats_count = None
        # S3（2026-09-06）：周期物化列兜底回填只跑一次（首次加载前）
        self._recalc_done = False
        # 自动刷新（2026-09-16 需求：他人填写免手动同步）：轮询轻量指纹，
        # 仅在数据真的变化时静默重查，并保持阅读位置。
        self._auto_timer = QTimer(self)
        self._auto_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._auto_timer.timeout.connect(self._auto_refresh_tick)
        self._last_fingerprint = None   # 上次全表指纹快照（None=需重建基线）
        self._preserve_view = None      # 静默重查待恢复的 (滚动偏移, 勾选id集)
        # 表格三态：加载中 / 失败 / 空结果。_last_success_ts 用于失败时
        # 标注表格里残留的是哪个时刻的数据，避免旧数据被当成当前结果
        self._loading = True
        self._load_failed = False
        self._last_success_ts = ""
        self._last_error_msg = ""
        # 最近一次「标记已解决」前的 resolved 原值 {id: 原值}，供 8 秒内撤销
        self._resolve_backup = None
        self._init_ui()
        self._sync_auto_timer()
        # pygwalker 统计图表（独立浏览器窗口，工具栏「统计图表」按钮触发）
        self._stats_opener = StatsOpener(_aftersale_options, "aftersale", self)
        self._stats_opener.finished.connect(self._on_stats_finished)
        self._stats_opener.phase_changed.connect(self._on_stats_phase)
        self._stats_opener.cancelled.connect(self._on_stats_cancelled)

    # ---------- 信号接线（controller → 视图） ----------

    def _connect_controller(self):
        """把后台任务的结果统一接到视图槽，本页与后台线程的唯一接口。

        在构造里、任何查询发出之前就连好，避免首帧结果回来时没有槽接住
        而被静默丢弃。
        """
        c = self._controller
        c.rows_ready.connect(self._on_loaded)
        c.load_failed.connect(self._on_load_error)
        c.cycles_ready.connect(self._on_cycles_loaded)
        c.cycles_failed.connect(lambda: self._load())
        c.recalc_finished.connect(self._after_recalc)
        c.fingerprint_ready.connect(self._on_fingerprint)
        c.mutation_done.connect(self._on_mutation_done)
        c.mutation_failed.connect(self._on_mutation_failed)
        c.export_done.connect(self._on_export_done)
        c.export_failed.connect(self._on_export_error)
        c.export_progress.connect(self._on_export_progress)
        c.export_cancelled.connect(self._on_export_cancelled)
        c.import_preview_ready.connect(self._on_import_preview_ready)
        c.import_done.connect(self._on_import_done)
        c.import_failed.connect(self._on_import_error)
        c.import_progress.connect(self._on_import_progress)
        c.import_cancelled.connect(self._on_import_cancelled)

    def detach_workers(self):
        """请求中断本页所有后台线程，关窗或切页时由 pivot_page 调用。

        页面自己不再持有线程对象，全部转交 controller 统一停；漏停一条
        线程会让它回摸已销毁的控件，崩在 C++ 层且没有栈可看。
        """
        self._controller.stop_all()
        opener = getattr(self, "_stats_opener", None)
        if opener is not None:
            opener.cancel()

    # 写操作完成后的 InfoBar 文案（tag → (标题, 文案模板)）与失败标题
    _MUTATION_DONE = {
        "quick_resolve": ("操作成功", "记录已标记为已解决"),
        "batch_resolve": ("批量操作", "已标记 {0} 条为已解决"),
        "undo_resolve": ("已撤销", "已恢复为未解决"),
        "batch_delete": ("批量操作", "已删除 {0} 条记录"),
        "duplicate": ("复制成功", "记录已复制并新增"),
        "update": ("保存成功", "记录已更新"),
        "delete": ("删除成功", "记录已删除"),
    }
    _MUTATION_ERROR_TITLE = {
        "quick_resolve": "操作失败",
        "batch_resolve": "批量操作失败",
        "undo_resolve": "撤销失败",
        "batch_delete": "批量操作失败",
        "duplicate": "复制失败",
        "update": "保存失败",
        "delete": "删除失败",
    }

    def _on_mutation_done(self, tag, payload):
        """写操作成功：按 tag 弹 InfoBar，然后重查当前页。

        成功后无条件重查而不是就地改单元格：写操作可能影响排序键和周期
        归属，就地更新会让界面顺序与数据库对不上。「标记已解决」类操作
        在提示条上挂 8 秒「撤销」按钮，误点不必再进编辑窗逐条改回。
        """
        if tag == "duplicate":
            # 复制新增成功后同样记住该发生日期（保持「下一条=这条的日期」）
            aftersale_db.save_last_occurred(getattr(self, "_dup_occurred", ""))
        title, text = self._MUTATION_DONE.get(tag, ("操作成功", "操作已完成"))
        if "{0}" in text:
            text = text.format(payload)
        action = None
        duration = 2500 if tag.startswith("batch_") else 2000
        if tag in ("quick_resolve", "batch_resolve"):
            backup = self._resolve_backup
            self._resolve_backup = None
            if backup:
                # 闭包绑定本次原值快照：连续两次操作时，旧提示条的撤销
                # 仍只恢复它自己那一批，不会误撤后一次操作
                action = ("撤销", lambda b=backup: self._undo_resolve(b))
                duration = 8000
        show_info_bar(text, "success", title=title, parent=self,
                      duration=duration, action=action)
        self._load()

    def _undo_resolve(self, backup):
        """撤销「标记已解决」：按原值恢复 resolved 字段并重查当前页。"""
        prev = {k: v for k, v in (backup or {}).items() if k}
        if not prev:
            return
        self._controller.mutate(
            "undo_resolve", aftersale_db.restore_resolved, prev)

    def _on_mutation_failed(self, tag, msg):
        """写操作失败：按操作类型给标题，原样展示后台的原因。

        标题要能区分删除失败还是保存失败，一句「操作失败」看不出该去
        查什么；停留 4 秒是留出读原因的时间。
        """
        if tag in ("quick_resolve", "batch_resolve"):
            self._resolve_backup = None
        show_info_bar(msg, "error",
                      title=self._MUTATION_ERROR_TITLE.get(tag, "操作失败"),
                      parent=self, duration=4000)

    def _init_ui(self):
        """搭界面：概览卡行、工具栏、批量条、表格、底部分页，自上而下排。

        只有表格拿伸缩因子 1 吃剩余高度，其余固定高：窗口拉高时该变长的
        是表格，工具栏跟着长会让首屏少显示好几行记录。
        """
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 12)
        root.setSpacing(8)

        # --- 周期概览指标卡（四张，随筛选口径实时更新） ---
        # 概览标题行：概览（左）+ 网页入口/数据源指示（右）。
        # 网页链接与数据源 2026-09-07 从独立页头行下移合并到本行、与概览
        # 齐平（页头左侧标题早已删除，原行只剩右侧两个小标签、单独占一行
        # 浪费垂直空间）。
        ov_head = QHBoxLayout()
        ov_head.setSpacing(8)
        self._lbl_overview = BodyLabel("概览", self)
        ov_head.addWidget(self._lbl_overview)
        ov_head.addStretch(1)
        # 网页版入口：浏览器打开售后面板网页（本地 8787 / 线上兜底）。
        # 用富文本 QLabel 而非 HyperlinkButton：与数据源标签同字体族渲染，
        # 天然基线对齐，无按钮内边距导致的文字顶部裁切
        self._btn_web = CaptionLabel("", self)
        self._btn_web.setTextFormat(Qt.TextFormat.RichText)
        self._btn_web.setOpenExternalLinks(True)
        self._btn_web.setText(_web_link_html())
        self._btn_web.setToolTip("在浏览器中打开售后面板网页")
        ov_head.addWidget(self._btn_web)
        # 数据源指示：MySQL / 本地 SQLite / 降级兜底
        self._lbl_source = CaptionLabel("", self)
        ov_head.addWidget(self._lbl_source)
        root.addLayout(ov_head)
        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)
        self._card_total = self._make_stats_card(cards_row)
        self._card_unresolved = self._make_stats_card(cards_row)
        self._card_initiative = self._make_stats_card(cards_row)
        self._card_our_problem = self._make_stats_card(cards_row)
        root.addLayout(cards_row)
        # 「未解决」卡可点击：一键联动「是否解决=否」筛选，展示未解决条目
        # 再次点击恢复全部
        unr_card = self._card_unresolved[0]
        unr_card.setCursor(Qt.CursorShape.PointingHandCursor)
        unr_card.setToolTip("点击查看未解决条目（再次点击恢复全部）")
        unr_card.clicked.connect(self._on_unresolved_card_clicked)
        # 「售后总数」卡可点击：打开详细统计弹窗（每日趋势/地区/问题类型，
        # 独立可缩放非模态窗口，统计范围跟随当前筛选）
        total_card = self._card_total[0]
        total_card.setCursor(Qt.CursorShape.PointingHandCursor)
        total_card.setToolTip(
            "详细统计")
        total_card.clicked.connect(self._on_total_card_clicked)

        # --- 工具栏（与主界面同范式：库版 FlowLayout 换行 + 滚动容器锁高，
        #     窄宽自动换行严禁重叠，折行超上限上下滚动；隐藏的任务反馈
        #     由 is_tight 跳过，空闲时不白占一行把工具栏撑高） ---
        self._toolbar_scroll, self._toolbar_widget, self._toolbar = \
            make_flow_toolbar(self)
        toolbar_scroll = self._toolbar_scroll
        toolbar_widget = self._toolbar_widget
        toolbar = self._toolbar

        # 周期筛选（默认当前周期；qfluentwidgets ComboBox 支持 findData/currentData，
        # 需求9 统一为 QFluentWidgets 组件；userData 周期值经 addItem 传入）
        # 录入页周期为只读芯片（按发生时间自动归属、不可选），筛选需可选项
        # 列表（全部/当前/各历史周期），故保持下拉形态不复用录入页组件
        self._cycle_combo = ComboBox(self)
        self._cycle_combo.setFixedWidth(210)
        self._cycle_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        toolbar.addWidget(self._cycle_combo)

        # 关键词搜索（防抖）
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("搜索")
        self._search_edit.setFixedWidth(180)
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)

        # 高级筛选折叠按钮：类型 + 三组判定收进下面的 _filter_panel，
        # 工具栏只留周期/搜索/动作按钮；徽标显示当前生效的筛选项数
        self._btn_filter = PushButton(FluentIcon.FILTER, "筛选", self)
        self._btn_filter.setToolTip("展开/收起类型、已解决、我方问题、主动发起筛选")
        self._btn_filter.clicked.connect(self._toggle_filter_panel)
        toolbar.addWidget(self._btn_filter)
        self._btn_clear_filter = PushButton("清除筛选", self)
        self._btn_clear_filter.setToolTip("清空关键词与全部筛选条件，回到全部周期")
        self._btn_clear_filter.clicked.connect(self._clear_filters)
        self._btn_clear_filter.setVisible(False)
        toolbar.addWidget(self._btn_clear_filter)

        self._btn_add = PrimaryPushButton(FluentIcon.ADD, "新增", self)
        self._btn_add.setToolTip("新增一条售后记录")
        self._btn_add.clicked.connect(self._on_add)
        toolbar.addWidget(self._btn_add)

        self._btn_import = PushButton(FluentIcon.ADD, "导入", self)
        self._btn_import.setToolTip("一次性导入 售后问题汇总 xlsx 历史数据")
        self._btn_import.clicked.connect(self._on_import)
        toolbar.addWidget(self._btn_import)
        # 每项异步任务的状态紧邻触发按钮，避免用户把别项任务的进度看串
        self._import_feedback = TaskFeedback(toolbar_widget)
        toolbar.addWidget(self._import_feedback)

        self._btn_export = PushButton(FluentIcon.DOWNLOAD, "导出", self)
        self._btn_export.setToolTip("按当前筛选条件导出")
        self._btn_export.clicked.connect(self._on_export)
        toolbar.addWidget(self._btn_export)
        self._export_feedback = TaskFeedback(toolbar_widget)
        toolbar.addWidget(self._export_feedback)

        self._btn_refresh = PushButton(FluentIcon.SYNC, "刷新", self)
        self._btn_refresh.setToolTip("重新查询数据库")
        self._btn_refresh.clicked.connect(self._on_refresh)
        toolbar.addWidget(self._btn_refresh)

        # pygwalker 自助分析入口
        self._btn_stats_chart = PushButton(
            FluentIcon.HISTORY, "统计", self)
        self._btn_stats_chart.setToolTip(
            "打开 pygwalker 自助分析窗口")
        self._btn_stats_chart.clicked.connect(self._on_open_stats_chart)
        toolbar.addWidget(self._btn_stats_chart)
        self._stats_feedback = TaskFeedback(toolbar_widget)
        toolbar.addWidget(self._stats_feedback)

        self._import_feedback.cancel_requested.connect(self._on_import_cancel)
        self._export_feedback.cancel_requested.connect(self._on_export_cancel)
        self._stats_feedback.cancel_requested.connect(self._on_stats_cancel)
        for feedback in (self._import_feedback, self._export_feedback,
                         self._stats_feedback):
            feedback.layout_changed.connect(self._refresh_toolbar_geometry)

        root.addWidget(toolbar_scroll)

        # --- 高级筛选面板（默认折叠：类型 + 已解决 / 我方问题 / 主动发起） ---
        # 12+ 控件全铺在工具栏会把首屏挤到 3 行并压缩表格；折叠后常用筛选
        # （周期 + 关键词）仍一键可达，其余点「筛选」展开，生效数写在按钮上
        self._filter_panel = QWidget(self)
        fp_lay = FlowLayout(self._filter_panel)
        fp_lay.setContentsMargins(2, 2, 2, 4)
        fp_lay.setHorizontalSpacing(8)
        fp_lay.setVerticalSpacing(4)

        # 类型筛选（与填写录入页同款 EditableComboBox：预置可选、可手输；
        # 需求13 替换 FluentCombo 原生 QComboBox 为 qfluentwidgets 组件）
        self._type_combo = EditableComboBox(self._filter_panel)
        self._type_combo.addItem("全部类型")
        self._type_combo.addItems(aftersale_db.ISSUE_TYPES)
        self._type_combo.setFixedWidth(140)
        self._type_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        # 手输时无 index 变化，走防抖搜索（与关键词同一 300ms 防抖）
        self._type_combo.currentTextChanged.connect(
            lambda _t: self._search_timer.start())
        fp_lay.addWidget(CaptionLabel("类型：", self._filter_panel))
        fp_lay.addWidget(self._type_combo)

        # 是否解决筛选（与填写录入页同款分段开关，三态：全部/否/是）
        self._resolved_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._resolved_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        fp_lay.addWidget(CaptionLabel("已解决：", self._filter_panel))
        fp_lay.addWidget(self._resolved_seg)

        # 是否是我们的问题筛选
        self._our_problem_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._our_problem_seg.setToolTip("我方问题")
        self._our_problem_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        fp_lay.addWidget(CaptionLabel("我方问题：", self._filter_panel))
        fp_lay.addWidget(self._our_problem_seg)

        # 是否我们主动发起筛选
        self._initiative_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._initiative_seg.setToolTip("主动发起")
        self._initiative_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        fp_lay.addWidget(CaptionLabel("主动发起：", self._filter_panel))
        fp_lay.addWidget(self._initiative_seg)

        self._filter_panel.setVisible(False)
        root.addWidget(self._filter_panel)

        # 搜索防抖定时器
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._on_filter_changed)

        # --- 批量操作条（勾选行后出现：批量标记已解决 / 批量删除） ---
        # 不放进 root 布局：作为 _table_stack 的子控件浮在表格底部，
        # 勾选时不再把表格整体下推（原实现勾选一行全表跳一次）
        self._batch_bar = self._make_batch_bar()
        self._batch_bar.setVisible(False)

        # --- 查询失败常驻错误条（表格上方，隐藏到首次失败） ---
        self._error_banner = self._make_error_banner()
        self._error_banner.setVisible(False)
        root.addWidget(self._error_banner)

        # --- 表格 ---
        self._table = TableWidget(self)
        # 操作列文字链接委托（2026-09-19）：单元格内自绘「已解决/编辑/删除」+ 矩形
        # 命中，取代原 cellWidget（60 行一页 = 210 个 QWidget，刷新填充实测
        # 31ms → 8ms）。必须装为视图级委托：qfluentwidgets 的 hover/selected 行
        # 状态是视图推给视图级委托实例的，用 setItemDelegateForColumn 会丢整行高亮。
        install_ops_links(self._table, self._on_ops_link)
        # 性能（2026-08-26）：默认关闭 qfluentwidgets 平滑滚动动画——滚轮触发
        # 动画引擎逐帧 moveScrollBar，50 行 + 行内控件逐帧重绘导致滚动卡顿；
        # NO_SMOOTH 走原生滚动。按 本面板覆盖→全局 生效，
        # 设置页开关可即时切换（见 _apply_smooth_mode）。
        self._apply_smooth_mode()
        # 勾选列 + 数据列（列号：勾选=0，数据列 1..N，注意不要少算勾选列）
        self._table.setColumnCount(_COL_CHECK + 1 + len(TABLE_COLUMNS))
        self._table.setHorizontalHeaderLabels(
            [""] + [c[1] for c in TABLE_COLUMNS])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        # 行高放宽到 40：双行单元格（位置/填写时间/响应）需要两行文字空间
        self._table.verticalHeader().setDefaultSectionSize(40)
        self._table.setAlternatingRowColors(True)
        self._table.setWordWrap(False)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_context_menu)
        self._table.doubleClicked.connect(lambda _idx: self._on_edit())
        self._table.itemChanged.connect(self._on_item_changed)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # 其他列保持 Interactive（可拖拽调宽）；最后一列（操作）stretch 拉伸填满
        # 剩余宽度，使表格铺满面板右侧不留白；操作列按钮仍靠左（addStretch 在右）。
        header.setStretchLastSection(True)
        self._table.setColumnWidth(_COL_CHECK, 36)
        for i, (_k, _h, w) in enumerate(TABLE_COLUMNS):
            self._table.setColumnWidth(_COL_CHECK + 1 + i, w)
        # 列排序：点击表头升/降序切换，排序键下推到 SQL 才能跨页一致
        self._sort_col = -1        # 当前排序逻辑列号，-1 表示按 id 倒序
        self._sort_asc = True
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._on_click_header)

        # 查询在途骨架屏：无数据行时叠灰行占位，延迟 150ms 避免快查询闪一下
        self._skeleton = TableSkeleton(self._table)

        # 表格与状态占位共用同一槽位：有行时只显示表格，0 行时换成
        # 加载中/空结果/失败说明，不再让「空表 + 共 0 条」承担全部解释
        self._table_stack = QStackedWidget(self)
        self._table_stack.addWidget(self._table)
        self._state_panel = _RecordsStatePanel(self)
        self._table_stack.addWidget(self._state_panel)
        # 构造即进入加载态：周期列表与首查都在途，表格 + 骨架灰行承接，
        # 不再用纯文本占位（骨架延迟 150ms，快查询直接看到数据）
        self._table_stack.setCurrentWidget(self._table)
        self._skeleton.begin()
        root.addWidget(self._table_stack, 1)
        # 批量条浮在表格区底部：不占布局高度，勾选/取消勾选时表格行不再跳动
        self._batch_bar.setParent(self._table_stack)
        self._table_stack.installEventFilter(self)
        self._batch_bar.raise_()

        # --- 分页 + 状态栏 ---
        bottom = QHBoxLayout()
        bottom.setSpacing(4)
        self._lbl_stats = CaptionLabel("正在查询…", self)
        bottom.addWidget(self._lbl_stats)
        bottom.addStretch(1)
        self._lbl_cycle = CaptionLabel("", self)
        bottom.addWidget(self._lbl_cycle)
        bottom.addStretch(1)
        self._btn_prev = ToolButton(FluentIcon.LEFT_ARROW, self)
        self._btn_prev.setToolTip("上一页")
        self._btn_prev.clicked.connect(lambda _=False: self._step_page(-1))
        bottom.addWidget(self._btn_prev)
        self._lbl_page = CaptionLabel("1/1", self)
        bottom.addWidget(self._lbl_page)
        self._btn_next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self._btn_next.setToolTip("下一页")
        self._btn_next.clicked.connect(lambda _=False: self._step_page(1))
        bottom.addWidget(self._btn_next)
        root.addLayout(bottom)
        self._update_filter_badge()

    def _refresh_toolbar_geometry(self):
        """任务条显隐会改变流式工具栏的宽度需求，立即重排并回写滚动区高度。"""
        self._toolbar.invalidate()
        self._toolbar.activate()
        self._toolbar_widget.updateGeometry()
        self._toolbar_scroll.refreshHeight()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置（本面板覆盖→全局）刷新表格滚动模式（即时）"""
        apply_table_smooth_mode(self._table, panel=self._PERF_PANEL_KEY)

    # ---------- 概览卡与批量条构造 ----------

    def _make_stats_card(self, layout) -> tuple:
        """造一张指标卡：小标题、大数字、辅助说明，返回四元组供后续改文案。

        数字用原生 QLabel 而不是 BodyLabel：qfluentwidgets 的标签样式跟着
        主题字号走，24px 的大数字会被覆盖回正文大小。
        """
        card = CardWidget(self)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)
        lbl = CaptionLabel("", card)
        num = QLabel("0", card)
        num.setStyleSheet("font-size: 24px; font-weight: 500; background: transparent;")
        sub = CaptionLabel("", card)
        lay.addWidget(lbl)
        lay.addWidget(num)
        lay.addWidget(sub)
        layout.addWidget(card, 1)
        return (card, lbl, num, sub)

    def _make_batch_bar(self) -> QWidget:
        """批量操作条：勾选行后浮现（全选本页 / 批量标记已解决 / 批量删除 / 取消）"""
        bar = QWidget(self)
        bar.setObjectName("batchBar")
        bar.setStyleSheet(
            "QWidget#batchBar { background: "
            f"{_hex_rgba(SEMANTIC['info'], 20)};"
            f" border: 1px solid {_hex_rgba(SEMANTIC['info'], 90)};"
            " border-radius: 6px; }")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)
        self._chk_all = CheckBox("全选本页", bar)
        self._chk_all.stateChanged.connect(self._on_toggle_all)
        lay.addWidget(self._chk_all)
        self._lbl_selected = BodyLabel("已选 0 项", bar)
        lay.addWidget(self._lbl_selected)
        lay.addWidget(CaptionLabel("仅当前页，翻页或重查后清空", bar))
        btn_resolve = _row_btn(
            "批量标记已解决", "primary", self._on_batch_resolve, bar)
        lay.addWidget(btn_resolve)
        btn_delete = _row_btn("批量删除", "danger", self._on_batch_delete, bar)
        lay.addWidget(btn_delete)
        btn_clear = _row_btn("取消选择", "ghost", self._on_clear_selection, bar)
        lay.addWidget(btn_clear)
        lay.addStretch(1)
        return bar

    def _make_error_banner(self) -> QWidget:
        """查询失败常驻错误条：带原因、旧数据时间与重试按钮。

        右下角 InfoBar 几秒就消失，失败后用户只剩底部一行小字可看；把失败
        原因固定在表格上方，既不用回想刚才闪过的提示，也能一眼看出表格里
        残留的是旧数据。
        """
        bar = QWidget(self)
        bar.setObjectName("recordsErrorBanner")
        bar.setStyleSheet(
            "QWidget#recordsErrorBanner { background: "
            f"{_hex_rgba(SEMANTIC['danger'], 18)};"
            f" border: 1px solid {_hex_rgba(SEMANTIC['danger'], 90)};"
            " border-radius: 6px; }")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)
        self._lbl_error = BodyLabel("", bar)
        self._lbl_error.setWordWrap(True)
        lay.addWidget(self._lbl_error, 1)
        self._btn_retry = PushButton(FluentIcon.SYNC, "重试", bar)
        self._btn_retry.setToolTip("按当前筛选条件重新查询")
        self._btn_retry.clicked.connect(self._on_retry_clicked)
        lay.addWidget(self._btn_retry)
        return bar

    def _has_active_filters(self) -> bool:
        """当前是否存在收窄结果的筛选条件（空态据此决定文案与主操作）"""
        if self._search_edit.text().strip():
            return True
        if self._type_combo.currentText().strip() not in ("", qs.ALL_TYPES_LABEL):
            return True
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            if seg.value():
                return True
        return bool(self._cycle_combo.currentData())

    def _clear_filters(self):
        """空态主操作：清空关键词/类型/三组判定，并把周期切回全部周期"""
        self._search_edit.blockSignals(True)
        self._search_edit.setText("")
        self._search_edit.blockSignals(False)
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)  # 第 0 项固定是「全部类型」
        self._type_combo.blockSignals(False)
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            seg.blockSignals(True)
            seg.setValue("")
            seg.blockSignals(False)
        idx = self._cycle_combo.findData("")
        if idx >= 0:
            self._cycle_combo.blockSignals(True)
            self._cycle_combo.setCurrentIndex(idx)
            self._cycle_combo.blockSignals(False)
        self._page_no = 1
        self._update_filter_badge()
        self._load()

    def _on_retry_clicked(self):
        """错误条/空态「重试」：按当前筛选重查，不重置周期下拉"""
        self._load()

    def _refresh_table_state(self):
        """按加载/失败/空结果切换表格与占位，并同步错误条显隐。

        有旧数据时始终保留表格（加载中/失败只加提示，不把正在看的行藏掉）；
        加载中且无行时切到表格 + 骨架灰行（延迟 150ms，快查询不闪）；
        空结果/失败仍用占位说明原因，并给出重试或清除筛选的出口。
        """
        self._skeleton.end()
        has_rows = self._table.rowCount() > 0
        if self._load_failed:
            if has_rows:
                self._table_stack.setCurrentWidget(self._table)
                self._error_banner.setVisible(True)
            else:
                self._error_banner.setVisible(False)
                self._table_stack.setCurrentWidget(self._state_panel)
                self._state_panel.show_state(
                    "查询失败，暂时没有可显示的记录",
                    f"{self._last_error_msg}。请检查数据库连接后重试。",
                    primary=("重试", self._on_retry_clicked))
            return
        self._error_banner.setVisible(False)
        if self._loading and not has_rows:
            # 骨架屏替代纯文本占位：灰行更接近最终数据形态；延迟显示的空窗
            # 由页脚「正在查询…」承担解释，不会是一张无解释的空表
            self._table_stack.setCurrentWidget(self._table)
            self._skeleton.begin()
            return
        if not has_rows:
            self._table_stack.setCurrentWidget(self._state_panel)
            if self._total > 0:
                # 总数不为 0 但当前页没有行（如删除后页码越界被夹回）：
                # 不能说「暂无记录」，提示刷新按修正后的页码重查
                self._state_panel.show_state(
                    "当前页没有可显示的记录",
                    f"共 {self._total} 条记录，请点刷新重新加载当前页。",
                    primary=("刷新", self._on_retry_clicked))
            elif self._has_active_filters():
                self._state_panel.show_state(
                    "没有符合当前筛选条件的记录",
                    "当前周期、类型、状态或关键词筛选下没有结果。",
                    primary=("清除筛选", self._clear_filters),
                    secondary=("刷新", self._on_retry_clicked))
            else:
                self._state_panel.show_state(
                    "暂无售后记录",
                    "点击「新增记录」录入第一条，或刷新重新查询。",
                    primary=("新增记录", self._on_add),
                    secondary=("刷新", self._on_retry_clicked))
            return
        self._table_stack.setCurrentWidget(self._table)

    @staticmethod
    def _short_dt(val: str) -> str:
        """把完整时间截成「月-日 时:分」，供表格单元格使用。

        单元格宽度只够放这个长度，带年份会把列撑宽；完整时间仍留在行
        tooltip 里。转换规则下沉在 query_state，便于脱离 Qt 单测。
        """
        return qs.short_dt(val)

    # ---------- 筛选条件 ----------

    def _current_filters(self) -> dict:
        """汇集当前筛选条件（周期/类型/状态/是否我们主动发起/是否我们的问题/关键词）"""
        return qs.build_filters(
            self._cycle_combo.currentData(),
            self._type_combo.currentText(),
            self._resolved_seg.value(),
            self._initiative_seg.value(),
            self._our_problem_seg.value(),
            self._search_edit.text())

    def _on_search_input(self, _text):
        """搜索框每次输入只重启防抖表，不立刻查库。

        连打五六个字会排出一串查询，先发后到还会让表格闪回旧结果；
        防抖到静默 300ms 后只留最后一次，与类型/周期筛选共用一个入口。
        """
        self._search_timer.start()

    def _on_filter_changed(self):
        """筛选条件变化：回到第一页重新查询。

        页码必须重置：筛选后总条数变小，停在第 5 页很可能直接越界，
        查回来是空表，用户会以为筛选把数据筛没了。
        """
        self._page_no = 1
        self._update_filter_badge()
        self._load()

    def _toggle_filter_panel(self):
        """展开/收起高级筛选面板（类型 + 三组判定）"""
        self._filter_panel.setVisible(not self._filter_panel.isVisible())

    def _has_narrowing_filters(self) -> bool:
        """工具栏「清除筛选」是否该出现：不含默认的当前周期。

        默认停在当前周期是常态，若把它也算进去，按钮几乎常驻显示；
        只有关键词/类型/三组判定生效，或周期被切到「全部/历史」时才显示。
        """
        if self._search_edit.text().strip():
            return True
        if self._type_combo.currentText().strip() not in ("", qs.ALL_TYPES_LABEL):
            return True
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            if seg.value():
                return True
        cur = self._cycle_combo.currentData()
        if not cur:
            return False
        try:
            return str(cur) != str(aftersale_db.current_cycle_start())
        except Exception:
            return True

    def _update_filter_badge(self):
        """刷新「筛选（N）」徽标与「清除筛选」显隐（N=高级筛选生效项数）"""
        n = 0
        if self._type_combo.currentText().strip() not in ("", qs.ALL_TYPES_LABEL):
            n += 1
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            if seg.value():
                n += 1
        self._btn_filter.setText(f"筛选（{n}）" if n else "筛选")
        self._btn_filter.setToolTip(
            f"已生效 {n} 项高级筛选，点击展开/收起" if n
            else "展开/收起类型、已解决、我方问题、主动发起筛选")
        self._btn_clear_filter.setVisible(self._has_narrowing_filters())

    def _update_source_label(self):
        """刷新数据源指示标签（读取时调用，反映最新后端状态）

        - MySQL 开启且可用：绿色「数据源: MySQL」
        - MySQL 未开启：灰色「数据源: 本地 SQLite」
        - MySQL 开启但不可用：橙色「本地 SQLite」
        """
        from database import backend
        if not backend.is_mysql_test_mode():
            text, color = "数据源: 本地 SQLite", SEMANTIC["neutral"]
        elif backend.get_state() == backend.STATE_ONLINE:
            text, color = "数据源: MySQL", SEMANTIC["success"]
        else:
            text, color = ("数据源: 本地 SQLite 原因：服务器 MySQL 连接不可达",
                           SEMANTIC["warning"])
        self._lbl_source.setText(text)
        self._lbl_source.setStyleSheet(f"color: {color};")
        self._lbl_source.setToolTip("MySQL 断开时改用本地库，恢复后自动合并")
        # 同步刷新网页入口（跟随主题色与 settings 中 local_web 最新配置）
        self._btn_web.setText(_web_link_html())

    def _on_unresolved_card_clicked(self):
        """点击概览「未解决」卡：切到未解决列表（再次点击恢复全部）"""
        if self._resolved_seg.value() == "否":
            self._resolved_seg.setValue("")   # 恢复「全部」
        else:
            self._resolved_seg.setValue("否")  # 只看未解决
        self._on_filter_changed()

    def _on_total_card_clicked(self):
        """点击概览「售后总数」卡：打开详细统计弹窗（非模态，实例复用）

        统计范围跟随当前筛选；弹窗内点击地区/类型行会联动筛选列表。
        """
        if self._stats_dialog is None:
            self._stats_dialog = AfterSaleStatsDialog(
                self._current_filters(), self.window())
            self._stats_dialog.apply_filter.connect(self._on_stats_filter)
        else:
            # 复用实例：更新统计范围并刷新（避免每次打开新建父级弹窗堆积）
            self._stats_dialog.set_filters(self._current_filters())
        self._stats_dialog.show()
        self._stats_dialog.raise_()
        self._stats_dialog.activateWindow()

    def _on_stats_filter(self, overrides: dict):
        """统计弹窗点击联动：按条件筛选记录列表并切回本页

        overrides 支持 {"issue_type": str} 与 {"keyword": str}（地区走关键词，
        关键词搜索覆盖 region 字段）。
        """
        f = overrides or {}
        self._type_combo.blockSignals(True)
        self._search_edit.blockSignals(True)
        try:
            if "issue_type" in f:
                t = str(f.get("issue_type") or "").strip()
                idx = self._type_combo.findText(t)
                if idx >= 0:
                    self._type_combo.setCurrentIndex(idx)
                elif t:
                    try:
                        self._type_combo.setEditText(t)
                    except Exception:
                        pass  # 非常规可编辑实现，忽略
            if "keyword" in f:
                self._search_edit.setText(str(f.get("keyword") or ""))
        finally:
            self._type_combo.blockSignals(False)
            self._search_edit.blockSignals(False)
        self._on_filter_changed()
        # 确保记录页可见（弹窗为非模态，期间可能已切到其他页）。
        # 宿主兼容：主窗口单窗口导航走 switch_to_page 路由（本页在
        # AftersaleHub 的 Pivot 内）；独立面板走 FluentWindow.switchTo
        win = self.window()
        router = getattr(win, "switch_to_page", None) if win is not None else None
        if router is not None:
            try:
                router(self)
            except Exception:
                pass
        elif win is not None and hasattr(win, "switchTo"):
            try:
                win.switchTo(self)
            except Exception:
                pass
        show_info_bar("已按统计条件筛选记录列表", "success",
                      title="统计联动", parent=self, duration=2000)

    def _on_open_stats_chart(self):
        """启动自助分析；加载与生成图表期间在原按钮旁反馈，并可请求取消。

        置灰只能防重复提交，用户在等待浏览器打开时仍需要知道任务做到哪一步。
        """
        if self._stats_feedback.busy:
            return
        self._btn_stats_chart.setEnabled(False)
        self._stats_count = None
        self._stats_feedback.begin("统计中…")
        if not self._stats_opener.open_analysis(self._current_filters()):
            self._stats_feedback.reset()
            self._btn_stats_chart.setEnabled(True)

    def _on_stats_phase(self, phase, count):
        """数据取完后切到图表生成阶段，同时显示本次参与分析的行数。"""
        if not self._stats_feedback.busy:
            return
        if phase == "generating":
            self._stats_count = count
            self._stats_feedback.set_phase(f"生成图表… {count} 条")

    def _on_stats_cancel(self):
        """取消加载或丢弃尚未打开的图表；已完成打开的动作不会重复撤销。"""
        if self._stats_opener.cancel():
            self._stats_feedback.mark_cancelling()

    def _on_stats_cancelled(self):
        self._btn_stats_chart.setEnabled(True)
        self._stats_feedback.finish("已取消")
        self._stats_count = None

    def _on_stats_finished(self, ok, msg):
        """分析窗口结束：恢复按钮，失败时把原因交给用户。

        成功也弹提示，因为图表在独立的浏览器标签里打开，
        主窗口这边没有别的反馈能说明「已经开了」。
        """
        self._btn_stats_chart.setEnabled(True)
        if ok:
            count = self._stats_count
            self._stats_feedback.finish(
                f"{count} 条" if count is not None else "已打开")
        else:
            self._stats_feedback.finish("统计失败")
        self._stats_count = None
        show_info_bar(msg, message_type="success" if ok else "error",
                      parent=self)

    def _on_refresh(self):
        """手动刷新：重建周期选项并重查（多人协作看到他人新数据）

        完成后弹 infobar 提示刷新结果（成功显示条数，失败显示原因）。
        """
        self._cycles_loaded = False
        self._manual_refresh = True
        self._load_cycles_then_data()

    def refresh_async(self):
        """其他页面提交后的静默刷新，不重置周期选择。

        必须保留周期：用户可能正看着历史周期，静默刷新把筛选重置回
        当前周期，等于替用户改了视图。
        """
        self._load()

    # ---------- 自动刷新（2026-09-16：他人填写免手动同步） ----------

    def _sync_auto_timer(self):
        """按当前配置启停轮询定时器，开关或间隔改动后调用，构造时也调一次。

        读配置失败按「关闭、30 秒」兜底：配置读不出来时宁可不同步，
        也不要拿一个猜出来的间隔一直查库。
        """
        try:
            enabled = aftersale_db.auto_refresh_enabled()
            interval = aftersale_db.auto_refresh_interval()
        except Exception:
            enabled, interval = False, 30
        self._auto_timer.setInterval(interval * 1000)
        # 启停同时受页面可见性约束（show/hideEvent 联动）：隐藏的页面
        # （弹窗口关闭仅隐藏/切走的其他 Pivot 页）不轮询，省无谓查询
        should_run = enabled and self.isVisible()
        if should_run:
            if not self._auto_timer.isActive():
                self._auto_timer.start()
        elif self._auto_timer.isActive():
            self._auto_timer.stop()

    def _auto_refresh_tick(self):
        """定时器回调：前置守卫后起一条轻量指纹查询。

        定时器仅在「开关开 + 页面可见」时运行（_sync_auto_timer 与
        show/hideEvent 联动）。跳过条件：有模态弹窗在前台（编辑/确认/
        设置）、或本表正在查询/写库——不打扰用户操作，等下个周期。
        """
        from PySide6.QtWidgets import QApplication
        if QApplication.activeModalWidget() is not None:
            return
        if self._controller.is_running(
                "_auto_worker", "_query_worker", "_mutate_worker"):
            return
        self._controller.check_fingerprint()

    def _on_fingerprint(self, fp):
        """指纹回来：与上次快照比对，一致则完全不动表格，变化才静默重查。"""
        if fp is None:
            return
        fp = tuple(fp)
        if self._last_fingerprint is None:
            self._last_fingerprint = fp  # 建立基线（首帧/重开后）不刷新
            return
        if fp == self._last_fingerprint:
            return  # 无远端变化：保留滚动/勾选/展开，零重绘
        self._last_fingerprint = fp
        # 先捕获阅读位置再重查；_load 自增 seq 后记录本轮期望值，
        # _on_loaded 只有拿到本次结果（seq 匹配）才还原，避免误消费
        cap = self._capture_view()
        self._load()
        self._preserve_view = cap + (self._query_seq,)

    def _capture_view(self):
        """记下当前阅读位置：垂直滚动偏移加已勾选记录 id 集合。

        存 id 而不是行号：重查后行可能被排序或插入挤走，按 id 才能原样
        勾回复选框。
        """
        sb = self._table.verticalScrollBar()
        offset = sb.value() if sb is not None else 0
        return (offset, set(self._checked_ids()))

    def _restore_view(self, captured):
        """静默重查后还原滚动位置与勾选（数据变了也尽量让用户停在原地）

        captured = (滚动偏移, 勾选id集, 期望seq)——仅当本轮结果 seq 匹配
        （即这是触发还原的那次查询的返回值）时才由 _on_loaded 调用。
        """
        offset, checked = captured[0], captured[1]
        try:
            if checked:
                self._table.blockSignals(True)
                try:
                    for r in range(self._table.rowCount()):
                        it = self._table.item(r, _COL_CHECK)
                        if it is None:
                            continue
                        rid = it.data(Qt.ItemDataRole.UserRole)
                        it.setCheckState(
                            Qt.CheckState.Checked if rid in checked
                            else Qt.CheckState.Unchecked)
                finally:
                    self._table.blockSignals(False)
                self._sync_batch_bar()
        except Exception:
            pass
        # 滚动还原延后一个事件循环：setRowCount 后 Qt 尚未重算 scrollbar
        # maximum，同步 setValue 会被陈旧上限夹小（实测停在 0 附近）
        def _apply_scroll():
            try:
                sb = self._table.verticalScrollBar()
                if sb is not None:
                    sb.setValue(min(offset, sb.maximum()))
            except Exception:
                pass
        QTimer.singleShot(0, _apply_scroll)

    def set_keyword(self, kw: str):
        """外部入口：按桌号/球房预筛选（球桌管理右键、排行明细跳转）。

        跳转前清掉类型与三组判定筛选，周期放宽为全部：只改关键词会让上次
        停留时的筛选残留下来，用户看到 0 条却不知道是哪条条件拦的。
        信号统一屏蔽后由本方法发起一次查询，调用方再 refresh_async 也不会
        因逐控件触发而连查多次。
        """
        self._search_edit.blockSignals(True)
        self._search_edit.setText(str(kw or ""))
        self._search_edit.blockSignals(False)
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)  # 第 0 项固定是「全部类型」
        self._type_combo.blockSignals(False)
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            seg.blockSignals(True)
            seg.setValue("")
            seg.blockSignals(False)
        # 跨球桌查询时周期放宽为全部，避免当前周期过滤掉历史记录
        idx = self._cycle_combo.findData("")
        if idx >= 0:
            self._cycle_combo.blockSignals(True)
            self._cycle_combo.setCurrentIndex(idx)
            self._cycle_combo.blockSignals(False)
        self._page_no = 1
        self._update_filter_badge()
        self._load()

    # ---------- 数据加载 ----------

    def showEvent(self, event):
        super().showEvent(event)
        if not self._cycles_loaded:
            self._load_cycles_then_data()
        # 切回本页：若开了自动刷新，重启定时器并立刻补一次比对——
        # 隐藏期间（在填写页/其他面板）他人的新记录即刻呈现
        if aftersale_db.auto_refresh_enabled():
            self._sync_auto_timer()
            self._auto_refresh_tick()

    def hideEvent(self, event):
        super().hideEvent(event)
        # 页面隐藏（切页/弹窗口关闭）：停轮询省查询；开关与基线保留，
        # 下次 showEvent 恢复
        self._auto_timer.stop()

    def _load_cycles_then_data(self):
        """先异步拉周期选项填充下拉，再加载数据

        S3（2026-09-06）：首次执行前先起一次周期物化列兜底 worker
        （recalc_cycle_starts_on_load：待办标志或空值行探测，干净库上
        毫秒级无感知；上次重算失败残留待办标志或存在空 cycle_start
        存量行时全量重算），完成后再拉周期与数据，保证周期筛选
        （物化列等值过滤）口径就绪。_recalc_done 标志只跑一次（每次
        打开面板检查一次待办，幂等）。
        """
        if not self._recalc_done:
            self._recalc_done = True
            # 成功/失败都由 recalc_finished 信号回到 _after_recalc
            self._controller.recalc_cycles()
            return
        self._fetch_cycles()

    def _after_recalc(self):
        """兜底重算完成：若期间已有周期链在跑/已完成则不再重复起链

        S2/S3 返工（2026-09-06）：showEvent 触发的链 A（recalc → cycles →
        data）与显式再调 _load_cycles_then_data 的链 B 并发交叠时，本回调
        会在任意时刻重入造成双链交错（QA 实测偶发最终无数据）——已有周期
        worker 在跑或周期已加载即跳过，链 B 会带着最新筛选取代本链。
        """
        if self._controller.is_running("_cycles_worker") or self._cycles_loaded:
            return
        self._fetch_cycles()

    def _fetch_cycles(self):
        """异步拉周期选项填充下拉，完成后加载数据

        重入保护：已有周期拉取在跑时不再重复起链（showEvent 与显式调用/
        连续刷新交叠场景）——在跑的链完成后会带着最新筛选项加载数据。
        """
        # 重入保护在 controller 内部；失败由 cycles_failed 信号接到 _load
        self._controller.fetch_cycles()

    def _on_cycles_loaded(self, cycle_starts):
        """周期列表回来：重建下拉、恢复原选择，再加载数据。

        重建期间必须 blockSignals，否则 clear/addItem 会逐条触发筛选重查，
        一次重载能起十几条查询。
        """
        self._cycles_loaded = True
        prev = self._cycle_combo.currentData()
        self._cycle_combo.blockSignals(True)
        self._cycle_combo.clear()
        current = aftersale_db.current_cycle_start()
        cycles = list(cycle_starts or [])
        # 当前周期仅在库中确实存在该周期数据时才出现（不额外新建库中不存在的周期）
        # 注意：项文本不可带前导空格——qfluentwidgets ComboBox 菜单点击用
        # findText(i.text().lstrip()) 匹配 index，带空格项会失配返回 -1，
        # 触发 setCurrentIndex(-1) 清空文字且 currentData() 变 None（查全部数据）。
        if current in cycles:
            self._cycle_combo.addItem(
                aftersale_db.cycle_label(current), userData=current)
            cycles.remove(current)
        self._cycle_combo.addItem("全部周期", userData="")
        for cs in cycles:
            self._cycle_combo.addItem(
                aftersale_db.cycle_label(cs), userData=cs)
        # 恢复之前的选择；默认当前周期（库中有数据）否则全部周期
        idx = self._cycle_combo.findData(prev if prev is not None else current)
        self._cycle_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._cycle_combo.blockSignals(False)
        self._load()

    def _load(self):
        """按当前筛选异步查询（分页数据 + 统计一次返回）

        查询代数守卫保留在页面侧：即便旧查询结果已排队，回调时按 seq
        丢弃过期帧（2026-09-08 搜索中新增竞态修复）。发起即置加载态：
        页脚立刻显示「正在查询…」，表格无行时骨架灰行延迟 150ms 承接。
        """
        self._query_seq = getattr(self, "_query_seq", 0) + 1
        self._loading = True
        self._load_failed = False
        self._lbl_stats.setText("正在查询…")
        self._refresh_table_state()
        # 排序状态下推到 SQL：翻页/筛选后仍是全量数据的顺序，而非当前 60 行
        self._controller.query(
            self._current_filters(), self._page_no, self._page_size,
            self._query_seq, self._sort_key(), self._sort_order())

    def _on_loaded(self, result, seq=None):
        """查询结果落地：填表、刷分页与数据源、更新概览，再做两种延迟反馈。

        seq 与当前代数不符说明结果已被更新的筛选取代，直接丢弃；手动刷新
        与静默重查的收尾也集中在这里，避免两条加载路径各写一份。
        """
        if seq is not None and seq != getattr(self, "_query_seq", None):
            return  # 过期查询结果（已被更新的筛选/翻页取代），丢弃
        total, rows, stats = result
        self._loading = False
        self._load_failed = False
        self._last_error_msg = ""
        self._last_success_ts = datetime.now().strftime("%H:%M:%S")
        self._total = total
        self._rows = rows
        self._populate(rows)
        self._update_pager()
        self._update_source_label()
        self._update_overview(stats)
        cycle = self._current_filters().get("cycle_start") or ""
        if cycle:
            self._lbl_cycle.setText(f"周期: {aftersale_db.cycle_label(cycle)}")
            self._lbl_overview.setText("概览")
        else:
            self._lbl_cycle.setText("周期: 全部")
            self._lbl_overview.setText("概览")
        # 成功即收掉失败条并切回表格/空态占位（0 条时给清除筛选出口）
        self._refresh_table_state()
        if self._manual_refresh:
            # 手动点击刷新后的完成反馈（筛选/翻页/静默刷新不弹）
            self._manual_refresh = False
            show_info_bar("已刷新", "success",
                          title="刷新", parent=self, duration=2500)
        # 自动刷新的静默重查：还原触发前的滚动位置与勾选（用户无感）
        pv = self._preserve_view
        if pv is not None:
            self._preserve_view = None
            if seq is None or seq == pv[2]:
                self._restore_view(pv)

    def _on_load_error(self, msg, seq=None):
        """查询失败：状态栏写原因、表格上方挂常驻错误条，手动刷新再弹 InfoBar。

        自动轮询失败仍不弹窗（每 30 秒弹一次会把正在填表的人逼疯），但错误条
        会留在表格上方并标明旧数据的时间；有旧数据时表格保持可见，不把用户
        正在看的行藏掉。
        """
        if seq is not None and seq != getattr(self, "_query_seq", None):
            return  # 过期查询的错误，丢弃
        self._loading = False
        self._load_failed = True
        self._last_error_msg = str(msg)
        self._lbl_stats.setText(f"查询失败: {msg}")
        # 只有表格里真的还留着旧行时才标「旧数据时间」；0 行时说旧数据会误导
        if self._table.rowCount() > 0 and self._last_success_ts:
            stale = f"当前显示的是 {self._last_success_ts} 查询的结果，可能已过期"
        else:
            stale = "当前没有可显示的数据"
        self._lbl_error.setText(f"查询失败：{msg}（{stale}）")
        self._update_source_label()
        self._refresh_table_state()
        if self._manual_refresh:
            self._manual_refresh = False
            show_info_bar(f"刷新失败: {msg}", "error",
                          title="刷新", parent=self, duration=4000)

    # ---------- 概览指标卡 ----------

    def _update_overview(self, stats: dict):
        """统计 → 四张指标卡（售后总数/未解决/主动发起占比/我方问题占比）"""
        total = int(stats.get("total") or 0)
        resolved = int(stats.get("resolved") or 0)
        unresolved = int(stats.get("unresolved") or 0)
        initiative = int(stats.get("initiative") or 0)
        our_problem = int(stats.get("our_problem") or 0)
        base = "font-size: 24px; font-weight: 500; background: transparent;"

        _card, _lbl, num, sub = self._card_total
        _lbl.setText("售后总数")
        num.setText(str(total))
        num.setStyleSheet(base)
        sub.setText(f"已解决 {resolved}　未解决 {unresolved}")

        _card, _lbl, num, sub = self._card_unresolved
        _lbl.setText("未解决")
        num.setText(str(unresolved))
        # 未解决为 0 时用常规字色，有积压时用危险红提醒
        color = SEMANTIC["danger"] if unresolved > 0 else ""
        num.setStyleSheet(base + (f" color: {color};" if color else ""))
        sub.setText("")

        _card, _lbl, num, sub = self._card_initiative
        _lbl.setText("主动发起")
        init_rate = int(round(initiative * 100 / total)) if total else 0
        num.setText(f"{init_rate}%")
        num.setStyleSheet(base)
        sub.setText("")

        _card, _lbl, num, sub = self._card_our_problem
        _lbl.setText("我方问题")
        our_rate = int(round(our_problem * 100 / total)) if total else 0
        num.setText(f"{our_rate}%")
        num.setStyleSheet(base)
        sub.setText("")

        self._lbl_stats.setText(f"共 {total} 条")

    # ---------- 表格渲染 ----------

    def _row_tooltip(self, rec: dict) -> str:
        """行 tooltip：整合字段完整信息（含移入 tooltip 的判定字段）

        实现下沉到 query_state.row_tooltip（无 Qt，可单测）；本方法保留
        是历史兼容点（tools/perf/scroll_profile.py:198 monkeypatch 它）。
        """
        return qs.row_tooltip(rec)

    def _populate(self, rows):
        """行数据 → 表格：勾选列 + 双行信息整合列 + 是/否徽章三列 + 行内操作链接

        呈现规则（文本/字体/前景底色/链接清单）已下沉到
        table_adapter.data_cells；本方法只负责「套用」与性能开关：

        - 派发上一代 deleteLater 僵尸控件（processEvents 不消化 DeferredDelete，
          须显式派发；2026-09-19 操作列文字化后已无 cellWidget，此行保留作为
          弹窗/其他控件延迟销毁的卫生兵，实测零开销）
        - setUpdatesEnabled(False) + blockSignals 包住整轮填充
        - 只读 item flags 循环外预计算（720 次/页跨边界枚举 → 1 次）
        - 字体实例循环外构造一次（避免每格 QFont 拷贝）
        - 勾选列 item 写入记录 id 锚（UserRole），行序变化后仍能按锚定位
        """
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self._rec_by_id = {rec.get("id"): rec for rec in rows}
        self._table.setUpdatesEnabled(False)
        self._table.blockSignals(True)
        try:
            self._table.setRowCount(len(rows))
            global _RO_FLAGS
            if _RO_FLAGS is None:
                _RO_FLAGS = QTableWidgetItem().flags() & \
                    ~Qt.ItemFlag.ItemIsEditable
            fonts = {FONT_SMALL: QFont(), FONT_BOLD: QFont()}
            fonts[FONT_SMALL].setPointSizeF(10.5)
            fonts[FONT_BOLD].setBold(True)
            for r, rec in enumerate(rows):
                tip = self._row_tooltip(rec)
                # 重要标记：勾选「重要」后该行整体淡黄底色（浅色亮黄 / 深色暗黄随主题）
                row_bg = row_background(rec)

                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                             | Qt.ItemFlag.ItemIsEnabled)
                chk.setCheckState(Qt.CheckState.Unchecked)
                chk.setData(Qt.ItemDataRole.UserRole, rec.get("id"))
                if row_bg is not None:
                    chk.setBackground(row_bg)
                self._table.setItem(r, _COL_CHECK, chk)

                for i, spec in enumerate(data_cells(rec)):
                    col = _COL_CHECK + 1 + i
                    cell = QTableWidgetItem(spec.text)
                    font = fonts.get(spec.font)
                    if font is not None:
                        cell.setFont(font)
                    if spec.fg is not None:
                        cell.setForeground(spec.fg)
                    if spec.bg is not None:
                        cell.setBackground(spec.bg)
                    if spec.align_center:
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if spec.links is not None:
                        cell.setData(LINKS_ROLE, spec.links)
                    cell.setToolTip(tip)
                    cell.setFlags(_RO_FLAGS)
                    if row_bg is not None:
                        cell.setBackground(row_bg)
                    self._table.setItem(r, col, cell)
        finally:
            self._table.setUpdatesEnabled(True)
            self._table.blockSignals(False)
        self._sync_batch_bar()

    def _on_ops_link(self, row: int, _col: int, action: str):
        """操作列文字链接点击分发（core.ops_link_delegate 的 editorEvent 回调）

        行号是表格可视行号，可能与 _rows 下标错位；统一经勾选列 id 锚
        反查记录，排序、筛选、静默刷新都不会把操作落到邻行。
        """
        rec = self._rec_at_row(row)
        if rec is None:
            return
        if action == "resolve":
            self._quick_resolve_rec(rec)
        elif action == "edit":
            self._on_edit_rec(rec)
        elif action == "delete":
            self._on_delete_rec(rec)

    # ---------- 勾选与批量操作 ----------

    def _checked_ids(self) -> list:
        """当前勾选行的记录 id 列表（按勾选列 UserRole 记录锚读取，
        排序移动整行后勾选状态与 id 随行移动，集合天然保持对应）"""
        ids = []
        for r in range(self._table.rowCount()):
            it = self._table.item(r, _COL_CHECK)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                rid = it.data(Qt.ItemDataRole.UserRole)
                if rid is not None:
                    ids.append(rid)
        return ids

    def _on_item_changed(self, item: QTableWidgetItem):
        """勾选列变动 → 刷新批量条计数（程序化改勾选也经此，幂等安全）"""
        if item.column() == _COL_CHECK:
            self._sync_batch_bar()

    def _position_batch_bar(self):
        """把批量条贴到表格区底部（悬浮覆盖，不参与布局，避免表格跳动）"""
        bar = getattr(self, "_batch_bar", None)
        stack = getattr(self, "_table_stack", None)
        if bar is None or stack is None:
            return
        h = max(40, bar.sizeHint().height())
        margin = 16
        w = max(120, stack.width() - margin * 2)
        bar.setGeometry(margin, max(0, stack.height() - h - margin), w, h)

    def eventFilter(self, obj, event):
        """表格区尺寸变化时重新贴齐悬浮批量条"""
        if (obj is getattr(self, "_table_stack", None)
                and event.type() == QEvent.Type.Resize):
            self._position_batch_bar()
        return super().eventFilter(obj, event)

    def _sync_batch_bar(self):
        """按勾选数显示/隐藏批量操作条，更新计数与全选状态"""
        n = len(self._checked_ids())
        self._batch_bar.setVisible(n > 0)
        if n > 0:
            self._position_batch_bar()
            self._batch_bar.raise_()
        self._lbl_selected.setText(f"已选 {n} 项")
        total_rows = self._table.rowCount()
        self._chk_all.blockSignals(True)
        if total_rows and n == total_rows:
            self._chk_all.setCheckState(Qt.CheckState.Checked)
        else:
            self._chk_all.setCheckState(Qt.CheckState.Unchecked)
        self._chk_all.blockSignals(False)

    def _on_toggle_all(self, state):
        """全选/取消全选本页

        根因修复（两处）：
        1. Qt.CheckState 在本环境是普通 enum.Enum（非 IntEnum），stateChanged 信号
           发出的是 int；旧写法 `state == Qt.CheckState.Checked` 恒为 False，
           导致「全选本页」永远把行勾选置为未勾选。这里统一取 .value 比较。
        2. 循环前 blockSignals 避免每行 setCheckState 同步触发 itemChanged →
           _sync_batch_bar 把 _chk_all 视觉状态弹回 Unchecked（blockSignals 只挡
           信号不挡视觉）的竞态；循环结束后统一同步一次。
        """
        want = (getattr(state, "value", state) == Qt.CheckState.Checked.value)
        new_state = (Qt.CheckState.Checked if want
                     else Qt.CheckState.Unchecked)
        self._table.blockSignals(True)
        try:
            for r in range(self._table.rowCount()):
                it = self._table.item(r, _COL_CHECK)
                if it is not None:
                    it.setCheckState(new_state)
        finally:
            self._table.blockSignals(False)
        self._sync_batch_bar()

    def _on_clear_selection(self):
        """清空本页勾选，复用全选逻辑并传「未勾选」。

        另写一遍循环容易漏掉「循环结束后统一同步批量条」这一步，
        表现是勾选没了、批量条还挂着。
        """
        self._on_toggle_all(Qt.CheckState.Unchecked)

    def _on_batch_resolve(self):
        """批量标记已解决：确认后只改 resolved 字段。

        走最小化更新而不是整行重写，免得把别人同时改的其他字段覆盖掉。
        """
        ids = self._checked_ids()
        if not ids:
            return
        if self._controller.is_running("_batch_worker"):
            return
        if not MessageBox("批量标记已解决",
                          f"确定将本页选中的 {len(ids)} 条记录标记为已解决？\n"
                          "完成后 8 秒内可在提示条上撤销",
                          self.window()).exec():
            return
        # 记录原值供撤销：只改 resolved 字段，撤销时按原值恢复
        self._resolve_backup = {
            rid: (self._rec_by_id.get(rid) or {}).get("resolved") or "否"
            for rid in ids}
        self._controller.batch_mutate(
            "batch_resolve", aftersale_db.mark_resolved_batch, ids)

    def _on_batch_delete(self):
        """批量删除：二次确认后按 id 一起删。

        确认文案里必须写明条数，删除不可恢复，用户还有机会发现勾错了。
        """
        ids = self._checked_ids()
        if not ids:
            return
        if self._controller.is_running("_batch_worker"):
            return
        if not MessageBox("批量删除",
                          f"确定删除选中的 {len(ids)} 条售后记录？\n删除后不可恢复",
                          self.window()).exec():
            return
        self._controller.batch_mutate(
            "batch_delete", aftersale_db.delete_records, ids)

    # ---------- 列排序 ----------

    def _col_key(self, col: int):
        """逻辑列号 → TABLE_COLUMNS 的数据键；勾选列/越界返回 None"""
        return qs.col_key(col, TABLE_COLUMNS, _COL_CHECK)

    def _rec_at_row(self, row: int):
        """可视行号 → 记录：以勾选列 id 锚反查，不依赖 _rows 下标"""
        if row < 0 or row >= self._table.rowCount():
            return None
        it = self._table.item(row, _COL_CHECK)
        rid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return self._rec_by_id.get(rid) if rid is not None else None

    def _sort_key(self) -> str:
        """当前排序对外的数据键；未排序为空串，由 DB 回退 id DESC"""
        return self._col_key(self._sort_col) if self._sort_col >= 0 else ""

    def _sort_order(self) -> str:
        """当前排序方向，与 _build_order 的 asc/desc 约定一致"""
        return "asc" if self._sort_asc else "desc"

    def _on_click_header(self, col: int):
        """表头点击：首点升序、再点降序；排序交给服务端跨页生效

        操作列与勾选列没有可排序的字段，点击直接忽略，避免指示器
        显示已排序而数据实际按 id 回退。
        """
        key = self._col_key(col)
        if col == _COL_CHECK or key not in aftersale_db.LIST_SORT_KEYS:
            return
        if self._sort_col == col:
            self._sort_asc = not self._sort_asc
        else:
            self._sort_col = col
            self._sort_asc = True
        header = self._table.horizontalHeader()
        header.setSortIndicator(
            col, Qt.SortOrder.AscendingOrder if self._sort_asc
            else Qt.SortOrder.DescendingOrder)
        # 排序变化后旧页号没有意义，从第一页重新取
        self._page_no = 1
        self._load()

    # ---------- 行内快捷操作 ----------

    def _quick_resolve(self, row: int):
        """一键标记已解决（按行号入口：右键菜单/双击等）"""
        rec = self._rec_at_row(row)
        if rec is not None:
            self._quick_resolve_rec(rec)

    def _quick_resolve_rec(self, rec: dict):
        """一键标记已解决：最小化更新（不弹编辑窗），3 步变 1 步

        按记录引用定位（行内按钮回调入口）——S2 排序移动整行后行号会失效，
        按引用/id 不受影响。"""
        if not rec or not rec.get("id"):
            return
        if self._controller.is_running("_batch_worker"):
            return
        self._resolve_backup = {
            rec.get("id"): rec.get("resolved") or "否"}
        self._controller.batch_mutate(
            "quick_resolve", aftersale_db.mark_resolved_batch,
            [rec.get("id")])

    def _update_pager(self):
        """按总条数刷新页码文案与翻页按钮状态。

        顺手把页码夹回有效范围：删除或筛选后总数变小，停在越界页时
        必须回到最后一页，否则用户看到的是空白表格。
        """
        pages = qs.pages_of(self._total, self._page_size)
        self._page_no = min(self._page_no, pages)
        self._lbl_page.setText(
            qs.pager_text(self._page_no, self._total, self._page_size))
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < pages)

    def _step_page(self, delta):
        self._page_no = max(1, self._page_no + delta)
        self._load()

    # ---------- 右键菜单与编辑 ----------

    def _selected_row(self):
        """取选中行里最靠上的一行，没有选中时返回 -1。

        右键与快捷键都可能选中多行，而编辑、复制只作用于一条，取首行
        与资源管理器「右键作用于首个选中项」的习惯一致。
        """
        rows = sorted({i.row() for i in self._table.selectedIndexes()})
        if rows and rows[0] < len(self._rows):
            return rows[0]
        return -1

    def _show_context_menu(self, pos):
        """在点击的单元格上弹右键菜单，先把该行选中再弹。

        「标记已解决」只对未解决记录出现：已解决行再点一次是空操作，
        菜单里留着只会让人怀疑点了没生效。
        """
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        self._table.selectRow(idx.row())
        menu = RoundMenu(parent=self._table)
        act_edit = Action(FluentIcon.EDIT, "编辑", self._table)
        act_edit.triggered.connect(
            lambda _=False: self._on_edit(idx.row()))
        menu.addAction(act_edit)
        # 复制：按原记录内容新增一条相同记录
        act_copy = Action(FluentIcon.COPY, "复制", self._table)
        act_copy.triggered.connect(
            lambda _=False: self._on_duplicate(idx.row()))
        menu.addAction(act_copy)
        rec = self._rec_at_row(idx.row()) or {}
        if str(rec.get("resolved") or "") != "是":
            act_done = Action(FluentIcon.ACCEPT, "标记已解决", self._table)
            act_done.triggered.connect(
                lambda _=False, r=idx.row(): self._quick_resolve(r))
            menu.addAction(act_done)
        act_del = Action(FluentIcon.DELETE, "删除", self._table)
        act_del.triggered.connect(
            lambda _=False: self._on_delete(idx.row()))
        menu.addAction(act_del)
        menu.exec_(self._table.viewport().mapToGlobal(pos),
                   aniType=_popup_ani_type())

    def _on_add(self):
        """工具栏「+」：唤起填写面板（连续录入模式，对齐 Web 端 2026-09-22）"""
        # 空表单 = 新增模式：复用 EditRecordDialog 的 AftersaleForm（含必填校验/收集）。
        # continuous=True：保存成功不关窗、清空问题字段等待下一条，点「完成」才关窗；
        # 每条成功经 on_saved 回调实时刷新列表（记住发生日期由弹窗内部处理）
        dlg = EditRecordDialog({}, self, title="新增售后记录",
                               continuous=True, on_saved=self._load)
        # 新增弹窗也需动态候选
        self._controller.candidates_ready.connect(dlg.form.load_candidates)
        self._controller.fetch_candidates()
        dlg.exec()
        # 关窗后兜底刷新一次（连续录入期间每条已实时刷新）
        self._load()

    def _on_duplicate(self, row: int = -1):
        """复制当前行：去掉几个由系统重算的字段后，原样插入一条新记录。

        id 必须去掉，否则撞主键；填写时间与周期留给 insert_record 重算，
        复制出来的记录才算发生在新的一天。
        """
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is None:
            return
        rec = dict(rec)
        rec.pop("id", None)
        rec.pop("created_at", None)    # insert_record 自动取当前填写时间
        rec.pop("cycle_start", None)   # 周期按发生时间重新归属
        # 复制新增成功 → 同样记住该发生日期（保持「下一条=这条的日期」语义一致）
        # 由 _on_mutation_done 的 duplicate 分支落地
        self._dup_occurred = str(rec.get("occurred_at") or "")
        self._controller.mutate("duplicate", aftersale_db.insert_record, rec)

    def _on_edit(self, row: int = -1):
        """编辑（按行号入口：双击/右键菜单/选中行）"""
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is not None:
            self._on_edit_rec(rec)

    def _on_edit_rec(self, rec: dict):
        """编辑（按记录引用入口：行内按钮回调，排序后行号失效不影响定位）"""
        if not rec:
            return
        rec = dict(rec)
        dlg = EditRecordDialog(rec, self)
        # 编辑弹窗也需动态候选
        self._controller.candidates_ready.connect(dlg.form.load_candidates)
        self._controller.fetch_candidates()
        if dlg.exec() and getattr(dlg, "collected", None):
            collected = dlg.collected
            collected["id"] = rec.get("id")
            collected["created_at"] = rec.get("created_at")  # 保留原填写时间
            self._run_update(collected)

    def _run_update(self, record):
        """把编辑后的记录交给后台更新，提示与重查由完成信号统一处理。

        不在页面里直接调数据库，是为了和其他写操作共用同一条
        「完成后提示并重查」的链路。
        """
        self._controller.mutate("update", aftersale_db.update_record, record)

    def _on_delete(self, row: int = -1):
        """删除（按行号入口：右键菜单/选中行）"""
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is not None:
            self._on_delete_rec(rec)

    def _on_delete_rec(self, rec: dict):
        """删除（按记录引用入口：行内按钮回调，排序后行号失效不影响定位）"""
        if not rec:
            return
        desc = f"{rec.get('table_no') or ''}　{rec.get('problem') or ''}"
        is_yes = str(rec.get("resolved") or "") == "是"
        msg = f"确定删除售后记录「{desc}」吗？\n删除后不可恢复。"
        if is_yes:
            msg += "\n该记录已标记为解决，删除后将无法恢复。"
        dlg = MessageBox("删除售后记录", msg, self)
        dlg.yesButton.setText("删除")
        dlg.cancelButton.setText("取消")
        if not dlg.exec():
            return
        self._controller.mutate("delete", aftersale_db.delete_record,
                                rec.get("id"))

    # ---------- 导出 / 导入 ----------

    def _on_export(self):
        """导出当前筛选结果：先让用户定路径，再交给后台写 xlsx。

        导出期间锁按钮防重复提交，进度与取消紧邻按钮显示；导出范围是
        全部筛选结果而不是当前页，所以默认文件名里不带页码。
        """
        if self._controller.is_running("_export_worker"):
            return
        # 查询未回落时 _total 还是上一轮筛选的数：既不能据此误拦，也不能放行空导出
        if self._loading or self._controller.is_running("_query_worker"):
            return
        if self._total <= 0:
            # 空结果在选路径前拦住：不用仅表头的空簿覆盖用户上一份好导出；
            # 失败态与真空态分开提示，出口与表格上方错误条同因同路
            if getattr(self, "_load_failed", False) and not self._table.rowCount():
                show_info_bar("当前查询失败，请先重试刷新后再导出", "warning",
                              title="无法导出", parent=self, duration=4000,
                              action=("重试", self._on_retry_clicked))
            elif self._has_active_filters():
                show_info_bar("当前筛选条件下没有记录，未生成导出文件", "warning",
                              title="无法导出", parent=self, duration=4000,
                              action=("清除筛选", self._clear_filters))
            else:
                show_info_bar("暂无售后记录，没有可导出的内容", "warning",
                              title="无法导出", parent=self, duration=4000)
            return
        f = self._current_filters()
        default_name = "售后记录_" + datetime.now().strftime("%Y%m%d_%H%M") + ".xlsx"
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出 xlsx", default_name, "Excel 文件 (*.xlsx)")
        if not path:
            return
        self._btn_export.setEnabled(False)
        if not self._controller.export_xlsx(path, f):
            self._btn_export.setEnabled(True)
            return
        # 上次失败留下的按钮 tooltip 在新任务开始时复位
        self._btn_export.setToolTip("按当前筛选条件导出")
        # 结果信号由工作线程排队回到主线程，先记下路径再进入运行态
        self._export_path = path
        self._export_feedback.begin("导出中…")

    def _on_export_progress(self, done, total):
        self._export_feedback.update_progress(done, total)

    def _on_export_cancel(self):
        """只请求取消；最终以工作线程的取消或成功信号为准，不提前启用按钮。"""
        if self._export_feedback.busy and self._controller.cancel_export():
            self._export_feedback.mark_cancelling()

    def _on_export_cancelled(self):
        self._btn_export.setEnabled(True)
        self._export_feedback.finish("已取消")
        self._export_path = ""

    def _on_export_done(self, count):
        """导出成功：恢复按钮，条数留在按钮旁，提示条保留定位文件的动作。

        条数取后台实际写入量，不取当前页行数；路径闭包要单独捕获，
        避免用户紧接着导出另一个文件时，旧提示条定位到新路径。
        count=0 只会出现在查询结果与落盘之间数据被别处删除的竞态兜底：
        文件确实已写成仅含表头，只能如实说明，不能谎称「未生成文件」。
        """
        self._btn_export.setEnabled(True)
        if not count:
            self._export_feedback.finish("0 条")
            show_info_bar("当前筛选下没有记录，文件仅含表头", "warning",
                          title="无可导出记录", parent=self, duration=4000,
                          action=("打开所在文件夹",
                                  lambda p=self._export_path: self._open_export_folder(p)))
            return
        self._export_feedback.finish(f"{count} 条")
        if self._export_path:
            self._btn_export.setToolTip(
                f"上次导出：{self._export_path}（{count} 条）")
        show_info_bar(f"已导出 {count} 条记录", "success",
                      title="导出成功", parent=self, duration=8000,
                      action=("打开所在文件夹",
                              lambda p=self._export_path: self._open_export_folder(p)))

    def _open_export_folder(self, path):
        """在文件管理器中选中导出文件；文件已被移走时退到原父目录。"""
        if not path:
            return False
        target = os.path.abspath(path)
        folder = target if os.path.isdir(target) else os.path.dirname(target)
        try:
            if os.name == "nt":
                if os.path.isfile(target):
                    subprocess.Popen(["explorer", "/select," + os.path.normpath(target)])
                else:
                    os.startfile(folder)
            elif not QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
                raise OSError("系统文件管理器不可用")
            return True
        except OSError:
            # 提示条动作本身会关闭导出提示，失败原因另起一条，避免静默无反应
            show_info_bar("无法打开所在文件夹", "warning",
                          title="打开失败", parent=self, duration=4000)
            return False

    def _on_export_error(self, msg):
        """导出失败：恢复按钮并原样展示原因。

        不吞异常文本：写文件失败的原因（无权限、文件正被 Excel 占用）
        只能靠原文区分，统一翻成「导出失败」等于没给信息。
        失败提示常驻化交给按钮 tooltip 与「重试导出」动作，InfoBar 收起后
        用户仍能知道上次失败原因并一键重试。
        """
        self._btn_export.setEnabled(True)
        self._export_feedback.finish("导出失败", kind="danger")
        self._export_path = ""
        self._btn_export.setToolTip(f"上次导出失败：{msg}")
        show_info_bar(msg, "error", title="导出失败", parent=self, duration=8000,
                      action=("重试导出", self._on_export))

    def _on_import(self):
        """选好文件后先解析、弹预览，用户确认才写库。

        拆成解析与提交两步，是因为历史表格的列名和系统字段不一定对得上，
        直接入库会把错列数据写进正式表，事后回滚很麻烦。
        """
        if self._controller.is_running("_import_worker"):
            return
        path, _sel = QFileDialog.getOpenFileName(
            self, "选择售后汇总 Excel", "", "Excel 文件 (*.xlsx)")
        if not path:
            return
        # 第一步：后台解析（不写库），成功后弹预览确认给出行级计数
        self._btn_import.setEnabled(False)
        self._preview_path = path
        if not self._controller.parse_excel(path):
            self._btn_import.setEnabled(True)
            self._preview_path = ""
            return
        self._import_feedback.begin("解析中…")

    def _on_import_progress(self, done, total):
        # 解析传扫描行数，提交传百分比；同一控件按比例呈现，文案由阶段决定
        self._import_feedback.update_progress(done, total)

    def _on_import_cancel(self):
        """解析与写库共用一个取消入口；提交中取消也要等实际结果再解锁。"""
        if self._import_feedback.busy and self._controller.cancel_import():
            self._import_feedback.mark_cancelling()

    def _on_import_cancelled(self):
        self._btn_import.setEnabled(True)
        self._import_feedback.finish("已取消")
        self._preview_path = ""

    def _on_import_preview_ready(self, result):
        """解析完成：先把写入、跳过、错误计数交给预览让用户核对。

        按钮在这里先解锁、提交前再锁上：预览是模态的，它弹着的时候
        不需要防连点，否则取消一次就得等下次才能再点。旧控制器只回
        二元组，此时无跳过与错误明细，按零处理以保持调用兼容。
        """
        self._btn_import.setEnabled(True)
        if hasattr(result, "headers") and hasattr(result, "rows"):
            excel_headers = result.headers
            rows = result.rows
            skipped = result.skipped
            errors = result.errors
        else:
            excel_headers, rows = result
            skipped = 0
            errors = 0
        self._import_feedback.finish(f"{len(rows)} 条")
        dlg = ImportPreviewDialog(excel_headers, rows, self,
                                  skipped=skipped, errors=errors)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            # 预览条数不是入库结果，用户拒绝后要收起，避免看起来已经导入
            self._import_feedback.finish("已取消")
            self._preview_path = ""
            return
        self._btn_import.setEnabled(False)
        if not self._controller.commit_import(self._preview_path):
            self._btn_import.setEnabled(True)
            self._import_feedback.reset()
            self._preview_path = ""
            return
        self._import_feedback.begin("导入中…")

    def _on_import_done(self, count):
        """导入完成：恢复按钮、提示条数，并重拉周期选项。

        新导入的记录可能落在下拉里还没有的周期上，不刷新周期就筛不到它们。
        """
        self._btn_import.setEnabled(True)
        self._import_feedback.finish(f"{count} 条")
        self._preview_path = ""
        show_info_bar(f"已导入 {count} 条历史记录", "success",
                      title="导入成功", parent=self, duration=3000)
        self._cycles_loaded = False
        self._load_cycles_then_data()

    def _on_import_error(self, msg):
        """导入失败：恢复按钮并展示后台给出的原因。

        解析失败与写库失败都会走到这里，具体是哪种看消息内容，
        所以不再加统一前缀。
        """
        self._btn_import.setEnabled(True)
        self._import_feedback.finish("导入失败")
        self._preview_path = ""
        show_info_bar(msg, "error", title="导入失败", parent=self, duration=4000)
