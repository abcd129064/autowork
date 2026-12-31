"""逐桌明细、催款球房和已付仍试用的查询与导出。"""
import os
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (Action, BodyLabel, CaptionLabel, CheckBox, ComboBox, FluentIcon, RoundMenu,
                            PrimaryPushButton, PushButton, SearchLineEdit, TableWidget, ToolButton,
                            isDarkTheme, qconfig, setCustomStyleSheet, themeColor)

from core.design_tokens import SEMANTIC, UI_V2, ui_color, ui_qss
from core.flow_widgets import make_flow_toolbar
from core.payment_ledger import CUTOVER, HISTORY, CollectionView, Ledger, export_xlsx
from core.payment_year import PaymentYear
from core.perf import apply_table_smooth_mode
from core.table_shortcuts import bind_refresh_shortcut, bind_table_copy_shortcut
from database.table_db import natural_sort_key
from windows.payment.assignment import ConflictDialog
from windows.payment.annual import (annual_cells, annual_headers, annual_export, annual_reminder,
                                    annual_sort_value, coverage)
from windows.payment.common import (SPACE, SIZE, TABLES, ROOMS, TRIALS, LABELS, PAGE_SIZE_OPTIONS,
                                    DEFAULT_PAGE_SIZE, TABLE_ROW_HEIGHT, TABLE_HEAD_HEIGHT,
                                    COLUMN_WIDTHS, EXTRA_COL_TIPS, STATUS_SORT_ORDER, available_months,
                                    _match_kind)
from windows.payment.details import TableDetailDialog, MonthDetailDialog
from windows.payment.dialogs import JumpDialog, ReminderDialog
from windows.payment.login import LeaseLogin
from windows.payment.summary import Summary


class PaymentPage(QWidget):
    """按逐桌明细、催款球房或试用核对展示同一份收款记录。"""

    periodChanged = Signal(str)

    def __init__(self, hub, view):
        super().__init__(hub)
        self.setObjectName(view)
        # 子页移到弹出面板后独立绘制背景，避免深色文字主题落在浅色窗口底上。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.view = view
        self.session = hub.session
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
        self._width_signature = None
        self._setup()
        self._style()
        qconfig.themeChangedFinished.connect(self._style)
        qconfig.themeColorChanged.connect(self._style)
        self.session.changed.connect(self._set_data)
        self.session.status.connect(self._status)
        self.session.login_required.connect(self._resume_sync)
        self._set_data(self.session.ledger, self.session.model)
        if self.session.message:
            self._status(self.session.message)

    @property
    def task(self):
        return self.session.task

    def apply_smooth_mode(self):
        apply_table_smooth_mode(self.table, panel="payment")

    def _setup(self):
        root = QVBoxLayout(self)
        root.setSpacing(SPACE["sm"])
        root.setContentsMargins(*([SPACE["md"]] * 4))
        head = QHBoxLayout()
        head.setSpacing(SPACE["xs"])
        self.heading = QLabel("账期", self)
        head.addWidget(self.heading)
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
        self.month.setFixedWidth(SIZE["field_narrow"])
        self.year = ComboBox(self)
        self.year.setAccessibleName("年度")
        self.year.setFixedWidth(SIZE["field_narrow"])
        self.year.hide()
        self.after = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self.after.setToolTip("下月")
        self.before.clicked.connect(lambda: self._move_period(-1))
        self.after.clicked.connect(lambda: self._move_period(1))
        self.month.currentTextChanged.connect(self.set_period)
        self.year.currentTextChanged.connect(self.set_period)
        self.origin = CaptionLabel(self)
        for widget in (self.before, self.month, self.year, self.after, self.origin):
            head.addWidget(widget)
        head.addStretch()
        self.import_btn = PushButton(FluentIcon.FOLDER, "预填历史", self)
        self.import_btn.clicked.connect(self._choose)
        self.account = ToolButton(FluentIcon.PEOPLE, self)
        self.account.setToolTip("收款账号")
        self.account.setAccessibleName("收款账号")
        self.account.clicked.connect(lambda: self._login())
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

        scroll, _, toolbar = make_flow_toolbar(self)
        self.search = SearchLineEdit(self)
        self.search.setPlaceholderText("球房、桌号、编号")
        self.search.setFixedWidth(SPACE["lg"] * 10)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(UI_V2["motion"]["duration_ms"])
        self.delay.timeout.connect(self._reset)
        self.search.textChanged.connect(lambda: self.delay.start())
        self.search.returnPressed.connect(self._reset)
        self.owner, self.mode = ComboBox(self), ComboBox(self)
        for box in (self.owner, self.mode):
            box.setFixedWidth(SIZE["field_narrow"])
            box.currentIndexChanged.connect(self._reset)
        self.pay_state = ComboBox(self)
        self.pay_state.setToolTip("按选月支付状态筛选")
        self.pay_state.setAccessibleName("支付状态")
        self.channel = ComboBox(self)
        self.channel.setToolTip("取自所选账期的支付渠道")
        self.channel.setAccessibleName("付款渠道")
        for box in (self.pay_state, self.channel):
            box.setFixedWidth(SIZE["field_narrow"])
            box.currentIndexChanged.connect(self._reset)
        self.bill_state = None
        if self.view == TABLES:
            self.bill_state = ComboBox(self)
            self.bill_state.setToolTip("台账状态取自预填表格")
            self.bill_state.setAccessibleName("台账状态")
            self.bill_state.setFixedWidth(SIZE["field_narrow"])
            self.bill_state.currentIndexChanged.connect(self._reset)
        reset = PushButton("重置", self)
        reset.clicked.connect(lambda: self.copy_filters())
        for widget in (self.search, self.owner, self.mode, self.pay_state, self.channel):
            toolbar.addWidget(widget)
        if self.bill_state is not None:
            toolbar.addWidget(self.bill_state)
        toolbar.addWidget(reset)
        if self.view == TABLES:
            self.wide = CheckBox("全部月份", self)
            self.wide.toggled.connect(self._reset)
            toolbar.addWidget(self.wide)
        elif self.view == TRIALS:
            self.only = CheckBox("仅选月已付", self)
            self.only.toggled.connect(self._reset)
            toolbar.addWidget(self.only)
        if self.view == TABLES:
            self.refresh_devices = PushButton("更新清单", self)
            self.refresh_devices.clicked.connect(self.session.refresh_roster)
            self.differences = PushButton("设备差异", self)
            self.differences.clicked.connect(self._show_differences)
            toolbar.addWidget(self.refresh_devices)
            toolbar.addWidget(self.differences)
        self.pending = PushButton("冲突核对", self)
        self.pending.clicked.connect(self._show_pending)
        toolbar.addWidget(self.pending)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出", self)
        self.export_btn.clicked.connect(self._export)
        toolbar.addWidget(self.export_btn)
        root.addWidget(scroll)

        self.description = CaptionLabel(self)
        self.description.setWordWrap(True)
        root.addWidget(self.description)
        self.table = TableWidget(self)
        self.apply_smooth_mode()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
        self.table.horizontalHeader().setFixedHeight(TABLE_HEAD_HEIGHT)
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.table.horizontalHeader().sectionDoubleClicked.connect(self._period_header)
        self.table.cellDoubleClicked.connect(self._open)
        self.table.itemSelectionChanged.connect(self._selection)
        bind_table_copy_shortcut(self.table)
        bind_refresh_shortcut(self, self._sync)
        root.addWidget(self.table, 1)

        foot = QHBoxLayout()
        self.info = BodyLabel(self)
        self.info.setWordWrap(True)
        foot.addWidget(self.info, 1)
        detail_text = {TABLES: "查看详情", ROOMS: "催款明细", TRIALS: "核对试用"}
        self.details = PushButton(detail_text[self.view], self)
        self.details.clicked.connect(lambda: self._open_summary(self.table.currentRow()))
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

    def _style(self):
        dark = isDarkTheme()
        self.setStyleSheet(f"QWidget#{self.view}{{background:{ui_color('page', dark)};}}")
        self.heading.setStyleSheet(ui_qss("title") + f"color:{ui_color('title', dark)};")
        for card in self.cards:
            card.restyle()
        if self.month.count():
            self._render()

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择设备支付状态表", str(self.session.source.parent),
                                              "Excel 工作簿 (*.xlsx)")
        if path:
            self.session.import_history(Path(path))

    def _sync(self):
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

    def _resume_sync(self, request):
        if request.page is self:
            self._login(request)

    def _login(self, request=None):
        if self.task:
            return
        dialog = LeaseLogin(self, manage=request is None,
                            challenge=request.challenge if request else None,
                            error=request.message if request else "")
        dialog.finished.connect(lambda result: self._login_finished(dialog, request, result))
        dialog.present()

    def _login_finished(self, dialog, request, accepted):
        # 登录和同步分两次返回，令牌只交给最初发起请求的页面。
        token = dialog.secret.text().strip() if accepted and not dialog.token else ""
        dialog.secret.clear()
        if not accepted:
            if request:
                self.session._notify("已取消登录，保留原数据。")
            return

        from core.utils import show_info_bar
        if dialog.save_failed:
            show_info_bar("账号未能加密保存，当前登录仍可使用。", "warning", title="保存失败", parent=self)
        elif request is None:
            show_info_bar("收款后台已登录。", "success", title="登录成功", parent=self)
        if request:
            self.session.sync_month(self, request.month, token=token, fresh=True)

    def _status(self, message):
        running = self.task is not None
        self.stop.setVisible(running and not self.session.saving)
        self.stop.setEnabled(running and not self.session.saving and not self.task.cancel.is_set())
        self.month.setEnabled(not running)
        self.year.setEnabled(not running)
        self.period_mode.setEnabled(not running)
        self.import_btn.setEnabled(not running and not self.session.needs_reload)
        self.account.setEnabled(not running)
        if self.view == TABLES:
            self.refresh_devices.setEnabled(not running and not self.session.needs_reload)
            self.differences.setEnabled(not running)
        if running:
            for widget in (self.before, self.after, self.sync):
                widget.setEnabled(False)
        elif message:
            self._render()
        self._show_info(message)

    def _show_info(self, message):
        mode = "MySQL 共享" if self.session.shared else "仅保存在本机"
        self.info.setText(f"{mode}　{message}".rstrip())

    def _set_data(self, ledger, model=None):
        current = self.month.currentText()
        year = self.year.currentText() if self.annual else ""
        initial = not self.ledger.bindings and not self.ledger.table_meta.get("roster")
        self.ledger = ledger
        self.model = model or CollectionView(ledger)
        self.months = available_months(ledger)
        if initial or current not in self.months:
            current = max(ledger.snapshots, default=CUTOVER if self.model.roster.devices else HISTORY[-1])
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
            # 月份列只保留少量内边距，窄列也要能区分待同步、待核对和退款待核。
            pad = SPACE["2xs"]
            style = f"TableWidget::item {{padding-left: {pad}px; padding-right: {pad}px;}}" if yearly else ""
            setCustomStyleSheet(self.table, style, style)
        elif self.view == TRIALS:
            self.only.setVisible(not yearly)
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
        # 弹出时带上当前条件，之后两边各自筛选。重置只清本页条件。
        if source is not None:
            self.set_period(source.annual.year if source.annual else source.month.currentText())
        with QSignalBlocker(self.search), QSignalBlocker(self.owner), QSignalBlocker(self.mode):
            self.search.setText(source.search.text() if source else "")
            self.owner.setCurrentIndex(source.owner.currentIndex() if source else 0)
            self.mode.setCurrentIndex(source.mode.currentIndex() if source else 0)
        for box, other in ((self.pay_state, source.pay_state if source else None),
                           (self.channel, source.channel if source else None),
                           (self.bill_state, source.bill_state if source else None)):
            if box is None:
                continue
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
        return max(1, (len(self.filtered_rows) + self.page_size - 1) // self.page_size)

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
            return natural_sort_key(row.remark)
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
            flag = self.model.trial_flags.get(row.row)
            return flag[0] + " 账单" if flag else "表格收费模式"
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

    def _table_rows(self, all_rows, unpaid, month, ready):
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
        for i, card in enumerate(self.cards):
            card.title.setText(labels[i])
            card.setChecked(i == self.status_index)
            card.count(len(buckets[i]) if not i or ready else None)
        return buckets[self.status_index]

    def _fill_combo(self, box, values):
        selected = box.currentText()
        box.blockSignals(True)
        box.clear()
        box.addItems(values)
        box.setCurrentIndex(values.index(selected) if selected in values else 0)
        box.blockSignals(False)

    def _render(self):
        month = self.month.currentText()
        annual = self.annual
        periods = annual.months if annual else [month]
        live = periods[-1] >= CUTOVER
        related = self.ledger.related_bills.get(month)
        source_rows = annual.rows if annual else self.model.rows_for(month)
        if annual:
            origin, ready = coverage(annual)
        else:
            ready = not live or month in self.ledger.snapshots or bool(related)
            updated = self.ledger.updated.get(month) or ""
            origin = f"接口账单　{updated}".rstrip() if ready else "接口待同步"
            if not live:
                origin = "表格预填、接口补缴" if related else "表格预填"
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
        self._fill_combo(self.pay_state, ["全部支付状态"] + sorted(states))
        channels = sorted({b.channel_text for m in periods for b in self.ledger.bills_for(m) if b.channel} - {"—"})
        self._fill_combo(self.channel, ["全部渠道"] + channels)
        if self.bill_state is not None:
            self._fill_combo(self.bill_state, ["全部台账状态"] + sorted(
                {r.state for r in source_rows if r.state}))
        self.origin.setText(origin)
        selector = self.year if annual else self.month
        index = selector.currentIndex()
        self.before.setEnabled(not self.task and index > 0)
        self.after.setEnabled(not self.task and index < selector.count() - 1)
        self.sync.setText("重新读取" if self.session.needs_reload else "同步单月" if annual else "同步账单")
        self.sync.setEnabled(not self.task and (self.session.needs_reload or live and bool(self.model.current)))
        unmatched_count = sum(len(self.model.unmatched.get(m, ())) for m in periods)
        has_manual = any(self.model.manual_records.get(m) for m in periods)
        self.pending.setVisible(bool(unmatched_count) or has_manual)
        self.pending.setText(f"冲突核对 ({unmatched_count})" if unmatched_count else "人工归属")
        filters = dict(
            keyword=self.search.text(),
            owner=self.owner.currentText() if self.owner.currentIndex() > 0 else "",
            mode=self.mode.currentText() if self.mode.currentIndex() > 0 else "",
            pay_state=self.pay_state.currentText() if self.pay_state.currentIndex() > 0 else "",
            channel=self.channel.currentText() if self.channel.currentIndex() > 0 else "",
            bill_state=(self.bill_state.currentText()
                        if self.bill_state is not None and self.bill_state.currentIndex() > 0 else ""))
        all_rows, unpaid, rooms, trials = annual.groups(**filters) if annual else self.model.groups(month, **filters)
        if self.view == TABLES:
            rows = self._table_rows(all_rows, unpaid, month, ready)
            note = (
                ("按球桌管理清单统计，含退单和手动版本，排除公司测试。" if live and has_roster
                 else "球桌清单尚未更新，暂按历史台账展示。" if live
                 else "按历史台账的桌台绑定统计。"),
                "按所选账期的已付状态统计，零元账单不作为收款凭证。",
                "选月未付含试用等记录，催款球房仅汇总符合催款条件的桌台。",
                "含买断、未填、待核对等状态。"
            )[self.status_index]
        elif self.view == ROOMS:
            rows = rooms
            note = "同一场地只列一次。催款前请核实当期应付、减免与到账情况。"
        else:
            rows = [r for r in trials if month in self.model.paid[r.row]] if not annual and self.only.isChecked() else trials
            note = "曾有已付记录且仍标为试用。首个已付月按现有记录计算，当前试用状态需到后台核实。"
        if annual:
            note = {
                TABLES: "每桌只列一次。不同月份有已付和未付时，两项都计入。待同步月份不算未付。",
                ROOMS: "按球房和场地汇总可催款月份。未付桌数按桌去重，逐月列出欠费桌号。",
                TRIALS: "仅列年内有实际付款且当前仍处于试用状态的桌台。首个和最近已付月限所选年度。",
            }[self.view]
        self.description.setText(note)
        self.headers = self._column_headers(index)
        if self.view == TABLES and any(r.remark for r in rows):
            self.headers.append("备注")
        self.filtered_rows = self._sort_rows(list(rows), month)
        count = len(self.filtered_rows)
        pages = max(1, (count + self.page_size - 1) // self.page_size)
        self.page = max(0, min(self.page, pages - 1))
        self.group_rows = (self.filtered_rows[self.page * self.page_size:(self.page + 1) * self.page_size])
        self.pager.setText(f"{self.page + 1} / {pages}")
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
        if live and self.ledger.table_meta.get("warning"):
            message += "　退单日期获取不完整"
        if live and self.ledger.table_meta.get("roster_warning"):
            message += "　球桌清单未更新"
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
        return headers + ["合同编号", "合同开始时间", "安装时间", "退单日期"] + list(reversed(months))

    def _fill_table(self, index):
        table = self.table
        table.clearSelection()
        table.setCurrentCell(-1, -1)
        headers = self.headers or self._column_headers(index)
        self.headers = list(headers)
        self.month_columns = {}
        self.current_months = []
        if self.view == TABLES:
            months = self.annual.months if self.annual else self.months
            self.month_columns = {i: h for i, h in enumerate(headers) if h in months}
            self.current_months = list(self.month_columns.values())

        table.setUpdatesEnabled(False)
        try:
            table.clearContents()
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setRowCount(len(self.group_rows))
            header = table.horizontalHeader()
            header.setMinimumSectionSize(64)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            header.setStretchLastSection(bool(self.annual and self.view == ROOMS))
            signature = (self.view, tuple(headers))
            if signature != self._width_signature:
                for col, title in enumerate(headers):
                    width = COLUMN_WIDTHS["球房"] if title == "备注" else COLUMN_WIDTHS.get(title, 88)
                    # 年份已在账期栏，缩短月份表头，给十二个月份留出并排空间。
                    if self.annual and col in self.month_columns:
                        width = header.minimumSectionSize() + SPACE["2xs"]
                    elif self.annual and title == "未付桌号":
                        width = SIZE["resolver"]
                    table.setColumnWidth(col, width)
                self._width_signature = signature
            for col, key in enumerate(headers):
                item = table.horizontalHeaderItem(col)
                if col in self.month_columns:
                    if self.annual:
                        item.setText(f"{int(key[-2:])}月")
                    source = "表格预填" if key < CUTOVER else "接口账单"
                    if key in self.ledger.related_bills:
                        source = "表格预填、接口补缴" if key < CUTOVER else "含跨月订单"
                    item.setToolTip(f"{key}　{source}")
                    if not self.annual and key == self.month.currentText():
                        item.setForeground(themeColor())
                elif key in EXTRA_COL_TIPS:
                    item.setToolTip(EXTRA_COL_TIPS[key])
            sort_col = headers.index(self._sort_key) if self._sort_key in headers else -1
            if sort_col >= 0:
                header.setSortIndicatorShown(True)
                order = Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder
                header.setSortIndicator(sort_col, order)
            else:
                header.setSortIndicatorShown(False)
            for i, value in enumerate(self.group_rows):
                if self.annual:
                    row = value[0] if self.view == ROOMS else value
                    cells = annual_cells(self.annual, self.view, value, compact=True)
                    if "备注" in headers:
                        cells.append(row.remark)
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
                        source = self.model.trial_flags.get(row.row)
                        cells.extend([paid[0], paid[-1], source[0] + " 账单" if source else "表格收费模式",
                                      row.state, row.code])
                    else:
                        meta = self.model.table_fields(row)
                        cells.extend([meta["contract_no"], meta["contract_start"],
                                      meta["install_time"], meta["cancel_date"]])
                        cells.extend(self.model.payment(row, m) for m in self.month_columns.values())
                        if "备注" in headers:
                            cells.append(row.remark)
                for col, label in enumerate(cells):
                    item = QTableWidgetItem((label or "—").replace("\n", "　"))
                    if headers[col] in ("未付桌数", "已付月数", "未付月数"):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if col in self.month_columns:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        item.setToolTip(f"{self.month_columns[col]}　{label}")
                        role = {"已付": "success", "未付": "warning", "待核对": "danger"}.get(label)
                        if role:
                            color = QColor(SEMANTIC[role])
                            item.setForeground(color.lighter(135) if isDarkTheme() else color.darker(128))
                        elif label in ("待同步", "无合同", "/"):
                            item.setForeground(QColor(ui_color("secondary", isDarkTheme())))
                        if not self.annual and self.month_columns[col] == self.month.currentText():
                            shade = themeColor()
                            shade.setAlpha(28)
                            item.setBackground(shade)
                    if headers[col] == "桌号" and self.model.device(row):
                        item.setToolTip(f"设备 ID {self.model.device(row)['id']}\n{row.remark}".rstrip())
                    if headers[col] == "退单日期" and not label and row.row in self.model.roster.replaced:
                        item.setToolTip("手动版已退单，日期未提供")
                    if col == 0 or headers[col] in ("未付桌号", "台账编号", "备注", "欠费月份", "已付月份", "分月未付桌号"):
                        item.setToolTip(label)
                    table.setItem(i, col, item)
                table.setRowHeight(i, TABLE_ROW_HEIGHT)
            table.scrollToTop()
            table.horizontalScrollBar().setValue(0)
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

    def _open_conflict(self, month, bill_id=None, *, differences=False):
        # 同一账期只开一扇核对窗口，保留分栏宽度和当前账单。
        dialog = next((w for w in self.findChildren(ConflictDialog)
                       if w.month == month and w.isVisible()), None)
        if dialog is None:
            dialog = ConflictDialog(self, month, bill_id=bill_id)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.pivot.setCurrentItem("devices" if differences else "bills")
            dialog.show()
        elif bill_id:
            dialog.locate(bill_id)
        else:
            dialog.pivot.setCurrentItem("devices" if differences else "bills")
        if dialog.isMinimized():
            dialog.setWindowState(dialog.windowState() & ~Qt.WindowState.WindowMinimized)
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _export(self):
        from core.utils import show_info_bar
        month = self.annual.year if self.annual else self.month.currentText()
        view_name = {TABLES: "逐桌明细", ROOMS: "催款球房", TRIALS: "已付仍试用"}[self.view]
        default = str(Path.home() / "Desktop" / f"设备收款_{view_name}_{month}.xlsx")
        if not Path(default).parent.is_dir():
            default = f"设备收款_{view_name}_{month}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出设备收款", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        data = self.filtered_rows
        if self.annual:
            header, rows = annual_export(self.annual, self.view, data, self.headers)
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
                source = self.model.trial_flags.get(r.row)
                bill = self.model.matches.get((r.row, month))
                rows.append([r.club, r.venue, r.no, r.owner, self.model.charge_mode(r, month), paid[0], paid[-1],
                             source[0] + " 账单" if source else "表格收费模式", r.state, r.code,
                             bill.channel_text if bill else "—"])
        else:
            months = list(self.current_months or self.month_columns.values())
            header = (["球房", "场地号", "桌号", "销售负责人", "收费模式", "台账状态", "台账编号"]
                      + months + [f"{month}支付状态", "付款渠道", "系统合同号", "账单 ID", "减免后金额",
                                  "收费设备数", "归属方式", "合同编号", "合同开始时间", "安装时间", "退单日期"])
            include_bill = month >= CUTOVER or month in self.ledger.related_bills
            if include_bill:
                header.extend(["订单号", "本期实际应收", "本期优惠", "本期实际付款", "待核原因"])
                if month < CUTOVER:
                    header.extend(["Excel 原值", "来源"])
            include_device = month >= CUTOVER and self.model.roster.devices
            if include_device:
                header.extend(["设备 ID", "设备差异"])
            if "备注" in self.headers:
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
                    pending = self.model.conflicts.get((r.row, month), ())
                    rows[-1].extend([bill.order_no if bill else "", bill.bill_price if bill else "",
                                     bill.discount_amount if bill else "", bill.bill_payable if bill else "",
                                     "；".join(self.model.reasons[b.id] for b in pending)])
                    if month < CUTOVER:
                        source = "接口补缴" if bill else "接口补缴待核对" if pending else "表格预填"
                        rows[-1].extend([r.history.get(month, ""), source])
                if include_device:
                    rows[-1].extend([self.model.device(r)["id"], self.model.roster.flags.get(r.row, "—")])
                if "备注" in self.headers:
                    rows[-1].append(r.remark)
        try:
            count = export_xlsx(path, header, rows, sheet_title=view_name)
        except (OSError, PermissionError) as error:
            show_info_bar(f"导出失败：{error}", "error", title="导出失败", parent=self)
            return
        show_info_bar(f"已导出 {count} 条到 {os.path.basename(path)}", "success",
                      title="导出成功", parent=self, duration=5000)

    def _show_table_dialog(self, row):
        months = self.annual.months if self.annual else self.months
        TableDetailDialog(self, self.model, row, months).present()

    def _open_summary(self, index):
        if not 0 <= index < len(self.group_rows):
            return
        if self.view == ROOMS:
            self._open(index, -1)
            return
        self._show_table_dialog(self.group_rows[index])

    def _open(self, index, column):
        if not 0 <= index < len(self.group_rows):
            return
        row = self.group_rows[index]
        if self.annual and self.view == ROOMS:
            message, draft = annual_reminder(self.annual, row)
            ReminderDialog(self, "催款明细", message, draft, "复制文案").present()
            return
        if self.view == ROOMS:
            month = self.month_columns.get(column, self.month.currentText())
            tables = "、".join(r.no for r in row)
            name = row[0].club
            draft = (f"{name}，您好！{month} 的 {tables} 暂未查到缴费记录，"
                     "麻烦核对一下。如已付款，请告知付款时间，谢谢。")
            bills = sorted({r.code if month < CUTOVER else self.model.matches[r.row, month].id for r in row})
            lines = [f"{name}　{len(row)} 桌", f"未付桌号　{tables}", "账单编号　" + "、".join(bills),
                     "", "催款文案", draft]
            dialog = ReminderDialog(self, "催款明细", "\n".join(lines), draft, "复制文案")
        elif self.view == TABLES and column in self.month_columns:
            dialog = MonthDetailDialog(
                self, self.model, row, self.month_columns[column],
                on_open_table=self._show_table_dialog, on_conflict=self._open_conflict)
        else:
            return self._show_table_dialog(row)
        dialog.present()
