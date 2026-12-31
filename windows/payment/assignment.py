"""只读核对账单来源、合同绑定和设备状态，保留旧人工记录供对照。"""
from PySide6.QtCore import QSignalBlocker, Qt, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QFileDialog, QGridLayout, QHBoxLayout,
                               QHeaderView, QListWidgetItem, QSizePolicy, QSplitter, QStackedWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, ComboBox, FluentIcon, ListWidget, Pivot,
                            PushButton, SearchLineEdit, StrongBodyLabel,
                            SubtitleLabel, TableWidget, TransparentPushButton, TransparentToolButton,
                            isDarkTheme, qconfig)
from qfluentwidgets.components.widgets.list_view import ListItemDelegate
from qfluentwidgets.components.widgets.table_view import TableItemDelegate
from qfluentwidgets.window.fluent_window import FluentTitleBar
from qframelesswindow import FramelessWindow

from core.design_tokens import DIALOG_SIZE, SEMANTIC, UI_V2, ui_color, with_alpha
from core.payment_ledger import CUTOVER, export_xlsx, money_text, text
from core.payment_roster import row_label
from core.table_shortcuts import bind_table_copy_shortcut
from windows.payment.common import SIZE, SPACE
from windows.payment.reconciliation import DifferencePage


_LINES = Qt.ItemDataRole.UserRole + 1
_HEIGHT = SIZE["table_row"] + SIZE["chip"]
_COUNT_TIPS = {
    "合同设备数": "最近同步的合同档案",
    "账单设备数": "本期账单缺项时沿用合同设备数",
    "实际绑定数": "本账期绑定的去重桌号数，含免赠",
}


def _review_counts(ledger, month, bill):
    """核对页和待核导出共用三项台数，未知值留空。"""
    code = bill.contract
    if not code:
        return (None, bill.count, None), ()

    # 档案以合同 ID 为键。合同号重名时用球房区分，不借用同球房的其他合同。
    contracts = ledger.table_meta.get("contracts") or {}
    records = [c for c in contracts.values() if isinstance(c, dict) and text(c.get("contractNo")) == code]
    matches = [c for c in records if not bill.club or text(c.get("clubName")) in ("", bill.club)]
    raw = text(matches[0].get("equipmentNum")) if len(matches) == 1 else ""
    contract_count = int(raw) if raw.isdecimal() else None

    # 绑定快照只按合同号索引。历史补缴、旧缓存缺清单或重号时，不能把缺失显示成零台。
    tables = ledger.bridge_by_month.get(month)
    if month < CUTOVER or not tables or len(records) > 1:
        return (contract_count, bill.count, None), ()
    numbers = tuple(dict.fromkeys(text(no).upper() for no in tables.get(code, ()) if text(no)))
    return (contract_count, bill.count, len(numbers)), numbers


class _CompareRows:
    """账单和桌台共用两行排版，右侧显示状态和金额。"""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = ""

    def sizeHint(self, option, index):
        return QSize(SIZE["field_mid"], _HEIGHT)

    def paint(self, painter, option, index):
        lines = index.data(_LINES)
        if not lines:
            return
        super().paint(painter, option, index)
        # 右侧状态和金额始终可见，超长名称在剩余宽度内省略。
        primary, secondary, state, extra = lines
        dark = isDarkTheme()
        rect = option.rect.adjusted(SPACE["md"], 0, -SPACE["md"], 0)
        line = rect.height() // 2
        main = rect.adjusted(0, SPACE["xs"], 0, -line)
        sub = rect.adjusted(0, line, 0, -SPACE["xs"])
        color = {"已付": "success", "未付": "danger", "待核对": "warning"}.get(state)
        painter.save()
        painter.setClipRect(rect)
        for box, left, right, heading in ((main, primary, state, True), (sub, secondary, extra, False)):
            font = QFont(option.font)
            font.setPixelSize(UI_V2["type"]["body" if heading else "caption"]["size"])
            font.setWeight(QFont.Weight.DemiBold if heading else QFont.Weight.Normal)
            painter.setFont(font)
            fm = QFontMetrics(font)
            role = "title" if heading else "secondary"
            ink = ui_color(role, dark)
            painter.setPen(QColor(SEMANTIC[color] if heading and color else ink))
            painter.drawText(box, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)
            painter.setPen(QColor(ink))
            space = max(0, box.width() - fm.horizontalAdvance(right) - SPACE["xs"])
            painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             fm.elidedText(left, Qt.TextElideMode.ElideRight, space))
        painter.restore()


class _BillDelegate(_CompareRows, TableItemDelegate):
    pass


class _DeskDelegate(_CompareRows, ListItemDelegate):
    pass


def _panel(parent, minimum):
    pane = QWidget(parent)
    pane.setMinimumWidth(minimum)
    layout = QVBoxLayout(pane)
    layout.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
    layout.setSpacing(SPACE["xs"])
    return pane, layout


def _splitter(parent):
    splitter = QSplitter(Qt.Orientation.Horizontal, parent)
    splitter.setChildrenCollapsible(False)
    splitter.setHandleWidth(UI_V2["line"]["width"])
    return splitter


def _plain(label):
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class ConflictDialog(FramelessWindow):
    """同一账期复用核对窗口，账单页只读，设备差异页独立处理原表多录。"""

    def __init__(self, page, month, *, bill_id=None):
        super().__init__(page)
        self.setWindowFlag(Qt.WindowType.Window, True)
        if hasattr(self, "updateFrameless"):
            self.updateFrameless()
        self.setTitleBar(FluentTitleBar(self))
        self.setWindowIcon(page.window().windowIcon())
        self.setMinimumSize(SIZE["window_min_w"], SIZE["window_min_h"])
        area = page.screen().availableGeometry()
        self.resize(min(area.width(), DIALOG_SIZE["L"][0] + SIZE["field_mid"]),
                    min(area.height(), DIALOG_SIZE["L"][1] + SIZE["overview_card"]))
        self.move(area.center() - self.rect().center())
        self.session = page.session
        self.month = month
        self.bills = []
        self._displayed_id = None

        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["2xs"], self.titleBar.height(), SPACE["2xs"], SPACE["sm"])
        root.setSpacing(SPACE["sm"])
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        root.addWidget(self.pivot, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.stack, 1)
        self.bill_page = QWidget(self.stack)
        self.stack.addWidget(self.bill_page)
        self.pivot.addItem("bills", "账单核对", icon=FluentIcon.DOCUMENT)
        self.difference_page = None
        if month >= CUTOVER:
            self.difference_page = DifferencePage(self.stack, self.session, month)
            self.stack.addWidget(self.difference_page)
            self.pivot.addItem("devices", "设备差异", icon=FluentIcon.LIBRARY)
            self.difference_page.open_bill.connect(self.locate)
        else:
            self.pivot.hide()
        self.pivot.currentItemChanged.connect(self._switch_page)
        self._update_counts()
        self.pivot.setCurrentItem("bills")
        self._switch_page("bills")

        # 切换页签时保留分栏位置、筛选条件和当前账单。
        bills = QVBoxLayout(self.bill_page)
        bills.setContentsMargins(0, 0, 0, 0)
        bills.setSpacing(SPACE["sm"])
        self.splitter = _splitter(self.bill_page)
        bills.addWidget(self.splitter, 1)
        self._setup_queue()
        body, layout = _panel(self.splitter, SIZE["dialog_min_w"])
        layout.setContentsMargins(0, 0, 0, 0)
        self._setup_heading(layout)
        self.compare = _splitter(body)
        layout.addWidget(self.compare, 1)
        self._setup_facts()
        self._setup_desks()
        self._setup_actions(bills)
        self.splitter.setSizes([SIZE["field_wide"], self.width() - SIZE["field_wide"]])
        self.compare.setSizes([SIZE["field_wide"], self.width() - 2 * SIZE["field_wide"]])
        for split in (self.splitter, self.compare):
            split.setStretchFactor(0, 0)
            split.setStretchFactor(1, 1)

        self._style()
        qconfig.themeChangedFinished.connect(self._style)
        self.bill_search.textChanged.connect(self._reload)
        self.scope.currentIndexChanged.connect(self._reload)
        self.session.changed.connect(self._data_changed)
        self._reload()
        if bill_id:
            self.locate(bill_id)

    def _switch_page(self, key):
        devices = key == "devices" and self.difference_page is not None
        self.stack.setCurrentWidget(self.difference_page if devices else self.bill_page)
        title = "设备差异" if devices else "账单核对"
        self.setWindowTitle(f"设备收款    {self.month} {title}")

    def _update_counts(self):
        model = self.session.model
        self.pivot.setItemText("bills", f"账单核对 ({len(model.unmatched.get(self.month, ()))})")
        if self.difference_page is not None:
            self.pivot.setItemText("devices", f"设备差异 ({len(model.differences)})")

    def _setup_queue(self):
        pane, layout = _panel(self.splitter, SIZE["field_mid"] + SIZE["button_min_w"])
        bar = QHBoxLayout()
        self.scope = ComboBox(pane)
        self.scope.addItems(["待核账单", "人工归属"])
        self.scope.setAccessibleName("账单范围")
        if not self.session.model.unmatched.get(self.month) and self.session.model.manual_records.get(self.month):
            self.scope.setCurrentIndex(1)
        bar.addWidget(self.scope, 1)
        self.export_btn = TransparentPushButton(FluentIcon.SAVE, "导出待核", pane)
        self.export_btn.clicked.connect(self._export_pending)
        bar.addWidget(self.export_btn)
        layout.addLayout(bar)
        self.bill_search = SearchLineEdit(pane)
        self.bill_search.setPlaceholderText("合同号、球房")
        self.bill_search.setAccessibleName("合同号、球房、订单号、账单 ID")
        layout.addWidget(self.bill_search)
        self.bill_table = TableWidget(pane)
        self.bill_table.setItemDelegate(_BillDelegate(self.bill_table))
        self.bill_table.setColumnCount(1)
        self.bill_table.setAccessibleName("账单列表")
        self.bill_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bill_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bill_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.bill_table.verticalHeader().hide()
        self.bill_table.verticalHeader().setDefaultSectionSize(_HEIGHT)
        self.bill_table.horizontalHeader().hide()
        self.bill_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.bill_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.bill_table.itemSelectionChanged.connect(self._bill_selected)
        bind_table_copy_shortcut(self.bill_table)
        layout.addWidget(self.bill_table, 1)
        self.hint = CaptionLabel(pane)
        layout.addWidget(self.hint)

    def _setup_heading(self, layout):
        row = QHBoxLayout()
        row.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        self.club = _plain(SubtitleLabel(self))
        row.addWidget(self.club, 1)
        self.prev_btn = TransparentToolButton(FluentIcon.UP, self)
        self.next_btn = TransparentToolButton(FluentIcon.DOWN, self)
        self.position = CaptionLabel(self)
        for button, step, title in ((self.prev_btn, -1, "上一笔"), (self.next_btn, 1, "下一笔")):
            button.setAccessibleName(title)
            button.setToolTip(title)
            button.clicked.connect(lambda _, d=step: self.bill_table.setCurrentCell(
                self.bill_table.currentRow() + d, 0))
        row.addWidget(self.prev_btn)
        row.addWidget(self.position)
        row.addWidget(self.next_btn)
        layout.addLayout(row)
        self.reason = _plain(BodyLabel(self))
        self.reason.setWordWrap(True)
        self.reason.setMinimumHeight(SIZE["control"])
        layout.addWidget(self.reason)

        # 三项台数跟随所选账单，右侧筛选只改变可见桌台。
        self.count_bar = QWidget(self)
        counts = QHBoxLayout(self.count_bar)
        counts.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        counts.setSpacing(SPACE["md"])
        self.count_labels = {}
        for name, tip in _COUNT_TIPS.items():
            group = QHBoxLayout()
            group.setSpacing(SPACE["xs"])
            label = CaptionLabel(name, self.count_bar)
            label.setToolTip(tip)
            value = StrongBodyLabel(self.count_bar)
            value.setAccessibleName(name)
            value.setToolTip(tip)
            value.setMinimumHeight(SIZE["chip"])
            group.addWidget(label)
            group.addWidget(value)
            group.addStretch()
            counts.addLayout(group, 1)
            self.count_labels[name] = value
        layout.addWidget(self.count_bar)

    def _setup_facts(self):
        pane, layout = _panel(self.compare, SIZE["field_mid"] + SIZE["overview_card"])
        heading = QHBoxLayout()
        title = StrongBodyLabel("接口账单", pane)
        title.setFixedHeight(SIZE["control"])
        heading.addWidget(title, 1)
        self.state = StrongBodyLabel(pane)
        heading.addWidget(self.state)
        layout.addLayout(heading)
        self.facts = {}
        grid = QGridLayout()
        grid.setHorizontalSpacing(SPACE["xs"])
        grid.setVerticalSpacing(SPACE["xs"])
        grid.setColumnStretch(1, 1)
        for index, name in enumerate(("合同号", "账单 ID", "订单号", "付款渠道", "收费设备数",
                                      "本期应收", "本期优惠", "本期实付", "应付参考")):
            label = CaptionLabel(name, pane)
            value = _plain(BodyLabel("—", pane))
            value.setMinimumHeight(SIZE["chip"])
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.facts[name] = value
            grid.addWidget(label, index, 0)
            grid.addWidget(value, index, 1)
        layout.addLayout(grid)
        layout.addStretch(1)

    def _setup_desks(self):
        pane, layout = _panel(self.compare, SIZE["field_wide"] + SPACE["xl"])
        bar = QHBoxLayout()
        self.desk_title = StrongBodyLabel("桌台核对", pane)
        bar.addWidget(self.desk_title)
        self.keyword = SearchLineEdit(pane)
        self.keyword.setPlaceholderText("桌号、球房")
        self.keyword.setAccessibleName("桌号、球房、场地号、设备 ID、台账编号")
        self.keyword.setMinimumWidth(SIZE["button_min_w"])
        self.keyword.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.desk_scope = ComboBox(pane)
        self.desk_scope.setAccessibleName("桌台范围")
        self.desk_scope.addItems(["待核候选", "同球房", "全部桌台"])
        self.desk_scope.currentIndexChanged.connect(self._fill_candidates)
        self.keyword.textChanged.connect(self._fill_candidates)
        bar.addWidget(self.keyword, 1)
        bar.addWidget(self.desk_scope)
        layout.addLayout(bar)
        self.binding_label = _plain(CaptionLabel(pane))
        layout.addWidget(self.binding_label)
        self.candidates = ListWidget(pane)
        self.candidates.setAccessibleName("桌台核对")
        self.candidates.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.candidates.setItemDelegate(_DeskDelegate(self.candidates))
        self.candidates.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.candidates.setUniformItemSizes(True)
        self.candidates.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.candidates.setAlternatingRowColors(True)
        layout.addWidget(self.candidates, 1)
        self.no_desks = BodyLabel("暂无匹配桌台", pane)
        self.no_desks.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_desks, 1)

    def _setup_actions(self, layout):
        bar = QHBoxLayout()
        bar.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        bar.setSpacing(SPACE["xs"])
        self.message = _plain(CaptionLabel(self))
        self.message.setWordWrap(True)
        bar.addWidget(self.message, 1)
        self.copy_contract = PushButton(FluentIcon.COPY, "复制合同号", self)
        self.copy_contract.clicked.connect(self._copy_contract)
        self.cancelButton = PushButton("关闭", self)
        self.cancelButton.clicked.connect(self.close)
        for button in (self.copy_contract, self.cancelButton):
            button.setMinimumWidth(SIZE["button_min_w"])
            bar.addWidget(button)
        layout.addLayout(bar)

    def _copy_contract(self):
        bill = self.current_bill()
        if bill and bill.contract:
            QApplication.clipboard().setText(bill.contract)
            self.copy_contract.setText("已复制")

    def _style(self):
        dark = isDarkTheme()
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(ui_color("page", dark)))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(ui_color("title", dark)))
        self.setPalette(palette)
        self.splitter.setStyleSheet(f"QSplitter::handle {{background: {ui_color('line', dark)};}}")
        self._style_facts()

    def _style_facts(self):
        bill = self.current_bill()
        if not bill:
            return
        pending = bill in self.session.model.unmatched.get(self.month, ())
        tone = SEMANTIC["warning" if pending else "success"]
        self.reason.setStyleSheet(f"background: {with_alpha(tone, .12)};"
                                  f"color: {ui_color('title', isDarkTheme())};"
                                  f"padding: {SPACE['2xs']}px {SPACE['sm']}px;")
        # 仅标出与另两项不一致的数值。收费数单独比较，免赠不减少实际绑定数。
        foreground = ui_color("title", isDarkTheme())
        highlight = f"background: {with_alpha(tone, .12)};" if pending else ""
        for label, count in zip(self.count_labels.values(), self.counts):
            distinct = count is not None and None not in self.counts and self.counts.count(count) == 1
            label.setStyleSheet(f"color: {foreground}; {highlight if distinct else ''}")
        different = bill.pay_count is not None and bill.pay_count >= 0 and bill.count != bill.pay_count
        self.facts["收费设备数"].setStyleSheet(f"color: {foreground}; {highlight if different else ''}")

    def closeEvent(self, event):
        self.session.changed.disconnect(self._data_changed)
        super().closeEvent(event)

    def locate(self, bill_id):
        # 原人工记录仍可能待核，从详情跳转时优先展示冲突原因。
        self.pivot.setCurrentItem("bills")
        model = self.session.model
        pending = any(b.id == bill_id for b in model.unmatched.get(self.month, ()))
        recorded = any(b.id == bill_id for b in model.manual_records.get(self.month, ()))
        self.scope.setCurrentIndex(1 if recorded and not pending else 0)
        self.bill_search.clear()
        index = next((i for i, b in enumerate(self.bills) if b.id == bill_id), None)
        if index is not None:
            self.bill_table.setCurrentCell(index, 0)

    def current_bill(self):
        row = self.bill_table.currentRow()
        return self.bills[row] if 0 <= row < len(self.bills) else None

    def _data_changed(self, *_):
        self._update_counts()
        self._reload()

    def _reload(self, *_):
        # 后台修正后原账单可能已退出待核，优先按 ID 定位，其次保留浏览位置。
        previous = self.current_bill()
        position = max(self.bill_table.currentRow(), 0)
        model = self.session.model
        pending = model.unmatched.get(self.month, [])
        assigned = model.manual_records.get(self.month, ())
        manual = self.scope.currentIndex() == 1
        term = self.bill_search.text().strip().casefold()

        def matches(bill):
            return not term or any(term in field.casefold()
                                   for field in (bill.contract, bill.club, bill.id, bill.order_no))

        self.pending = [b for b in pending if matches(b)]
        self.bills = [b for b in assigned if matches(b)] if manual else self.pending
        self.hint.setText(f"待核 {len(pending)} 笔　人工归属 {len(assigned)} 笔")
        self.export_btn.setEnabled(bool(self.pending) and not manual)
        with QSignalBlocker(self.bill_table):
            self.bill_table.clearContents()
            self.bill_table.setRowCount(len(self.bills))
            for i, bill in enumerate(self.bills):
                fields = [bill.club or "未知球房", bill.contract or "未填合同号",
                          bill.payment, money_text(bill.payable)]
                item = QTableWidgetItem("　".join(fields))
                item.setData(_LINES, fields)
                item.setToolTip(item.text())
                self.bill_table.setItem(i, 0, item)
            index = next((i for i, b in enumerate(self.bills) if previous and b.id == previous.id),
                         min(position, len(self.bills) - 1))
            self.bill_table.setCurrentCell(index, 0)
        self.bill_table.updateSelectedRows()
        self._bill_selected()

    def _bill_selected(self):
        bill = self.current_bill()
        row = self.bill_table.currentRow()
        self.position.setText(f"{row + 1} / {len(self.bills)}")
        self.prev_btn.setEnabled(row > 0)
        self.next_btn.setEnabled(0 <= row < len(self.bills) - 1)
        self.copy_contract.setText("复制合同号")
        self.copy_contract.setVisible(bool(bill and bill.contract))
        self.message.setText("账单只读。请在后台网页核对合同绑定、收费台数和设备类型（含免赠），更正后重新同步账单。"
                             if self.month >= CUTOVER else "历史补缴只读。后台核对合同和设备类型后，需在付款月份重新同步账单。")
        self.compare.setVisible(bill is not None)
        self.reason.setVisible(bill is not None)
        self.count_bar.setVisible(bill is not None)
        if bill is None:
            self._displayed_id = None
            self.candidates.clear()
            self.club.setToolTip("")
            self.club.setText("未找到符合条件的账单" if self.bill_search.text().strip()
                              else f"本月暂无{self.scope.currentText()}")
            return

        model = self.session.model
        self.club.setText(bill.club or "未知球房")
        self.club.setToolTip(self.club.text())
        self.state.setText(bill.payment)
        color = SEMANTIC[{"已付": "success", "未付": "danger"}.get(bill.payment, "warning")]
        self.state.setTextColor(color, color)
        linked = self.session.ledger.manual_links.get(bill.id, ())
        reason = model.reasons.get(bill.id) or bill.issue
        if bill.id in self.session.ledger.manual_links:
            previous = [r.no for r in model.rows_for(self.month) if r.row in linked]
            if not previous:
                previous = [d["no"] or row_label(d["row"]) for d in
                            self.session.ledger.table_meta.get("invalid_manual", {}).get(bill.id, [])]
            record = "原人工归属　" + ("、".join(previous) or "桌台已变更")
            if not reason:
                active = any((n, self.month) in model.manual_matched and
                             model.matches[n, self.month].id == bill.id for n in linked)
                reason = f"沿用{record}" if active else f"本期按后台绑定计算　{record}"
            elif "原人工归属" not in reason:
                reason = f"{reason}　{record}"
        self.reason.setText(reason or "账单与桌台未能唯一对应")
        self.counts, self.bound = _review_counts(self.session.ledger, self.month, bill)
        for label, count in zip(self.count_labels.values(), self.counts):
            label.setText(f"{count} 台" if count is not None else "—")
        self._style_facts()
        fields = [bill.contract, bill.id, bill.order_no, bill.channel_text,
                  f"{bill.pay_count} 台" if bill.pay_count is not None and bill.pay_count >= 0 else "",
                  *[money_text(v) if v else "" for v in (
                      bill.bill_price, bill.discount_amount, bill.bill_payable, bill.payable)]]
        for label, value in zip(self.facts.values(), fields):
            label.setText(value or "—")
            label.setToolTip(value or "")

        # 接口绑定来自所选账期，台账编号只作参考。保留已移除的原人工桌号方便对照。
        missing = "未绑定" if self.counts[2] == 0 else "未提供"
        summary = "接口绑定桌号　" + ("、".join(self.bound) or missing)
        self.binding_label.setText(summary)
        self.binding_label.setToolTip(summary)
        self.binding_label.setVisible(self.month >= CUTOVER)
        self.related_rows = {n for (n, month), bills in model.conflicts.items()
                             if month == self.month and bill in bills}
        if self.scope.currentIndex() == 1:
            self.related_rows.update(linked)
            self.related_rows.update(n for (n, m), target in model.matches.items()
                                     if m == self.month and target.id == bill.id)
            self.related_rows.update(n for (n, m), target in model.gifts.items()
                                     if m == self.month and target.id == bill.id)
        # 两端刷新同一笔时保留右侧检索，切换账单后恢复默认范围。
        if self._displayed_id != (bill.id, self.scope.currentIndex()):
            self._displayed_id = (bill.id, self.scope.currentIndex())
            with QSignalBlocker(self.keyword), QSignalBlocker(self.desk_scope):
                self.keyword.clear()
                self.desk_scope.setCurrentIndex(0 if self.related_rows and not bill.issue else 1 if bill.club else 2)
        self._fill_candidates()

    def _fill_candidates(self):
        bill = self.current_bill()
        if bill is None:
            return
        term = self.keyword.text().strip().casefold()
        model = self.session.model
        ledger_rows = model.rows_for(self.month)
        # 已退单的手动版仍可在原人工记录中查看。
        replaced = model.roster.replaced if self.month >= CUTOVER else {}
        linked = self.session.ledger.manual_links.get(bill.id, ())
        pool = [r for r in ledger_rows if r.row in linked or
                (r.row not in replaced and self.month >= model.billing_start(r))]
        scopes = ([r for r in pool if r.row in self.related_rows], [r for r in pool if r.club == bill.club], pool)
        related = "归属桌台" if self.scope.currentIndex() == 1 else "待核候选"
        for i, title in enumerate((related, "同球房", "全部桌台")):
            self.desk_scope.setItemText(i, f"{title} {len(scopes[i])}")
        pool = scopes[self.desk_scope.currentIndex()]
        only_club = all(r.club == bill.club for r in pool)
        if term:
            pool = [r for r in pool if any(term in s.casefold() for s in (r.no, r.club, r.venue, r.code))
                    or (self.month >= CUTOVER and term in str(model.device(r).get("id", "")))]
        state_rank = {"未付": 0, "无合同": 1, "待核对": 2, "已付": 3}
        pool.sort(key=lambda r: (r.row not in self.related_rows, r.no.upper() not in self.bound,
                                 r.club != bill.club, r.state != "生效中",
                                 state_rank.get(model.payment(r, self.month), 4), r.no))
        self.candidates.setVisible(bool(pool))
        self.no_desks.setVisible(not pool)
        with QSignalBlocker(self.candidates):
            self.candidates.clear()
            for r in pool:
                state = model.payment(r, self.month)
                key = (r.row, self.month)
                assigned = model.matches[key] if key in model.manual_matched else None
                if r.row in replaced:
                    source = "手动版已退单"
                elif assigned:
                    source = f"人工归属 {assigned.id}"
                elif r.no.upper() in self.bound:
                    source = "接口绑定"
                elif r.row in linked:
                    source = "原人工归属"
                else:
                    source = "待核候选" if r.row in self.related_rows else ""
                if model.is_gift(r, self.month) and state != "免赠":
                    source = f"免赠　{source}".rstrip()

                # 列表不能勾选。显示设备 ID 和版本，便于在后台判断同号换版。
                device = model.device(r) if self.month >= CUTOVER else {}
                version = {"1": "自动版", "2": "手动版"}.get(str(device.get("tableType")), "")
                identity = f"设备 ID {device['id']}" if device.get("id") else row_label(r.row)
                place = f"{r.club or '未填球房'}　场地 {r.venue or '—'}"
                reference = f"台账参考　{r.state}　{r.code or '无编号'}"
                label = "　".join(part for part in (
                    source, identity, version, r.no, place, f"当月接口 {state}", reference,
                    row_label(r.row) if device.get("id") and r.row > 0 else "") if part)
                item = QListWidgetItem(label)
                item.setToolTip(label)
                title = "　".join(s for s in (r.no, source, version, r.venue if only_club else place) if s)
                item.setData(_LINES, [title, reference, state, identity])
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                item.setData(Qt.ItemDataRole.UserRole, r.row)
                self.candidates.addItem(item)
            self.candidates.scrollToTop()

    def _export_pending(self):
        from core.utils import show_info_bar
        # 选路径期间共享台账可能刷新，整份导出沿用打开对话框时的快照。
        pending = self.pending
        model = self.session.model
        ledger = self.session.ledger
        if not pending:
            self.message.setText("当前没有可导出的待核账单。")
            return
        default = f"待核账单_{self.month}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出待核账单", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = ["账单 ID", "合同号", "球房", "桌号", "账单设备数", "收费设备数", "减免后金额",
                  "接口支付状态", "付款渠道", "订单 ID", "有人工记录", "原因", "订单号",
                  "本期实际应收", "本期优惠", "本期实际付款", "待核桌号",
                  "合同设备数", "实际绑定数", "接口绑定桌号"]
        rows = []
        for b in pending:
            (contract, count, actual), numbers = _review_counts(ledger, self.month, b)
            candidates = "、".join(r.no for r in model.rows_for(self.month)
                                  if b in model.conflicts.get((r.row, self.month), ()))
            charged = b.pay_count if b.pay_count is not None and b.pay_count >= 0 else None
            rows.append([b.id, b.contract, b.club, b.no, count, charged, b.payable, b.payment,
                         b.channel_text, b.order, "是" if b.id in ledger.manual_links else "",
                         model.reasons.get(b.id) or b.issue, b.order_no, b.bill_price,
                         b.discount_amount, b.bill_payable, candidates, contract, actual, "、".join(numbers)])
        try:
            count = export_xlsx(path, header, rows, sheet_title=f"{self.month}待核")
        except OSError as error:
            self.message.setText(f"导出失败：{error}")
            return
        show_info_bar(f"已导出 {count} 条待核账单", "success", title="导出成功", parent=self)
