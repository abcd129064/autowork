# -*- coding: utf-8 -*-
"""install_page 模块：安装清单页。"""

import math
import logging
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QHeaderView, QAbstractItemView, QTableWidgetItem, QFileDialog)
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton, ToolButton,
    FluentIcon, ComboBox, RoundMenu, Action, CheckBox,
    TransparentDropDownPushButton)

from core.flow_widgets import make_flow_toolbar
from core.perf import apply_table_smooth_mode
from core.utils import show_info_bar
from workers.table_worker import TableFetchWorker, SnookerOmFetchWorker
from database import table_db
from windows.batch_select import RowBatchController

from windows.management.common import *  # noqa: F401,F403

logger = logging.getLogger(__name__)

# 页面列定义：(行数据键, 标题, 列宽)
# 人工样例 7 列中的「销售-归属/销售-催款」同源 sales，页面合并为一列「销售」展示，导出时由 export_install_xlsx 拆回两列；「销售转移」为 xqzg status/ 接口增量字段
INSTALL_COLUMNS = [
    ("roomName", "球房名字", 200),
    ("roomAddress", "球房地址", 380),
    ("room_count", "本月安装数量", 100),
    ("name", "球桌编号", 90),
    ("createTime", "安装时间", 110),
    ("sales", "销售", 130),
    ("sales_transfer", "销售转移", 150),
]

_MONTH_ALL = "全部月份"
_SALES_ALL = "全部销售"


def _fetch_install_options() -> tuple:
    """月份/销售候选合并取数。"""
    return table_db.install_month_options(), table_db.install_sales_options()


class InstallPage(QWidget):
    """安装清单页：每个台子/球桌的安装时间列表。"""

    def __init__(self, parent=None):
        """建页、装 UI、先读本地库再异步补候选。构造期间不碰网络：_load_local 走的是本地 SQLite 分页查询，候选与同步都是后台 Worker，页面能立刻显示骨架而不是白屏等接口。"""
        # 先把运行字段和尺寸间距收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self._page_no = 1
        self._page_size = 50
        self._total = 0
        self._current_rows = []
        self._worker = None           # API 同步拉取
        self._save_worker = None      # 同步结果落库
        self._query_worker = None     # 分页查询
        self._export_worker = None    # 导出
        self._meta_worker = None      # 数据时间元信息
        self._options_worker = None   # 月份/销售候选
        # Worker 必须挂在 self 上：QThread 被局部变量释放会析构仍在跑的线程，打印 "QThread: Destroyed while thread is still running" 并可能崩进程
        self._xqzg_sync_worker = None  # xqzg 实时行
        # 过滤口径与球桌管理对齐；差异：手动版本/退单设备默认包含内部测试球房默认排除
        self._show_test = False
        self._show_manual = True
        self._show_tuidan = True
        # 搜索防抖：停止输入 300ms 后才查库
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_search)
        self._init_ui()
        self._load_local()
        self._refresh_options_async()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置刷新本页表格。设置页改完开关后对已建页面逐个调用；本页不重查数据，只重设滚动参数，改设置不会让表格闪一下重新加载。"""
        apply_table_smooth_mode(self._table, panel="management")

    # UI

    def _init_ui(self):
        """搭工具栏 / 表格 / 分页栏三段式布局。三段都直接挂在 root 上，表格 stretch=1 吃掉剩余高度：窗口缩放时只有表格变高，工具栏与分页栏保持原高度，避免按钮被拉成细条。"""
        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(8)

        # 工具栏统一流式范式：窄窗自动换行、折行超上限滚动
        # 搜索框固定 300px：流式布局按 sizeHint 排布，不固定会按最长候选撑宽
        toolbar_scroll, toolbar_widget, toolbar = make_flow_toolbar(self)
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText(
            "搜索")
        self._search_edit.setFixedWidth(300)
        self._search_edit.textChanged.connect(self._on_search_input)
        toolbar.addWidget(self._search_edit)

        # 两个下拉的第一项固定是「全部 X」：空字符串在这里既当哨兵又当查询条件，新增候选时永远插在它后面，不用同步维护索引
        self._month_combo = ComboBox(self)
        self._month_combo.addItem(_MONTH_ALL)
        self._month_combo.currentTextChanged.connect(self._on_month_changed)
        self._month_combo.setToolTip("按安装月份筛选")
        toolbar.addWidget(self._month_combo)

        # 连续完成界面控件以及业务方法调用，每一步都在为下一句做铺垫
        self._sales_combo = ComboBox(self)
        self._sales_combo.addItem(_SALES_ALL)
        self._sales_combo.currentTextChanged.connect(self._on_sales_changed)
        self._sales_combo.setToolTip("按销售筛选")
        toolbar.addWidget(self._sales_combo)

        # 这一段连着处理界面控件和显示文案，前后顺序接起来看更清楚
        self._btn_export = PushButton(FluentIcon.DOWNLOAD, "导出 Excel", self)
        self._btn_export.setToolTip("按当前筛选导出 xlsx")
        self._btn_export.clicked.connect(self._export_xlsx)
        toolbar.addWidget(self._btn_export)

        self._payment_btn = PushButton(FluentIcon.MARKET, "设备收款", self)
        self._payment_btn.clicked.connect(self._show_payments)
        toolbar.addWidget(self._payment_btn)

        # 筛选按钮用 TransparentDropDownPushButton 而不是普通按钮 + 弹窗：
        # 下拉菜单贴着按钮展开，勾选后菜单不关闭，可以连续改三个开关

        # 先把界面控件准备好，再接着处理样式外观，几步连着做完
        self._filter_btn = TransparentDropDownPushButton("筛选", self)
        self._filter_btn.setIcon(FluentIcon.FILTER.qicon())
        self._build_filter_menu()
        toolbar.addWidget(self._filter_btn)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        self._refresh_btn = PushButton(FluentIcon.SYNC, "同步数据", self)
        self._refresh_btn.setToolTip(
            "从服务器拉取全量球桌数据")
        self._refresh_btn.clicked.connect(self._sync_from_api)
        toolbar.addWidget(self._refresh_btn)
        root.addWidget(toolbar_scroll)

        # 表格 --- 平滑滚动按「管理面板」这一档生效：与球桌管理页共用同一份
        # 设置，否则两页在同一窗口里滚动手感不一致
        self._table = TableWidget(self)
        apply_table_smooth_mode(self._table, panel="management")
        self._table.setColumnCount(len(INSTALL_COLUMNS))
        self._table.setHorizontalHeaderLabels([c[1] for c in INSTALL_COLUMNS])
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectItems)
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
        # 自定义 delegate 只允许「选中 + 复制」，双击不会把单元格改成编辑态：
        # 台账是只读视图，任何就地编辑都不会落库，放开只会误导用户
        self._table.setItemDelegate(_ReadOnlySelectDelegate(self._table))
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_FIXED_ROW_HEIGHT)
        self._table.setAlternatingRowColors(True)
        # 关闭自动换行：长地址省略号截断 + tooltip 展示全文
        self._table.setWordWrap(False)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_copy_menu)
        sc_copy = QShortcut(QKeySequence.StandardKey.Copy, self._table)
        sc_copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_copy.activated.connect(lambda: _copy_table_selection(self._table))

        # 下面几步连续调用方法把这段流程走完，顺序有先后
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for i, (_, _, w) in enumerate(INSTALL_COLUMNS):
            self._table.setColumnWidth(i, w)
        root.addWidget(self._table, 1)

        # 分页栏 --- 「正在加载中」是初始文案，首查完成后由 _update_pager 换成
        # 「共 N 台」；留空会让窗口在首查返回前显示一个没有任何反馈的空表
        pager = QHBoxLayout()
        pager.setSpacing(4)
        self._lbl_info = QLabel("正在加载中，请稍等", self)
        pager.addWidget(self._lbl_info)
        pager.addStretch(1)
        pager.addWidget(QLabel("每页:", self))
        self._size_combo = ComboBox(self)
        # 填初值时屏蔽信号：addItems/setCurrentText 会各发一次 currentTextChanged，不屏蔽就会在 UI 还没搭完时触发两次查询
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

        self._batch_ctl = RowBatchController(
            self, self._table, columns=INSTALL_COLUMNS,
            sheet_title="安装清单", export_prefix="安装清单选中",
            primary_copy=("names", "复制桌号", "复制桌号", "name", False),
            extra_copy=(("room_name", "复制球房名", "roomName", True),),
            base_count_fn=lambda: (f"共 {self._total} 台", []),
            count_label=self._lbl_info,
            rows_provider=lambda: self._current_rows,
        )

    def _show_payments(self):
        # 主窗口和弹出的运维面板共用一级收款页，独立运行的运维程序才需要另开窗口。
        open_payments = getattr(self.window(), "open_payments", None)
        if callable(open_payments):
            open_payments()
            return

        from windows.management.payment_page import PaymentWindow
        if not hasattr(self, "_payment_window"):
            self._payment_window = PaymentWindow(self)
        self._payment_window.showNormal()
        self._payment_window.raise_()
        self._payment_window.activateWindow()

    def _build_filter_menu(self):
        """筛选下拉菜单：公司测试/手动版本/退单设备三类数据显隐开关。"""
        # 三个默认值刻意不对称：公司测试默认关，手动版本/退单设备默认开
        menu = RoundMenu("筛选", self)
        self._test_cb = CheckBox("公司测试", self)
        self._test_cb.setChecked(self._show_test)
        self._test_cb.setFixedSize(
            max(self._test_cb.sizeHint().width() + 30, 120), 36)
        self._test_cb.setToolTip("显示内部测试球房")
        self._test_cb.checkStateChanged.connect(self._toggle_test_data)
        menu.addWidget(self._test_cb, selectable=False)
        self._manual_cb = CheckBox("手动版本", self)
        self._manual_cb.setChecked(self._show_manual)
        self._manual_cb.setFixedSize(
            max(self._manual_cb.sizeHint().width() + 30, 120), 36)
        self._manual_cb.setToolTip("显示手动版本设备（tableType=2）；"
                                   "安装台账默认包含")
        self._manual_cb.checkStateChanged.connect(self._toggle_manual_data)
        menu.addWidget(self._manual_cb, selectable=False)
        self._tuidan_cb = CheckBox("退单设备", self)
        self._tuidan_cb.setChecked(self._show_tuidan)
        self._tuidan_cb.setFixedSize(
            max(self._tuidan_cb.sizeHint().width() + 30, 120), 36)
        self._tuidan_cb.setToolTip("显示退单设备 接口 status=2；"
                                   "安装台账默认包含")
        self._tuidan_cb.checkStateChanged.connect(self._toggle_tuidan_data)
        menu.addWidget(self._tuidan_cb, selectable=False)
        _patch_menu_animation(menu)
        self._filter_btn.setMenu(menu)

    # 数据加载

    def _current_ym(self) -> str:
        """当前月份筛选值；「全部月份」归一成空串，交给 SQL 当"不过滤"。"""
        text = self._month_combo.currentText()
        return "" if text == _MONTH_ALL else text

    def _current_sales(self) -> str:
        """当前销售筛选值；「全部销售」归一成空串。"""
        text = self._sales_combo.currentText()
        return "" if text == _SALES_ALL else text

    def _load_local(self):
        """异步分页查询本地数据库，快速切换时取消前一个 Worker。Worker 的 error 信号必须接：查询抛异常时若不接，Qt 只会在控制台打一行 traceback，界面停在旧数据上且没有任何提示。"""
        # 先断信号再置空引用：requestInterruption 只是置标志位，旧 Worker 还可能跑完并 emit result_ready，不断开就会用旧筛选的结果覆盖新表格
        if self._query_worker and self._query_worker.isRunning():
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._query_worker.requestInterruption()
            self._query_worker.disconnect(self)
        # 把信号回调和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._query_worker = _DBQueryWorker(
            table_db.query_install_page,
            self._page_no, self._page_size,
            self._search_edit.text().strip(),
            self._current_ym(), self._current_sales(),
            self._show_test, self._show_manual, self._show_tuidan)
        self._query_worker.result_ready.connect(self._on_query_finished)
        self._query_worker.error.connect(
            lambda msg: show_info_bar(str(msg).split(chr(10))[0], "error",
                                      title="查询失败", parent=self,
                                      duration=4000))
        self._query_worker.start()

    def _on_query_finished(self, result):
        """查询完成回调：更新表格与分页，顺带取数据时间。"""
        # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
        total, rows = result
        self._total = total
        self._populate(rows)
        self._update_pager()
        # 数据时间单独发一次查询：get_meta 读的是另一张元信息表，和分页结果没有事务关系；失败静默，只让状态栏停在旧值
        self._meta_worker = _DBQueryWorker(table_db.get_meta)
        self._meta_worker.result_ready.connect(self._on_time_meta)
        self._meta_worker.error.connect(self._on_meta_time_error)
        self._meta_worker.start()

    def _on_meta_time_error(self, msg):
        """同步时间查询失败：落日志并在数据时间位置给失败反馈，不再静默留白。"""
        logger.warning("安装清单数据时间查询失败: %s", msg)
        if hasattr(self, "_lbl_time"):
            self._lbl_time.setText("数据时间获取失败")

    def _on_time_meta(self, result):
        """同步时间元数据到手：状态栏展示数据时间。没有同步时间时显示「未同步」而不是留空：空白分不清"没同步过"和"还在加载"，用户会反复点同步按钮。"""
        # 这一段连着处理中间变量计算和显示文案，前后顺序接起来看更清楚
        _db_total, sync_time = result
        self._lbl_time.setText(f"数据时间: {sync_time}" if sync_time else "未同步")

    def _populate(self, rows):
        """填充表格。先 setRowCount(0) 再 setRowCount(len(rows)) 不是多余：直接改小行数时 Qt 会复用旧 item，残留的 tooltip/对齐会串到新数据上。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._current_rows = list(rows or [])
        self._table.setRowCount(0)
        self._table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            for c, (key, _title, _w) in enumerate(INSTALL_COLUMNS):
                v = item.get(key)
                # 接口时间带时分秒，台账只需要日期；截断只影响显示，tooltip 仍给全量值，需要精确时间时不会丢信息
                if key == "createTime":
                    text = str(v or "")[:10]
                elif key == "room_count":
                    text = str(int(v or 0))
                else:
                    text = str(v or "")
                cell = QTableWidgetItem(text)
                if key in ("room_count", "name", "createTime"):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                # 先把显示文案准备好，再接着处理业务方法调用，几步连着做完
                cell.setToolTip(str(v or ""))
                self._table.setItem(r, c, cell)
        self._batch_ctl.after_populate()

    def _update_pager(self):
        """刷新分页栏。"""
        # 末页保护：删数据/改筛选后总数可能变小，当前页会越过末页；钳制到末页而不是回到第一页，用户不会因为"当前页空了"被弹回开头
        total_pages = max(1, math.ceil(self._total / self._page_size))
        self._page_no = min(self._page_no, total_pages)
        self._lbl_page.setText(f"{self._page_no}/{total_pages}")
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < total_pages)
        self._batch_ctl.refresh_count_label(force=True)

    # 月份/销售候选

    def _refresh_options_async(self):
        """异步刷新月份/销售下拉候选。同步完成后必须重跑一次：新落库的月份/销售不该等到下次进页面才出现在下拉里。"""
        if self._options_worker and self._options_worker.isRunning():
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._options_worker.requestInterruption()
            self._options_worker.disconnect(self)
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._options_worker = _DBQueryWorker(_fetch_install_options)
        self._options_worker.result_ready.connect(self._on_options_ready)
        self._options_worker.error.connect(self._on_options_error)
        self._options_worker.start()

    def _on_options_error(self, msg):
        """候选加载失败保留现有下拉选项并落日志，避免把加载失败伪装成无候选。"""
        logger.warning("安装清单月份/销售候选加载失败: %s", msg)

    def _on_options_ready(self, result):
        """候选到货：分别重建两个下拉，各自保留当前选中项。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        months, sales_opts = result
        self._rebuild_combo(self._month_combo, _MONTH_ALL, months)
        self._rebuild_combo(self._sales_combo, _SALES_ALL, sales_opts)

    @staticmethod
    def _rebuild_combo(combo, all_text, items):
        """重建下拉项并保持当前选择。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        current = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(all_text)
        combo.addItems(items)
        # 当前值仍在新候选里才恢复，否则停在「全部 X」：qfluentwidgets 会把文本留在框里而选中态为空，导致 currentText() 与实际筛选条件不一致
        if current and combo.findText(current) >= 0:
            combo.setCurrentText(current)
        combo.blockSignals(False)

    # 交互

    def _on_search_input(self, _text):
        """搜索输入防抖：300ms 静默后才触发查询。每敲一个字就查库会让 LIKE 全表扫描排队，输入体验直接变成卡顿；300ms 足够覆盖正常打字间隔，又不会让人觉得"搜了没反应"。"""
        self._search_timer.start()

    def _do_search(self):
        """防抖计时器到点：回到第一页查库。筛选条件变了必须回第一页——留在第 3 页而新结果只有 1 页时，用户会看到一张空表，误以为"搜不到"。"""
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._page_no = 1
        self._load_local()

    def _on_month_changed(self, _text):
        """月份下标变化即重查；下拉是单击选择，无需防抖。"""
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._page_no = 1
        self._load_local()

    def _on_sales_changed(self, _text):
        """销售筛选变化即重查。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._page_no = 1
        self._load_local()

    def _on_page_size_changed(self, text):
        """每页条数变化：解析失败直接忽略，保留旧页大小。下拉项是硬编码的数字字符串，正常不会失败；但 Qt 在某些样式下会发出空串，int("") 抛 ValueError，不吞掉会打断信号链。"""
        try:
            self._page_size = int(text)
        except ValueError:
            return
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._page_no = 1
        self._load_local()

    def _on_prev_page(self):
        """上一页。按钮在首页本就禁用，这里再判一次是防键盘/程序化触发。"""
        if self._page_no > 1:
            # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
            self._page_no -= 1
            self._load_local()

    def _on_next_page(self):
        """下一页。上限用 ceil 现算而不是缓存 total_pages：同步后总数会变，缓存值会让最后一页翻不过去或翻出界。"""
        if self._page_no < max(1, math.ceil(self._total / self._page_size)):
            # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
            self._page_no += 1
            self._load_local()

    def _toggle_test_data(self, state):
        """「公司测试」数据显隐切换：回到第一页重新查询。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._show_test = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_manual_data(self, state):
        """「手动版本」设备显隐切换：回到第一页重新查询。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._show_manual = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    def _toggle_tuidan_data(self, state):
        """「退单设备」显隐切换：回到第一页重新查询。"""
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._show_tuidan = (state == Qt.CheckState.Checked)
        self._page_no = 1
        self._load_local()

    # 多选与批量操作（与球桌管理同一控制器）

    def _selected_row_indices(self):
        """当前选中行号列表。"""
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
        """单行右键菜单：复制选中格、复制桌号与复制球房名。"""
        menu = RoundMenu(parent=self._table)
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制",
            lambda: _copy_table_selection(self._table))
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制桌号",
            lambda: self._copy_selected_text("names"))
        self._batch_ctl.add_menu_action(
            menu, FluentIcon.COPY, "复制球房名",
            lambda: self._copy_selected_text("room_name"))
        return menu

    # 导出

    def _export_xlsx(self):
        """按当前筛选导出 xlsx。"""
        # 默认文件名复刻人工样例的「球房安装清单 YYYYMM.xlsx」；未选月份时落在当前月，避免默认名里的 ym 为空拼出「球房安装清单.xlsx」
        ym = self._current_ym() or datetime.now().strftime("%Y-%m")
        default = f"球房安装清单{ym.replace('-', '')}.xlsx"
        path, _sel = QFileDialog.getSaveFileName(
            self, "导出安装清单", default, "Excel 文件 (*.xlsx)")
        if not path:
            return
        # 导出是重活，不并发：两个 Worker 同时写同一个路径会互相截断，还会让按钮的启用状态算错
        if self._export_worker and self._export_worker.isRunning():
            show_info_bar("已有导出进行中，请稍候", "warning",
                          title="提示", parent=self, duration=2000)
            return
        # 把信号回调和控件状态放在一起做，处理完的结果直接给后面用
        self._btn_export.setEnabled(False)
        self._export_worker = _DBQueryWorker(
            table_db.export_install_xlsx, path,
            self._search_edit.text().strip(),
            self._current_ym(), self._current_sales(),
            self._show_test, self._show_manual, self._show_tuidan)
        self._export_worker.result_ready.connect(
            lambda count, p=path: self._on_export_done(count, p))
        self._export_worker.error.connect(self._on_export_error)
        self._export_worker.start()

    def _on_export_done(self, count, path):
        """导出成功：恢复按钮并给出「打开所在文件夹」的提示条。"""
        # 这一段连着处理控件状态和业务方法调用，前后顺序接起来看更清楚
        self._btn_export.setEnabled(True)
        _show_export_bar(self, path, count)

    def _on_export_error(self, msg):
        """导出失败：按钮必须恢复，否则一次写盘异常就让导出永久不可用。"""
        # 连续完成控件状态以及日志和用户提示，每一步都在为下一句做铺垫
        self._btn_export.setEnabled(True)
        show_info_bar(str(msg).split(chr(10))[0], "error",
                      title="导出失败", parent=self, duration=4000)

    # 同步球桌管理同款链路，安装数据随球桌同步落地

    def _sync_from_api(self):
        """从服务器拉取全量球桌数据并落库。"""
        # 已在同步则直接返回：TableFetchWorker 一次拉全量球桌，重复点会并发两轮全量请求，还会让 _on_sync_done 触发两次 save_all
        if self._worker and self._worker.isRunning():
            return
        # 先把信号回调准备好，再接着处理控件状态，几步连着做完
        self._refresh_btn.setEnabled(False)
        self._lbl_info.setText("正在从服务器同步...")
        self._worker = TableFetchWorker()
        self._worker.result_ready.connect(self._on_sync_done)
        self._worker.error.connect(self._on_sync_error)
        self._worker.start()

    def _on_sync_done(self, rows):
        """API 同步完成：异步保存到本地数据库。"""
        # 把信号回调和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._save_worker = _DBQueryWorker(table_db.save_all, rows)
        self._save_worker.result_ready.connect(self._on_save_finished)
        self._save_worker.error.connect(self._on_sync_error)
        self._save_worker.start()

    def _on_save_finished(self, count):
        """保存完成：重置页码重查 + 刷新月份/销售候选 + 追加 xqzg 实时行。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._page_no = 1
        self._load_local()
        self._refresh_options_async()
        # 按钮在这里才恢复：_on_sync_done 里保存还没落库，过早恢复会让用户立刻再点一次同步，和正在跑的 save_all 抢同一个库连接
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText(f"同步完成，共 {count} 条")
        self._sync_xqzg_live()

    def _sync_xqzg_live(self):
        """追加拉 xqzg 实时行：sales_transfer 回填数据源。"""
        if self._xqzg_sync_worker and self._xqzg_sync_worker.isRunning():
            return
        # 先把信号回调准备好，再接着处理实例字段赋值，几步连着做完
        self._xqzg_sync_worker = SnookerOmFetchWorker(file_path="")
        self._xqzg_sync_worker.result_ready.connect(self._on_xqzg_live_done)
        self._xqzg_sync_worker.error.connect(
            lambda msg: logger.warning(
                "xqzg 实时行同步失败: %s", msg))
        self._xqzg_sync_worker.start()

    def _on_xqzg_live_done(self, rows):
        """xqzg 实时行拉取完成：异步落库，完成后重查列表展示最新转移信息。"""
        # 空结果不落库：save_xqzg 的 today 参数会写进快照表，用空行跑一次只会白写一次日期戳
        if not rows:
            return
        # 先把信号回调准备好，再接着处理中间变量计算，几步连着做完
        today = datetime.now().strftime("%Y/%m/%d")
        self._save_worker = _DBQueryWorker(table_db.save_xqzg, rows, today)
        self._save_worker.result_ready.connect(lambda _c: self._load_local())
        self._save_worker.error.connect(
            lambda msg: logger.warning("xqzg 实时行落库失败: %s", msg))
        self._save_worker.start()

    def _on_sync_error(self, msg):
        # 这一段连着处理控件状态和显示文案，前后顺序接起来看更清楚
        self._refresh_btn.setEnabled(True)
        self._lbl_info.setText("同步失败")
        show_info_bar(str(msg).split(chr(10))[0], "error",
                      title="同步失败", parent=self, duration=4000)
