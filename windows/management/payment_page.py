"""设备收款一级页面，也可用 python -m windows.management.payment_page 单独启动。"""
import os
from datetime import date
from pathlib import Path

from PySide6.QtCore import QObject, QSignalBlocker, QStandardPaths, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QAbstractItemView, QApplication,
                               QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QListWidget, QListWidgetItem, QSizePolicy, QTableWidgetItem,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, FluentIcon,
                            LineEdit, PasswordLineEdit, PrimaryPushButton, PushButton,
                            SearchLineEdit, TableWidget, TextEdit, ToolButton,
                            isDarkTheme, qconfig, themeColor)

from core.design_tokens import SEMANTIC, UI_V2, ui_color, ui_hover_colors, ui_qss
from core.flow_widgets import make_flow_toolbar
from core.payment_ledger import (CUTOVER, HISTORY, CollectionView, Ledger, export_xlsx,
                                 read_history)
from core.perf import apply_table_smooth_mode
from core.table_shortcuts import bind_refresh_shortcut, bind_table_copy_shortcut
from windows.pivot_page import PivotPage
from workers.payment_worker import PaymentTask, captcha, fetch_bills, service_url

SPACE = UI_V2["space"]
SIZE = UI_V2["size"]
TABLES, ROOMS, TRIALS = "paymentTables", "paymentRooms", "paymentTrials"
LABELS = ("全部桌台", "选月已付", "选月未付", "其他状态")
PAGE_SIZE = 50


def available_months(ledger):
    # 保留表头最近的 2027-01 供预览，跨年后按本地月份自然延长。
    last = max("2027-01", date.today().strftime("%Y-%m"), *ledger.snapshots)
    return [f"{y}-{m:02}" for y in range(2026, int(last[:4]) + 1)
            for m in range(1, 13) if f"{y}-{m:02}" <= last]


class Summary(QAbstractButton):
    def __init__(self, index, parent):
        super().__init__(parent)
        self.setObjectName("paymentCard")
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(SIZE["overview_card"])
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.index = index
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*([SPACE["md"]] * 4))
        layout.setSpacing(SPACE["sm"])
        self.glyph = QLabel(self)
        layout.addWidget(self.glyph)
        text = QVBoxLayout()
        text.setSpacing(SPACE["2xs"])
        self.title = QLabel(LABELS[index], self)
        self.number = QLabel("—", self)
        text.addWidget(self.title)
        text.addWidget(self.number)
        layout.addLayout(text, 1)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.restyle()

    def paintEvent(self, event):
        # 按组件画廊的整卡按钮绘制，避开主窗口给普通按钮设置的最小内容高度。
        dark = isDarkTheme()
        accent = themeColor()
        border = ui_hover_colors(dark)["line"] if self.underMouse() else ui_color("line", dark)
        fill = QColor(ui_color("control", dark))
        if self.isChecked():
            fill = QColor(accent)
            fill.setAlphaF(0.12)
        if self.isChecked() or self.hasFocus():
            border = accent
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            line = UI_V2["line"]["width"]
            radius = UI_V2["radius"]["card"]
            painter.setPen(QPen(QColor(border), line))
            painter.setBrush(fill)
            painter.drawRoundedRect(self.rect().adjusted(line, line, -line, -line), radius, radius)

    def restyle(self):
        dark = isDarkTheme()
        self.update()
        self.title.setStyleSheet(ui_qss("body") + f"color:{ui_color('body', dark)};")
        style = UI_V2["type"]["number"]
        self.number.setStyleSheet(f"font-size:{style['size']}px;font-weight:{style['weight']};"
                                  f"color:{ui_color('number', dark)};")
        icon = (FluentIcon.LIBRARY, FluentIcon.ACCEPT, FluentIcon.HISTORY, FluentIcon.MORE)[self.index]
        color = SEMANTIC[("info", "success", "warning", "info")[self.index]]
        self.glyph.setPixmap(icon.icon(color=QColor(color)).pixmap(SPACE["lg"]))

    def count(self, value):
        label = "—" if value is None else f"{value:,}"
        self.number.setText(label)
        self.setAccessibleName(f"{LABELS[self.index]} {label}")


class LeaseLogin(QDialog):
    """验证码由使用人输入，收款账号和令牌仅供这次同步使用。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("收款后台登录")
        self.setMinimumWidth(SIZE["dialog_min_w"])
        self.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        root = QVBoxLayout(self)
        root.setContentsMargins(*([SPACE["lg"]] * 4))
        root.setSpacing(SPACE["sm"])
        root.addWidget(CaptionLabel(service_url(), self))
        self.method = ComboBox(self)
        self.method.addItems(["账号登录", "已有令牌"])
        root.addWidget(self.method)
        self.username = LineEdit(self)
        self.secret = PasswordLineEdit(self)
        self.username.setPlaceholderText("后台账号")
        root.addWidget(self.username)
        root.addWidget(self.secret)

        # 图片只展示给用户，切换认证方式不复用上一种输入。
        self.code = LineEdit(self)
        self.code.setPlaceholderText("验证码")
        self.image = QLabel(self)
        self.reload = PushButton("获取验证码", self)
        self.reload.clicked.connect(self._request_code)
        code_row = QHBoxLayout()
        for control in (self.code, self.image, self.reload):
            code_row.addWidget(control)
        root.addLayout(code_row)
        self.message = CaptionLabel("账号、密码与令牌不保存。", self)
        root.addWidget(self.message)
        accept = PrimaryPushButton("同步账单", self)
        accept.clicked.connect(self._accept)
        root.addWidget(accept)
        self.code_task = None
        self.uuid = None
        self.method.currentIndexChanged.connect(self._method_changed)
        self._method_changed()

    def _method_changed(self):
        credentials = self.method.currentIndex() == 0
        self.secret.clear()
        self.secret.setPlaceholderText("后台密码" if credentials else "后台令牌")
        for control in (self.username, self.image, self.reload):
            control.setVisible(credentials)
        self.code.setVisible(credentials and self.uuid != "")

    def _request_code(self):
        if self.code_task:
            return
        self.reload.setEnabled(False)
        self.code.clear()
        self.uuid = None
        self.image.clear()
        self.message.setText("正在获取验证码")
        self.code_task = PaymentTask(lambda *_: captcha())
        self.code_task.signals.done.connect(self._code_ready)
        self.code_task.signals.failed.connect(self._finished)
        QThreadPool.globalInstance().start(self.code_task)

    def _finished(self, message):
        self.code_task = None
        self.reload.setEnabled(True)
        self.message.setText(message)

    def _code_ready(self, result):
        uuid, image = result
        if uuid:
            pixmap = QPixmap()
            if not pixmap.loadFromData(image):
                self._finished("无法显示验证码，请重新获取。")
                return
            self.image.setPixmap(pixmap.scaledToHeight(SIZE["table_row"], Qt.TransformationMode.SmoothTransformation))
        self.uuid = uuid
        self.code.setVisible(bool(uuid) and self.method.currentIndex() == 0)
        self.reload.setText("换一张")
        self._finished("验证码已更新" if uuid else "本次登录无需验证码。")

    def _accept(self):
        if not self.secret.text().strip():
            self.message.setText("请填写后台密码或令牌。")
            return
        if self.method.currentIndex() == 0:
            if not self.username.text().strip():
                self.message.setText("请填写后台账号。")
                return
            if self.uuid is None:
                self._request_code()
                return
            if self.uuid and not self.code.text().strip():
                self.message.setText("请填写验证码。")
                return
        self.accept()

    def credentials(self):
        if self.method.currentIndex():
            return self.secret.text()
        return {"username": self.username.text().strip(), "password": self.secret.text(),
                "code": self.code.text().strip(), "uuid": self.uuid}


class PaymentSession(QObject):
    """主窗口和弹出面板共用一份快照，同一时间只允许一次预填或同步。"""

    changed = Signal(object, object)
    status = Signal(str)

    def __init__(self, parent, cache, source):
        super().__init__(parent)
        self.task = None
        self.message = ""
        self.ledger = Ledger()
        self.model = CollectionView(self.ledger)
        self.cache = cache or Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.AppLocalDataLocation)) / "AutoWork" / "device_payments.json"
        self.source = source or Path(QStandardPaths.writableLocation(
            QStandardPaths.StandardLocation.DesktopLocation)) / "设备支付状态.xlsx"

    def start(self):
        if self.cache.is_file():
            self.run(lambda *_: Ledger.load(self.cache), "正在读取本地快照", persist=False)
        elif self.source.is_file():
            self.import_history(self.source)
        else:
            self._notify("未找到设备支付状态表，请选择预填历史。")

    def import_history(self, path):
        ledger = self.ledger
        self.run(lambda *_: ledger.imported(read_history(path)), "正在预填 2026 年 1 至 11 月")

    def run(self, action, message, *, persist=True):
        if self.task:
            return
        self._persist = persist
        self.task = PaymentTask(action)
        self.task.signals.failed.connect(self._failed)
        self.task.signals.done.connect(self._done)
        self.task.signals.progress.connect(self._progress)
        self._notify(message)
        QThreadPool.globalInstance().start(self.task)

    def _notify(self, message):
        self.message = message
        self.status.emit(message)

    def apply_local(self, ledger, message="已更新"):
        """本地映射修改立即生效并落盘，不占用后台同步任务。"""
        if self.task:
            self._notify("正在同步账单，请完成后再修改归属。")
            return False
        try:
            model = CollectionView(ledger)
            if ledger != self.ledger:
                ledger.save(self.cache)
        except (ValueError, KeyError, OSError, TypeError):
            self._notify("归属保存失败，未修改原数据。")
            return False
        self.ledger, self.model = ledger, model
        self._notify(message)
        self.changed.emit(ledger, model)
        return True

    def cancel(self):
        if self.task:
            self.task.cancel.set()
            self._notify("正在取消，保留上次结果。")

    def _progress(self, index, total):
        if self.task and not self.task.cancel.is_set():
            self._notify(f"正在核对月度账单　{index} / {total}")

    def _failed(self, message):
        self.task = None
        self._notify(message)

    def _done(self, result):
        if self.task and self.task.cancel.is_set():
            self._failed("已取消，保留原数据。")
            return
        try:
            model = CollectionView(result)
            if self._persist and result.bindings and result != self.ledger:
                result.save(self.cache)
        except (ValueError, KeyError, OSError, TypeError):
            self._failed("快照无法保存或校验失败，保留原数据。")
            return
        self.task = None
        self.ledger, self.model = result, model
        self._notify("")
        self.changed.emit(result, model)


class PaymentHub(PivotPage):
    """设备收款的三个子页共用账期，查询条件在各页独立保留。"""

    def __init__(self, parent=None, *, cache=None, source=None, session=None):
        super().__init__(parent)
        self.setObjectName("paymentHub")
        self.setWindowTitle("设备收款")
        self.session = session or PaymentSession(self, cache, source)

        self.tables_page = self.addPage(PaymentPage(self, TABLES), "逐桌明细", FluentIcon.LIBRARY)
        self.rooms_page = self.addPage(PaymentPage(self, ROOMS), "催款球房", FluentIcon.HOME)
        self.trial_page = self.addPage(PaymentPage(self, TRIALS), "已付仍试用", FluentIcon.INFO)
        self.lock_pivot_width()
        for page in self.pages():
            page.month.currentIndexChanged.connect(self._sync_month)
        if session is None:
            QTimer.singleShot(0, self, self.session.start)

    def _sync_month(self, index):
        # 弹出面板会把子页移出 stack，仍按注册列表同步账期。
        for page in self.pages():
            if page.month.currentIndex() != index:
                with QSignalBlocker(page.month):
                    page.month.setCurrentIndex(index)
                page._reset()

    def create_popout(self, parent):
        return PaymentHub(parent, session=self.session)

    def _on_popout(self):
        window = self.window().open_hub_popout(self)
        if window is None:
            return
        current = self.stack.currentWidget()
        target = window.hub.pages()[self.stack.currentIndex()]
        target.copy_filters(current)
        window.hub.switchTo(target)

    def _apply_table_smooth_all(self):
        for page in self.pages():
            page.apply_smooth_mode()

    def detach_workers(self):
        # 关闭弹出面板时主窗口仍在使用同一任务。
        if self.session.parent() is self:
            self.session.cancel()

    def closeEvent(self, event):
        self.detach_workers()
        super().closeEvent(event)


class PaymentPage(QWidget):
    """按逐桌明细、催款球房或试用核对展示同一份收款记录。"""

    def __init__(self, hub, view):
        super().__init__(hub)
        self.setObjectName(view)
        self.view = view
        self.session = hub.session
        self.ledger = Ledger()
        self.page = 0
        self.status_index = 0
        self.cards = []
        self.group_rows = []
        self.filtered_rows = []
        self._setup()
        self._style()
        qconfig.themeChangedFinished.connect(self._style)
        qconfig.themeColorChanged.connect(self._style)
        self.session.changed.connect(self._set_data)
        self.session.status.connect(self._status)
        self._set_data(self.session.ledger, self.session.model)
        if self.session.message:
            self._status(self.session.message)

    @property
    def task(self):
        return self.session.task

    def apply_smooth_mode(self):
        apply_table_smooth_mode(self.table, panel="management")

    def _setup(self):
        root = QVBoxLayout(self)
        root.setSpacing(SPACE["sm"])
        root.setContentsMargins(*([SPACE["md"]] * 4))
        head = QHBoxLayout()
        head.setSpacing(SPACE["xs"])
        self.heading = QLabel("账期", self)
        head.addWidget(self.heading)
        self.before = ToolButton(FluentIcon.LEFT_ARROW, self)
        self.before.setToolTip("上月")
        self.month = ComboBox(self)
        self.month.setAccessibleName("账期")
        self.month.setFixedWidth(SIZE["field_narrow"])
        self.after = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self.after.setToolTip("下月")
        self.before.clicked.connect(lambda: self.month.setCurrentIndex(self.month.currentIndex() - 1))
        self.after.clicked.connect(lambda: self.month.setCurrentIndex(self.month.currentIndex() + 1))
        self.month.currentIndexChanged.connect(self._reset)
        self.origin = CaptionLabel(self)
        for widget in (self.before, self.month, self.after, self.origin):
            head.addWidget(widget)
        head.addStretch()
        self.import_btn = PushButton(FluentIcon.FOLDER, "预填历史", self)
        self.import_btn.clicked.connect(self._choose)
        self.sync = PrimaryPushButton(FluentIcon.SYNC, "同步账单", self)
        self.sync.clicked.connect(self._sync)
        self.stop = PushButton("取消", self)
        self.stop.clicked.connect(self.session.cancel)
        self.stop.hide()
        for widget in (self.import_btn, self.sync, self.stop):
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
        self.channel.setToolTip("按接口支付渠道筛选（微信 / 手动）")
        self.channel.setAccessibleName("付款渠道")
        for box in (self.pay_state, self.channel):
            box.setFixedWidth(SIZE["field_narrow"])
            box.currentIndexChanged.connect(self._reset)
        self.bill_state = None
        if self.view == TABLES:
            self.bill_state = ComboBox(self)
            self.bill_state.setToolTip("按表格账单状态筛选（未绑账单 / 未绑合同等）")
            self.bill_state.setAccessibleName("账单状态")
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
        self.pending = PushButton("冲突处理", self)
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
        self.table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
        self.table.horizontalHeader().setSectionsClickable(True)
        self.table.horizontalHeader().sectionClicked.connect(self._period_header)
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
        self.details.clicked.connect(lambda: self._open(self.table.currentRow(), self.table.currentColumn()))
        self.prev = ToolButton(FluentIcon.LEFT_ARROW, self)
        self.prev.setToolTip("上一页")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.pager = CaptionLabel(self)
        self.next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self.next.setToolTip("下一页")
        self.next.clicked.connect(lambda: self._move(1))
        for widget in (self.details, self.prev, self.pager, self.next):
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
        month = self.month.currentText()
        if self.task or not self.ledger.bindings or month < CUTOVER:
            return
        auth = os.environ.get("AUTOWORK_LEASE_TOKEN", "").strip()
        if not auth:
            dialog = LeaseLogin(self)
            accepted = dialog.exec()
            auth = dialog.credentials() if accepted else None
            dialog.secret.clear()
            dialog.deleteLater()
            if not accepted:
                return
        ledger = self.ledger
        self.session.run(lambda cancel, report: ledger.synced(
            month, fetch_bills(auth, month, cancel, report)), f"正在同步 {month}")

    def _status(self, message):
        running = self.task is not None
        self.stop.setVisible(running)
        self.stop.setEnabled(running and not self.task.cancel.is_set())
        self.month.setEnabled(not running)
        self.import_btn.setEnabled(not running)
        if running:
            for widget in (self.before, self.after, self.sync):
                widget.setEnabled(False)
        elif message:
            self._render()
        self.info.setText(message)

    def _set_data(self, ledger, model=None):
        current = self.month.currentText()
        initial = not self.ledger.bindings
        self.ledger = ledger
        self.model = model or CollectionView(ledger)
        self.months = available_months(ledger)
        if initial or current not in self.months:
            current = max(ledger.snapshots, default=HISTORY[-1])
        for box, values, selected in (
                (self.month, self.months, current),
                (self.owner, ["全部销售"] + sorted({r.owner for r in ledger.bindings if r.owner}), self.owner.currentText()),
                (self.mode, ["收费模式"] + sorted({r.mode for r in ledger.bindings if r.mode}), self.mode.currentText())):
            box.blockSignals(True)
            box.clear()
            box.addItems(values)
            box.setCurrentIndex(values.index(selected) if selected in values else 0)
            box.blockSignals(False)
        self._reset()

    def _reset(self):
        self.delay.stop()
        self.page = 0
        self._render()

    def copy_filters(self, source=None):
        # 弹出时带上当前条件，之后两边各自筛选。重置只清本页条件。
        if source is not None:
            self.month.setCurrentIndex(source.month.currentIndex())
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
        self._reset()

    def _filter_status(self, index):
        self.status_index = index
        with QSignalBlocker(self.pay_state):
            self.pay_state.setCurrentIndex(0)
        self._reset()

    def _move(self, delta):
        self.page += delta
        self._render()

    def _period_header(self, col):
        if col in self.month_columns:
            self.month.setCurrentIndex(self.months.index(self.month_columns[col]))

    def _selection(self):
        self.details.setEnabled(bool(self.table.selectedItems()))

    def _table_rows(self, all_rows, unpaid, month, ready):
        # 只按选中月份的展示值分组。接口未同步时没有可判断的支付状态。
        buckets = [all_rows, [], unpaid, []]
        if ready:
            for row in all_rows:
                state = self.model.payment(row, month)
                if state == "已付":
                    buckets[1].append(row)
                elif state != "未付":
                    buckets[3].append(row)
        for i, card in enumerate(self.cards):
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
        live = month >= CUTOVER
        ready = not live or month in self.ledger.snapshots
        self._fill_combo(self.pay_state, ["全部支付状态"] + sorted(
            {self.model.payment(r, month) for r in self.ledger.bindings}))
        channels = sorted({b.channel_text for b in self.ledger.snapshots.get(month, [])
                           if b.channel} - {"—"})
        self._fill_combo(self.channel, ["全部渠道"] + channels)
        if self.bill_state is not None:
            self._fill_combo(self.bill_state, ["全部账单状态"] + sorted(
                {r.state for r in self.ledger.bindings if r.state}))
        self.origin.setText(("接口账单　" + self.ledger.updated[month] if ready else "接口待同步")
                            if live else "表格预填")
        index = self.month.currentIndex()
        self.before.setEnabled(not self.task and index > 0)
        self.after.setEnabled(not self.task and index < len(self.months) - 1)
        self.sync.setEnabled(live and bool(self.ledger.bindings) and not self.task)
        unmatched_count = len(self.model.unmatched.get(month, []))
        self.pending.setVisible(bool(unmatched_count))
        self.pending.setText(f"冲突处理 ({unmatched_count})" if unmatched_count else "冲突处理")
        all_rows, unpaid, rooms, trials = self.model.groups(
            month, self.search.text(),
            self.owner.currentText() if self.owner.currentIndex() > 0 else "",
            self.mode.currentText() if self.mode.currentIndex() > 0 else "",
            pay_state=self.pay_state.currentText() if self.pay_state.currentIndex() > 0 else "",
            channel=self.channel.currentText() if self.channel.currentIndex() > 0 else "",
            bill_state=(self.bill_state.currentText()
                        if self.bill_state is not None and self.bill_state.currentIndex() > 0 else ""))
        if self.view == TABLES:
            rows = self._table_rows(all_rows, unpaid, month, ready)
            note = (
                "每行对应一条桌台绑定。斜杠表示未知或不适用。",
                "选中账期内标为已付的桌台。",
                "选中账期内标为未付的桌台，含试用和未绑账单记录。",
                "除已付、未付以外的状态，含买断、未填和待核对。"
            )[self.status_index]
        elif self.view == ROOMS:
            rows = rooms
            note = "同一场地只列一次。催款前请核实当期应付、减免与到账情况。"
        else:
            rows = [r for r in trials if month in self.model.paid[r.row]] if self.only.isChecked() else trials
            note = "曾有已付记录且仍标为试用。首个已付月按现有记录计算，当前试用状态需到后台核实。"
        self.description.setText(note)
        self.filtered_rows = list(rows)
        count = len(rows)
        pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
        self.page = max(0, min(self.page, pages - 1))
        self.group_rows = rows[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]
        self.pager.setText(f"{self.page + 1} / {pages}")
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < pages)
        self._fill_table(index)
        if self.task:
            return
        if not self.ledger.bindings:
            message = "暂无绑定，请预填历史。"
        elif not ready and (self.status_index or self.view == ROOMS
                            or self.view == TRIALS and self.only.isChecked()):
            message = "该月尚未同步，未计算收款结果。"
        elif self.view == ROOMS:
            message = f"共 {count} 家球房　{sum(map(len, rows))} 桌待核实"
        else:
            message = f"共 {count:,} 条　{len({r.venue for r in rows if r.venue})} 家球房"
            if self.view == TABLES and live and ready:
                message += f"　当期已关联 {sum((r.row, month) in self.model.matches for r in rows)} 条"
        if self.model.unmatched.get(month):
            message += f"　{len(self.model.unmatched[month])} 笔账单待核"
        self.info.setText(message)

    def _fill_table(self, index):
        table = self.table
        table.clearSelection()
        table.setCurrentCell(-1, -1)
        self.month_columns = {}
        self.current_months = []
        if self.view == ROOMS:
            headers = ["球房", "场地号", "销售负责人", "未付桌数", "未付桌号"]
        else:
            headers = ["球房", "桌号", "销售负责人", "收费模式", "付款渠道"]
            if self.view == TRIALS:
                headers += ["首个已付月", "最近已付月", "试用依据", "账单状态", "账单编号"]
            else:
                start = min(max(index - 3, 0), len(self.months) - 5)
                months = self.months if self.wide.isChecked() else self.months[start:start + 5]
                self.current_months = list(reversed(months))
                self.month_columns = dict(enumerate(self.current_months, len(headers)))
                headers += list(self.month_columns.values())

        table.setUpdatesEnabled(False)
        try:
            table.clearContents()
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setRowCount(len(self.group_rows))
            header = table.horizontalHeader()
            header.setMinimumSectionSize(SIZE["button_min_w"])
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            for col, key in enumerate(headers):
                if col in self.month_columns:
                    item = table.horizontalHeaderItem(col)
                    item.setToolTip("表格预填" if key < CUTOVER else "接口账单")
                    if key == self.month.currentText():
                        item.setForeground(themeColor())
                if col == 0 or (self.view == ROOMS and col == 4):
                    header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
                    table.setColumnWidth(col, SIZE["field_wide"] if col else SIZE["field_mid"])
            for i, value in enumerate(self.group_rows):
                if self.view == ROOMS:
                    row = value[0]
                    owners = "、".join(sorted({r.owner for r in value if r.owner}))
                    cells = [row.club, row.venue, owners, str(len(value)), "、".join(r.no for r in value)]
                else:
                    row = value
                    bill = self.model.matches.get((row.row, self.month.currentText()))
                    cells = [row.club, row.no, row.owner, row.mode, bill.channel_text if bill else "—"]
                    if self.view == TRIALS:
                        paid = self.model.paid[row.row]
                        source = self.model.trial_flags.get(row.row)
                        cells.extend([paid[0], paid[-1], source[0] + " 账单" if source else "表格收费模式",
                                      row.state, row.code])
                    else:
                        cells.extend(self.model.payment(row, m) for m in self.month_columns.values())
                for col, label in enumerate(cells):
                    item = QTableWidgetItem(label or "—")
                    if self.view == ROOMS and col == 3:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if col in self.month_columns:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        role = {"已付": "success", "未付": "warning", "待核对": "danger"}.get(label)
                        if role:
                            color = QColor(SEMANTIC[role])
                            item.setForeground(color.lighter(135) if isDarkTheme() else color.darker(128))
                        elif label in ("待同步", "未匹配", "/"):
                            item.setForeground(QColor(ui_color("secondary", isDarkTheme())))
                        if self.month_columns[col] == self.month.currentText():
                            shade = themeColor()
                            shade.setAlpha(28)
                            item.setBackground(shade)
                    if col == 0 or headers[col] in ("未付桌号", "账单编号"):
                        item.setToolTip(label)
                    table.setItem(i, col, item)
            table.scrollToTop()
            table.horizontalScrollBar().setValue(0)
        finally:
            table.setUpdatesEnabled(True)
        self._selection()

    def _dialog(self, title):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setMinimumWidth(SIZE["dialog_min_w"])
        dialog.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(*([SPACE["lg"]] * 4))
        layout.setSpacing(SPACE["sm"])
        return dialog, layout

    def _show_text(self, title, message, copy_text="", label="复制桌号"):
        dialog, layout = self._dialog(title)
        content = TextEdit(dialog)
        content.setReadOnly(True)
        content.setPlainText(message)
        content.setMinimumHeight(SIZE["field_wide"])
        layout.addWidget(content)
        bar = QHBoxLayout()
        bar.addStretch()
        close = PushButton("关闭", dialog)
        close.clicked.connect(dialog.reject)
        bar.addWidget(close)
        if copy_text:
            copy = PrimaryPushButton(label, dialog)

            def copy_content():
                QApplication.clipboard().setText(copy_text)
                copy.setText("已复制")

            copy.clicked.connect(copy_content)
            bar.addWidget(copy)
        layout.addLayout(bar)
        dialog.exec()
        dialog.deleteLater()

    def _show_pending(self):
        dialog = ConflictDialog(self, self.month.currentText())
        dialog.exec()
        dialog.deleteLater()

    def _export(self):
        from core.utils import show_info_bar
        month = self.month.currentText()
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
        if self.view == ROOMS:
            header = ["球房", "场地号", "销售负责人", "未付桌数", "未付桌号"]
            rows = [[g[0].club, g[0].venue, "、".join(sorted({r.owner for r in g if r.owner})),
                     str(len(g)), "、".join(r.no for r in g)] for g in data]
        elif self.view == TRIALS:
            header = ["球房", "场地号", "桌号", "销售负责人", "收费模式", "首个已付月", "最近已付月",
                      "试用依据", "账单状态", "表格账单编号", f"{month}付款渠道"]
            rows = []
            for r in data:
                paid = self.model.paid[r.row]
                source = self.model.trial_flags.get(r.row)
                bill = self.model.matches.get((r.row, month))
                rows.append([r.club, r.venue, r.no, r.owner, r.mode, paid[0], paid[-1],
                             source[0] + " 账单" if source else "表格收费模式", r.state, r.code,
                             bill.channel_text if bill else "—"])
        else:
            months = list(self.current_months or self.month_columns.values())
            header = (["球房", "场地号", "桌号", "销售负责人", "收费模式", "账单状态", "表格账单编号"]
                      + months + [f"{month}支付状态", "付款渠道", "系统合同号", "账单 ID", "减免后金额",
                                  "实付桌数", "归属方式"])
            rows = []
            for r in data:
                bill = self.model.matches.get((r.row, month))
                rows.append([r.club, r.venue, r.no, r.owner, r.mode, r.state, r.code]
                            + [self.model.payment(r, m) for m in months]
                            + [self.model.payment(r, month),
                               bill.channel_text if bill else "—",
                               bill.contract if bill else "—", bill.id if bill else "—",
                               bill.payable if bill else "—",
                               str(bill.pay_count) if bill and bill.pay_count is not None else "—",
                               ("人工归属" if (r.row, month) in self.model.manual_matched
                                else "自动匹配") if bill else "—"])
        try:
            count = export_xlsx(path, header, rows, sheet_title=view_name)
        except (OSError, PermissionError) as error:
            show_info_bar(f"导出失败：{error}", "error", title="导出失败", parent=self)
            return
        show_info_bar(f"已导出 {count} 条到 {os.path.basename(path)}", "success",
                      title="导出成功", parent=self, duration=5000)

    def _open(self, index, column):
        if not 0 <= index < len(self.group_rows):
            return
        month = self.month_columns.get(column, self.month.currentText())
        row = self.group_rows[index]
        if self.view == ROOMS:
            tables = "、".join(r.no for r in row)
            name = row[0].club
            draft = (f"{name}，您好！{month} 的 {tables} 暂未查到缴费记录，"
                     "麻烦核对一下。如已付款，请告知付款时间，谢谢。")
            bills = sorted({r.code if month < CUTOVER else self.model.matches[r.row, month].id for r in row})
            lines = [f"{name}　{len(row)} 桌", f"未付桌号　{tables}", "账单编号　" + "、".join(bills),
                     "", "催款文案", draft, "", "仅复制到剪贴板，不会发送消息。"]
            self._show_text("催款明细", "\n".join(lines), draft, "复制文案")
            return

        paid = self.model.paid[row.row]
        latest = self.model.trial_flags.get(row.row)
        lines = [f"{row.club or '未填球房'}　{row.no}　{row.owner}",
                 f"场地号　{row.venue or '未填'}　表格账单编号　{row.code or '未填'}",
                 f"表格收费模式　{row.mode}　账单类型　{row.kind}　账单状态　{row.state}",
                 f"已付月份　{'、'.join(paid) or '暂无'}"]
        if latest:
            lines.append(f"{latest[0]} 接口试用标记　{'是' if latest[1] else '否'}")
        if self.model.trial(row) and paid:
            lines.append("已有已付记录，试用状态待后台核实。")
        lines.extend(["", f"{month}　{self.model.payment(row, month)}"])
        if month < CUTOVER:
            lines.append(f"支付情况 第 {row.row} 行　原值　{row.history.get(month) or '未填'}")
        elif (bill := self.model.matches.get((row.row, month))):
            lines.extend([f"合同编号　{bill.contract}　账单 ID　{bill.id}",
                          f"订单 ID　{bill.order}　覆盖 {bill.count} 桌",
                          f"实付桌数　{bill.pay_count if bill.pay_count is not None else '—'}　"
                          f"付款渠道　{bill.channel_text}",
                          f"整笔减免后金额　{bill.payable or '未提供'}"])
            if (row.row, month) in self.model.manual_matched:
                lines.append("归属方式　人工在冲突处理中指定")
        lines.extend(["", "逐月支付情况"])
        lines.extend(f"{m}　{self.model.payment(row, m)}" for m in reversed(self.months))
        self._show_text("桌台详情", "\n".join(lines), row.no)


class ConflictDialog(QDialog):
    """待核与跨订单冲突账单的人工归属窗口，确认后写入本地映射并即时刷新。"""

    def __init__(self, page, month):
        super().__init__(page)
        self.page = page
        self.session = page.session
        self.month = month
        self.bills = []
        self.checked_rows = set()
        self.setWindowTitle(f"{month} 待核与冲突处理")
        self.setMinimumSize(SIZE["window_min_w"], SIZE["window_min_h"])
        self.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        root = QVBoxLayout(self)
        root.setSpacing(SPACE["sm"])

        top = QHBoxLayout()
        self.hint = CaptionLabel(self)
        self.hint.setWordWrap(True)
        top.addWidget(self.hint, 1)
        export_btn = PushButton(FluentIcon.SAVE, "导出待核", self)
        export_btn.clicked.connect(self._export_pending)
        top.addWidget(export_btn)
        root.addLayout(top)

        self.bill_table = TableWidget(self)
        self.bill_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bill_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bill_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.bill_table.verticalHeader().hide()
        self.bill_table.setWordWrap(False)
        self.bill_table.setMaximumHeight(SIZE["overview_card"] * 3)
        self.bill_table.itemSelectionChanged.connect(self._bill_selected)
        root.addWidget(self.bill_table)

        self.target_label = BodyLabel("选中上方一笔账单后，勾选要归属的桌台行：", self)
        root.addWidget(self.target_label)
        bar = QHBoxLayout()
        self.keyword = SearchLineEdit(self)
        self.keyword.setPlaceholderText("桌号、球房、场地号、表格合同编号")
        self.same_club = CheckBox("仅看同球房", self)
        self.same_club.setChecked(True)
        self.same_club.toggled.connect(self._fill_candidates)
        self.keyword.textChanged.connect(self._fill_candidates)
        bar.addWidget(self.keyword, 1)
        bar.addWidget(self.same_club)
        root.addLayout(bar)

        self.candidates = QListWidget(self)
        self.candidates.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.candidates.itemChanged.connect(self._item_toggled)
        root.addWidget(self.candidates, 1)
        self.message = CaptionLabel("人工归属保存在本地快照，不修改原 Excel 或后台数据；保存后立即可见，后续同步继续生效。", self)
        self.message.setWordWrap(True)
        root.addWidget(self.message)

        foot = QHBoxLayout()
        foot.addStretch()
        close = PushButton("关闭", self)
        close.clicked.connect(self.reject)
        self.clear_btn = PushButton("清除归属", self)
        self.clear_btn.clicked.connect(self._clear_link)
        save = PrimaryPushButton("保存归属", self)
        save.clicked.connect(self._save_link)
        for btn in (self.clear_btn, save, close):
            foot.addWidget(btn)
        root.addLayout(foot)

        self.session.changed.connect(self._on_data)
        self.finished.connect(self._disconnect)
        self._reload()

    def _disconnect(self, *_):
        try:
            self.session.changed.disconnect(self._on_data)
        except (RuntimeError, TypeError):
            pass

    def _on_data(self, *_):
        self._reload()

    def current_bill(self):
        row = self.bill_table.currentRow()
        return self.bills[row] if 0 <= row < len(self.bills) else None

    def _reload(self):
        previous = self.current_bill()
        previous_id = previous.id if previous else None
        self.bills = list(self.session.model.unmatched.get(self.month, []))
        reasons = self.session.model.reasons
        self.bill_table.blockSignals(True)
        self.bill_table.clearContents()
        headers = ["合同号", "球房", "桌数", "减免后金额", "接口状态", "付款渠道", "账单 ID", "未自动归属原因"]
        self.bill_table.setColumnCount(len(headers))
        self.bill_table.setHorizontalHeaderLabels(headers)
        self.bill_table.setRowCount(len(self.bills))
        self.bill_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.bill_table.horizontalHeader().setStretchLastSection(True)
        for i, b in enumerate(self.bills):
            why = reasons.get(b.id) or b.issue or "无法唯一对应桌台"
            for j, value in enumerate([b.contract or "未填", b.club or "未知",
                                       f"{b.count} / 实付 {b.pay_count if b.pay_count is not None else '—'}",
                                       b.payable or "—", b.payment, b.channel_text, b.id, why]):
                item = QTableWidgetItem(value)
                if len(value) > 40:
                    item.setToolTip(value)
                self.bill_table.setItem(i, j, item)
        index = next((i for i, b in enumerate(self.bills) if b.id == previous_id), 0)
        self.bill_table.setCurrentCell(index if self.bills else -1, 0 if self.bills else -1)
        self.bill_table.blockSignals(False)
        self.hint.setText(
            f"{self.month} 共 {len(self.bills)} 笔账单未自动落到桌台（含跨订单冲突）。"
            "下方按球房与编号辅助排序，请核对后勾选归属。")
        self._bill_selected()

    def _bill_selected(self):
        bill = self.current_bill()
        has = bill is not None
        for widget in (self.keyword, self.same_club, self.candidates, self.clear_btn):
            widget.setEnabled(has)
        if not has:
            self.candidates.clear()
            self.checked_rows.clear()
            self.target_label.setText("当前账期没有待处理账单。" if not self.bills else "请先选择一笔账单。")
            return
        self.checked_rows = set(self.session.ledger.manual_links.get(bill.id, []))
        with QSignalBlocker(self.keyword):
            self.keyword.clear()
        linked = bool(bill.id in self.session.ledger.manual_links)
        self.target_label.setText(
            f"账单 {bill.id}（{bill.club or '未知球房'}　合同 {bill.contract or '未填'}　"
            f"{bill.payment}　{bill.count} 桌）当前已勾选 {len(self.checked_rows)} 行"
            + ("，已有人工归属。" if linked else "。"))
        self._fill_candidates()

    def _fill_candidates(self):
        bill = self.current_bill()
        self.candidates.blockSignals(True)
        self.candidates.clear()
        if bill is None:
            self.candidates.blockSignals(False)
            return
        term = self.keyword.text().strip().casefold()
        only_club = self.same_club.isChecked() and bool(bill.club)
        ledger_rows = self.session.ledger.bindings
        pool = [r for r in ledger_rows if not only_club or r.club == bill.club]
        if term:
            pool = [r for r in pool if any(term in s.casefold()
                                         for s in (r.no, r.club, r.venue, r.code))]
        state_rank = {"未付": 0, "未匹配": 1, "待核对": 2, "已付": 3}
        pool.sort(key=lambda r: (r.club != bill.club, r.state != "生效中",
                                 state_rank.get(self.session.model.payment(r, self.month), 4), r.no))
        for r in pool[:600]:
            state = self.session.model.payment(r, self.month)
            manual = "人工" if (r.row, self.month) in self.session.model.manual_matched else ""
            label = (f"第 {r.row} 行　{r.no}　{r.club or '未填球房'}　场地 {r.venue or '—'}　"
                     f"当前 {state}{manual}　表格状态 {r.state}　编号 {r.code or '无'}")
            item = QListWidgetItem(label)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, r.row)
            item.setCheckState(Qt.CheckState.Checked if r.row in self.checked_rows else Qt.CheckState.Unchecked)
            self.candidates.addItem(item)
        if len(pool) > 600:
            self.message.setText(f"候选过多，仅显示前 600 行，请用上方搜索框按桌号或场地号缩小范围。")
        self.candidates.blockSignals(False)

    def _item_toggled(self, item):
        number = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_rows.add(number)
        else:
            self.checked_rows.discard(number)

    def _apply(self, bill_id, rows, message):
        if self.session.apply_local(self.session.ledger.with_manual_link(bill_id, rows), message):
            self.message.setText(message)
            self._reload()

    def _save_link(self):
        bill = self.current_bill()
        if bill is None:
            return
        if not self.checked_rows:
            self.message.setText("请至少勾选一个桌台行，或点「清除归属」取消人工归属。")
            return
        self._apply(bill.id, self.checked_rows, f"账单 {bill.id} 已人工归属到 {len(self.checked_rows)} 行。")

    def _clear_link(self):
        bill = self.current_bill()
        if bill is not None:
            self._apply(bill.id, [], f"已清除账单 {bill.id} 的人工归属。")

    def _export_pending(self):
        from core.utils import show_info_bar
        if not self.bills:
            self.message.setText("当前没有可导出的待核账单。")
            return
        default = f"待核账单_{self.month}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出待核账单", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = ["账单 ID", "合同号", "球房", "桌号", "设备数", "实付桌数", "减免后金额",
                  "接口支付状态", "付款渠道", "订单 ID", "是否人工已排除", "原因"]
        linked_ids = set(self.session.ledger.manual_links)
        rows = [[b.id, b.contract, b.club, b.no, b.count,
                 b.pay_count if b.pay_count is not None else "", b.payable, b.payment,
                 b.channel_text, b.order, "是" if b.id in linked_ids else "",
                 self.session.model.reasons.get(b.id) or b.issue] for b in self.bills]
        try:
            count = export_xlsx(path, header, rows, sheet_title=f"{self.month}待核")
        except OSError as error:
            self.message.setText(f"导出失败：{error}")
            return
        show_info_bar(f"已导出 {count} 条待核账单", "success", title="导出成功", parent=self)


class PaymentWindow(PaymentHub):
    """供独立运维程序和命令行启动使用。"""

    def __init__(self, parent=None, *, cache=None, source=None):
        super().__init__(parent, cache=cache, source=source)
        self.setWindowFlag(Qt.WindowType.Window)
        self.btn_popout.hide()
        self.setMinimumSize(SIZE["window_min_w"], SIZE["window_min_h"])
        self.resize(8 * SIZE["field_mid"], 8 * SIZE["overview_card"])


def main():
    app = QApplication.instance() or QApplication([])
    window = PaymentWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
