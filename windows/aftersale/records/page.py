# -*- coding: utf-8 -*-
"""记录与统计页。"""

import os
import time
import weakref
import subprocess
from datetime import datetime, timedelta

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableWidgetItem, QHeaderView,
    QAbstractItemView, QLabel, QFileDialog, QApplication, QStackedWidget,
    QBoxLayout, QDialog, QPushButton as _QPushButton, QStyle, QFrame, QSizePolicy,
)
from PySide6.QtCore import (
    Qt, QTimer, QPoint, QEvent, QUrl, QRectF, QRect,
)
from PySide6.QtGui import QPainter, QFont, QDesktopServices
from qfluentwidgets import (
    TableWidget, SearchLineEdit, PushButton, PrimaryPushButton, ToolButton,
    FluentIcon, RoundMenu, Action, LineEdit, PlainTextEdit, BodyLabel,
    CaptionLabel, TitleLabel, CardWidget, MessageBox, MessageBoxBase, CheckBox,
    FluentWindow, MenuAnimationType, setCustomStyleSheet, qconfig, isDarkTheme,
    RadioButton, SpinBox, SegmentedWidget, ProgressBar, FlowLayout, ComboBox,
    EditableComboBox, IconWidget, TransparentPushButton,
)
from qfluentwidgets.components.widgets.menu import (
    CheckableMenu, CheckIndicatorMenuItemDelegate, MenuIndicatorType)

import json

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC, UI_V2, darken, lighten, ui_color, with_alpha
from core.flow_widgets import make_flow_toolbar
from core.ops_link_delegate import LINKS_ROLE, install_ops_links
from core.perf import (
    apply_table_smooth_mode, stop_table_smooth_animation,
    is_table_smooth_animating,
)
from core.table_shortcuts import bind_refresh_shortcut, bind_table_copy_shortcut
from core.theme_qss import current_accent_hex
from core.utils import show_info_bar
from database import aftersale_db, table_db
from database.record_identity import write_ref
from windows.table_skeleton import TableSkeleton

from windows.aftersale.common import *  # noqa: F401,F403
from windows.aftersale.records import query_state as qs
from windows.aftersale.records.controller import RecordsController
from windows.aftersale.records.task_feedback import TaskFeedback
from windows.batch_select import (
    selection_summary_tip, write_dicts_xlsx, copy_table_rows_tsv)
from windows.aftersale.records.table_adapter import (
    data_cells, row_background,
    FONT_BOLD, FONT_SMALL, OPS_LINKS_RESOLVED, OPS_LINKS_UNRESOLVED)
from windows.aftersale.dialogs import EditRecordDialog, ImportPreviewDialog
from windows.aftersale.stats_dialog import AfterSaleStatsDialog
from windows.stat_charts import StatsOpener, _aftersale_options

# 重要标记行底色与操作列链接清单下沉到 table_adapter.py，排序键则直接交给 database/aftersale_db.py 的 ORDER BY 白名单

# S5 填充微优化：只读 item flags 循环外预计算一次
_RO_FLAGS = None

# 线上售后面板兜底地址
_WEB_FALLBACK_URL = "http://49.235.34.253/"


def _web_entry_url():
    """售后面板网页入口：本地 Web 服务（core.local_web_server）启用时指向http://localhost:<port>，否则回退线上站点。"""
    try:
        from core import app_settings
        cfg = (app_settings.get("local_web") or {})
        if bool(cfg.get("enabled", True)):
            return f"http://localhost:{int(cfg.get('port') or 8787)}/"
    except Exception:
        pass
    return _WEB_FALLBACK_URL


def _web_link_html():
    """网页入口只显示用途，保留本地服务或线上站点的实际链接。"""
    url = _web_entry_url().rstrip("/")
    accent = current_accent_hex()
    color = lighten(accent, 0.35) if isDarkTheme() else darken(accent, 0.25)
    return (f'<a href="{url}" style="color: {color}; '
            f'text-decoration: none;">网页版</a>')


_SPACE = UI_V2["space"]
_SIZE = UI_V2["size"]
_LINE = UI_V2["line"]["width"]

# 板块二：记录与统计页

class _RecordsStatePanel(QWidget):
    """表格区的状态占位：首次加载中 / 空结果 / 失败且无旧数据时替换表格。只在表格没有任何可展示行时出现；已有旧数据的加载与失败走顶部提示条，不把用户正在看的行突然藏掉，避免「一刷新表格就空了」的错觉。"""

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
        """设置占位文案与动作按钮；primary/secondary 为 (文案, 回调) 或 None。"""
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


class _ColumnCheckDelegate(CheckIndicatorMenuItemDelegate):
    """列开关对勾绘制：继承父类勾选判断，把对勾改为强调青并固定几何。"""

    def _drawIndicator(self, painter, option, index):
        rect = option.rect
        s = 12
        x = rect.x() + 19
        y = rect.center().y() - s / 2.0
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform)
        # 非悬停略降透明度避免满屏高亮刺眼，悬停行恢复 1.0 强化反馈
        if not option.state & QStyle.StateFlag.State_MouseOver:
            painter.setOpacity(0.85)
        # 浅色底用深青保证对比度，深色底用亮青；通过 SVG fill 属性着色
        color = "#00BCD4" if isDarkTheme() else "#007F8C"
        FluentIcon.ACCEPT.render(painter, QRectF(x, y, s, s), fill=color)


class _ColumnSettingsMenu(CheckableMenu):
    """支持连续勾选的列显示设置菜单。"""

    def __init__(self, page, parent=None):
        super().__init__("列显示设置", parent if parent is not None else page,
                         indicatorType=MenuIndicatorType.CHECK)
        self._page_ref = weakref.ref(page)
        self._key_actions = {}
        self._act_all = None
        self._act_default = None
        # 显式使用 CHECK 类型后再替换为自定义 delegate，保留 view 对象名 checkableListWidget 让 qfw MENU QSS 的 padding-left:36px 生效
        self.view.setObjectName("checkableListWidget")
        self.view.setItemDelegate(_ColumnCheckDelegate(self.view))
        self.setItemHeight(32)
        self.setMinimumWidth(220)
        # MenuActionListWidget.adjustSize 只读自身 minimumWidth，需同步下限撑到菜单 220px 最小宽，避免窗口宽度缩水
        self.view.setMinimumWidth(210)
        self.setAccessibleName("列显示设置")
        # 不添加顶部标题头，第一行直接就是列开关勾选行
        self.view.installEventFilter(self)

    def bind_column_actions(self, key_actions, act_all, act_default):
        """绑定列开关 Action 字典与底部两个命令 Action，随后刷新可用态。"""
        self._key_actions = dict(key_actions)
        self._act_all = act_all
        self._act_default = act_default
        self.refresh_states()

    def item_for_action(self, action):
        """取 Action 对应的 QListWidgetItem。"""
        item = action.property("item")
        if item is not None:
            return item
        for i in range(self.view.count()):
            it = self.view.item(i)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) is action:
                return it
        return None

    def focus_first_column(self):
        """把键盘焦点行定位到第一个可勾选的列开关，跳过禁用项。"""
        for act in self._key_actions.values():
            if not act.isEnabled():
                continue
            item = self.item_for_action(act)
            if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEnabled):
                self.view.setCurrentItem(item)
                return

    def refresh_states(self):
        """从表格实际显隐同步勾选态、防呆禁用与底部命令可用态，不重建行。"""
        page = self._page_ref()
        if page is None:
            return
        idx_map = page._column_index_map()
        hidden_keys = set()
        for key, act in self._key_actions.items():
            col = idx_map.get(key)
            if col is not None:
                # 以表格真实 isColumnHidden 为准，外部「显示全部」后也不会漂移
                hidden = bool(page._table.isColumnHidden(col))
                act.blockSignals(True)
                act.setChecked(not hidden)
                act.blockSignals(False)
            elif not act.isChecked():
                hidden = True
            if hidden:
                hidden_keys.add(key)
        checked_count = len(self._key_actions) - len(hidden_keys)
        for act in self._key_actions.values():
            # 仅剩最后一个勾选列时禁用它自身，其余列始终可切
            enabled = not (checked_count <= 1 and act.isChecked())
            act.setEnabled(enabled)
        if self._act_all is not None:
            self._act_all.setEnabled(len(hidden_keys) > 0)
        if self._act_default is not None:
            try:
                default_hidden = set(aftersale_db.default_hidden_table_columns())
            except Exception:
                default_hidden = {"problem", "response_time"}
            self._act_default.setEnabled(hidden_keys != default_hidden)
        # 只刷按钮文案而不回调本方法，避免 refresh_states 之间互相递归
        page._update_columns_tooltip_text(len(hidden_keys))

    def _onItemClicked(self, item):
        """列开关只触发并留在原菜单；命令项触发后走 qfw 标准关闭流程。"""
        action = item.data(Qt.ItemDataRole.UserRole)
        if action not in self._actions or not action.isEnabled():
            return
        # 双保险：NoItemFlags 或 disabled item 一律不响应
        if not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        if self.view.itemWidget(item) and not action.property("selectable"):
            return
        if action.isCheckable():
            # QAction.trigger 对 checkable 自动翻转 checked 并发 triggered(checked)，已有 _on_column_action 负责 setColumnHidden 与持久化；绝不重建 item
            action.trigger()
            self.refresh_states()
            return
        action.trigger()
        self.refresh_states()
        self._hideMenu(False)

    def eventFilter(self, watched, event):
        """接管列表的 Enter/Space：避免 Space 原生改选中态而不触发 Action。"""
        if watched is self.view and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                item = self.view.currentItem()
                if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEnabled):
                    self._onItemClicked(item)
                # 即使落在禁用项也吞掉按键，阻止 Space 默认行为或回车冒泡
                return True
            # Esc 不在此拦截，交给原生 QMenu 关闭流程
        return super().eventFilter(watched, event)


# 勾选导出列口径与 aftersale 导出表头一致，按字段 key 从记录字典取值
_CHECKED_EXPORT_COLS = (
    ("issue_type", "类型"), ("room_name", "球房"), ("table_no", "桌号"),
    ("region", "地区"), ("problem", "问题"), ("cause", "发生原因"),
    ("resolved", "是否解决"), ("solution", "解决方案"), ("resolver", "解决人"),
    ("response_time", "响应时间"), ("created_at", "填写时间"),
    ("occurred_at", "发生时间"), ("creator", "填写人"),
    ("cycle_start", "周期"),
)


class RecordsPage(QWidget):
    """记录与统计页：周期概览指标卡 + 筛选/分页/批量操作/一键解决/编辑/删除/导出/导入。表格列经过信息整合；发生原因/解决方案/三个是否判定直接成列展示，完整信息保留在行 tooltip；未解决行提供行内一键「标记已解决」。"""

    # 面板标识：供 core.perf 面板级覆盖取值与全局刷新发现使用
    _PERF_PANEL_KEY = "aftersale"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page_no = 1
        try:
            self._page_size = int(aftersale_db.load_page_size() or 60)
        except Exception:
            self._page_size = 60
        # 外部精确筛选：
        # 走 SQL TRIM 等值与日期区间，不走 8 字段 LIKE，避免串数据
        self._external_filters = {}
        self._forced_cycle_start = None
        # 滚动活跃度与概览统计缓存：滚动中推迟静默重查；纯翻页/排序复用概览免重算 SUM
        self._last_wheel_ts = 0.0
        self._last_stats = None
        self._stats_dirty = True
        self._light_load_once = False
        self._total = 0
        self._rows = []
        # 行 id → 记录：表格行被排序/重建后，仍按锚定位原记录
        self._rec_by_id = {}
        # 后台任务全部交给 controller。worker 属性、重入保护、seq 闭包都在 controller 内部；页面只连信号
        self._controller = RecordsController(self)
        self._connect_controller()
        self._cycles_loaded = False
        self._manual_refresh = False  # 手动刷新标志：完成/失败时弹 infobar 反馈
        self._stats_dialog = None  # 售后统计弹窗
        # 当前打开的列设置菜单弱引用：供页面列变化回调刷新菜单可用态，菜单关闭后释放引用，避免页面强持有弹窗导致内存泄漏
        self._column_menu_ref = None
        # 工具栏异步任务反馈的上下文：导出成功后要定位刚写入的文件，导入预览确认后要继续用同一路径提交，统计成功要回报分析行数
        self._export_path = ""
        self._preview_path = ""
        self._stats_count = None
        # S3：周期物化列兜底回填只跑一次
        self._recalc_done = False
        # 自动刷新：轮询轻量指纹，仅在数据真的变化时静默重查，并保持阅读位置
        self._auto_timer = QTimer(self)
        self._auto_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._auto_timer.timeout.connect(self._auto_refresh_tick)
        # 滚动中延后执行的自动刷新定时器
        self._refresh_defer_timer = QTimer(self)
        self._refresh_defer_timer.setSingleShot(True)
        self._refresh_defer_timer.setInterval(300)
        self._refresh_defer_timer.timeout.connect(
            self._run_deferred_fingerprint_load)
        self._last_fingerprint = None   # 上次全表指纹快照
        self._preserve_view = None      # 静默重查待恢复的 (滚动偏移, 勾选 id 集)
        # 表格三态：加载中 / 失败 / 空结果。_last_success_ts 用于失败时标注表格里残留的是哪个时刻的数据，避免旧数据被当成当前结果
        self._loading = True
        self._load_failed = False
        self._last_success_ts = ""
        self._last_error_msg = ""
        # 最近一次「标记已解决」前的 resolved 原值 {id: 原值}，供 8 秒内撤销
        self._resolve_backup = None
        self._init_ui()
        self._sync_auto_timer()
        # pygwalker 统计图表
        self._stats_opener = StatsOpener(_aftersale_options, "aftersale", self)
        self._stats_opener.finished.connect(self._on_stats_finished)
        self._stats_opener.phase_changed.connect(self._on_stats_phase)
        self._stats_opener.cancelled.connect(self._on_stats_cancelled)

    # 信号接线

    def _connect_controller(self):
        """把后台任务的结果统一接到视图槽，本页与后台线程的唯一接口。在构造里、任何查询发出之前就连好，避免首帧结果回来时没有槽接住而被静默丢弃。"""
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
        """请求中断本页所有后台线程，关窗或切页时由 pivot_page 调用。页面自己不再持有线程对象，全部转交 controller 统一停；漏停一条线程会让它回摸已销毁的控件，崩在 C++ 层且没有栈可看。"""
        self._controller.stop_all()
        opener = getattr(self, "_stats_opener", None)
        if opener is not None:
            opener.cancel()

    # 写操作完成后的 InfoBar 文案与失败标题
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
        """写操作成功：按 tag 弹 InfoBar，然后重查当前页。"""
        if tag == "duplicate":
            # 复制新增成功后同样记住该发生日期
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
                # 闭包绑定本次原值快照：连续两次操作时，旧提示条的撤销仍只恢复它自己那一批，不会误撤后一次操作
                action = ("撤销", lambda b=backup: self._undo_resolve(b))
                duration = 8000
        show_info_bar(text, "success", title=title, parent=self,
                      duration=duration, action=action)
        self._stats_dirty = True
        self._load()

    def _undo_resolve(self, backup):
        """撤销「标记已解决」：按原值恢复 resolved 字段并重查当前页。"""
        prev = {k: v for k, v in (backup or {}).items() if k}
        if not prev:
            return
        self._controller.mutate(
            "undo_resolve", aftersale_db.restore_resolved, prev)

    def _on_mutation_failed(self, tag, msg):
        """写操作失败：按操作类型给标题，原样展示后台的原因。标题要能区分删除失败还是保存失败，一句「操作失败」看不出该去查什么；停留 4 秒是留出读原因的时间。"""
        if tag in ("quick_resolve", "batch_resolve"):
            self._resolve_backup = None
        show_info_bar(msg, "error",
                      title=self._MUTATION_ERROR_TITLE.get(tag, "操作失败"),
                      parent=self, duration=4000)

    def _init_ui(self):
        """周期和概览共用一行，余下高度优先留给记录表。"""
        root = QVBoxLayout(self)
        root.setContentsMargins(_SPACE["lg"], _SPACE["sm"], _SPACE["lg"], _SPACE["sm"])
        root.setSpacing(_SPACE["xs"])
        root.addWidget(self._make_overview())

        # 工具栏用库版 FlowLayout 加滚动容器锁高：窄宽自动换行不重叠，隐藏的任务反馈由 is_tight 跳过不占高度
        self._toolbar_scroll, self._toolbar_widget, self._toolbar = \
            make_flow_toolbar(self)
        toolbar_scroll = self._toolbar_scroll
        toolbar_widget = self._toolbar_widget
        toolbar = self._toolbar

        toolbar.setHorizontalSpacing(_SPACE["xs"])
        toolbar.setContentsMargins(0, 0, 0, 0)

        # 关键词搜索
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("搜索")
        self._search_edit.setFixedWidth(_SIZE["field_mid"] + _SPACE["lg"])
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)

        # 「筛选」按钮恒文案恒宽留在流式工具栏；项数提示与两个清除入口放页脚 stretch 左侧，显隐时不推挤工具栏按钮
        self._btn_filter = PushButton(FluentIcon.FILTER, "筛选", self)
        self._btn_filter.setToolTip("展开/收起类型、已解决、我方问题、主动发起筛选")
        self._btn_filter.clicked.connect(self._toggle_filter_panel)
        toolbar.addWidget(self._btn_filter)
        self._btn_clear_filter = PushButton("清除筛选", self)
        self._btn_clear_filter.setToolTip("清空关键词与全部筛选条件，回到全部周期")
        self._btn_clear_filter.clicked.connect(self._clear_filters)
        self._btn_clear_filter.setVisible(False)
        # 外部明细条件胶囊
        self._btn_ext_filter = PushButton("", self)
        self._btn_ext_filter.setToolTip("清除外部带入的明细筛选条件")
        self._btn_ext_filter.clicked.connect(self._clear_external_filters)
        self._btn_ext_filter.setVisible(False)

        self._btn_add = PrimaryPushButton(FluentIcon.ADD, "新增", self)
        self._btn_add.setToolTip(
            "弹窗快速新增（连续录入，离开有未保存确认）；"
            "顶部「填写录入」页支持草稿自动保存")
        self._btn_add.clicked.connect(self._on_add)
        toolbar.addWidget(self._btn_add)

        self._btn_import = TransparentPushButton(FluentIcon.FOLDER, "导入", self)
        self._btn_import.setToolTip("一次性导入 售后问题汇总 xlsx 历史数据")
        self._btn_import.clicked.connect(self._on_import)
        toolbar.addWidget(self._btn_import)
        # 每项异步任务的状态紧邻触发按钮，避免用户把别项任务的进度看串
        self._import_feedback = TaskFeedback(toolbar_widget)
        toolbar.addWidget(self._import_feedback)

        self._btn_export = TransparentPushButton(FluentIcon.DOWNLOAD, "导出", self)
        self._btn_export.setToolTip("按当前筛选条件导出")
        self._btn_export.clicked.connect(self._on_export)
        toolbar.addWidget(self._btn_export)
        self._export_feedback = TaskFeedback(toolbar_widget)
        toolbar.addWidget(self._export_feedback)

        self._btn_refresh = TransparentPushButton(FluentIcon.SYNC, "刷新", self)
        self._btn_refresh.setToolTip("重新查询数据库")
        self._btn_refresh.clicked.connect(self._on_refresh)
        toolbar.addWidget(self._btn_refresh)

        # pygwalker 自助分析入口
        self._btn_stats_chart = TransparentPushButton(FluentIcon.PIE_SINGLE, "统计", self)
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

        # 查询和操作从左侧换行，右侧只显示数据来源和独立的网页入口。
        tools = QHBoxLayout()
        tools.setSpacing(_SPACE["md"])
        tools.addWidget(toolbar_scroll, 1)
        self._lbl_source = CaptionLabel("", self)
        tools.addWidget(self._lbl_source, 0, Qt.AlignTop)
        self._btn_web = CaptionLabel(_web_link_html(), self)
        self._btn_web.setTextFormat(Qt.TextFormat.RichText)
        self._btn_web.setOpenExternalLinks(True)
        self._btn_web.setToolTip("售后网页独立连接数据源")
        tools.addWidget(self._btn_web, 0, Qt.AlignTop)
        for label in (self._lbl_source, self._btn_web):
            label.setFixedHeight(_SIZE["control"])
        root.addLayout(tools)

        # 每组筛选条件一起换行，避免窄窗口里标签留在上一行。
        self._filter_panel = QWidget(self)
        fp_lay = FlowLayout(self._filter_panel)
        fp_lay.setContentsMargins(0, 0, 0, 0)
        fp_lay.setHorizontalSpacing(_SPACE["lg"])
        fp_lay.setVerticalSpacing(_SPACE["xs"])

        def add_filter(title, control):
            pair = QWidget(self._filter_panel)
            row = QHBoxLayout(pair)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(_SPACE["xs"])
            row.addWidget(CaptionLabel(title, pair))
            row.addWidget(control)
            fp_lay.addWidget(pair)

        # 类型筛选
        self._type_combo = EditableComboBox(self._filter_panel)
        self._type_combo.addItem("全部类型")
        self._type_combo.addItems(aftersale_db.ISSUE_TYPES)
        self._type_combo.setFixedWidth(140)
        self._type_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        # 手输时无 index 变化，走防抖搜索
        self._type_combo.currentTextChanged.connect(
            lambda _t: self._search_timer.start())
        add_filter("类型", self._type_combo)

        # 是否解决筛选
        self._resolved_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._resolved_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        add_filter("已解决", self._resolved_seg)

        # 是否是我们的问题筛选
        self._our_problem_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._our_problem_seg.setToolTip("我方问题")
        self._our_problem_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        add_filter("我方问题", self._our_problem_seg)

        # 是否我们主动发起筛选
        self._initiative_seg = YesNoSegment("", self._filter_panel, include_all=True)
        self._initiative_seg.setToolTip("主动发起")
        self._initiative_seg.currentItemChanged.connect(
            lambda _k: self._on_filter_changed())
        add_filter("主动发起", self._initiative_seg)

        self._filter_panel.setVisible(False)
        root.addWidget(self._filter_panel)

        # 搜索防抖定时器
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._on_filter_changed)

        # 批量操作条
        # 不放进 root 布局：作为 _table_stack 的子控件浮在表格底部，勾选时不再把表格整体下推
        self._batch_bar = self._make_batch_bar()
        self._batch_bar.setVisible(False)

        # 查询失败常驻错误条
        self._error_banner = self._make_error_banner()
        self._error_banner.setVisible(False)
        root.addWidget(self._error_banner)

        # 表格
        self._table = TableWidget(self)
        self._table.viewport().installEventFilter(self)
        # 操作列文字链接委托：单元格内自绘「已解决/编辑/删除」+ 矩形命中，取代原 cellWidget
        # 必须装为视图级委托：qfluentwidgets 的 hover/selected 行状态是视图推给视图级委托实例的，用 setItemDelegateForColumn 会丢整行高亮
        install_ops_links(self._table, self._on_ops_link)
        # 平滑滚动模式按「aftersale 面板覆盖 → 全局开关」读取生效值；设置开关变更时由 _apply_smooth_mode 即时刷新，不在初始化里写死某一种模式
        self._apply_smooth_mode()
        # 勾选列 + 数据列
        self._table.setColumnCount(_COL_CHECK + 1 + len(TABLE_COLUMNS))
        self._table.setHorizontalHeaderLabels(
            [""] + [c[1] for c in TABLE_COLUMNS])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        # 行高放宽到 40：双行单元格需要两行文字空间
        self._table.verticalHeader().setDefaultSectionSize(_SIZE["table_row"])
        self._table.setAlternatingRowColors(True)
        self._table.setWordWrap(False)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_context_menu)
        # Ctrl+C 复制选中单元格文本，与右键菜单里的「复制」（复制新增记录）区分开
        bind_table_copy_shortcut(self._table)
        bind_refresh_shortcut(self, self.refresh_async)
        self._table.doubleClicked.connect(lambda _idx: self._on_edit())
        self._table.itemChanged.connect(self._on_item_changed)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        # 表头跟随数据的对齐方式，操作列拉伸时标题仍靠近行内链接。
        for index, (key, _title, _width) in enumerate(TABLE_COLUMNS, start=_COL_CHECK + 1):
            if key not in _YES_NO_COLORS:
                self._table.horizontalHeaderItem(index).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._apply_record_theme()
        qconfig.themeChanged.connect(self._apply_record_theme)
        qconfig.themeColorChanged.connect(self._apply_record_theme)
        header.setStretchLastSection(True)
        self._table.setColumnWidth(_COL_CHECK, 36)
        for i, (_k, _h, w) in enumerate(TABLE_COLUMNS):
            self._table.setColumnWidth(_COL_CHECK + 1 + i, w)
        # 列显隐：默认紧凑列减少横向滚动，用户可经表头右键或底部列按钮调整
        self._apply_column_visibility()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._open_column_menu)
        # 列排序：点击表头升/降序切换，排序键下推到 SQL 才能跨页一致
        self._sort_col = -1        # 当前排序逻辑列号，-1 表示按 id 倒序
        self._sort_asc = True
        header.setSortIndicatorShown(True)
        header.sectionClicked.connect(self._on_click_header)

        # 查询在途骨架屏：无数据行时叠灰行占位，延迟 150ms 避免快查询闪一下
        self._skeleton = TableSkeleton(self._table)

        # 表格与状态占位共用同一槽位：有行时只显示表格，0 行时换成加载中/空结果/失败说明，不再让「空表 + 共 0 条」承担全部解释
        self._table_stack = QStackedWidget(self)
        self._table_stack.addWidget(self._table)
        self._state_panel = _RecordsStatePanel(self)
        self._table_stack.addWidget(self._state_panel)
        # 构造即进入加载态：周期列表与首查都在途，表格 + 骨架灰行承接，不再用纯文本占位
        self._table_stack.setCurrentWidget(self._table)
        self._skeleton.begin()
        root.addWidget(self._table_stack, 1)
        # 批量条浮在表格区底部：不占布局高度，勾选/取消勾选时表格行不再跳动
        self._batch_bar.setParent(self._table_stack)
        self._table_stack.installEventFilter(self)
        self._batch_bar.raise_()

        # 分页 + 状态栏
        bottom = QHBoxLayout()
        bottom.setSpacing(_SPACE["xs"])
        self._lbl_stats = CaptionLabel("正在查询…", self)
        bottom.addWidget(self._lbl_stats)
        self._btn_columns = ToolButton(FluentIcon.VIEW, self)
        self._btn_columns.setToolTip("设置表格显示哪些列（也可在表头上点击右键）")
        self._btn_columns.clicked.connect(self._open_column_menu_from_button)
        bottom.addWidget(self._btn_columns)
        # 初始 tooltip 按当前隐藏列数动态生成
        self._refresh_columns_button_state()
        self._lbl_filter_count = CaptionLabel("", self)
        bottom.addWidget(self._lbl_filter_count)
        bottom.addWidget(self._btn_clear_filter)
        bottom.addWidget(self._btn_ext_filter)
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
        # 跳页输入与每页条数选择：长列表不必逐页点箭头
        self._page_jump_edit = LineEdit(self)
        self._page_jump_edit.setFixedWidth(64)
        self._page_jump_edit.setPlaceholderText("跳页")
        self._page_jump_edit.setToolTip("输入目标页码后按回车跳转")
        self._page_jump_edit.returnPressed.connect(self._on_jump_page)
        bottom.addWidget(self._page_jump_edit)
        self._page_size_combo = ComboBox(self)
        self._page_size_combo.setFixedWidth(_SIZE["button_min_w"] + _SPACE["lg"])
        for size in (30, 60, 100, 200):
            self._page_size_combo.addItem(f"{size} 条/页", userData=size)
        cur_idx = self._page_size_combo.findData(self._page_size)
        self._page_size_combo.setCurrentIndex(cur_idx if cur_idx >= 0 else 1)
        self._page_size_combo.setToolTip("每页显示的记录条数")
        # 用 activated 而非 currentIndexChanged，避免 show/布局/程序化 setCurrentIndex 误改页大小并写盘
        self._page_size_combo.activated.connect(self._on_page_size_activated)
        bottom.addWidget(self._page_size_combo)
        root.addLayout(bottom)

        # 主窗口会给按钮加最小内容高度，和画廊一样扣除上下边框再对齐搜索框。
        inner = _SIZE["control"] - 2 * _LINE
        height_qss = (f"ComboBox, PushButton[hasIcon=true], PrimaryPushButton {{"
                      f" min-height: {inner}px; padding-top: 0; padding-bottom: 0; }}"
                      f"TransparentPushButton[hasIcon=true] {{ min-height: {_SIZE['control']}px;"
                      f" padding-top: 0; padding-bottom: 0; }}")
        self._search_edit.setFixedHeight(_SIZE["control"])
        for control in (self._cycle_combo, self._btn_filter, self._btn_add, self._btn_import,
                        self._btn_export, self._btn_refresh, self._btn_stats_chart, self._page_size_combo):
            control.setFixedHeight(_SIZE["control"])
            setCustomStyleSheet(control, height_qss, height_qss)
        self._update_filter_badge()
        self._card_total[0].installEventFilter(self)

    def _refresh_toolbar_geometry(self):
        """任务条显隐会改变流式工具栏的宽度需求，立即重排并回写滚动区高度。"""
        self._toolbar.invalidate()
        self._toolbar.activate()
        self._toolbar_widget.updateGeometry()
        self._toolbar_scroll.refreshHeight()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置刷新表格滚动模式。"""
        apply_table_smooth_mode(self._table, panel=self._PERF_PANEL_KEY)

    # 概览卡与批量条构造

    def _make_overview(self):
        """周期选择决定统计范围，四个指标共享同一条基线。"""
        self._overview = QFrame(self)
        self._overview.setObjectName("recordsOverview")
        row = QHBoxLayout(self._overview)
        row.setContentsMargins(_SPACE["sm"], _SPACE["xs"], _SPACE["xs"], _SPACE["xs"])
        row.setSpacing(_SPACE["xs"])

        # 周期始终与概览相邻，翻页和收起筛选都不改变范围。
        scope = QVBoxLayout()
        scope.setSpacing(_SPACE["2xs"])
        self._lbl_overview = QLabel("概览", self._overview)
        self._lbl_overview.setToolTip("按周期、类型和关键词统计，不随判定项变化")
        self._cycle_combo = ComboBox(self._overview)
        self._cycle_combo.setFixedWidth(_SIZE["date"])
        self._cycle_combo.currentIndexChanged.connect(lambda _i: self._on_filter_changed())
        scope.addWidget(self._lbl_overview)
        scope.addWidget(self._cycle_combo)
        row.addLayout(scope)

        # 只有前两项能操作，用原生按钮保留键盘焦点和空格触发。
        self._metric_layouts = []
        self._card_total = self._make_stats_card(row, "售后总数", FluentIcon.CHEVRON_RIGHT)
        self._card_unresolved = self._make_stats_card(row, "未解决", FluentIcon.FILTER)
        self._card_initiative = self._make_stats_card(row, "主动发起")
        self._card_our_problem = self._make_stats_card(row, "我方问题")
        total, unresolved = self._card_total[0], self._card_unresolved[0]
        total.setToolTip("详细统计")
        total.clicked.connect(self._on_total_card_clicked)
        unresolved.setToolTip("仅筛选未解决记录")
        unresolved.setCheckable(True)
        unresolved.clicked.connect(self._on_unresolved_card_clicked)
        return self._overview

    def _make_stats_card(self, layout, title, icon=None) -> tuple:
        """标题与来源数量靠近主值，只有可操作项显示图标。"""
        divider = QFrame(self._overview)
        divider.setObjectName("metricDivider")
        divider.setFixedSize(_LINE, _SIZE["table_row"])
        layout.addWidget(divider, 0, Qt.AlignVCenter)
        cell = _QPushButton(self._overview) if icon else QWidget(self._overview)
        cell.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(cell, 1)
        body = QVBoxLayout(cell)
        body.setContentsMargins(_SPACE["xs"], _SPACE["2xs"], _SPACE["xs"], _SPACE["2xs"])
        body.setSpacing(0)

        # 标题和图标都属于同一点击区域，读屏使用完整指标名。
        heading = QHBoxLayout()
        heading.setSpacing(_SPACE["xs"])
        label = QLabel(title, cell)
        heading.addWidget(label)
        if icon:
            cell.setObjectName("metricButton")
            cell.setAccessibleName(title)
            cell.setCursor(Qt.PointingHandCursor)
            mark = IconWidget(icon, cell)
            mark.setFixedSize(_SPACE["sm"], _SPACE["sm"])
            heading.addWidget(mark)
        heading.addStretch(1)
        body.addLayout(heading)

        values = QHBoxLayout()
        values.setSpacing(_SPACE["xs"])
        num = QLabel("—", cell)
        num.setObjectName("metricValue")
        sub = QLabel("—", cell)
        sub.setObjectName("metricDetail")
        values.addWidget(num)
        values.addWidget(sub, 1, Qt.AlignVCenter)
        body.addLayout(values)
        self._metric_layouts.append(values)
        return cell, label, num, sub

    def _fit_overview(self):
        """任一指标放不下分母时，整行说明移到数字下方，保持数值对齐。"""
        cells = (self._card_total, self._card_unresolved, self._card_initiative,
                 self._card_our_problem)
        needed = max(num.sizeHint().width() + sub.sizeHint().width()
                     for _, _, num, sub in cells)
        # 窄窗口在查询返回前就给说明预留一行，首批结果不会把表格往下推。
        stacked = max(needed, _SIZE["field_mid"]) + 3 * _SPACE["xs"] > cells[0][0].width()
        direction = QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight
        if self._metric_layouts[0].direction() == direction:
            return
        for values in self._metric_layouts:
            values.setDirection(direction)
            values.setSpacing(0 if stacked else _SPACE["xs"])

    def _apply_record_theme(self):
        """只刷新当前页的概览和表头，切换主题时不重新查询记录。"""
        dark = isDarkTheme()
        accent = current_accent_hex()
        line = ui_color("line", dark)
        number = UI_V2["type"]["number"]
        radius = UI_V2["radius"]
        self._overview.setStyleSheet(
            f"QFrame#recordsOverview {{ background: {ui_color('card' if dark else 'control', dark)};"
            f" border: {_LINE}px solid {line}; border-radius: {radius['card']}px; }}"
            f"QFrame#metricDivider {{ background: {line}; }}"
            f"QLabel {{ color: {ui_color('body', dark)}; background: transparent; }}"
            f"QLabel#metricValue {{ color: {ui_color('number', dark)};"
            f" font-size: {number['size']}px; font-weight: {number['weight']}; }}"
            f"QLabel#metricDetail {{ color: {ui_color('secondary', dark)};"
            f" font-size: {UI_V2['type']['caption']['size']}px; }}"
            f"QPushButton#metricButton {{ background: transparent; border: {_LINE}px solid transparent;"
            f" border-radius: {radius['control']}px; }}"
            f"QPushButton#metricButton:hover {{ background: {ui_color('hover', dark)}; }}"
            f"QPushButton#metricButton:focus {{ border-color: {accent}; }}"
            f"QPushButton#metricButton:checked {{ background: {with_alpha(accent, 0.14)}; }}")

        # 文字列与行内文案对齐，三列判定值居中。
        header = self._table.horizontalHeader()
        header.setStyleSheet(
            f"QHeaderView::section {{ background: transparent; color: {ui_color('body', dark)};"
            f" border: none; border-bottom: {_LINE}px solid {line};"
            f" padding: 0 {_SPACE['md']}px; height: {_SIZE['control']}px; }}"
            f"QHeaderView::section:hover {{ background: {ui_color('hover', dark)}; }}")
        self._btn_web.setText(_web_link_html())

    def _make_batch_bar(self) -> QWidget:
        """批量操作条：勾选后浮现的实底卡片。"""
        bar = QWidget(self)
        bar.setObjectName("batchBar")
        # 开启样式自绘背景，防止透出下层表格
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(8)
        self._chk_all = CheckBox("全选本页", bar)
        # 先关三态避免新建时状态循环
        self._chk_all.setTristate(False)
        self._chk_all.setToolTip("全选本页")
        self._chk_all.stateChanged.connect(self._on_toggle_all)
        lay.addWidget(self._chk_all)
        self._lbl_selected = BodyLabel("已选 0 项", bar)
        f = self._lbl_selected.font()
        f.setWeight(QFont.Weight.DemiBold)
        self._lbl_selected.setFont(f)
        self._lbl_selected.setToolTip("仅当前页有效，翻页或重新查询后清空")
        lay.addWidget(self._lbl_selected)
        self._batch_sep = QFrame(bar)
        self._batch_sep.setObjectName("batchSep")
        self._batch_sep.setFixedSize(1, 20)
        lay.addWidget(self._batch_sep)
        for attr, cls, text, slot in (
            ("_btn_batch_resolve", PrimaryPushButton, "标记已解决", self._on_batch_resolve),
            ("_btn_batch_delete", PushButton, "批量删除", self._on_batch_delete),
            ("_btn_batch_clear", PushButton, "取消选择", self._on_clear_selection),
        ):
            btn = cls(text, bar)
            btn.setFixedHeight(32)
            btn.clicked.connect(slot)
            setattr(self, attr, btn)
            lay.addWidget(btn)
        self._refresh_batch_bar_style(bar)
        return bar

    def _refresh_batch_bar_style(self, bar):
        """按当前深浅主题刷新批量条和删除按钮配色。"""
        if bar is None:
            return
        dark = isDarkTheme()
        bg, bd, sep = ("#2C2C2C", "#383838", "#454545") if dark else ("#FFFFFF", "#E0E0E0", "#E0E0E0")
        bar.setStyleSheet(
            f"QWidget#batchBar {{ background-color: {bg};"
            f" border: 1px solid {bd}; border-radius: 8px; }}"
            f"QFrame#batchSep {{ background-color: {sep}; }}")
        # 深色卡片上提亮危险按钮文字保证对比度
        danger = lighten(SEMANTIC["danger"], 0.22) if dark else SEMANTIC["danger"]
        self._btn_batch_delete.setStyleSheet(
            f"QPushButton {{ color: {danger};"
            f" border: 1px solid {_hex_rgba(danger, 130)};"
            " border-radius: 4px; background: transparent; }"
            f"QPushButton:hover {{ background: {_hex_rgba(danger, 36)};"
            f" border-color: {danger}; }}"
            f"QPushButton:pressed {{ background: {_hex_rgba(danger, 60)}; }}")

    def _make_error_banner(self) -> QWidget:
        """查询失败常驻错误条：带原因、旧数据时间与重试按钮。右下角 InfoBar 几秒就消失，失败后用户只剩底部一行小字可看；把失败原因固定在表格上方，既不用回想刚才闪过的提示，也能一眼看出表格里残留的是旧数据。"""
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
        """当前是否存在收窄结果的筛选条件。"""
        if self._search_edit.text().strip():
            return True
        if self._type_combo.currentText().strip() not in ("", qs.ALL_TYPES_LABEL):
            return True
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            if seg.value():
                return True
        if self._external_filters or self._forced_cycle_start:
            return True
        return bool(self._cycle_combo.currentData())

    def _reset_filter_controls(self, keyword: str = ""):
        """静默重置关键词、类型、三组判定与周期下拉为全部（不触发查询信号）。"""
        self._search_edit.blockSignals(True)
        self._search_edit.setText(keyword)
        self._search_edit.blockSignals(False)
        self._type_combo.blockSignals(True)
        self._type_combo.setCurrentIndex(0)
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

    def _clear_filters(self):
        """空态主操作：清空关键词/类型/三组判定与外部明细条件，并把周期切回全部周期。"""
        self._external_filters = {}
        self._forced_cycle_start = None
        self._stats_dirty = True
        self._reset_filter_controls("")
        self._page_no = 1
        self._update_filter_badge()
        self._load()

    def _on_retry_clicked(self):
        """错误条/空态「重试」：按当前筛选重查，不重置周期下拉。"""
        self._load()

    def _refresh_table_state(self):
        """按加载/失败/空结果切换表格与占位，并同步错误条显隐。有旧数据时始终保留表格；加载中且无行时切到表格 + 骨架灰行；空结果/失败仍用占位说明原因，并给出重试或清除筛选的出口。"""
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
            # 骨架屏替代纯文本占位：灰行更接近最终数据形态；延迟显示的空窗由页脚「正在查询…」承担解释，不会是一张无解释的空表
            self._table_stack.setCurrentWidget(self._table)
            self._skeleton.begin()
            return
        if not has_rows:
            self._table_stack.setCurrentWidget(self._state_panel)
            if self._total > 0:
                # 总数不为 0 但当前页没有行：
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
        """把完整时间截成「月-日时:分」，供表格单元格使用。单元格宽度只够放这个长度，带年份会把列撑宽；完整时间仍留在行 tooltip 里。转换规则下沉在 query_state，便于脱离 Qt 单测。"""
        return qs.short_dt(val)

    # 筛选条件

    def _current_filters(self) -> dict:
        """汇集当前筛选条件。"""
        return qs.build_filters(
            self._cycle_combo.currentData(),
            self._type_combo.currentText(),
            self._resolved_seg.value(),
            self._initiative_seg.value(),
            self._our_problem_seg.value(),
            self._search_edit.text())

    def _on_search_input(self, _text):
        """搜索框每次输入只重启防抖表，不立刻查库。连打五六个字会排出一串查询，先发后到还会让表格闪回旧结果；防抖到静默 300ms 后只留最后一次，与类型/周期筛选共用一个入口。"""
        self._search_timer.start()

    def _on_filter_changed(self):
        """筛选条件变化：回到第一页重新查询。页码必须重置：筛选后总条数变小，停在第 5 页很可能直接越界，查回来是空表，用户会以为筛选把数据筛没了。"""
        self._page_no = 1
        self._stats_dirty = True
        self._update_filter_badge()
        self._load()

    def _toggle_filter_panel(self):
        """展开/收起高级筛选面板。"""
        self._filter_panel.setVisible(not self._filter_panel.isVisible())

    def _has_narrowing_filters(self) -> bool:
        """工具栏「清除筛选」是否该出现：不含默认的当前周期。默认停在当前周期是常态，若把它也算进去，按钮几乎常驻显示；只有关键词/类型/三组判定/外部明细条件生效，或周期被切到「全部/历史」时才显示。"""
        if self._external_filters or self._forced_cycle_start:
            return True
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
        """刷新页脚筛选项数提示、筛选按钮 tooltip 与「清除筛选」显隐（按钮文案恒定）。"""
        n = 0
        if self._type_combo.currentText().strip() not in ("", qs.ALL_TYPES_LABEL):
            n += 1
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            if seg.value():
                n += 1
        self._lbl_filter_count.setText(f"高级筛选 {n} 项" if n else "")
        self._btn_filter.setToolTip(
            f"已生效 {n} 项高级筛选，当前已收窄筛选范围" if n
            else "展开/收起类型、已解决、我方问题、主动发起筛选")
        self._btn_clear_filter.setVisible(self._has_narrowing_filters())
        self._sync_ext_filter_chip()
        self._sync_unresolved_card_state()

    def _sync_ext_filter_chip(self):
        """把外部精确筛选条件浓缩显示在工具栏胶囊上。"""
        btn = getattr(self, "_btn_ext_filter", None)
        if btn is None:
            return
        ext = self._external_filters or {}
        parts = []
        if ext.get("room_name_eq"):
            parts.append(str(ext["room_name_eq"]))
        if ext.get("table_no_eq"):
            parts.append("桌号 %s" % ext["table_no_eq"])
        if ext.get("region_eq"):
            parts.append("地区:%s" % ext["region_eq"])
        if ext.get("start") or ext.get("end"):
            rng = "%s~%s" % (str(ext.get("start") or "")[5:],
                             str(ext.get("end") or "")[5:])
            parts.append(rng.strip("~") or "指定日期")
        if self._forced_cycle_start:
            parts.append("周期 %s" % self._forced_cycle_start)
        if not parts:
            btn.setVisible(False)
            return
        full = "  ".join(parts)
        short = full if len(full) <= 26 else full[:25] + "…"
        btn.setText("%s ×" % short)
        btn.setToolTip("外部带入的筛选条件：%s\n点击仅清除这些外部条件" % full)
        btn.setVisible(True)

    def _sync_unresolved_card_state(self):
        """「未解决」筛选激活时在未解决卡副标题写明状态，防止用户忘清筛选。"""
        card_info = getattr(self, "_card_unresolved", None)
        if not card_info:
            return
        card, _, _, sub = card_info
        active = self._resolved_seg.value() == "否"
        sub.setText("筛选中" if active else "")
        if card is not None:
            card.setChecked(active)

    def apply_external_filter(self, payload: dict):
        """外部结构化筛选入口。"""
        p = payload or {}
        ext = {}
        for k in ("room_name_eq", "table_no_eq", "region_eq", "start", "end"):
            v = str(p.get(k) or "").strip()
            if v:
                ext[k] = v
        self._external_filters = ext
        self._forced_cycle_start = None

        cyc = str(p.get("cycle_start") or "").strip()
        widgets = [(self._search_edit, None), (self._cycle_combo, None)]
        self._search_edit.blockSignals(True)
        self._cycle_combo.blockSignals(True)
        self._type_combo.blockSignals(True)
        try:
            if cyc:
                cidx = self._cycle_combo.findData(cyc)
                if cidx >= 0:
                    self._cycle_combo.setCurrentIndex(cidx)
                else:
                    fidx = self._cycle_combo.findData("")
                    if fidx >= 0:
                        self._cycle_combo.setCurrentIndex(fidx)
                    self._forced_cycle_start = cyc
            elif ext.get("start") or ext.get("end"):
                # 日期区间条件与周期等值互斥：清到「全部周期」避免双重过滤
                fidx = self._cycle_combo.findData("")
                if fidx >= 0:
                    self._cycle_combo.setCurrentIndex(fidx)
            if "keyword" in p:
                self._search_edit.setText(str(p.get("keyword") or ""))
            if "issue_type" in p:
                t = str(p.get("issue_type") or "").strip() or qs.ALL_TYPES_LABEL
                tidx = self._type_combo.findText(t)
                if tidx >= 0:
                    self._type_combo.setCurrentIndex(tidx)
                else:
                    try:
                        self._type_combo.setEditText(t)
                    except Exception:
                        pass
        finally:
            self._search_edit.blockSignals(False)
            self._cycle_combo.blockSignals(False)
            self._type_combo.blockSignals(False)
        for seg, k in ((self._resolved_seg, "resolved"),
                       (self._our_problem_seg, "is_our_problem"),
                       (self._initiative_seg, "is_initiative")):
            seg.blockSignals(True)
            seg.setValue(str(p.get(k) or ""))
            seg.blockSignals(False)
        self._page_no = 1
        self._stats_dirty = True
        self._update_filter_badge()
        self._load()

    def _clear_external_filters(self):
        """仅清除外部带入的精确条件与强制周期，保留用户手输的关键词等。"""
        self._external_filters = {}
        self._forced_cycle_start = None
        self._page_no = 1
        self._stats_dirty = True
        self._update_filter_badge()
        self._load()

    def _on_jump_page(self):
        """跳页输入框回车：合法页码夹取到 [1, pages] 后查询。"""
        txt = self._page_jump_edit.text().strip()
        if not txt.isdigit():
            self._page_jump_edit.clear()
            return
        pages = qs.pages_of(self._total, self._page_size)
        target = max(1, min(pages, int(txt)))
        self._page_jump_edit.clear()
        if target != self._page_no:
            self._page_no = target
            self._request_light_load()

    def _on_page_size_activated(self, idx):
        """用户主动从下拉选择每页条数时触发。"""
        try:
            data = self._page_size_combo.itemData(int(idx))
        except Exception:
            data = self._page_size_combo.currentData()
        if not data:
            return
        size = int(data)
        if size == self._page_size:
            return
        self._page_size = size
        self._page_no = 1
        try:
            aftersale_db.save_page_size(size)
        except Exception:
            pass
        self._load()

    def _update_source_label(self):
        """刷新数据源指示标签：MySQL 开启且可用：绿色「数据源: MySQL」。"""
        from database import backend
        if not backend.is_mysql_test_mode():
            text, color = "数据源: 本地 SQLite", SEMANTIC["neutral"]
        elif backend.get_state() == backend.STATE_ONLINE:
            text, color = "数据源: MySQL", SEMANTIC["success"]
        else:
            text, color = ("数据源: 本地 SQLite 原因：服务器 MySQL 连接不可达",
                           SEMANTIC["warning"])
        self._lbl_source.setText(text)
        self._lbl_source.setTextColor(color, lighten(color, 0.45))
        self._lbl_source.setToolTip("MySQL 断开时改用本地库，恢复后自动合并")
        # 同步刷新网页入口
        self._btn_web.setText(_web_link_html())

    def _on_unresolved_card_clicked(self):
        """点击概览「未解决」卡：切到未解决列表。"""
        if self._resolved_seg.value() == "否":
            self._resolved_seg.setValue("")   # 恢复「全部」
        else:
            self._resolved_seg.setValue("否")  # 只看未解决
        self._on_filter_changed()

    def _on_total_card_clicked(self):
        """点击概览「售后总数」卡：打开详细统计弹窗。统计范围跟随当前筛选；弹窗内点击地区/类型行会联动筛选列表。"""
        if self._stats_dialog is None:
            self._stats_dialog = AfterSaleStatsDialog(
                self._current_filters(), self.window())
            self._stats_dialog.apply_filter.connect(self._on_stats_filter)
        else:
            # 复用实例：更新统计范围并刷新
            self._stats_dialog.set_filters(self._current_filters())
        self._stats_dialog.show()
        self._stats_dialog.raise_()
        self._stats_dialog.activateWindow()

    def _on_stats_filter(self, overrides: dict):
        """统计弹窗点击联动：按弹窗统计同口径筛选记录列表并切回本页。"""
        f = overrides or {}
        self._type_combo.blockSignals(True)
        self._search_edit.blockSignals(True)
        self._cycle_combo.blockSignals(True)
        for seg in (self._resolved_seg, self._our_problem_seg,
                    self._initiative_seg):
            seg.blockSignals(True)
            try:
                seg.setValue("")
            finally:
                seg.blockSignals(False)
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
            if "region_eq" in f:
                reg = str(f.get("region_eq") or "").strip()
                if reg:
                    self._external_filters["region_eq"] = reg
                else:
                    self._external_filters.pop("region_eq", None)
            dlg = self._stats_dialog
            dlg_cyc = str((getattr(dlg, "_filters", None) or {}).get("cycle_start") or "")
            if dlg_cyc:
                cidx = self._cycle_combo.findData(dlg_cyc)
                if cidx >= 0:
                    self._cycle_combo.setCurrentIndex(cidx)
        finally:
            self._type_combo.blockSignals(False)
            self._search_edit.blockSignals(False)
            self._cycle_combo.blockSignals(False)
        self._on_filter_changed()
        # 确保记录页可见；宿主路由统一走 switch_host_to_page 兼容主窗口/弹出窗/独立窗
        switch_host_to_page(self.window(), self)
        show_info_bar("已按统计范围筛选记录列表（含全部解决状态）", "success",
                      title="统计联动", parent=self, duration=2000)

    def _on_open_stats_chart(self):
        """启动自助分析；加载与生成图表期间在原按钮旁反馈，并可请求取消。置灰只能防重复提交，用户在等待浏览器打开时仍需要知道任务做到哪一步。"""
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
        """分析窗口结束：恢复按钮，失败时把原因交给用户。成功也弹提示，因为图表在独立的浏览器标签里打开，主窗口这边没有别的反馈能说明「已经开了」。"""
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
        """手动刷新：重建周期选项并重查。完成后弹 infobar 提示刷新结果。"""
        self._cycles_loaded = False
        self._manual_refresh = True
        self._load_cycles_then_data()

    def refresh_async(self):
        """其他页面提交后的静默刷新，不重置周期选择。必须保留周期：用户可能正看着历史周期，静默刷新把筛选重置回当前周期，等于替用户改了视图。"""
        self._load()

    # 自动刷新

    def _sync_auto_timer(self):
        """按当前配置启停轮询定时器，开关或间隔改动后调用，构造时也调一次。读配置失败按「关闭、30 秒」兜底：配置读不出来时宁可不同步，也不要拿一个猜出来的间隔一直查库。"""
        try:
            enabled = aftersale_db.auto_refresh_enabled()
            interval = aftersale_db.auto_refresh_interval()
        except Exception:
            enabled, interval = False, 30
        self._auto_timer.setInterval(interval * 1000)
        # 启停同时受页面可见性约束：隐藏的页面不轮询，省无谓查询
        should_run = enabled and self.isVisible()
        if should_run:
            if not self._auto_timer.isActive():
                self._auto_timer.start()
        elif self._auto_timer.isActive():
            self._auto_timer.stop()

    def _auto_refresh_tick(self):
        """定时器回调：前置守卫后起一条轻量指纹查询。定时器仅在「开关开 + 页面可见」时运行。跳过条件：有模态弹窗在前台、或本表正在查询/写库——不打扰用户操作，等下个周期。"""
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
            self._last_fingerprint = fp  # 建立基线不刷新
            return
        if fp == self._last_fingerprint:
            return  # 无远端变化：保留滚动/勾选/展开，零重绘
        self._last_fingerprint = fp
        self._stats_dirty = True
        # 用户正在滚动时延后到停手再重查，避免阅读途中整表重建并与残余动画互相拉扯位置
        if self._is_scroll_active():
            self._refresh_defer_timer.start()
            return
        self._do_fingerprint_reload()

    def _is_scroll_active(self) -> bool:
        """当前是否处于滚动活跃期。"""
        recent = (time.monotonic() - self._last_wheel_ts) < 0.6
        return recent or is_table_smooth_animating(self._table)

    def _do_fingerprint_reload(self):
        """真正执行指纹触发的静默重查。"""
        self._refresh_defer_timer.stop()
        cap = self._capture_view()
        self._load()
        self._preserve_view = cap + (getattr(self, "_query_seq", 0),)

    def _run_deferred_fingerprint_load(self):
        """延后定时器回调：若用户还在滚动则继续顺延 300ms，停手后再重查。"""
        if self._is_scroll_active():
            self._refresh_defer_timer.start()
            return
        self._do_fingerprint_reload()

    def _capture_view(self):
        """记下当前阅读位置：垂直滚动偏移加已勾选记录 id 集合。存 id 而不是行号：重查后行可能被排序或插入挤走，按 id 才能原样勾回复选框。"""
        sb = self._table.verticalScrollBar()
        offset = sb.value() if sb is not None else 0
        return (offset, {write_ref(self._rec_by_id[i]) for i in self._checked_ids()})

    def _restore_view(self, captured):
        """静默重查后还原滚动位置与勾选。captured = (滚动偏移, 勾选 id 集, 期望 seq)——仅当本轮结果 seq 匹配时才由 _on_loaded 调用。"""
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
                            Qt.CheckState.Checked if rid in self._rec_by_id and write_ref(self._rec_by_id[rid]) in checked
                            else Qt.CheckState.Unchecked)
                finally:
                    self._table.blockSignals(False)
                self._sync_batch_bar()
        except Exception:
            pass
        # 滚动还原延后一个事件循环：setRowCount 后 Qt 尚未重算 scrollbar maximum，同步 setValue 会被陈旧上限夹小
        def _apply_scroll():
            try:
                stop_table_smooth_animation(self._table)
                sb = self._table.verticalScrollBar()
                if sb is not None:
                    sb.setValue(min(offset, sb.maximum()))
            except Exception:
                pass
        QTimer.singleShot(0, _apply_scroll)

    def set_keyword(self, kw: str):
        """外部入口：按桌号/球房预筛选：跳转前清掉类型与三组判定筛选，周期放宽为全部：只改关键词会让上次停留时的筛选残留下来，用户看到 0 条却不知道是哪条条件拦的。"""
        self._reset_filter_controls(str(kw or ""))
        self._page_no = 1
        self._stats_dirty = True
        self._update_filter_badge()
        self._load()

    # 数据加载

    def showEvent(self, event):
        super().showEvent(event)
        if not self._cycles_loaded:
            self._load_cycles_then_data()
        # 切回本页：若开了自动刷新，重启定时器并立刻补一次比对隐藏期间他人的新记录即刻呈现
        if aftersale_db.auto_refresh_enabled():
            self._sync_auto_timer()
            self._auto_refresh_tick()

    def hideEvent(self, event):
        super().hideEvent(event)
        # 页面隐藏：停轮询与挂起的延后刷新省查询；开关与基线保留，下次 showEvent 恢复
        self._auto_timer.stop()
        self._refresh_defer_timer.stop()

    def _load_cycles_then_data(self):
        """先异步拉周期选项填充下拉，再加载数据。S3：首次执行前先起一次周期物化列兜底 worker，完成后再拉周期与数据，保证周期筛选口径就绪。_recalc_done 标志只跑一次。"""
        if not self._recalc_done:
            self._recalc_done = True
            # 成功/失败都由 recalc_finished 信号回到 _after_recalc
            self._controller.recalc_cycles()
            return
        self._fetch_cycles()

    def _after_recalc(self):
        """兜底重算完成：若期间已有周期链在跑/已完成则不再重复起链。"""
        if self._controller.is_running("_cycles_worker") or self._cycles_loaded:
            return
        self._fetch_cycles()

    def _fetch_cycles(self):
        """异步拉周期选项填充下拉，完成后加载数据。重入保护：已有周期拉取在跑时不再重复起链——在跑的链完成后会带着最新筛选项加载数据。"""
        # 重入保护在 controller 内部；失败由 cycles_failed 信号接到 _load
        self._controller.fetch_cycles()

    def _on_cycles_loaded(self, cycle_starts):
        """周期列表回来：重建下拉、恢复原选择，再加载数据。重建期间必须 blockSignals，否则 clear/addItem 会逐条触发筛选重查，一次重载能起十几条查询。"""
        self._cycles_loaded = True
        prev = self._cycle_combo.currentData()
        self._cycle_combo.blockSignals(True)
        self._cycle_combo.clear()
        current = aftersale_db.current_cycle_start()
        cycles = list(cycle_starts or [])
        # 当前周期仅在库中确实存在该周期数据时才出现注意：项文本不可带前导空格——qfluentwidgets ComboBox 菜单点击用 findText(i.text().lstrip()) 匹配 index，带空格项会失配返回 -1，触发 setCurrentIndex(-1) 清空文字且 currentData() 变 None
        if current in cycles:
            self._cycle_combo.addItem(
                aftersale_db.cycle_label(current), userData=current)
            cycles.remove(current)
        self._cycle_combo.addItem("全部周期", userData="")
        for cs in cycles:
            self._cycle_combo.addItem(
                aftersale_db.cycle_label(cs), userData=cs)
        # 恢复之前的选择；默认当前周期否则全部周期
        idx = self._cycle_combo.findData(prev if prev is not None else current)
        self._cycle_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._cycle_combo.blockSignals(False)
        self._load()

    def _can_reuse_stats(self) -> bool:
        """概览统计缓存是否可直接复用。"""
        return self._last_stats is not None and not self._stats_dirty

    def _request_light_load(self):
        """翻页/跳页/排序入口：设一次性免重算统计标记后调用无参 _load()。保持 _load 无参调用形态，兼容外部将 page._load 替换为无参桩函数的场景。"""
        self._light_load_once = True
        self._load()

    def _load(self):
        """按当前筛选异步查询。纯翻页/跳页/排序且已有可复用概览缓存时只查分页数据，省掉 SUM 全表聚合；手动刷新、筛选变化、自动刷新仍照常重算四张概览卡。"""
        stop_table_smooth_animation(self._table)
        light = self._light_load_once
        self._light_load_once = False
        use_stats = not (light and self._can_reuse_stats())
        self._query_seq = getattr(self, "_query_seq", 0) + 1
        self._loading = True
        self._load_failed = False
        self._lbl_stats.setText("正在查询…")
        self._refresh_table_state()
        f = self._current_filters()
        if self._forced_cycle_start:
            f["cycle_start"] = self._forced_cycle_start
        q_kw = dict(extra=self._external_filters)
        if not use_stats:
            q_kw["include_stats"] = False
        self._controller.query(
            f, self._page_no, self._page_size,
            self._query_seq, self._sort_key(), self._sort_order(), **q_kw)

    def _on_loaded(self, result, seq=None):
        """查询结果落地：填表、刷分页与数据源、更新概览，再做两种延迟反馈。seq 与当前代数不符说明结果已被更新的筛选取代，直接丢弃；手动刷新与静默重查的收尾也集中在这里，避免两条加载路径各写一份。"""
        if seq is not None and seq != getattr(self, "_query_seq", None):
            return  # 过期查询结果，丢弃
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
        if stats is not None:
            self._last_stats = stats
        self._stats_dirty = False
        self._update_overview(stats if stats is not None else (self._last_stats or {}))
        cycle = self._current_filters().get("cycle_start") or ""
        period = aftersale_db.cycle_label(cycle) if cycle else "全部"
        self._lbl_cycle.setText(f"周期: {period}")
        # 成功即收掉失败条并切回表格/空态占位
        self._refresh_table_state()
        if self._manual_refresh:
            # 手动点击刷新后的完成反馈
            self._manual_refresh = False
            show_info_bar("已刷新", "success",
                          title="刷新", parent=self, duration=2500)
        # 自动刷新的静默重查：还原触发前的滚动位置与勾选
        pv = self._preserve_view
        if pv is not None:
            self._preserve_view = None
            if seq is None or seq == pv[2]:
                self._restore_view(pv)

    def _on_load_error(self, msg, seq=None):
        """查询失败：状态栏写原因、表格上方挂常驻错误条，手动刷新再弹 InfoBar。自动轮询失败仍不弹窗，但错误条会留在表格上方并标明旧数据的时间；有旧数据时表格保持可见，不把用户正在看的行藏掉。"""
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

    # 概览指标卡

    def _update_overview(self, stats: dict):
        """判定筛选只收窄表格，概览中的比例沿用同一分母。"""
        total = int(stats.get("total") or 0)
        resolved = int(stats.get("resolved") or 0)
        unresolved = int(stats.get("unresolved") or 0)
        self._card_total[2].setText(str(total))
        self._card_total[3].setText(f"已解决 {resolved}")
        self._card_unresolved[2].setText(str(unresolved))
        pending = self._card_unresolved[2]
        style = f"color: {SEMANTIC['danger']};" if unresolved else ""
        if pending.styleSheet() != style:
            pending.setStyleSheet(style)
        self._sync_unresolved_card_state()

        for key, card in (("initiative", self._card_initiative), ("our_problem", self._card_our_problem)):
            count = int(stats.get(key) or 0)
            card[2].setText(qs.format_rate_pct(count, total))
            card[3].setText(f"{count} / {total} 条" if total else "—")
        self._fit_overview()

    # 表格渲染

    def _row_tooltip(self, rec: dict) -> str:
        """行 tooltip：整合字段完整信息。实现下沉到 query_state.row_tooltip；本方法保留是历史兼容点。"""
        return qs.row_tooltip(rec)

    def _populate(self, rows):
        """行数据 → 表格：勾选列 + 双行信息整合列 + 是/否徽章三列 + 行内操作链接。"""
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
                # 重要标记：勾选「重要」后该行整体淡黄底色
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
        """操作列文字链接点击分发。行号是表格可视行号，可能与 _rows 下标错位；统一经勾选列 id 锚反查记录，排序、筛选、静默刷新都不会把操作落到邻行。"""
        rec = self._rec_at_row(row)
        if rec is None:
            return
        if action == "resolve":
            self._quick_resolve_rec(rec)
        elif action == "edit":
            self._on_edit_rec(rec)
        elif action == "delete":
            self._on_delete_rec(rec)

    # 勾选与批量操作

    def _checked_ids(self) -> list:
        """当前勾选行的记录 id 列表。"""
        ids = []
        for r in range(self._table.rowCount()):
            it = self._table.item(r, _COL_CHECK)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                rid = it.data(Qt.ItemDataRole.UserRole)
                if rid is not None:
                    ids.append(rid)
        return ids

    def _checked_row_indices(self) -> list:
        """当前勾选行在表格里的行号升序列表。"""
        rows = []
        for r in range(self._table.rowCount()):
            it = self._table.item(r, _COL_CHECK)
            if it is not None and it.checkState() == Qt.CheckState.Checked:
                rows.append(r)
        return rows

    def _on_item_changed(self, item: QTableWidgetItem):
        """勾选列变动 → 刷新批量条计数。"""
        if item.column() == _COL_CHECK:
            self._sync_batch_bar()

    def _position_batch_bar(self):
        """批量条居中贴底，窄宽时逐级收起全选文字或全选框。"""
        bar = getattr(self, "_batch_bar", None)
        stack = getattr(self, "_table_stack", None)
        if bar is None or stack is None:
            return
        avail_w = max(120, stack.width() - 24)
        # 先恢复完整再判断，保证由窄变宽能复原
        self._chk_all.setText("全选本页")
        self._chk_all.setVisible(True)
        self._batch_sep.setVisible(True)
        bar.adjustSize()
        if bar.sizeHint().width() > avail_w:
            # 先收起文字保留勾选框
            self._chk_all.setText("")
            self._chk_all.setToolTip("全选本页")
            self._batch_sep.setVisible(False)
            bar.adjustSize()
        if bar.sizeHint().width() > avail_w:
            # 仍放不下再藏全选框
            self._chk_all.setVisible(False)
            bar.adjustSize()
        w = min(bar.sizeHint().width(), avail_w)
        h = max(40, bar.sizeHint().height())
        x = max(0, min((stack.width() - w) // 2, stack.width() - w))
        y = max(0, stack.height() - h - 12)
        bar.setGeometry(x, y, w, h)

    def eventFilter(self, obj, event):
        """表格区尺寸变化时贴齐悬浮批量条；记录滚轮时间供静默刷新避让。"""
        if obj is self._table.viewport() and event.type() == QEvent.Type.Wheel:
            self._last_wheel_ts = time.monotonic()
        elif obj is self._card_total[0] and event.type() == QEvent.Type.Resize:
            self._fit_overview()
        elif (obj is getattr(self, "_table_stack", None)
                and event.type() == QEvent.Type.Resize):
            self._position_batch_bar()
        return super().eventFilter(obj, event)

    def _sync_batch_bar(self):
        """同步批量条显隐、计数与全选三态。纯悬浮在表格上，不改视口尺寸。"""
        n = len(self._checked_ids())
        total_rows = self._table.rowCount()
        self._lbl_selected.setText(f"已选 {n} 项")
        # 屏蔽信号防回写勾选反向触发 _on_toggle_all
        self._chk_all.blockSignals(True)
        try:
            # 设半选后不能再调 setTristate(False)，否则会被 Qt 掰回全选
            if total_rows > 0 and n == total_rows:
                state = Qt.CheckState.Checked
            elif n > 0:
                state = Qt.CheckState.PartiallyChecked
            else:
                state = Qt.CheckState.Unchecked
            self._chk_all.setCheckState(state)
        finally:
            self._chk_all.blockSignals(False)
        if n > 0:
            self._refresh_batch_bar_style(self._batch_bar)
            self._batch_bar.setVisible(True)
            self._position_batch_bar()
            self._batch_bar.raise_()
        else:
            self._batch_bar.setVisible(False)
        self._refresh_stats_count_label()

    def _refresh_stats_count_label(self, force: bool = False):
        """底部「共 N 条」拼上勾选已选提示，加载中/查询失败文案不覆盖。"""
        lbl = getattr(self, "_lbl_stats", None)
        if lbl is None:
            return
        if not force and not lbl.text().startswith("共 "):
            return
        tip = selection_summary_tip(
            len(self._checked_ids()), self._table.rowCount())
        suffix = f"（{tip}）" if tip else ""
        lbl.setText(f"共 {self._total} 条{suffix}")

    def _on_toggle_all(self, state):
        """全选/取消全选本页。"""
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
        """清空本页勾选。"""
        self._on_toggle_all(Qt.CheckState.Unchecked)

    @staticmethod
    def _focus_cancel_on_box(dlg):
        """确认弹窗默认停在取消按钮，防误敲回车。"""
        cb = getattr(dlg, "cancelButton", None)
        yb = getattr(dlg, "yesButton", None)
        if cb is not None and hasattr(cb, "setDefault"):
            cb.setDefault(True)
            cb.setFocus()
        if yb is not None and hasattr(yb, "setDefault"):
            yb.setDefault(False)

    def _on_batch_resolve(self):
        """批量标记已解决，只改 resolved 字段。"""
        ids = self._checked_ids()
        if not ids:
            return
        if self._controller.is_running("_batch_worker"):
            return
        backup = {write_ref(self._rec_by_id[i]): self._rec_by_id[i].get("resolved") or "否" for i in ids}
        dlg = MessageBox("批量标记已解决",
                         f"确定将本页选中的 {len(ids)} 条记录标记为已解决？\n"
                         "完成后 8 秒内可在提示条上撤销\n"
                         "若当前筛选为未解决，完成后这些记录将从本列表移除。",
                         self.window())
        self._focus_cancel_on_box(dlg)
        if not dlg.exec():
            return
        self._resolve_backup = backup
        self._controller.batch_mutate(
            "batch_resolve", aftersale_db.mark_resolved_batch, list(backup))

    def _on_batch_delete(self):
        """批量删除，确认后按 id 删除。"""
        ids = [write_ref(self._rec_by_id[i]) for i in self._checked_ids()]
        if not ids:
            return
        if self._controller.is_running("_batch_worker"):
            return
        dlg = MessageBox("批量删除",
                         f"确定删除选中的 {len(ids)} 条售后记录？\n删除后不可恢复",
                         self.window())
        self._focus_cancel_on_box(dlg)
        if not dlg.exec():
            return
        self._controller.batch_mutate(
            "batch_delete", aftersale_db.delete_records, ids)

    # 列排序

    def _col_key(self, col: int):
        """逻辑列号 → TABLE_COLUMNS 的数据键；勾选列/越界返回 None。"""
        return qs.col_key(col, TABLE_COLUMNS, _COL_CHECK)

    def _rec_at_row(self, row: int):
        """可视行号 → 记录：以勾选列 id 锚反查，不依赖 _rows 下标。"""
        if row < 0 or row >= self._table.rowCount():
            return None
        it = self._table.item(row, _COL_CHECK)
        rid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        return self._rec_by_id.get(rid) if rid is not None else None

    def _sort_key(self) -> str:
        """当前排序对外的数据键；未排序为空串，由 DB 回退 id DESC。"""
        return self._col_key(self._sort_col) if self._sort_col >= 0 else ""

    def _sort_order(self) -> str:
        """当前排序方向，与 _build_order 的 asc/desc 约定一致。"""
        return "asc" if self._sort_asc else "desc"

    def _on_click_header(self, col: int):
        """表头点击：首点升序、再点降序；排序交给服务端跨页生效。操作列与勾选列没有可排序的字段，点击直接忽略，避免指示器显示已排序而数据实际按 id 回退。"""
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
        # 排序只改变顺序不改变各分组统计，概览缓存可直接复用免 SUM 聚合
        self._request_light_load()

    # 行内快捷操作

    def _quick_resolve(self, row: int):
        """一键标记已解决。"""
        rec = self._rec_at_row(row)
        if rec is not None:
            self._quick_resolve_rec(rec)

    def _quick_resolve_rec(self, rec: dict):
        """一键标记已解决：最小化更新，3 步变 1 步。按记录引用定位——S2 排序移动整行后行号会失效，按引用/id 不受影响。"""
        if not rec or not rec.get("id"):
            return
        if self._controller.is_running("_batch_worker"):
            return
        self._resolve_backup = {
            write_ref(rec): rec.get("resolved") or "否"}
        self._controller.batch_mutate(
            "quick_resolve", aftersale_db.mark_resolved_batch,
            [write_ref(rec)])

    def _update_pager(self):
        """按总条数刷新页码文案与翻页按钮状态。顺手把页码夹回有效范围：删除或筛选后总数变小，停在越界页时必须回到最后一页，否则用户看到的是空白表格。"""
        pages = qs.pages_of(self._total, self._page_size)
        self._page_no = min(self._page_no, pages)
        self._lbl_page.setText(
            qs.pager_text(self._page_no, self._total, self._page_size))
        # 跳页框 placeholder 保持简短「跳页」，不与左侧「当前页 / 总页数」重复显示
        if hasattr(self, "_page_jump_edit") and not self._page_jump_edit.text():
            self._page_jump_edit.setPlaceholderText("跳页")
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < pages)
        if hasattr(self, "_page_size_combo") and self._page_size_combo.currentData() != self._page_size:
            self._page_size_combo.blockSignals(True)
            idx = self._page_size_combo.findData(self._page_size)
            if idx >= 0:
                self._page_size_combo.setCurrentIndex(idx)
            self._page_size_combo.blockSignals(False)
        # 页脚条数必须等于列表真实筛选总数 self._total，与页码分母一致；不写 stats["total"]
        self._refresh_stats_count_label(force=True)
        self._lbl_stats.setToolTip("当前筛选条件下的记录总数（与右侧分页范围一致）")

    # 列显隐

    def _column_index_map(self) -> dict:
        """数据 key → 表格逻辑列号。"""
        return {key: _COL_CHECK + 1 + i for i, (key, _h, _w) in enumerate(TABLE_COLUMNS)}

    def _apply_column_visibility(self):
        """按配置应用各列显隐。"""
        try:
            hidden = set(aftersale_db.load_hidden_table_columns() or [])
        except Exception:
            hidden = {"problem", "response_time"}
        idx_map = self._column_index_map()
        for key, col in idx_map.items():
            self._table.setColumnHidden(col, key in hidden)
        self._refresh_columns_button_state()

    def _save_column_visibility(self):
        """把当前隐藏的列持久化，失败只降级为本次会话有效。"""
        hidden_keys = [key for key, col in self._column_index_map().items()
                       if self._table.isColumnHidden(col)]
        try:
            aftersale_db.save_hidden_table_columns(hidden_keys)
        except Exception:
            pass

    def _hidden_column_count(self) -> int:
        """当前被隐藏的数据列数量。"""
        return sum(1 for col in self._column_index_map().values()
                   if self._table.isColumnHidden(col))

    def _update_columns_tooltip_text(self, hidden_count=None):
        """按隐藏列数刷新列设置按钮的 tooltip 与无障碍名称。"""
        btn = getattr(self, "_btn_columns", None)
        if btn is None:
            # __init__ 早期 _apply_column_visibility 先于 _btn_columns 创建
            return
        if hidden_count is None:
            hidden_count = self._hidden_column_count()
        tip = (f"设置表格显示列（当前隐藏 {hidden_count} 列，也可右键表头）"
               if hidden_count > 0
               else "设置表格显示列（当前全部显示，也可右键表头）")
        btn.setToolTip(tip)
        btn.setAccessibleName(tip)

    def _refresh_columns_button_state(self):
        """同步按钮提示，并在列设置菜单打开时同步其勾选与可用状态。"""
        self._update_columns_tooltip_text()
        ref = getattr(self, "_column_menu_ref", None)
        menu = ref() if ref is not None else None
        if menu is not None:
            try:
                menu.refresh_states()
            except RuntimeError:
                # C++ 菜单已销毁但弱引用尚未清掉时直接丢弃引用
                self._column_menu_ref = None

    def _open_column_menu_from_button(self, _checked=False):
        """底部列设置按钮点击：在按钮上方弹出列菜单并限制在主窗口内。"""
        btn = self._btn_columns
        return self._popup_column_menu(
            btn.mapToGlobal(btn.rect().topLeft()), from_button=True)

    def _open_column_menu(self, pos):
        """表头右键入口：pos 为表头局部坐标，换算为全局屏幕坐标。"""
        gp = self._table.horizontalHeader().mapToGlobal(QPoint(pos))
        self._popup_column_menu(gp)

    def _build_column_menu(self):
        """构建列显示设置菜单但不 exec，便于单测直接驱动交互与状态。"""
        menu = _ColumnSettingsMenu(self, parent=self)
        idx_map = self._column_index_map()
        key_actions = {}
        for key, label_text, _w in TABLE_COLUMNS:
            col = idx_map[key]
            act = Action(label_text, menu)
            act.setCheckable(True)
            act.setChecked(not self._table.isColumnHidden(col))
            act.triggered.connect(
                lambda checked, k=key: self._on_column_action(k, checked))
            menu.addAction(act)
            key_actions[key] = act
        menu.addSeparator()
        act_all = Action("显示全部列", menu)
        act_all.triggered.connect(self._show_all_columns)
        menu.addAction(act_all)
        act_default = Action("恢复默认紧凑列", menu)
        act_default.triggered.connect(self._reset_default_columns)
        menu.addAction(act_default)
        menu.bind_column_actions(key_actions, act_all, act_default)
        menu.focus_first_column()
        # 弱引用 + 关闭时清理：页面不反向持有已关闭弹窗，也不形成强引用环
        self_ref = weakref.ref(self)
        menu_ref = weakref.ref(menu)

        def _clear_open_ref():
            owner = self_ref()
            if owner is not None and owner._column_menu_ref is not None:
                if owner._column_menu_ref() is menu_ref():
                    owner._column_menu_ref = None

        menu.closedSignal.connect(_clear_open_ref)
        self._column_menu_ref = menu_ref
        return menu

    def _column_menu_safe_rect(self) -> QRect:
        """主窗口在屏幕上的可视矩形内缩 8px 的安全区，列菜单必须完整落在其中。"""
        host = self.window()
        host_rect = QRect(host.mapToGlobal(host.rect().topLeft()),
                          host.rect().size())
        return host_rect.adjusted(8, 8, -8, -8)

    def _fit_column_menu_size(self, menu, safe_rect: QRect):
        """在菜单高度/宽度超出宿主安全区时收缩菜单尺寸，内部列表改为滚动。"""
        if safe_rect.width() < 60 or safe_rect.height() < 60:
            return
        # RoundMenu 最小宽 220；宿主安全区比它还窄时同步收 view 宽度防越界
        max_view_w = max(40, safe_rect.width() - 28)
        if menu.view.minimumWidth() > max_view_w:
            menu.view.setMinimumWidth(max_view_w)
        menu.view.adjustSize()
        menu.adjustSize()
        if menu.width() > safe_rect.width():
            menu.view.setFixedWidth(max_view_w)
            menu.adjustSize()
        # qfw setMaxVisibleItems 通过 view 固定高度限制可见行数，超出部分滚轮滚动
        if menu.height() > safe_rect.height():
            max_n = max(1, (safe_rect.height() - 46) // 32)
            menu.setMaxVisibleItems(max_n)
            if menu.height() > safe_rect.height():
                # 极端矮窗口兜底：直接限制 view 视口高度，菜单总高不越安全区
                max_vh = max(24, safe_rect.height() - 34)
                menu.view.setFixedHeight(max_vh)
                menu.adjustSize()

    def _calc_column_menu_top_left(self, menu, anchor_global_pos=None,
                                  from_button=False) -> QPoint:
        """计算列菜单左上角全局坐标：按钮触发向上弹，表头右键按空间选向并夹取进主窗口。anchor_global_pos：from_button 时取按钮左上角，否则为表头右键的全局鼠标位置。"""
        safe = self._column_menu_safe_rect()
        self._fit_column_menu_size(menu, safe)
        menu_w, menu_h = menu.width(), menu.height()
        if from_button:
            btn = getattr(self, "_btn_columns", None)
            if btn is not None:
                btn_tl = btn.mapToGlobal(QPoint(0, 0))
            else:
                btn_tl = anchor_global_pos if anchor_global_pos is not None else QPoint(0, 0)
            # 菜单底边贴在按钮顶边上方 6px，左缘与按钮左缘对齐
            x = btn_tl.x()
            y = btn_tl.y() - menu_h - 6
        else:
            pos = anchor_global_pos if anchor_global_pos is not None else QPoint(0, 0)
            # 默认在右键点下方展开；下方安全区放不下时向上展开
            x = pos.x()
            y = pos.y() - 4
            if y + menu_h - 1 > safe.bottom():
                y = pos.y() - menu_h + 4
        # 统一把菜单矩形完整平移夹取进内缩 8px 的宿主安全区
        x = max(safe.left(), min(x, safe.right() - menu_w + 1))
        y = max(safe.top(), min(y, safe.bottom() - menu_h + 1))
        return QPoint(x, y)

    def _popup_column_menu(self, global_pos, from_button=False):
        """弹出列显隐菜单：无动画 exec 后立即精确 move 到主窗口安全区内坐标。"""
        old_ref = getattr(self, "_column_menu_ref", None)
        old_menu = old_ref() if old_ref is not None else None
        if old_menu is not None:
            try:
                if old_menu.isVisible():
                    old_menu.close()
            except RuntimeError:
                pass
        menu = self._build_column_menu()
        menu.focus_first_column()
        top_left = self._calc_column_menu_top_left(
            menu, global_pos, from_button=from_button)
        # DROP_DOWN 动画与 _endPosition 都按屏幕边缘摆位，必须用 NONE 关闭动画；Python 子类实例的 .exec 会被 shiboken 解析成 C++ QMenu.exec，显式走 RoundMenu.exec
        RoundMenu.exec(menu, top_left, ani=False, aniType=MenuAnimationType.NONE)
        # show 后布局/尺寸可能微调，重新夹取高度与坐标后再精确落位
        top_left = self._calc_column_menu_top_left(
            menu, global_pos, from_button=from_button)
        menu.move(top_left)
        return menu

    def _on_column_action(self, key: str, checked: bool):
        col = self._column_index_map().get(key)
        if col is not None:
            self._table.setColumnHidden(col, not checked)
            self._save_column_visibility()
            self._refresh_columns_button_state()

    def _show_all_columns(self):
        for col in self._column_index_map().values():
            self._table.setColumnHidden(col, False)
        self._save_column_visibility()
        self._refresh_columns_button_state()

    def _reset_default_columns(self):
        try:
            hidden = set(aftersale_db.default_hidden_table_columns())
        except Exception:
            hidden = {"problem", "response_time"}
        idx_map = self._column_index_map()
        for key, col in idx_map.items():
            self._table.setColumnHidden(col, key in hidden)
        self._save_column_visibility()
        self._refresh_columns_button_state()

    def _step_page(self, delta):
        self._page_no = max(1, self._page_no + delta)
        self._request_light_load()

    # 右键菜单与编辑

    def _selected_row(self):
        """取选中行里最靠上的一行，没有选中时返回 -1。右键与快捷键都可能选中多行，而编辑、复制只作用于一条，取首行与资源管理器「右键作用于首个选中项」的习惯一致。"""
        rows = sorted({i.row() for i in self._table.selectedIndexes()})
        if rows and rows[0] < len(self._rows):
            return rows[0]
        return -1

    def _show_context_menu(self, pos):
        """在点击的单元格上弹右键菜单：点在已勾选行且勾选 ≥2 条时给勾选批量菜单，否则按原逻辑选中该行弹单行菜单。"""
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        checked_rows = self._checked_row_indices()
        if len(checked_rows) >= 2 and idx.row() in checked_rows:
            menu = self._build_checked_batch_menu(len(checked_rows))
            menu.exec_(self._table.viewport().mapToGlobal(pos),
                       aniType=_popup_ani_type())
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

    def _build_checked_batch_menu(self, count: int):
        """勾选多行时的右键批量菜单，动作全部复用现有按勾选 id 执行的入口。"""
        menu = RoundMenu(parent=self._table)
        tip = Action(FluentIcon.INFO, f"已选 {count} 条记录", menu)
        tip.setEnabled(False)
        menu.addAction(tip)
        for icon, text, slot in (
                (FluentIcon.COPY, "复制选中内容", self._copy_checked_rows_text),
                (FluentIcon.DOWNLOAD, f"导出选中为 Excel（{count} 条）",
                 self._export_checked_rows),
                (FluentIcon.ACCEPT, f"标记已解决（{count} 条）",
                 self._on_batch_resolve),
                (FluentIcon.DELETE, f"批量删除（{count} 条）",
                 self._on_batch_delete)):
            act = Action(icon, text, menu)
            act.triggered.connect(lambda _=False, s=slot: s())
            menu.addAction(act)
        menu.addSeparator()
        for icon, text, state in (
                (FluentIcon.CHECKBOX, "全选本页", Qt.CheckState.Checked.value),
                (FluentIcon.CANCEL, "取消选择", Qt.CheckState.Unchecked.value)):
            act = Action(icon, text, menu)
            act.triggered.connect(
                lambda _=False, st=state: self._on_toggle_all(st))
            menu.addAction(act)
        return menu

    def _copy_checked_rows_text(self):
        """复制勾选行的可见业务列（跳过勾选列与操作列）。"""
        ops_cols = [_COL_CHECK + 1 + i for i, (k, _h, _w)
                    in enumerate(TABLE_COLUMNS) if k == "ops"]
        skip = [_COL_CHECK] + ops_cols
        n = copy_table_rows_tsv(
            self._table, self._checked_row_indices(), skip_cols=skip)
        if n:
            show_info_bar(f"已复制 {n} 行记录到剪贴板", "success",
                          title="复制", parent=self, duration=2000)

    def _export_checked_rows(self):
        """把勾选记录按 id 反查原始 dict 后导出 Excel。"""
        recs = [self._rec_at_row(r) for r in self._checked_row_indices()]
        recs = [r for r in recs if r]
        if not recs:
            return
        default = f"售后选中_{len(recs)}条_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出选中", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = [t for _k, t in _CHECKED_EXPORT_COLS]
        keys = [k for k, _t in _CHECKED_EXPORT_COLS]
        try:
            n = write_dicts_xlsx(path, header, keys, recs, "售后记录")
        except OSError as e:
            show_info_bar(str(e), "error", title="导出失败",
                          parent=self, duration=4000)
            return
        show_info_bar(
            f"已导出 {n} 条选中记录", "success", title="导出成功",
            parent=self, duration=6000,
            action=("打开所在文件夹", lambda p=path: self._open_export_folder(p)))

    def _on_add(self):
        """工具栏「+」：唤起填写面板。"""
        # 空表单 = 新增模式：复用 EditRecordDialog 的 AftersaleForm。continuous=True：保存成功不关窗、清空问题字段等待下一条，点「完成」才关窗；每条成功经 on_saved 回调实时刷新列表
        dlg = EditRecordDialog({}, self, title="新增售后记录",
                               continuous=True, on_saved=self._load)
        try:
            # bind_candidates 随弹窗关闭自动解绑，finally 里销毁控件释放内存
            dlg.bind_candidates(self._controller.candidates_ready)
            self._controller.fetch_candidates()
            dlg.exec()
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        # 关窗后兜底刷新一次
        self._load()

    def _on_duplicate(self, row: int = -1):
        """复制当前行：去掉几个由系统重算的字段后，原样插入一条新记录。id 必须去掉，否则撞主键；填写时间与周期留给 insert_record 重算，复制出来的记录才算发生在新的一天。"""
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is None:
            return
        rec = dict(rec)
        rec.pop("id", None)
        rec.pop("created_at", None)    # insert_record 自动取当前填写时间
        rec.pop("cycle_start", None)   # 周期按发生时间重新归属
        # 复制新增成功 → 同样记住该发生日期由 _on_mutation_done 的 duplicate 分支落地
        self._dup_occurred = str(rec.get("occurred_at") or "")
        self._controller.mutate("duplicate", aftersale_db.insert_record, rec)

    def _on_edit(self, row: int = -1):
        """编辑按行号入口：双击/右键菜单/选中行。"""
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is not None:
            self._on_edit_rec(rec)

    def _on_edit_rec(self, rec: dict):
        """编辑按记录引用入口：行内按钮回调，排序后行号失效不影响定位。"""
        if not rec:
            return
        rec = dict(rec)
        dlg = EditRecordDialog(rec, self)
        collected = None
        try:
            dlg.bind_candidates(self._controller.candidates_ready)
            self._controller.fetch_candidates()
            if dlg.exec() and getattr(dlg, "collected", None):
                # 先拷出 dict 到局部变量，finally 销毁弹窗后再发更新
                collected = dict(dlg.collected)
        finally:
            dlg.setParent(None)
            dlg.deleteLater()
        if collected:
            collected["id"] = rec.get("id")
            if "record_uuid" in rec:
                collected["record_uuid"] = rec["record_uuid"]
            collected["created_at"] = rec.get("created_at")  # 保留原填写时间
            self._run_update(collected)

    def _run_update(self, record):
        """把编辑后的记录交给后台更新，提示与重查由完成信号统一处理。不在页面里直接调数据库，是为了和其他写操作共用同一条「完成后提示并重查」的链路。"""
        self._controller.mutate("update", aftersale_db.update_record, record)

    def _on_delete(self, row: int = -1):
        """删除按行号入口：右键菜单/选中行。"""
        if row < 0:
            row = self._selected_row()
        rec = self._rec_at_row(row)
        if rec is not None:
            self._on_delete_rec(rec)

    def _on_delete_rec(self, rec: dict):
        """删除按记录引用入口：行内按钮回调，排序后行号失效不影响定位。"""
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
                                write_ref(rec))

    # 导出 / 导入

    def _on_export(self):
        """导出当前筛选结果：先让用户定路径，再交给后台写 xlsx。导出期间锁按钮防重复提交，进度与取消紧邻按钮显示；导出范围是全部筛选结果而不是当前页，所以默认文件名里不带页码。"""
        if self._controller.is_running("_export_worker"):
            return
        # 查询未回落时 _total 还是上一轮筛选的数：既不能据此误拦，也不能放行空导出
        if self._loading or self._controller.is_running("_query_worker"):
            return
        if self._total <= 0:
            # 空结果在选路径前拦住：不用仅表头的空簿覆盖用户上一份好导出；失败态与真空态分开提示，出口与表格上方错误条同因同路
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
        if self._external_filters:
            f = dict(f, extra=dict(self._external_filters))
        if self._forced_cycle_start:
            f["cycle_start"] = self._forced_cycle_start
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
        """导出成功：恢复按钮，条数留在按钮旁，提示条保留定位文件的动作。count=0 只会出现在查询结果与落盘之间数据被别处删除的竞态兜底：文件确实已写成仅含表头，只能如实说明，不能谎称「未生成文件」。"""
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
        """导出失败：恢复按钮并原样展示原因：不吞异常文本：写文件失败的原因只能靠原文区分，统一翻成「导出失败」等于没给信息。"""
        self._btn_export.setEnabled(True)
        self._export_feedback.finish("导出失败", kind="danger")
        self._export_path = ""
        self._btn_export.setToolTip(f"上次导出失败：{msg}")
        show_info_bar(msg, "error", title="导出失败", parent=self, duration=8000,
                      action=("重试导出", self._on_export))

    def _on_import(self):
        """选好文件后先解析、弹预览，用户确认才写库。拆成解析与提交两步，是因为历史表格的列名和系统字段不一定对得上，直接入库会把错列数据写进正式表，事后回滚很麻烦。"""
        if self._controller.is_running("_import_worker"):
            return
        path, _sel = QFileDialog.getOpenFileName(
            self, "选择售后汇总 Excel", "", "Excel 文件 (*.xlsx)")
        if not path:
            return
        # 第一步：后台解析，成功后弹预览确认给出行级计数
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
        """解析完成：先把写入、跳过、错误计数交给预览让用户核对。按钮在这里先解锁、提交前再锁上：预览是模态的，它弹着时不需要防连点，否则取消一次就得等下次才能再点。旧控制器只回二元组，此时无跳过与错误明细，按零处理以保持调用兼容。"""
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
        """导入完成：恢复按钮、提示条数，并重拉周期选项。新导入的记录可能落在下拉里还没有的周期上，不刷新周期就筛不到它们。"""
        self._btn_import.setEnabled(True)
        self._import_feedback.finish(f"{count} 条")
        self._preview_path = ""
        show_info_bar(f"已导入 {count} 条历史记录", "success",
                      title="导入成功", parent=self, duration=3000)
        self._cycles_loaded = False
        self._load_cycles_then_data()

    def _on_import_error(self, msg):
        """导入失败：恢复按钮并展示后台给出的原因。解析失败与写库失败都会走到这里，具体是哪种看消息内容，所以不再加统一前缀。"""
        self._btn_import.setEnabled(True)
        self._import_feedback.finish("导入失败")
        self._preview_path = ""
        show_info_bar(msg, "error", title="导入失败", parent=self, duration=4000)
