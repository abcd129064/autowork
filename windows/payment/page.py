"""逐桌明细、催款球房和已付仍试用的查询与导出。"""
import os
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QStackedLayout,
                               QTableWidgetItem, QToolTip, QVBoxLayout, QWidget)
from qfluentwidgets import (Action, BodyLabel, CaptionLabel, CheckBox, ComboBox, FluentIcon, RoundMenu,
                            PrimaryPushButton, PushButton, SearchLineEdit, ToolButton,
                            isDarkTheme, qconfig, setCustomStyleSheet, themeColor)

from core.design_tokens import UI_V2, text_color, ui_color, ui_qss, with_alpha
from core.flow_widgets import make_flow_toolbar
from core.payment_ledger import CUTOVER, CollectionView, Ledger, export_xlsx, sync_months
from core.payment_year import PaymentYear
from core.perf import apply_table_smooth_mode
from core.record_metrics import format_rate_pct, pager_text, pages_of
from core.table_shortcuts import bind_refresh_shortcut, copy_table_selection
from database.table_db import natural_sort_key
from windows.batch_select import copy_table_rows_tsv
from windows.payment.assignment import ConflictDialog
from windows.payment.annual import (annual_cells, annual_headers, annual_export, annual_reminder,
                                    annual_sort_value, coverage)
from windows.payment.common import (SPACE, SIZE, TABLES, ROOMS, TRIALS, LABELS, PAGE_SIZE_OPTIONS,
                                    DEFAULT_PAGE_SIZE,
                                    COLUMN_WIDTHS, EXTRA_COL_TIPS, STATUS_SORT_ORDER, available_months, current_month,
                                    _match_kind, _state_color_item)
from windows.payment.details import MonthDetailDialog
from windows.payment.dialogs import DeskEditDialog, JumpDialog, PaymentDialog, ReminderDialog
from windows.payment.login import LeaseLogin, PaymentPlaceholder
from windows.payment.room_table import RoomTable
from windows.payment.summary import Summary
from windows.record_widgets import RecordTable


class PaymentPage(QWidget):
    """按逐桌明细、催款球房或试用核对展示同一份收款记录。"""

    periodChanged = Signal(str)

    def __init__(self, hub, view):
        super().__init__(hub)
        self.setObjectName(view)
        # 主窗口和弹出窗口都由 Fluent 宿主绘制底色，子页不再覆盖云母材质。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.view = view
        self.session = hub.session
        self._login_form = None
        self.ledger = Ledger()
        self.annual = None
        self.page = 0
        self.page_size = DEFAULT_PAGE_SIZE
        self.status_index = 0
        self.cards = []
        self.group_rows = []
        self.filtered_rows = []
        self.headers = []
        self._sort_key = ""
        self._sort_desc = False
        # 面板弹出后子页会移到另一扇窗口，每页自己切换骨架和业务内容。
        self.layers = QStackedLayout(self)
        self.placeholder = PaymentPlaceholder(self)
        self.placeholder.retry.clicked.connect(self._login)
        self.layers.addWidget(self.placeholder)
        self.content = QWidget(self)
        self._setup()
        self.layers.addWidget(self.content)
        self._style()
        qconfig.themeChangedFinished.connect(self._style)
        qconfig.themeColorChanged.connect(self._style)
        self.session.changed.connect(self._set_data)
        self.session.status.connect(self._status)
        self.session.access_changed.connect(self._access_changed)
        self._access_changed(self.session.check_access())
        self._set_data(self.session.ledger, self.session.model)
        if self.session.message:
            self._status(self.session.message)

    @property
    def task(self):
        return self.session.task

    def apply_smooth_mode(self):
        apply_table_smooth_mode(self.table, panel="payment")

    def _setup(self):
        root = QVBoxLayout()
        root.setSpacing(SPACE["xs"])
        root.setContentsMargins(SPACE["md"], SPACE["xs"], SPACE["md"], SPACE["sm"])
        # 三个子页的账期固定在左上角，切换视图时保持操作位置一致。
        head = QHBoxLayout()
        head.setSpacing(SPACE["xs"])
        self.heading = QLabel("账期", self)
        head.addWidget(self.heading)
        self.origin = CaptionLabel(self)
        self.origin.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.origin.setWordWrap(True)
        self.period_mode = ComboBox(self)
        self.period_mode.addItems(["按月", "按年"])
        self.period_mode.setFixedWidth(SIZE["button_min_w"])
        self.period_mode.setAccessibleName("账期范围")
        self.period_mode.currentIndexChanged.connect(self._change_mode)
        head.addWidget(self.period_mode)
        self.before = ToolButton(FluentIcon.LEFT_ARROW, self)
        self.before.setToolTip("上月")
        self.month = ComboBox(self)
        self.month.setAccessibleName("账期")
        self.month.setFixedWidth(SIZE["button_min_w"] + SPACE["lg"])
        self.year = ComboBox(self)
        self.year.setAccessibleName("年度")
        self.year.setFixedWidth(self.month.width())
        self.year.hide()
        self.after = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self.after.setToolTip("下月")
        self.before.clicked.connect(lambda: self._move_period(-1))
        self.after.clicked.connect(lambda: self._move_period(1))
        self.month.currentTextChanged.connect(self.set_period)
        self.year.currentTextChanged.connect(self.set_period)
        for widget in (self.before, self.month, self.year, self.after):
            head.addWidget(widget)
        if self.view == TABLES:
            self.wide = CheckBox("全部月份", self)
            self.wide.toggled.connect(self._reset)
            head.addWidget(self.wide)
        head.addWidget(self.origin, 1)
        head.addSpacing(SPACE["xs"])
        self.import_btn = PushButton(FluentIcon.FOLDER, "预填历史", self)
        self.import_btn.clicked.connect(self._choose)
        self.account = ToolButton(FluentIcon.PEOPLE, self)
        self.account.setToolTip("收款账号")
        self.account.setAccessibleName("收款账号")
        self.account.clicked.connect(self._login)
        self.sync = PrimaryPushButton(FluentIcon.SYNC, "同步账单", self)
        self.sync.clicked.connect(self._sync)
        self.stop = PushButton("取消", self)
        self.stop.clicked.connect(self.session.cancel)
        self.stop.hide()
        for widget in (self.import_btn, self.account, self.sync, self.stop):
            head.addWidget(widget)
        root.addLayout(head)

        if self.view == TABLES:
            cards = QHBoxLayout()
            cards.setSpacing(SPACE["sm"])
            for index in range(len(LABELS)):
                card = Summary(index, self)
                card.clicked.connect(lambda _, i=index: self._filter_status(i))
                cards.addWidget(card, 1)
                self.cards.append(card)
            root.addLayout(cards)

        self.filter_bar, _, toolbar = make_flow_toolbar(self)
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setHorizontalSpacing(SPACE["xs"])
        toolbar.setVerticalSpacing(SPACE["xs"])
        self.search = SearchLineEdit(self)
        self.search.setPlaceholderText("球房、桌号、编号")
        self.search.setFixedWidth(SIZE["resolver"] - SPACE["md"])
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(UI_V2["motion"]["duration_ms"])
        self.delay.timeout.connect(self._reset)
        self.search.textChanged.connect(lambda: self.delay.start())
        self.search.returnPressed.connect(self._reset)
        self.owner, self.mode = ComboBox(self), ComboBox(self)
        short_width = SIZE["button_min_w"] + SPACE["md"]
        for box in (self.owner, self.mode):
            box.setFixedWidth(short_width)
            box.currentIndexChanged.connect(self._reset)
        self.pay_state = ComboBox(self)
        self.pay_state.setToolTip("按选月支付状态筛选")
        self.pay_state.setAccessibleName("支付状态")
        self.pay_state.setFixedWidth(SIZE["field_narrow"])
        self.pay_state.currentIndexChanged.connect(self._payment_filter_changed)
        if self.view == TABLES:
            self.cards[3].detail.linkActivated.connect(lambda _: self.pay_state.setCurrentText("待核对"))
        self.channel = ComboBox(self)
        self.channel.setToolTip("取自所选账期的支付渠道")
        self.channel.setAccessibleName("付款渠道")
        self.channel.setFixedWidth(short_width)
        self.channel.currentIndexChanged.connect(self._reset)
        reset = PushButton("重置", self)
        reset.clicked.connect(lambda: self.copy_filters())
        for widget in (self.search, self.owner, self.mode, self.pay_state, self.channel):
            toolbar.addWidget(widget)
        toolbar.addWidget(reset)
        if self.view == TRIALS:
            self.only = CheckBox("仅选月已付", self)
            self.only.toggled.connect(self._reset)
            toolbar.addWidget(self.only)

        self.action_bar = QWidget(self)
        actions = QHBoxLayout(self.action_bar)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(SPACE["xs"])
        if self.view == TABLES:
            self.refresh_devices = PushButton("更新清单", self)
            self.refresh_devices.clicked.connect(self.session.refresh_roster)
            self.differences = PushButton("设备差异", self)
            self.differences.clicked.connect(self._show_differences)
            actions.addWidget(self.refresh_devices)
            actions.addWidget(self.differences)
        self.contracts = PushButton("合同核对", self)
        self.contracts.clicked.connect(self._show_contracts)
        actions.addWidget(self.contracts)
        self.pending = PushButton("冲突核对", self)
        self.pending.clicked.connect(self._show_pending)
        actions.addWidget(self.pending)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出", self)
        self.export_btn.clicked.connect(self._export)
        actions.addWidget(self.export_btn)

        self.description = CaptionLabel(self)
        self.description.setWordWrap(True)
        self.description.hide()
        self.query_layout = QGridLayout()
        self.query_layout.setSpacing(SPACE["xs"])
        self.query_layout.setColumnStretch(0, 1)
        self.query_layout.addWidget(self.filter_bar, 0, 0)
        self.query_layout.addWidget(self.description, 1, 0)
        self.query_layout.addWidget(self.action_bar, 0, 1)
        self._actions_below = False
        root.addLayout(self.query_layout)
        if self.view == ROOMS:
            self.table = RoomTable(self)
            self.table.deskRequested.connect(self._open_month)
        else:
            self.table = RecordTable(self, extended=self.view == TABLES)
        if self.view == TABLES:
            # 逐桌明细按格复制，选中球房时不带上整排账期。双击仍打开当月详情。
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
            self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self.table.customContextMenuRequested.connect(self._copy_menu)
        self._compact = None
        self.apply_smooth_mode()
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(SIZE["control"])
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._on_header_clicked)
        header.sectionDoubleClicked.connect(self._period_header)
        self.table.cellDoubleClicked.connect(self._open)
        self.table.itemSelectionChanged.connect(self._selection)
        bind_refresh_shortcut(self.content, self._sync)
        root.addWidget(self.table, 1)

        foot = QHBoxLayout()
        self.info = BodyLabel(self)
        self.info.setWordWrap(True)
        foot.addWidget(self.info, 1)
        detail_text = {TABLES: "查看详情", ROOMS: "催款明细", TRIALS: "核对试用"}
        self.details = PushButton(detail_text[self.view], self)
        self.details.clicked.connect(lambda: self._open(self.table.currentRow()))
        self.prev = ToolButton(FluentIcon.LEFT_ARROW, self)
        self.prev.setToolTip("上一页")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.pager = BodyLabel(self)
        self.pager.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pager.setMinimumWidth(56)
        self.next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self.next.setToolTip("下一页")
        self.next.clicked.connect(lambda: self._move(1))
        self.jump_btn = PushButton("跳页", self)
        self.jump_btn.setToolTip("输入页码直接跳转")
        self.jump_btn.clicked.connect(self._jump_page)
        self.size_combo = ComboBox(self)
        self.size_combo.addItems([f"{n} 条/页" for n in PAGE_SIZE_OPTIONS])
        self.size_combo.setCurrentText(f"{self.page_size} 条/页")
        self.size_combo.setFixedWidth(124)
        self.size_combo.currentTextChanged.connect(self._on_page_size_changed)
        for widget in (self.details, self.prev, self.pager, self.next, self.jump_btn, self.size_combo):
            foot.addWidget(widget)
        root.addLayout(foot)
        self.content.setLayout(root)

    def _fit_filters(self):
        # 按实际控件宽度决定是否把操作移到说明行，避免窄窗口只剩一个按钮换行。
        content = self.contentsRect().marginsRemoved(self.content.layout().contentsMargins())
        available = content.width() - self.action_bar.sizeHint().width() - SPACE["xs"]
        below = self.filter_bar.heightForWidth(available) > self.search.height() + SPACE["xs"]
        if below != self._actions_below:
            self._actions_below = below
            self.query_layout.addWidget(self.filter_bar, 0, 0, 1, 2 if below else 1)
            self.query_layout.addWidget(self.action_bar, int(below), 1)
        self.filter_bar.refreshHeight()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_filters()

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_filters()
        if not self.session.check_access():
            QTimer.singleShot(0, self, self._prompt_if_locked)

    def hideEvent(self, event):
        if not event.spontaneous() and self._login_form is not None:
            self._login_form.reject()
        super().hideEvent(event)

    def _access_changed(self, unlocked):
        self.layers.setCurrentWidget(self.content if unlocked else self.placeholder)
        if unlocked:
            self._fit_filters()
            return
        self.search.clear()
        self.delay.stop()
        for menu in self.findChildren(RoundMenu):
            if menu.isVisible():
                menu.close()
        for window in self.findChildren(ConflictDialog):
            if window.isVisible():
                window.close()
        # 详情和催款弹窗挂在宿主窗口上，切换子页的布局不会自动收起它们。
        for dialog in self.window().findChildren(PaymentDialog, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if dialog.isVisible() and not isinstance(dialog, LeaseLogin):
                dialog.reject()
        if self.isVisible():
            QToolTip.hideText()
            QTimer.singleShot(0, self, self._prompt_if_locked)

    def _prompt_if_locked(self):
        if self.isVisible() and not self.session.check_access() and self.session.login_dialog is None:
            self._login()

    def _style(self):
        dark = isDarkTheme()
        self.heading.setStyleSheet(ui_qss("title") + f"color:{ui_color('title', dark)};")
        self.origin.setStyleSheet(ui_qss("caption") + f"color:{ui_color('secondary', dark)};")
        self.description.setStyleSheet(ui_qss("caption") + f"color:{ui_color('secondary', dark)};")
        for card in self.cards:
            card.restyle()
        if self.view == TABLES:
            self._style_table()
        if self.month.count():
            self._render()

    def _style_table(self):
        # Fluent 默认只高亮整行，单元格选区再用主题色标出实际复制范围。
        shade = with_alpha(themeColor().name(), .24)
        style = f"TableWidget {{selection-background-color: {shade};}}"
        if self._compact:
            pad = SPACE["2xs"]
            style += f"TableWidget::item {{padding-left: {pad}px; padding-right: {pad}px;}}"
        setCustomStyleSheet(self.table, style, style)

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择设备支付状态表", str(self.session.source.parent),
                                              "Excel 工作簿 (*.xlsx)")
        if path and self.session.check_access():
            self.session.import_history(Path(path))

    def _sync(self):
        if not self.session.check_access():
            return
        if self.session.needs_reload:
            self.session.poll_now()
            return
        if self.annual:
            months = [m for m in self.annual.months if m >= CUTOVER and m in self.months]
            self._month_menu(self.sync, months, self._sync_one)
            return
        self._sync_one(self.month.currentText())

    def _sync_one(self, month):
        if self.task or not self.model.current or month < CUTOVER:
            return
        token = os.environ.get("AUTOWORK_LEASE_TOKEN", "").strip()
        self.session.sync_month(self, month, token=token)

    def _login(self):
        current = self.session.login_dialog
        if current is not None:
            if current.window().isMinimized():
                current.window().showNormal()
            current.window().raise_()
            current.window().activateWindow()
            return
        locked = not self.session.check_access()
        if self.task and not locked:
            return
        dialog = LeaseLogin(self, manage=True, error=self.session.message if locked else "")
        self._login_form = self.session.login_dialog = dialog
        dialog.finished.connect(self._login_finished)
        self.placeholder.retry.hide()
        dialog.present()
        if locked and dialog.isVisible():
            dialog._request_code()

    def _login_finished(self, accepted):
        dialog = self._login_form
        self._login_form = self.session.login_dialog = None
        self.placeholder.retry.show()
        dialog.secret.clear()
        if not accepted:
            return

        from core.utils import show_info_bar
        if dialog.save_failed:
            show_info_bar("账号未能加密保存，当前登录仍可使用。", "warning", title="保存失败", parent=self)
        else:
            show_info_bar("收款后台已登录。", "success", title="登录成功", parent=self)

    def _status(self, message):
        running = self.task is not None
        self.stop.setVisible(running and not self.session.saving)
        self.stop.setEnabled(running and not self.session.saving and not self.task.cancel.is_set())
        self.month.setEnabled(not running)
        self.year.setEnabled(not running)
        self.period_mode.setEnabled(not running)
        self.import_btn.setEnabled(not running and not self.session.needs_reload)
        self.account.setEnabled(not running)
        self.contracts.setEnabled(not running)
        if self.view == TABLES:
            self.refresh_devices.setEnabled(not running and not self.session.needs_reload)
            self.differences.setEnabled(not running)
        if running:
            for widget in (self.before, self.after, self.sync):
                widget.setEnabled(False)
        elif message and self.ledger is self.session.ledger:
            self._render()
        self._show_info(message)

    def _show_info(self, message):
        mode = "MySQL 共享" if self.session.shared else "仅保存在本机"
        self.info.setText(f"{mode}　{message}".rstrip())

    def _set_data(self, ledger, model=None):
        # 异步加载和同步完成时保留用户刚选的账期。
        editing = (ledger.bindings is self.ledger.bindings and ledger.snapshots is self.ledger.snapshots
                   and any(ledger.table_meta.get(k) != self.ledger.table_meta.get(k)
                           for k in ("desk_remarks", "history_edits")))
        offset = self.table.verticalScrollBar().value()
        self.ledger = ledger
        self.model = model or CollectionView(ledger)
        if editing:
            if self.annual:
                self.annual = PaymentYear(self.model, self.annual.year)
            self._render()
            self.table.verticalScrollBar().setValue(offset)
            return
        self._set_period_options(self.month.currentText(), self.year.currentText() if self.annual else "")

    def show_current_month(self):
        month = current_month()
        # 缓存的页面可能跨月复用，新月份还没有快照，也要能选中。
        if month not in self.months:
            self._set_period_options(month)
        elif self.annual or self.month.currentText() != month:
            self.set_period(month, notify=False)

    def _set_period_options(self, current, year=""):
        self.months = available_months(self.ledger)
        if current not in self.months:
            current = max(self.months[0], current_month())
        years = sorted({m[:4] for m in self.months})
        with QSignalBlocker(self.month), QSignalBlocker(self.year):
            self.month.clear()
            self.month.addItems(self.months)
            self.month.setCurrentIndex(self.months.index(current))
            self.year.clear()
            self.year.addItems(years)
            self.year.setCurrentText(year if year in years else current[:4])
        self.set_period(self.year.currentText() if year else current, notify=False)

    def _change_mode(self, index):
        self.set_period(self.month.currentText()[:4] if index else self.month.currentText())

    def _move_period(self, delta):
        selector = self.year if self.annual else self.month
        selector.setCurrentIndex(selector.currentIndex() + delta)

    def set_period(self, value, *, notify=True):
        """按账期文本联动子页，年度切换时保留可返回的月度账期。"""
        yearly = len(value) == 4
        if not value or (yearly and self.year.findText(value) < 0) or (not yearly and value not in self.months):
            return
        month = self.month.currentText() if yearly else value
        if month[:4] != value[:4]:
            candidates = [m for m in self.months if m.startswith(value)]
            month = max((m for m in candidates if m in self.ledger.snapshots), default=candidates[-1])
        with QSignalBlocker(self.month), QSignalBlocker(self.year), QSignalBlocker(self.period_mode):
            self.month.setCurrentText(month)
            self.year.setCurrentText(value[:4])
            self.period_mode.setCurrentIndex(int(yearly))
        self.annual = PaymentYear(self.model, value) if yearly else None
        self.month.setVisible(not yearly)
        self.year.setVisible(yearly)
        self.before.setToolTip("上年" if yearly else "上月")
        self.after.setToolTip("下年" if yearly else "下月")
        self.pay_state.setToolTip("年内任一月符合条件" if yearly else "按选月支付状态筛选")
        if self.view == TABLES:
            self.wide.setVisible(not yearly)
        elif self.view == TRIALS:
            self.only.setVisible(not yearly)
        # 年度月份列用较小的内边距，让四字状态也能完整显示。
        if self.view == TABLES and yearly != self._compact:
            self._compact = yearly
            self._style_table()
        if self._sort_key and self._sort_key[:4].isdigit() and self._sort_key[:4] != value[:4]:
            self._sort_key = ""
        self._reset()
        if notify:
            self.periodChanged.emit(value)

    def _reset(self):
        self.delay.stop()
        self.page = 0
        self._render()

    def copy_filters(self, source=None):
        # 弹出面板沿用筛选条件，账期由面板打开时单独设置。
        with QSignalBlocker(self.search), QSignalBlocker(self.owner), QSignalBlocker(self.mode):
            self.search.setText(source.search.text() if source else "")
            self.owner.setCurrentIndex(source.owner.currentIndex() if source else 0)
            self.mode.setCurrentIndex(source.mode.currentIndex() if source else 0)
        for box, other in ((self.pay_state, source.pay_state if source else None),
                           (self.channel, source.channel if source else None)):
            text_value = other.currentText() if other else ""
            with QSignalBlocker(box):
                index = box.findText(text_value)
                box.setCurrentIndex(index if index >= 0 else 0)
        self.status_index = source.status_index if source else 0
        if self.view == TABLES:
            with QSignalBlocker(self.wide):
                self.wide.setChecked(bool(source and source.wide.isChecked()))
        elif self.view == TRIALS:
            with QSignalBlocker(self.only):
                self.only.setChecked(bool(source and source.only.isChecked()))
        self.page_size = source.page_size if source else self.page_size
        with QSignalBlocker(self.size_combo):
            self.size_combo.setCurrentText(f"{self.page_size} 条/页")
        if source is not None:
            self._sort_key, self._sort_desc = source._sort_key, source._sort_desc
            self.page = source.page
            self.delay.stop()
            self._render()
        else:
            self._reset()

    def _filter_status(self, index):
        self.status_index = index
        with QSignalBlocker(self.pay_state):
            self.pay_state.setCurrentIndex(0)
        self._reset()

    def _payment_filter_changed(self):
        # 下拉框和概览卡筛选同一字段，沿用上一张卡会把新选的状态排除。
        self.status_index = 0
        self._reset()

    def _move(self, delta):
        self.page += delta
        self._render()

    def _on_page_size_changed(self, text):
        try:
            size = int(text.split(" ")[0])
        except (ValueError, IndexError):
            return
        if size > 0 and size != self.page_size:
            self.page_size = size
            self.page = 0
            self._render()

    def _go_page(self, raw):
        text_value = str(raw).strip()
        try:
            number = int(text_value) if text_value.isdecimal() else 0
        except ValueError:
            return False
        if not 1 <= number <= self._total_pages():
            return False
        target = number - 1
        if target != self.page:
            self.page = target
            self._render()
        return True

    def _total_pages(self):
        return pages_of(len(self.filtered_rows), self.page_size)

    def _jump_page(self):
        JumpDialog(self).present()

    def _period_header(self, col):
        # 双击月份表头才切换选中账期；单击留给三态排序，避免排序时把整页月份切走。
        if col in self.month_columns:
            self.set_period(self.month_columns[col])

    def _on_header_clicked(self, column):
        """与球房管理一致的三态排序：升序、降序、还原默认桌号自然升序。"""
        if not 0 <= column < len(self.headers):
            return
        key = self.headers[column]
        if key == self._sort_key and self._sort_desc:
            self._sort_key = ""
            self._sort_desc = False
        else:
            desc = (not self._sort_desc) if key == self._sort_key else False
            self._sort_key = key
            self._sort_desc = desc
        self._render()

    def _sort_value(self, item, title, month):
        if self.annual:
            key = annual_sort_value(self.annual, self.view, item, title)
            if key is not None:
                return key
            if title in self.annual.months:
                return STATUS_SORT_ORDER.get(self.annual.payment(item, title), 99)
        row = item[0] if self.view == ROOMS else item
        if title == "球房":
            return natural_sort_key(row.club)
        if title == "桌号":
            return natural_sort_key(row.no)
        if title == "场地号":
            return natural_sort_key(row.venue)
        if title == "销售负责人":
            text_v = "、".join(sorted({r.owner for r in item if r.owner})) if self.view == ROOMS else row.owner
            return natural_sort_key(text_v)
        if title == "未付桌数":
            return len(item)
        if title == "未付桌号":
            return natural_sort_key(row.no)
        if title == "收费模式":
            return natural_sort_key(self.model.charge_mode(row, month))
        if title == "台账状态":
            return (row.state or "").lower()
        if title == "台账编号":
            return natural_sort_key(row.code)
        if title == "备注":
            return natural_sort_key(self.model.remark(row))
        if title in ("合同编号", "合同开始时间", "安装时间", "退单日期"):
            meta = self.model.table_fields(row)
            key = {"合同编号": "contract_no", "合同开始时间": "contract_start",
                   "安装时间": "install_time", "退单日期": "cancel_date"}[title]
            return natural_sort_key(meta[key]) if title == "合同编号" else meta[key]
        if title == "付款渠道":
            bill = self.model.matches.get((row.row, month))
            return (bill.channel_text if bill else "—").lower()
        if title == "首个已付月":
            paid = self.model.paid[row.row]
            return paid[0] if paid else ""
        if title == "最近已付月":
            paid = self.model.paid[row.row]
            return paid[-1] if paid else ""
        if title == "试用依据":
            return self.model.trial_source(row)
        # 月份列：按业务状态档位排，状态相同时由下面的桌号自然序兜底。
        return STATUS_SORT_ORDER.get(self.model.payment(row, title), 99)

    def _sort_rows(self, rows, month):
        title = self._sort_key
        # 一家球房可能横跨两份清单，先统一桌号顺序，列表、导出和催款文案用同一份明细。
        if self.annual and self.view == ROOMS:
            rows = [sorted(group, key=lambda r: natural_sort_key(r.no)) for group in rows]
        base_no = (lambda item: natural_sort_key(item[0].no)) if self.view == ROOMS else (
            lambda item: natural_sort_key(item.no))
        out = sorted(rows, key=base_no)
        if title and title in self.headers:
            out.sort(key=lambda item: self._sort_value(item, title, month), reverse=self._sort_desc)
        return out

    def _selection(self):
        self.details.setEnabled(bool(self.table.selectedItems()))

    def _copy_menu(self, pos):
        table = self.table
        item = table.itemAt(pos)
        if item is None or not self.session.check_access():
            return
        if not item.isSelected():
            table.setCurrentItem(item)

        # 右键落在选区内时保留原选区，整行复制只取这些格子对应的行。
        menu = RoundMenu(parent=table)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        cells = Action(FluentIcon.COPY, "复制选中内容", menu)
        rows = Action(FluentIcon.COPY, "复制整行", menu)
        cells.triggered.connect(lambda: copy_table_selection(table))
        rows.triggered.connect(lambda: copy_table_rows_tsv(table, sorted({i.row() for i in table.selectedItems()})))
        # 菜单弹出期间清单可能更新，编辑时仍核对右键命中的桌台与快照。
        model, row = self.model, self.group_rows[item.row()]
        actions = [cells, rows]
        month = self.month_columns.get(item.column())
        if month and model.can_edit_history(row, month):
            state = Action(FluentIcon.EDIT, f"修改 {month} 支付状态", menu)
            state.triggered.connect(lambda: self._edit_desk(model, row, month))
            actions.append(state)
        edit = Action(FluentIcon.EDIT, "编辑备注", menu)
        edit.triggered.connect(lambda: self._edit_desk(model, row))
        menu.addActions([*actions, edit])
        menu.exec(table.viewport().mapToGlobal(pos))

    def _edit_desk(self, model, row, month=None):
        if self.session.check_access() and self.model is model:
            DeskEditDialog(self, model, row, month).present()

    def _table_rows(self, all_rows, unpaid, rooms, month, ready):
        # 年内同桌不同月可以既有已付、也有未付。其他状态只收两类都没有的桌。
        buckets = [all_rows, [], unpaid, []]
        labels = ("全部桌台", "年内已付", "年内未付", "其他状态") if self.annual else LABELS
        if self.annual and ready:
            for row in all_rows:
                if self.annual.paid_months(row):
                    buckets[1].append(row)
                elif not self.annual.unpaid_months(row):
                    buckets[3].append(row)
        elif ready:
            for row in all_rows:
                state = self.model.payment(row, month)
                if state == "已付":
                    buckets[1].append(row)
                elif state != "未付":
                    buckets[3].append(row)
        # 分母和可催款球房沿用当前查询结果，切换卡片只影响下方的列表。
        details = [f"{len({r.venue for r in all_rows if r.venue}):,} 家球房", "", "", ""]
        pending = 0
        if ready:
            if all_rows:
                paid = len(buckets[1])
                rate = format_rate_pct(paid, len(all_rows))
                # 少数几桌时避免取整成全部已付或全部未付。
                if 0 < paid < len(all_rows):
                    rate = {"0%": "不足 1%", "100%": "超过 99%"}.get(rate, rate)
                details[1] = f"占全部桌台 {rate}"
            details[2] = f"可催款 {len(rooms):,} 家球房"
            if self.annual:
                pending = sum(any(self.annual.payment(r, m) == "待核对" for m in self.annual.months)
                              for r in buckets[3])
            else:
                pending = sum(self.model.payment(r, month) == "待核对" for r in buckets[3])
            if self.annual or month >= CUTOVER or pending or self.pay_state.currentText() == "待核对":
                details[3] = f"其中待核对 {pending:,} 桌"
            # 试用桌没有归属到待核账单，不能把它计入“待核对”筛选。
            if not self.annual and not pending and self.model.trial_reviews:
                suspected = sum((r.row, month) in self.model.trial_reviews for r in buckets[3])
                if suspected:
                    details[3] = f"疑似试用转正 {suspected:,} 桌"
        for i, card in enumerate(self.cards):
            card.title.setText(labels[i])
            card.setChecked(i == self.status_index)
            # 年度其他状态不含年内已付或未付的桌，只有按月统计时与待核对筛选范围相同。
            card.count(len(buckets[i]) if not i or ready else None, details[i],
                       review_link=i == 3 and not self.annual and pending > 0)
        return buckets[self.status_index]

    def _fill_combo(self, box, values):
        selected = box.currentText()
        box.blockSignals(True)
        box.clear()
        box.addItems(values)
        box.setCurrentIndex(values.index(selected) if selected in values else 0)
        box.blockSignals(False)

    def _history_source(self, month):
        sources = ["表格预填"]
        if month in self.model.edited_months:
            sources.append("人工修正")
        if self.model.supplements.get(month):
            sources.append("接口补缴")
        return "、".join(sources)

    def _render(self):
        month = self.month.currentText()
        annual = self.annual
        periods = annual.months if annual else [month]
        live = periods[-1] >= CUTOVER
        related = self.model.supplements.get(month)
        source_rows = annual.rows if annual else self.model.rows_for(month)
        if annual:
            origin, ready = coverage(annual)
        else:
            ready = not live or month in self.ledger.snapshots or bool(related)
            updated = self.ledger.updated.get(month) or ""
            origin = f"接口账单　{updated}".rstrip() if ready else "接口待同步"
            if not live:
                origin = self._history_source(month)
            elif related and month not in self.ledger.snapshots:
                origin = "跨月订单（部分账单）"
        has_roster = bool(self.model.roster.devices)
        if self.view == TABLES:
            self.refresh_devices.setVisible(live)
            meta = self.ledger.table_meta
            stamp = meta.get("roster_updated") or meta.get("updated", "")
            self.refresh_devices.setToolTip(f"清单 {stamp}" if has_roster and stamp else "更新球桌管理清单")
            self.refresh_devices.setEnabled(not self.task and not self.session.needs_reload)
            self.differences.setVisible(live and has_roster)
            self.differences.setEnabled(not self.task)
            self.differences.setText(f"设备差异 ({len(self.model.differences)})")
            # 首次打开旧收款快照时补齐清单。切换月份或任务失败后不反复请求。
            if live and source_rows and not has_roster and not self.task and self.session.auto_roster:
                self.session.auto_roster = False
                QTimer.singleShot(0, self, self._load_missing_roster)
        self._fill_combo(self.owner, ["全部销售"] + sorted({r.owner for r in source_rows if r.owner}))
        modes = annual.modes if annual else {self.model.charge_mode(r, month) for r in source_rows}
        self._fill_combo(self.mode, ["收费模式"] + sorted(modes - {""}))
        states = annual.states if annual else {self.model.payment(r, month) for r in source_rows}
        # 历史表中手填的“待核对”仍可筛选。正在查看该状态时，即使结果清空也保留筛选。
        keep_review = live or self.pay_state.currentText() == "待核对"
        priority = ["待核对"] if self.view == TABLES and keep_review else []
        self._fill_combo(self.pay_state, ["全部支付状态", *priority, *sorted(states.difference(priority))])
        bills = (self.model.supplements.get(m, ()) if m < CUTOVER else self.ledger.bills_for(m) for m in periods)
        channels = sorted({b.channel_text for group in bills for b in group if b.channel} - {"—"})
        self._fill_combo(self.channel, ["全部渠道"] + channels)
        self.origin.setText(origin)
        selector = self.year if annual else self.month
        index = selector.currentIndex()
        self.before.setEnabled(not self.task and index > 0)
        self.after.setEnabled(not self.task and index < selector.count() - 1)
        self.sync.setText("重新读取" if self.session.needs_reload else "同步账单")
        scope = ""
        if live and not self.session.needs_reload:
            if annual:
                scope = "同步所选月份及其前后各一个月，历史台账除外。"
            else:
                window = sync_months(month)
                scope = f"同步 {window[0]} 至 {window[-1]} 的账单"
        self.sync.setToolTip(scope)
        self.sync.setEnabled(not self.task and (self.session.needs_reload or live and bool(self.model.current)))
        # 合同可能尚未出账，核对入口不能依赖待核账单的数量。
        reviews = [issue for m in periods for issue in self.model.contract_issues.get(m, ())]
        snapshots = [m for m in periods if m >= CUTOVER and m in self.ledger.snapshots]
        missing_sources = [m for m in snapshots if m not in self.model.contract_issues]
        self.contracts.setVisible(bool(reviews) or self.view == TABLES and bool(snapshots))
        self.contracts.setEnabled(not self.task)
        count_label = "待同步" if missing_sources and not reviews else len(reviews)
        self.contracts.setText(f"合同核对 ({count_label})")
        severe = sum(issue.level == "严重" for issue in reviews)
        hint = f"严重异常 {severe} 项，涉及的桌台暂停当期催款。" if severe else "核对合同台数、设备绑定和出账情况。"
        if missing_sources:
            hint += f"\n请重新同步 {'、'.join(missing_sources)} 的账单以补齐合同资料。"
        self.contracts.setToolTip(hint)
        unmatched_count = sum(len(self.model.unmatched.get(m, ())) for m in periods)
        has_manual = any(self.model.manual_records.get(m) for m in periods)
        self.pending.setVisible(bool(unmatched_count) or has_manual)
        self.pending.setText(f"冲突核对 ({unmatched_count})" if unmatched_count else "人工归属")
        if self.isVisible():
            self._fit_filters()
        filters = dict(
            keyword=self.search.text(),
            owner=self.owner.currentText() if self.owner.currentIndex() > 0 else "",
            mode=self.mode.currentText() if self.mode.currentIndex() > 0 else "",
            pay_state=self.pay_state.currentText() if self.pay_state.currentIndex() > 0 else "",
            channel=self.channel.currentText() if self.channel.currentIndex() > 0 else "")
        all_rows, unpaid, rooms, trials = annual.groups(**filters) if annual else self.model.groups(month, **filters)
        if self.view == TABLES:
            rows = self._table_rows(all_rows, unpaid, rooms, month, ready)
            scopes = (
                "球桌管理清单含退单和手动版本，排除公司测试" if live and has_roster
                else "历史台账以已确认的接口补缴为准" if not live else "",
                "零元账单不计收款",
                "试用和待核账单不计催款",
                "含买断、未填、待核对等状态" if live else "含买断、免赠、未填等状态",
            )
            for card, scope in zip(self.cards, scopes):
                card.setToolTip(scope if not annual else "")
            note = "球桌清单尚未更新，暂按历史台账展示。" if live and not has_roster else ""
            if self.status_index:
                note = " ".join(part for part in (note, scopes[self.status_index]) if part)
        elif self.view == ROOMS:
            rows = rooms
            note = ("仅列已起收的正式合同，当期应付大于零且未付。催款前核实减免与到账情况。"
                    if live and "contracts" in self.model.ledger.table_meta
                    else "催款前核实当期应付、减免与到账情况。")
        else:
            rows = [r for r in trials if month in self.model.paid[r.row]] if not annual and self.only.isChecked() else trials
            note = "首个已付月按现有记录计算，试用状态需后台核实。"
        if annual:
            note = {
                TABLES: "已付与未付可同时计入，待同步月份不计未付。",
                ROOMS: "未付桌数按桌去重，逐月列出欠费桌号。",
                TRIALS: "仅统计所选年度内的付款记录，试用状态需后台核实。",
            }[self.view]
        self.description.setText(note)
        self.description.setVisible(bool(note))
        self.headers = self._column_headers(index)
        if self.view == TABLES:
            self.headers.append("备注")
        self.filtered_rows = self._sort_rows(list(rows), month)
        count = len(self.filtered_rows)
        pages = self._total_pages()
        self.page = max(0, min(self.page, pages - 1))
        self.group_rows = (self.filtered_rows[self.page * self.page_size:(self.page + 1) * self.page_size])
        self.pager.setText(pager_text(self.page + 1, count, self.page_size))
        self.pager.setToolTip(f"第 {self.page + 1} / {pages} 页，每页 {self.page_size} 条")
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < pages)
        self._fill_table(index)
        if self.task:
            return
        if self.session.needs_reload:
            message = self.session.message or "等待读取共享收款数据。"
        elif not source_rows:
            message = "暂无球桌清单。" if live else "暂无绑定，请预填历史。"
        elif annual and not ready:
            message = "该年暂无已同步账单。"
        elif not ready and (self.status_index or self.view == ROOMS
                            or self.view == TRIALS and self.only.isChecked()):
            message = "该月尚未同步，未计算收款结果。"
        elif self.view == ROOMS:
            message = f"共 {count} 家球房　{sum(map(len, rows))} 桌待核实"
        else:
            message = f"共 {count:,} 条　{len({r.venue for r in rows if r.venue})} 家球房"
            if self.view == TABLES and live and ready and not annual:
                message += f"　当期已关联 {sum((r.row, month) in self.model.matches for r in rows)} 条"
        if unmatched_count:
            message += f"　{unmatched_count} 笔账单待核"
        if severe:
            message += f"　{severe} 项严重合同异常"
        if missing_sources:
            message += "　部分账期缺少合同资料，请重新同步"
        if live and self.ledger.table_meta.get("warning"):
            message += "　退单日期获取不完整"
        if live and self.ledger.table_meta.get("roster_warning"):
            message += "　球桌清单未更新"
        kept = self.ledger.table_meta.get("kept_months")
        if live and kept:
            message += f"　{'、'.join(kept)} 未返回账单，保留原记录"
        self._show_info(message)

    def _column_headers(self, index):
        if self.annual:
            return annual_headers(self.annual, self.view)
        if self.view == ROOMS:
            return ["球房", "场地号", "销售负责人", "未付桌数", "未付桌号"]
        headers = ["球房", "桌号", "销售负责人", "收费模式", "付款渠道"]
        if self.view == TRIALS:
            return headers + ["首个已付月", "最近已付月", "试用依据", "台账状态", "台账编号"]
        start = min(max(index - 3, 0), len(self.months) - 5)
        months = self.months if self.wide.isChecked() else self.months[start:start + 5]
        return [*headers[:2], *reversed(months), *headers[2:], "合同编号", "合同开始时间", "安装时间", "退单日期"]

    def _column_spec(self, col, title, flagged_months):
        # 年度月份用短标题，和月度明细分开记宽度。球房、桌号等公共字段跨视图沿用。
        if col in self.month_columns:
            extra = SPACE["lg"] if title in flagged_months else 0
            if self.annual:
                return ("annual", title[-2:]), f"{int(title[-2:])}月", SPACE["3xl"] + SPACE["2xs"] + extra
            return title, title, SIZE["button_min_w"] + extra
        if self.annual and title == "未付桌号":
            return ("annual", title), title, SIZE["resolver"]
        width = COLUMN_WIDTHS["球房"] if title == "备注" else COLUMN_WIDTHS.get(title, SIZE["button_min_w"])
        return title, title, width

    def _fill_table(self, index):
        table = self.table
        offset = table.horizontalScrollBar().value()
        table.clearSelection()
        table.setCurrentCell(-1, -1)
        headers = self.headers or self._column_headers(index)
        self.headers = list(headers)
        self.month_columns = {}
        self.current_months = []
        flagged_months = set()
        if self.view == TABLES:
            months = self.annual.months if self.annual else self.months
            self.month_columns = {i: h for i, h in enumerate(headers) if h in months}
            self.current_months = list(self.month_columns.values())
            # 核对图标和文字共用列宽。按整个月份预留空间，筛选或翻页时不让列宽来回变化。
            for marks in (self.model.contract_alerts, self.model.trial_reviews, self.model.reminder_blocks):
                flagged_months.update(month for _, month in marks)

        table.setUpdatesEnabled(False)
        try:
            if self.view == ROOMS:
                table.clearSpans()
            table.clearContents()
            table.set_columns([self._column_spec(i, title, flagged_months) for i, title in enumerate(headers)],
                              expand=("球房", "未付桌号", "分月未付桌号", "合同编号", "销售负责人", "台账编号", "备注"))
            table.setRowCount(len(self.group_rows))
            for col, key in enumerate(headers):
                item = table.horizontalHeaderItem(col)
                if col in self.month_columns:
                    if key < CUTOVER:
                        source = self._history_source(key)
                    else:
                        source = "含跨月订单" if key in self.model.supplements else "接口账单"
                    item.setToolTip(f"{key}　{source}")
                    current = not self.annual and key == self.month.currentText()
                    item.setForeground(QBrush(themeColor()) if current else QBrush())
                else:
                    item.setToolTip(EXTRA_COL_TIPS.get(key, key))
            sort_col = headers.index(self._sort_key) if self._sort_key in headers else -1
            order = Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder
            table.setSortIndicator(sort_col, order)
            for i, value in enumerate(self.group_rows):
                if self.annual:
                    row = value[0] if self.view == ROOMS else value
                    cells = annual_cells(self.annual, self.view, value, compact=True)
                elif self.view == ROOMS:
                    row = value[0]
                    owners = "、".join(sorted({r.owner for r in value if r.owner}))
                    cells = [row.club, row.venue, owners, str(len(value)), "、".join(r.no for r in value)]
                else:
                    row = value
                    month = self.month.currentText()
                    bill = self.model.matches.get((row.row, month))
                    cells = [row.club, row.no, row.owner, self.model.charge_mode(row, month),
                             bill.channel_text if bill else "—"]
                    if self.view == TRIALS:
                        paid = self.model.paid[row.row]
                        cells.extend([paid[0], paid[-1], self.model.trial_source(row),
                                      row.state, row.code])
                    else:
                        meta = self.model.table_fields(row)
                        cells.extend([meta["contract_no"], meta["contract_start"],
                                      meta["install_time"], meta["cancel_date"]])
                        cells[2:2] = [self.model.payment(row, m) for m in self.current_months]
                if self.view == TABLES:
                    cells.append(self.model.remark(row))
                for col, label in enumerate(cells):
                    display = (label or "—").replace("\n", "　")
                    item = _state_color_item(display) if col in self.month_columns else QTableWidgetItem(display)
                    if headers[col] in ("未付桌数", "已付月数", "未付月数"):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if col in self.month_columns:
                        period = self.month_columns[col]
                        item.setToolTip(f"{period}　{label}")
                        if self.model.can_edit_history(row, period):
                            source = self.model.history_source(row, period)
                            item.setToolTip(f"{period}　{label}　{source}\n右键修改支付状态")
                        elif period < CUTOVER and (row.row, period) in self.model.matches:
                            item.setToolTip(f"{period}　{label}　接口已确认补缴，不能修改")
                        if label == "试用" and (row.row, period) in self.model.trial_reviews:
                            color = QColor(text_color("info", isDarkTheme()))
                            item.setIcon(FluentIcon.INFO.icon(color=color))
                            item.setForeground(color)
                            item.setToolTip(f"{period} 试用，疑似转正，账单待核")
                        elif label in ("待同步", "无合同", "/"):
                            item.setForeground(QColor(ui_color("secondary", isDarkTheme())))
                        alerts = self.model.contract_alerts.get((row.row, period), ())
                        held = label == "未付" and (row.row, period) in self.model.reminder_blocks
                        if alerts or held:
                            role = "danger" if held or any(a.level == "严重" for a in alerts) else "warning"
                            item.setIcon(FluentIcon.INFO.icon(color=QColor(text_color(role, isDarkTheme()))))
                            lines = [item.toolTip()]
                            if held:
                                lines.append("本月暂停催款")
                            lines.extend(dict.fromkeys(a.reason for a in alerts))
                            item.setToolTip("\n".join(lines))
                        if not self.annual and self.month_columns[col] == self.month.currentText():
                            shade = themeColor()
                            shade.setAlpha(28)
                            item.setBackground(shade)
                    if headers[col] == "桌号" and self.model.device(row):
                        item.setToolTip(f"设备 ID {self.model.device(row)['id']}\n{self.model.remark(row)}".rstrip())
                    if headers[col] == "退单日期" and not label and row.row in self.model.roster.replaced:
                        item.setToolTip("手动版已退单，日期未提供")
                    elif headers[col] == "备注":
                        item.setToolTip(f"{label}\n双击编辑备注" if label else "双击编辑备注")
                    elif col == 0 or headers[col] in ("未付桌号", "台账编号", "欠费月份", "已付月份", "分月未付桌号",
                                                      "合同编号", "合同开始时间", "安装时间", "退单日期"):
                        item.setToolTip(label)
                    table.setItem(i, col, item)
                if self.view == ROOMS:
                    table.mark_group(i)
            table.scrollToTop()
            table.horizontalScrollBar().setValue(offset)
        finally:
            table.setUpdatesEnabled(True)
        self._selection()

    def _load_missing_roster(self):
        if (self.annual or self.month.currentText() >= CUTOVER) and not self.model.roster.devices:
            self.session.refresh_roster()

    def _show_differences(self):
        month = self.month.currentText()
        if self.annual:
            # 设备清单没有年度版本，核对入口沿用本年最近的接口月，避免跳到尚未到来的十二月。
            months = [m for m in self.annual.months if m >= CUTOVER and m in self.months]
            month = max((m for m in months if m in self.ledger.snapshots), default=months[-1])
        return self._open_conflict(month, differences=True)

    def _month_menu(self, button, months, callback):
        # 同步与核对都要指定具体月份，不能把年度字符串当作账期传给后台。
        menu = RoundMenu(parent=button)
        for month in reversed(months):
            action = Action(month, menu)
            action.triggered.connect(lambda _, m=month: callback(m))
            menu.addAction(action)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))

    def _show_pending(self):
        if self.annual:
            months = [m for m in self.annual.months
                      if self.model.unmatched.get(m) or self.model.manual_records.get(m)]
            return self._month_menu(self.pending, months, self._open_conflict)
        self._open_conflict(self.month.currentText())

    def _show_contracts(self):
        def open_month(month):
            self._open_conflict(month, contracts=True)

        if self.annual:
            months = [m for m in self.annual.months if m >= CUTOVER and m in self.ledger.snapshots]
            return self._month_menu(self.contracts, months, open_month)
        open_month(self.month.currentText())

    def _open_conflict(self, month, bill_id=None, *, differences=False, contracts=False, table_no=""):
        if month < CUTOVER or not self.session.check_access():
            return
        # 同一账期只开一扇核对窗口，保留分栏宽度和当前账单。
        dialog = next((w for w in self.findChildren(ConflictDialog)
                       if w.month == month and w.isVisible()), None)
        if dialog is None:
            dialog = ConflictDialog(self, month, bill_id=bill_id)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.show()
        elif bill_id:
            dialog.locate(bill_id)
        if contracts:
            dialog.show_contracts(table_no)
        elif not bill_id:
            dialog.pivot.setCurrentItem("devices" if differences else "bills")
        if dialog.isMinimized():
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMinimized)
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _export(self):
        from core.utils import show_info_bar
        if not self.session.check_access():
            return
        month = self.annual.year if self.annual else self.month.currentText()
        view_name = {TABLES: "逐桌明细", ROOMS: "催款球房", TRIALS: "已付仍试用"}[self.view]
        default = str(Path.home() / "Desktop" / f"设备收款_{view_name}_{month}.xlsx")
        if not Path(default).parent.is_dir():
            default = f"设备收款_{view_name}_{month}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出设备收款", default, "Excel 工作簿 (*.xlsx)")
        if not path or not self.session.check_access():
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        data = self.filtered_rows
        # 空白备注列保留在界面上供双击录入，导出时沿用原来的列顺序。
        include_remarks = self.view == TABLES and any(self.model.remark(r) for r in data)
        if self.annual:
            headers = [h for h in self.headers if include_remarks or h != "备注"]
            header, rows = annual_export(self.annual, self.view, data, headers)
        elif self.view == ROOMS:
            header = ["球房", "场地号", "销售负责人", "未付桌数", "未付桌号"]
            rows = [[g[0].club, g[0].venue, "、".join(sorted({r.owner for r in g if r.owner})),
                     str(len(g)), "、".join(r.no for r in g)] for g in data]
        elif self.view == TRIALS:
            header = ["球房", "场地号", "桌号", "销售负责人", "收费模式", "首个已付月", "最近已付月",
                      "试用依据", "台账状态", "台账编号", f"{month}付款渠道"]
            rows = []
            for r in data:
                paid = self.model.paid[r.row]
                bill = self.model.matches.get((r.row, month))
                rows.append([r.club, r.venue, r.no, r.owner, self.model.charge_mode(r, month), paid[0], paid[-1],
                             self.model.trial_source(r), r.state, r.code,
                             bill.channel_text if bill else "—"])
        else:
            months = list(self.current_months or self.month_columns.values())
            header = (["球房", "场地号", "桌号", "销售负责人", "收费模式", "台账状态", "台账编号"]
                      + months + [f"{month}支付状态", "付款渠道", "系统合同号", "账单 ID", "减免后金额",
                                  "收费设备数", "归属方式", "合同编号", "合同开始时间", "安装时间", "退单日期"])
            include_bill = month >= CUTOVER or month in self.model.supplements
            include_source = month < CUTOVER and (include_bill or month in self.model.edited_months)
            if include_bill:
                header.extend(["订单号", "本期实际应收", "本期优惠", "本期实际付款"])
            if include_source:
                header.extend(["Excel 原值", "来源"])
            elif month >= CUTOVER:
                header.append("待核原因")
            include_device = month >= CUTOVER and self.model.roster.devices
            if include_device:
                header.extend(["设备 ID", "设备差异"])
            if include_remarks:
                header.append("备注")
            rows = []
            for r in data:
                bill = self.model.matches.get((r.row, month))
                meta = self.model.table_fields(r)
                rows.append([r.club, r.venue, r.no, r.owner, self.model.charge_mode(r, month), r.state, r.code]
                            + [self.model.payment(r, m) for m in months]
                            + [self.model.payment(r, month),
                               bill.channel_text if bill else "—",
                               bill.contract if bill else "—", bill.id if bill else "—",
                               bill.payable if bill else "—",
                               str(bill.pay_count) if bill and bill.pay_count is not None else "—",
                               _match_kind(self.model, r.row, month) if bill else "—",
                               meta["contract_no"], meta["contract_start"],
                               meta["install_time"], meta["cancel_date"]])
                if include_bill:
                    rows[-1].extend([bill.order_no if bill else "", bill.bill_price if bill else "",
                                     bill.discount_amount if bill else "", bill.bill_payable if bill else ""])
                if include_source:
                    rows[-1].extend([r.history.get(month, ""), self.model.history_source(r, month)])
                elif month >= CUTOVER:
                    pending = self.model.conflicts.get((r.row, month), ())
                    rows[-1].append("；".join(self.model.reasons[b.id] for b in pending))
                if include_device:
                    rows[-1].extend([self.model.device(r)["id"], self.model.roster.flags.get(r.row, "—")])
                if include_remarks:
                    rows[-1].append(self.model.remark(r))
        try:
            count = export_xlsx(path, header, rows, sheet_title=view_name)
        except (OSError, PermissionError) as error:
            show_info_bar(f"导出失败：{error}", "error", title="导出失败", parent=self)
            return
        show_info_bar(f"已导出 {count} 条到 {os.path.basename(path)}", "success",
                      title="导出成功", parent=self, duration=5000)

    def _open(self, index, column=-1):
        if not self.session.check_access():
            return
        if self.view == ROOMS:
            index = self.table.reminder_index(index, column)
        if not 0 <= index < len(self.group_rows):
            return
        row = self.group_rows[index]
        if self.view == TABLES and 0 <= column < len(self.headers) and self.headers[column] == "备注":
            self._edit_desk(self.model, row)
            return
        if self.annual and self.view == ROOMS:
            message, draft = annual_reminder(self.annual, row)
            ReminderDialog(self, "催款明细", message, draft, "复制文案").present()
            return
        # 月份格直达对应账期，桌号、查看详情和核对试用沿用页面选月。
        month = self.month_columns.get(column, self.month.currentText())
        if self.view == ROOMS:
            tables = "、".join(r.no for r in row)
            name = row[0].club
            draft = (f"{name}，您好！{month} 的 {tables} 暂未查到缴费记录，"
                     "麻烦核对一下。如已付款，请告知付款时间，谢谢。")
            bills = sorted({r.code if month < CUTOVER else self.model.matches[r.row, month].id for r in row})
            lines = [f"{name}　{len(row)} 桌", f"未付桌号　{tables}", "账单编号　" + "、".join(bills),
                     "", "催款文案", draft]
            ReminderDialog(self, "催款明细", "\n".join(lines), draft, "复制文案").present()
        else:
            self._open_month(row, month)

    def _open_month(self, row, month):
        if self.session.check_access():
            MonthDetailDialog(self, self.model, row, month, on_conflict=self._open_conflict).present()
