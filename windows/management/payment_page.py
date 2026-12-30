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
                                 money_text, read_history, table_rent, table_share)
from core.perf import apply_table_smooth_mode
from core.table_shortcuts import bind_refresh_shortcut, bind_table_copy_shortcut
from database.table_db import natural_sort_key
from windows.management.common import _SortableTableWidget
from windows.pivot_page import PivotPage
from workers.payment_worker import PaymentTask, captcha, fetch_bills, service_url

SPACE = UI_V2["space"]
SIZE = UI_V2["size"]
TABLES, ROOMS, TRIALS = "paymentTables", "paymentRooms", "paymentTrials"
LABELS = ("全部桌台", "选月已付", "选月未付", "其他状态")
PAGE_SIZE_OPTIONS = (30, 60, 100, 200)
DEFAULT_PAGE_SIZE = 200
TABLE_ROW_HEIGHT = 34
TABLE_HEAD_HEIGHT = 30
COLUMN_WIDTHS = {
    "球房": 170, "桌号": 88, "场地号": 96, "销售负责人": 92, "收费模式": 88,
    "付款渠道": 88, "未付桌数": 80, "未付桌号": 380, "首个已付月": 96, "最近已付月": 96,
    "试用依据": 128, "台账状态": 92, "台账编号": 140,
    "合同编号": 152, "合同开始时间": 112, "安装时间": 112, "退单日期": 112,
}
EXTRA_COL_TIPS = {
    "合同编号": "接口合同编号 contractNo（设备绑定合同优先，未绑定回退台账编号对应合同）；单击排序",
    "合同开始时间": "合同表 startTime（合同开始时间）；单击排序",
    "安装时间": "设备表 installTime（安装日期）；单击排序",
    "退单日期": "listext 的 cancelOrderDate（退单/取消订单日期，同步后显示）；单击排序",
}
# 月份状态列升序优先展示催款关注的未付与待核状态，降序则先看已付。
STATUS_SORT_ORDER = {"未付": 0, "待核对": 1, "退款待核": 2, "待同步": 3, "无合同": 4,
                     "未填": 5, "试用": 6, "已付": 7, "/": 8}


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
            self.bill_state.setToolTip("按 Excel 台账账单状态辅助筛选（12 月起支付结果统一按接口数据）")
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
        self.table = _SortableTableWidget(self)
        self.apply_smooth_mode()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setToolTip("单击表头：升序 → 降序 → 还原默认；双击月份表头切换账期")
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

        def action(cancel, report):
            bills, meta = fetch_bills(auth, month, cancel, report, with_meta=True)
            return ledger.synced(month, bills, meta)

        self.session.run(action, f"正在同步 {month}")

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
        self.page_size = source.page_size if source else self.page_size
        with QSignalBlocker(self.size_combo):
            self.size_combo.setCurrentText(f"{self.page_size} 条/页")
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
        if not (text_value.isdigit() and 1 <= int(text_value) <= self._total_pages()):
            return False
        target = int(text_value) - 1
        if target != self.page:
            self.page = target
            self._render()
        return True

    def _total_pages(self):
        return max(1, (len(self.filtered_rows) + self.page_size - 1) // self.page_size)

    def _jump_page(self):
        pages = self._total_pages()
        dialog = QDialog(self)
        dialog.setWindowTitle("跳页")
        dialog.setMinimumWidth(320)
        dialog.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(*([SPACE["lg"]] * 4))
        layout.setSpacing(SPACE["sm"])
        layout.addWidget(BodyLabel(f"当前第 {self.page + 1} 页，共 {pages} 页", dialog))
        edit = LineEdit(dialog)
        edit.setText(str(self.page + 1))
        edit.setPlaceholderText(f"输入 1 到 {pages} 的页码")
        edit.selectAll()
        layout.addWidget(edit)
        error = CaptionLabel(dialog)
        error.setObjectName("jumpError")
        error.setStyleSheet(f"color:{SEMANTIC['danger']};")
        error.setVisible(False)
        layout.addWidget(error)
        bar = QHBoxLayout()
        bar.addStretch(1)
        cancel = PushButton("取消", dialog)
        cancel.clicked.connect(dialog.reject)
        ok = PrimaryPushButton("跳转", dialog)
        bar.addWidget(cancel)
        bar.addWidget(ok)
        layout.addLayout(bar)

        def submit():
            if self._go_page(edit.text()):
                dialog.accept()
            else:
                error.setText(f"页码无效，请输入 1 到 {pages} 之间的整数。")
                error.setVisible(True)
                edit.selectAll()
                edit.setFocus()

        ok.clicked.connect(submit)
        edit.returnPressed.connect(submit)
        dialog.exec()
        dialog.deleteLater()

    def _period_header(self, col):
        # 双击月份表头才切换选中账期；单击留给三态排序，避免排序时把整页月份切走。
        if col in self.month_columns:
            self.month.setCurrentIndex(self.months.index(self.month_columns[col]))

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
            return natural_sort_key(row.mode)
        if title == "台账状态":
            return (row.state or "").lower()
        if title == "台账编号":
            return natural_sort_key(row.code)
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
        base_no = (lambda item: natural_sort_key(item[0].no)) if self.view == ROOMS else (
            lambda item: natural_sort_key(item.no))
        out = sorted(rows, key=base_no)
        if title and title in self.headers:
            out.sort(key=lambda item: self._sort_value(item, title, month), reverse=self._sort_desc)
        return out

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
            self._fill_combo(self.bill_state, ["全部台账状态"] + sorted(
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
                "单击表头排序，双击月份表头切账期；双击月份格看当月详情，点「查看详情」看整台。",
                "选中账期内标为已付的桌台（单击表头可排序）。",
                "选中账期内标为未付的桌台，含试用和未绑账单记录（单击表头可排序）。",
                "除已付、未付以外的状态，含买断、未填和待核对（单击表头可排序）。"
            )[self.status_index]
        elif self.view == ROOMS:
            rows = rooms
            note = "同一场地只列一次。催款前请核实当期应付、减免与到账情况。"
        else:
            rows = [r for r in trials if month in self.model.paid[r.row]] if self.only.isChecked() else trials
            note = "曾有已付记录且仍标为试用。首个已付月按现有记录计算，当前试用状态需到后台核实。"
        self.description.setText(note)
        self.headers = self._column_headers(index)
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

    def _column_headers(self, index):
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
            current_months = [h for h in headers if h in self.months]
            self.current_months = current_months
            self.month_columns = {len(headers) - len(current_months) + i: m
                                  for i, m in enumerate(current_months)}

        table.setUpdatesEnabled(False)
        try:
            table.clearContents()
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(headers)
            table.setRowCount(len(self.group_rows))
            header = table.horizontalHeader()
            header.setMinimumSectionSize(64)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            header.setStretchLastSection(False)
            signature = (self.view, tuple(headers))
            if signature != self._width_signature:
                for col, title in enumerate(headers):
                    table.setColumnWidth(col, COLUMN_WIDTHS.get(title, 88))
                self._width_signature = signature
            for col, key in enumerate(headers):
                item = table.horizontalHeaderItem(col)
                if col in self.month_columns:
                    source = "表格预填" if key < CUTOVER else "接口账单"
                    item.setToolTip(f"{source}；单击按状态排序，双击切换为该月账期")
                    if key == self.month.currentText():
                        item.setForeground(themeColor())
                    else:
                        item.setToolTip(EXTRA_COL_TIPS.get(key) or "单击排序：升序 → 降序 → 还原默认")
            sort_col = headers.index(self._sort_key) if self._sort_key in headers else -1
            if sort_col >= 0:
                header.setSortIndicatorShown(True)
                order = Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder
                table.setSortIndicator(sort_col, order)
            else:
                header.setSortIndicatorShown(False)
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
                        meta = self.model.table_fields(row)
                        cells.extend([meta["contract_no"], meta["contract_start"],
                                      meta["install_time"], meta["cancel_date"]])
                        cells.extend(self.model.payment(row, m) for m in self.month_columns.values())
                for col, label in enumerate(cells):
                    item = QTableWidgetItem(label or "—")
                    if self.view == ROOMS and col == 3:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if col in self.month_columns:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        item.setToolTip(f"双击查看 {self.month_columns[col]} 支付详情")
                        role = {"已付": "success", "未付": "warning", "待核对": "danger"}.get(label)
                        if role:
                            color = QColor(SEMANTIC[role])
                            item.setForeground(color.lighter(135) if isDarkTheme() else color.darker(128))
                        elif label in ("待同步", "无合同", "/"):
                            item.setForeground(QColor(ui_color("secondary", isDarkTheme())))
                        if self.month_columns[col] == self.month.currentText():
                            shade = themeColor()
                            shade.setAlpha(28)
                            item.setBackground(shade)
                    if col == 0 or headers[col] in ("未付桌号", "台账编号"):
                        item.setToolTip(label)
                    table.setItem(i, col, item)
                    table.setRowHeight(i, TABLE_ROW_HEIGHT)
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
                      "试用依据", "台账状态", "台账编号", f"{month}付款渠道"]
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
            header = (["球房", "场地号", "桌号", "销售负责人", "收费模式", "台账状态", "台账编号"]
                      + months + [f"{month}支付状态", "付款渠道", "系统合同号", "账单 ID", "减免后金额",
                                  "收费设备数", "归属方式", "合同编号", "合同开始时间", "安装时间", "退单日期"])
            rows = []
            for r in data:
                bill = self.model.matches.get((r.row, month))
                meta = self.model.table_fields(r)
                rows.append([r.club, r.venue, r.no, r.owner, r.mode, r.state, r.code]
                            + [self.model.payment(r, m) for m in months]
                            + [self.model.payment(r, month),
                               bill.channel_text if bill else "—",
                               bill.contract if bill else "—", bill.id if bill else "—",
                               bill.payable if bill else "—",
                               str(bill.pay_count) if bill and bill.pay_count is not None else "—",
                               _match_kind(self.model, r.row, month) if bill else "—",
                               meta["contract_no"], meta["contract_start"],
                               meta["install_time"], meta["cancel_date"]])
        try:
            count = export_xlsx(path, header, rows, sheet_title=view_name)
        except (OSError, PermissionError) as error:
            show_info_bar(f"导出失败：{error}", "error", title="导出失败", parent=self)
            return
        show_info_bar(f"已导出 {count} 条到 {os.path.basename(path)}", "success",
                      title="导出成功", parent=self, duration=5000)

    def _show_table_dialog(self, row):
        dialog = TableDetailDialog(self, self.model, row, self.months)
        dialog.exec()
        dialog.deleteLater()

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
        if self.view == ROOMS:
            month = self.month_columns.get(column, self.month.currentText())
            tables = "、".join(r.no for r in row)
            name = row[0].club
            draft = (f"{name}，您好！{month} 的 {tables} 暂未查到缴费记录，"
                     "麻烦核对一下。如已付款，请告知付款时间，谢谢。")
            bills = sorted({r.code if month < CUTOVER else self.model.matches[r.row, month].id for r in row})
            lines = [f"{name}　{len(row)} 桌", f"未付桌号　{tables}", "账单编号　" + "、".join(bills),
                     "", "催款文案", draft, "", "仅复制到剪贴板，不会发送消息。"]
            self._show_text("催款明细", "\n".join(lines), draft, "复制文案")
            return
        if self.view == TABLES and column in self.month_columns:
            dialog = MonthDetailDialog(
                self, self.model, row, self.month_columns[column],
                on_open_table=self._show_table_dialog)
        else:
            dialog = TableDetailDialog(self, self.model, row, self.months)
        dialog.exec()
        dialog.deleteLater()


def _match_kind(model, row_no, month, *, detailed=False):
    if (row_no, month) in model.manual_matched:
        return "人工归属（冲突处理指定）" if detailed else "人工归属"
    if (row_no, month) in getattr(model, "bridge_matched", ()):
        return "合同绑定设备自动归属" if detailed else "合同设备匹配"
    if (row_no, month) in model.club_matched:
        return "球房+桌数自动归属" if detailed else "球房匹配"
    return "合同号自动匹配" if detailed else "合同匹配"


def _state_color_item(label, align=True):
    item = QTableWidgetItem(label)
    if align:
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    role = {"已付": "success", "未付": "warning", "待核对": "danger"}.get(label)
    if role:
        color = QColor(SEMANTIC[role])
        item.setForeground(color.lighter(135) if isDarkTheme() else color.darker(128))
    return item


def _missing_money(raw):
    text_value = money_text(raw)
    return text_value if text_value != "—" else "未获取（重新同步账单后显示）"


class TableDetailDialog(QDialog):
    """单台桌子的总览弹窗，逐月列出状态并为每个月提供「查看详情」入口。"""

    def __init__(self, parent, model, row, months, initial_month=None):
        super().__init__(parent)
        self.model = model
        self.row = row
        self.month_order = list(reversed(months))
        self.month_buttons = {}
        self.setWindowTitle(f"{row.no} 桌台详情")
        self.setMinimumWidth(SIZE["dialog_min_w"] + SIZE["field_narrow"])
        self.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        root = QVBoxLayout(self)
        root.setContentsMargins(*([SPACE["lg"]] * 4))
        root.setSpacing(SPACE["sm"])

        paid = model.paid[row.row]
        latest = model.trial_flags.get(row.row)
        meta = model.table_fields(row)
        lines = [
            f"{row.club or '未填球房'}　桌号 {row.no}　销售 {row.owner or '未填'}",
            f"场地号　{row.venue or '未填'}　台账编号　{row.code or '未填'}",
            f"台账收费模式　{row.mode}　台账类型　{row.kind}　台账状态　{row.state}",
            f"安装时间　{meta['install_time'] or '—'}　退单日期　{meta['cancel_date'] or '—'}",
            f"合同编号　{meta['contract_no'] or '未绑合同'}　合同开始时间　{meta['contract_start'] or '—'}",
            f"已付月份　{'、'.join(paid) or '暂无'}",
        ]
        if latest:
            lines.append(f"{latest[0]} 接口试用标记　{'是' if latest[1] else '否'}")
        if model.trial(row) and paid:
            lines.append("已有已付记录，试用状态待后台核实。")
        summary = TextEdit(self)
        summary.setReadOnly(True)
        summary.setPlainText("\n".join(lines))
        summary.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        summary.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        summary.setFixedHeight(min(240, max(120, 23 * len(lines) + 26)))
        root.addWidget(summary)

        hint = CaptionLabel("每个月都可以点开：双击月份行，或点右侧「查看详情」按钮。", self)
        root.addWidget(hint)

        self.month_table = TableWidget(self)
        self.month_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.month_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.month_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.month_table.verticalHeader().hide()
        self.month_table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
        self.month_table.setColumnCount(3)
        self.month_table.setHorizontalHeaderLabels(["账期", "支付状态", "操作"])
        self.month_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.month_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self.month_table.setColumnWidth(2, SIZE["field_narrow"] + SPACE["lg"])
        self.month_table.setRowCount(len(self.month_order))
        for i, m in enumerate(self.month_order):
            month_item = QTableWidgetItem(m)
            month_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.month_table.setItem(i, 0, month_item)
            self.month_table.setItem(i, 1, _state_color_item(model.payment(row, m)))
            btn = PushButton("查看详情", self.month_table)
            btn.clicked.connect(lambda _, period=m: self.open_month(period))
            self.month_table.setCellWidget(i, 2, btn)
            self.month_buttons[m] = btn
            if m == initial_month:
                self.month_table.setCurrentCell(i, 0)
        self.month_table.cellDoubleClicked.connect(
            lambda r, _c: self.open_month(self.month_order[r]))
        root.addWidget(self.month_table, 1)

        foot = QHBoxLayout()
        foot.addStretch()
        copy = PushButton("复制桌号", self)
        copy.clicked.connect(self._copy_no)
        close = PushButton("关闭", self)
        close.clicked.connect(self.reject)
        foot.addWidget(copy)
        foot.addWidget(close)
        root.addLayout(foot)

    def _copy_no(self):
        QApplication.clipboard().setText(self.row.no)

    def open_month(self, month):
        dialog = MonthDetailDialog(self, self.model, self.row, month, back_to_table=True)
        dialog.exec()
        dialog.deleteLater()


class MonthDetailDialog(QDialog):
    """单桌单月详情：接口订单号、合同号、合同总金额与本桌金额。"""

    def __init__(self, parent, model, row, month, *, back_to_table=False, on_open_table=None):
        super().__init__(parent)
        self.model = model
        self.row = row
        self.month = month
        self.bill = model.matches.get((row.row, month))
        self.state = model.payment(row, month)
        self.pairs = self._build_pairs()
        self.setWindowTitle(f"{row.no}　{month} 详情")
        self.setMinimumWidth(SIZE["dialog_min_w"] + SIZE["field_narrow"])
        self.setStyleSheet(f"QDialog{{background:{ui_color('page', isDarkTheme())};}}")
        root = QVBoxLayout(self)
        root.setContentsMargins(*([SPACE["lg"]] * 4))
        root.setSpacing(SPACE["sm"])

        head = BodyLabel(
            f"{row.club or '未知球房'}　桌号 {row.no}　{month}　支付状态：{self.state}", self)
        head.setWordWrap(True)
        root.addWidget(head)

        self.table = TableWidget(self)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
        self.table.setColumnCount(2)
        self.table.setHorizontalHeaderLabels(["项目", "内容"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setRowCount(len(self.pairs))
        for i, (key, value) in enumerate(self.pairs):
            key_item = QTableWidgetItem(key)
            value_item = QTableWidgetItem(value or "—")
            if key in ("支付状态（接口）", "支付状态"):
                value_item = _state_color_item(value or "—", align=False)
            value_item.setToolTip(f"{value}\n双击或 Ctrl+C 复制")
            self.table.setItem(i, 0, key_item)
            self.table.setItem(i, 1, value_item)
        bind_table_copy_shortcut(self.table)
        self.table.cellDoubleClicked.connect(self._copy_value)
        root.addWidget(self.table, 1)

        note = CaptionLabel(
            "合同/订单总金额优先取接口 originalPrice（未生成支付订单时取合同 totalRent）；"
            "本期账单总额取账单 totalRent；「本桌金额」优先取账单 rent 单价，缺失时按减免后金额均摊折算并注明。",
            self)
        note.setWordWrap(True)
        root.addWidget(note)

        foot = QHBoxLayout()
        if back_to_table:
            table_btn = PushButton("返回整台详情", self)
            table_btn.clicked.connect(self.accept)
            foot.addWidget(table_btn)
        elif on_open_table is not None:
            table_btn = PushButton("整台详情", self)
            table_btn.clicked.connect(self._go_table)
            self._on_open_table = on_open_table
            foot.addWidget(table_btn)
        foot.addStretch()
        self.copy_contract = PushButton("复制合同编号", self)
        self.copy_contract.setEnabled(bool(self.bill and self.bill.contract))
        self.copy_contract.clicked.connect(self._copy_contract)
        foot.addWidget(self.copy_contract)
        close = PushButton("关闭", self)
        close.clicked.connect(self.reject)
        foot.addWidget(close)
        root.addLayout(foot)

    def _build_pairs(self):
        model, row, month, bill = self.model, self.row, self.month, self.bill
        if month < CUTOVER:
            return [
                ("支付状态", self.state),
                ("Excel 原值", row.history.get(month) or "未填"),
                ("来源", "《设备支付状态.xlsx》支付情况表（预填历史）"),
                ("台账行号", str(row.row)),
                ("台账编号 / 收费模式", f"{row.code or '未填'} / {row.mode or '未填'}"),
            ]
        if bill is None:
            if self.state in ("买断", "退单", "免赠"):
                return [
                    ("支付状态", self.state),
                    ("来源", f"前月「{self.state}」自动延续（买断/退单/免赠无付费情况，未匹配到接口账单时不按欠款处理）"),
                    ("接口匹配情况", "当月接口账单中无对应记录" if month in model.ledger.snapshots else "该账期尚未同步接口账单"),
                    ("台账行号", str(row.row)),
                    ("台账编号 / 收费模式", f"{row.code or '未填'} / {row.mode or '未填'}"),
                ]
            why = {
                "待同步": "该账期尚未同步接口账单，点「同步账单」后再查看。",
                "待核对": "该桌当月匹配到多笔候选账单或存在归属歧义，请到「冲突处理」确认归属。",
                "无合同": "当月已同步的接口账单中无该桌对应合同账单（合同编号未填或需在冲突处理中人工指定）。",
            }.get(self.state, "该月暂无对应接口账单。")
            return [("支付状态（接口）", self.state), ("说明", why)]

        rent_value, rent_basis = table_rent(bill)
        rent_display = (rent_value if rent_basis == "接口 rent 单台月租"
                        else f"{rent_value}（{rent_basis}）" if rent_value != "—" else rent_basis)
        no_order_tip = "未生成支付订单（账单未下单支付）"
        no_order_money = "未支付，暂无订单实付" if bill.state != "1" else "未获取（重新同步账单后显示）"
        pairs = [
            ("支付状态（接口）", bill.payment),
            ("订单编号（orderNo）", bill.order_no or (no_order_tip if not bill.order else "未获取（重新同步账单后显示）")),
            ("系统订单 ID", bill.order or (no_order_tip if not bill.order else "—")),
            ("合同编号（contractNo）", bill.contract or "未填"),
            ("合同里的总金额（整份减免前原价）", _missing_money(bill.order_original)),
            ("订单实付金额（订单口径 price）", _missing_money(bill.order_price) if bill.order or bill.order_price else (no_order_tip if bill.state != "1" else no_order_money)),
            ("这台的金额（单台月租）", rent_display),
            ("本桌减免后均摊金额", table_share(bill)),
            ("本期账单总金额（整笔 totalRent）", _missing_money(bill.total_rent)),
            ("本期减免后应付（整笔 payableAmount）", money_text(bill.payable)),
            ("设备数量 / 收费设备数（接口 equipmentNum / payNum）", f"{bill.count} 台 / {bill.pay_count if bill.pay_count is not None else '—'} 台"),
            ("付款渠道", bill.channel_text),
            ("试用标记（接口 isTrial）", "是（试用）" if bill.trial is True else ("否" if bill.trial is False else "未提供")),
            ("账单 ID", bill.id),
            ("归属方式", _match_kind(model, row.row, month, detailed=True)),
        ]
        if bill.issue:
            pairs.append(("跨订单差异记录", bill.issue))
        return pairs

    def value_of(self, key):
        return next((v for k, v in self.pairs if k == key), "")

    def _copy_value(self, row, _col):
        if 0 <= row < len(self.pairs):
            QApplication.clipboard().setText(self.pairs[row][1])

    def _copy_contract(self):
        if self.bill and self.bill.contract:
            QApplication.clipboard().setText(self.bill.contract)
            self.copy_contract.setText("已复制")

    def _go_table(self):
        callback = self._on_open_table
        self.accept()
        callback(self.row)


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
                                       f"{b.count} / 收费 {b.pay_count if b.pay_count is not None else '—'}",
                                       b.payable or "—", b.payment, b.channel_text, b.id, why]):
                item = QTableWidgetItem(value)
                if len(value) > 40:
                    item.setToolTip(value)
                self.bill_table.setItem(i, j, item)
        index = next((i for i, b in enumerate(self.bills) if b.id == previous_id), 0)
        self.bill_table.setCurrentCell(index if self.bills else -1, 0 if self.bills else -1)
        self.bill_table.blockSignals(False)
        self.hint.setText(
            f"{self.month} 已按接口规则自动归属，剩余 {len(self.bills)} 笔无法自动判定："
            "合同号在台账里的直接按合同号写入（球房错字、桌数差不拦）；台账没填该合同号的，"
            "同球房空闲桌数恰好等于设备数才自动挂。剩下的一般是同球房桌数对不上或多单争用同一行，"
            "勾选对应桌台保存后该行即按接口账单状态写入；不勾选也不会影响其他已匹配账单。")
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
        state_rank = {"未付": 0, "无合同": 1, "待核对": 2, "已付": 3}
        pool.sort(key=lambda r: (r.club != bill.club, r.state != "生效中",
                                 state_rank.get(self.session.model.payment(r, self.month), 4), r.no))
        for r in pool[:600]:
            state = self.session.model.payment(r, self.month)
            manual = "人工" if (r.row, self.month) in self.session.model.manual_matched else ""
            label = (f"第 {r.row} 行　{r.no}　{r.club or '未填球房'}　场地 {r.venue or '—'}　"
                     f"当月接口 {state}{manual}　台账参考 {r.state} / {r.code or '无编号'}")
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
        header = ["账单 ID", "合同号", "球房", "桌号", "设备数", "收费设备数", "减免后金额",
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
