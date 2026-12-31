"""在独立窗口对照租赁账单和候选桌台，人工归属不改变后台合同。"""
from dataclasses import replace

from PySide6.QtCore import QEvent, QSignalBlocker, Qt, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QGridLayout, QHBoxLayout,
                               QHeaderView, QListWidgetItem, QSizePolicy, QSplitter, QStackedWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, ComboBox, FluentIcon, ListWidget, Pivot,
                            PrimaryPushButton, PushButton, SearchLineEdit, StrongBodyLabel,
                            SubtitleLabel, TableWidget, TransparentPushButton, TransparentToolButton,
                            isDarkTheme, qconfig, themeColor)
from qfluentwidgets.components.widgets.list_view import ListItemDelegate
from qfluentwidgets.components.widgets.table_view import TableItemDelegate
from qfluentwidgets.window.fluent_window import FluentTitleBar
from qframelesswindow import FramelessWindow

from core.design_tokens import DIALOG_SIZE, SEMANTIC, UI_V2, ui_color, with_alpha
from core.payment_ledger import CUTOVER, export_xlsx, money_text
from core.payment_roster import row_label
from core.table_shortcuts import bind_table_copy_shortcut
from windows.payment.common import SIZE, SPACE
from windows.payment.reconciliation import DifferencePage


_LINES = Qt.ItemDataRole.UserRole + 1
_HEIGHT = SIZE["table_row"] + SIZE["chip"]


class _CompareRows:
    """账单和桌台共用两行排版，保留 Fluent 的复选框与选中标记。"""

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
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        checked = index.data(Qt.ItemDataRole.CheckStateRole)
        inset = SPACE["md"] if checked is None else SPACE["2xl"]
        rect = option.rect.adjusted(inset, 0, -SPACE["md"], 0)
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
            role = ("title" if heading else "secondary") if enabled else "caption"
            ink = ui_color(role, dark)
            painter.setPen(QColor(SEMANTIC[color] if heading and enabled and color else ink))
            painter.drawText(box, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)
            painter.setPen(QColor(ink))
            space = max(0, box.width() - fm.horizontalAdvance(right) - SPACE["xs"])
            painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                             fm.elidedText(left, Qt.TextElideMode.ElideRight, space))
        painter.restore()


class _BillDelegate(_CompareRows, TableItemDelegate):
    pass


class _DeskDelegate(_CompareRows, ListItemDelegate):
    def _drawBackground(self, painter, option, index):
        # 勾选后整行着色，即使焦点移回左侧账单也保留选中的桌台。
        if index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value:
            color = themeColor()
            color.setAlphaF(.14)
            painter.setBrush(color)
        super()._drawBackground(painter, option, index)

    def editorEvent(self, event, model, option, index):
        # 允许整行切换，空格键仍交给 Qt 的复选项处理。
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
                return False
            checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked.value
            state = Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
            return model.setData(index, state.value, Qt.ItemDataRole.CheckStateRole)
        return super().editorEvent(event, model, option, index)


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
    """同一账期共用一扇核对窗口，设备处理和账单归属各自保存。"""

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
        self._bill_source = self._source_for_bills()
        self.bills = []
        self.checked_rows = set()
        self.drafts = {}
        self._applying = None

        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE["2xs"], self.titleBar.height(), SPACE["2xs"], SPACE["sm"])
        root.setSpacing(SPACE["sm"])
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        root.addWidget(self.pivot, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.stack, 1)
        self.bill_page = QWidget(self.stack)
        self.stack.addWidget(self.bill_page)
        self.pivot.addItem("bills", "账单归属", icon=FluentIcon.DOCUMENT)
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

        # 将账单的分栏和操作区放在同一页，切换页签不会重建表格或丢失未保存的选择。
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
        self.session.assignment_finished.connect(self._apply_finished)
        self._reload()
        if bill_id:
            self.locate(bill_id)

    def _switch_page(self, key):
        devices = key == "devices" and self.difference_page is not None
        self.stack.setCurrentWidget(self.difference_page if devices else self.bill_page)
        title = "设备差异" if devices else "账单归属"
        self.setWindowTitle(f"设备收款    {self.month} {title}")

    def _update_counts(self):
        model = self.session.model
        self.pivot.setItemText("bills", f"账单归属 ({len(model.unmatched.get(self.month, ()))})")
        if self.difference_page is not None:
            self.pivot.setItemText("devices", f"设备差异 ({len(model.differences)})")

    def _source_for_bills(self):
        # 只确认或撤销多录时，桌台与账单未变，原勾选仍然有效。
        ledger = self.session.ledger
        if "difference_resolutions" not in ledger.table_meta:
            return ledger
        meta = dict(ledger.table_meta)
        meta.pop("difference_resolutions")
        return replace(ledger, table_meta=meta)

    def _setup_queue(self):
        pane, layout = _panel(self.splitter, SIZE["field_mid"] + SIZE["button_min_w"])
        bar = QHBoxLayout()
        self.scope = ComboBox(pane)
        self.scope.addItems(["待核账单", "人工归属"])
        self.scope.setAccessibleName("账单范围")
        if not self.session.model.unmatched.get(self.month):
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
        for index, name in enumerate(("合同号", "账单 ID", "订单号", "付款渠道", "设备数", "收费设备数",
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
        self.keyword.setAccessibleName("桌号、球房、场地号、台账编号")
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
        self.candidates = ListWidget(pane)
        self.candidates.setItemDelegate(_DeskDelegate(self.candidates))
        self.candidates.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.candidates.setUniformItemSizes(True)
        self.candidates.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.candidates.setAlternatingRowColors(True)
        self.candidates.itemChanged.connect(self._item_toggled)
        layout.addWidget(self.candidates, 1)
        self.no_desks = BodyLabel("暂无匹配桌台", pane)
        self.no_desks.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_desks, 1)
        self.target_label = StrongBodyLabel(pane)
        self.chosen = _plain(CaptionLabel(pane))
        layout.addWidget(self.target_label)
        layout.addWidget(self.chosen)

    def _setup_actions(self, layout):
        bar = QHBoxLayout()
        bar.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], 0)
        bar.setSpacing(SPACE["xs"])
        self.message = _plain(CaptionLabel(self))
        self.message.setWordWrap(True)
        bar.addWidget(self.message, 1)
        self.clear_btn = TransparentPushButton("清除归属", self)
        self.clear_btn.clicked.connect(self._clear_link)
        self.cancelButton = PushButton("关闭", self)
        self.cancelButton.clicked.connect(self.close)
        self.save_btn = PrimaryPushButton(FluentIcon.SAVE, "保存归属", self)
        self.save_btn.clicked.connect(self._save_link)
        for button in (self.clear_btn, self.cancelButton, self.save_btn):
            button.setMinimumWidth(SIZE["button_min_w"])
            bar.addWidget(button)
        layout.addLayout(bar)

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
        pending = self.scope.currentIndex() == 0
        tone = SEMANTIC["warning" if pending else "success"]
        self.reason.setStyleSheet(f"background: {with_alpha(tone, .12)};"
                                  f"color: {ui_color('title', isDarkTheme())};"
                                  f"padding: {SPACE['2xs']}px {SPACE['sm']}px;")
        different = bill.pay_count is not None and bill.count != bill.pay_count
        foreground = ui_color("title", isDarkTheme())
        for name in ("设备数", "收费设备数"):
            highlight = f"background: {with_alpha(tone, .12)};" if different and pending else ""
            self.facts[name].setStyleSheet(f"color: {foreground}; {highlight}")

    def closeEvent(self, event):
        self.session.changed.disconnect(self._data_changed)
        self.session.assignment_finished.disconnect(self._apply_finished)
        super().closeEvent(event)

    def locate(self, bill_id):
        # 已经归属的账单在人工归属列表内，需先切换范围再定位。
        self.pivot.setCurrentItem("bills")
        assigned = any(key[1] == self.month and self.session.model.matches[key].id == bill_id
                       for key in self.session.model.manual_matched)
        self.scope.setCurrentIndex(1 if assigned else 0)
        self.bill_search.clear()
        index = next((i for i, b in enumerate(self.bills) if b.id == bill_id), None)
        if index is not None:
            self.bill_table.setCurrentCell(index, 0)

    def current_bill(self):
        row = self.bill_table.currentRow()
        return self.bills[row] if 0 <= row < len(self.bills) else None

    def _data_changed(self, *_):
        self._update_counts()
        current = self._source_for_bills()
        if not self._applying and current == self._bill_source:
            return
        self._bill_source = current
        # 其他窗口可能已换过整份清单，旧行号不能继续作为待保存的选择。
        discarded = bool(self.drafts) and not self._applying
        if not self._applying:
            self.drafts.clear()
        else:
            # 同桌可能暂时出现在多笔草稿中，保存一笔后从其余草稿中取消勾选。
            self.drafts.pop(self._applying, None)
            model = self.session.model
            taken = {n: model.matches[n, m].id for n, m in model.manual_matched if m == self.month}
            for bill_id, numbers in self.drafts.items():
                numbers.difference_update(n for n in taken if taken[n] != bill_id)
        self._reload()
        if discarded:
            self.message.setText("收款数据已更新，未保存的勾选已重置。")

    def _reload(self, *_):
        # 保存后原行从待核列表移除。优先保留当前账单，否则选中相同位置的下一笔。
        previous = self.current_bill()
        position = max(self.bill_table.currentRow(), 0)
        model = self.session.model
        self._gift_rows = {r.row for r in model.rows_for(self.month) if model.is_gift(r, self.month)}
        pending = model.unmatched.get(self.month, [])
        assigned = {model.matches[key].id for key in model.manual_matched if key[1] == self.month}
        manual = self.scope.currentIndex() == 1
        term = self.bill_search.text().strip().casefold()

        def matches(bill):
            return not term or any(term in field.casefold()
                                   for field in (bill.contract, bill.club, bill.id, bill.order_no))

        self.pending = [b for b in pending if matches(b)]
        self.bills = ([b for b in self.session.ledger.bills_for(self.month) if b.id in assigned and matches(b)]
                      if manual else self.pending)
        self.hint.setText(f"待核 {len(pending)} 笔　人工归属 {len(assigned)} 笔")
        self.export_btn.setEnabled(bool(self.pending))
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
                         min(position if self._applying else 0, len(self.bills) - 1))
            self.bill_table.setCurrentCell(index, 0)
        self.bill_table.updateSelectedRows()
        self._bill_selected()

    def _bill_selected(self):
        bill = self.current_bill()
        row = self.bill_table.currentRow()
        self.position.setText(f"{row + 1} / {len(self.bills)}")
        self.prev_btn.setEnabled(row > 0)
        self.next_btn.setEnabled(0 <= row < len(self.bills) - 1)
        self.message.clear()
        for widget in (self.keyword, self.desk_scope, self.candidates, self.save_btn):
            widget.setEnabled(bill is not None)
        links = self.session.ledger.manual_links
        self.clear_btn.setVisible(bill is not None and bill.id in links)
        self.clear_btn.setEnabled(bill is not None and bill.id in links)
        self.checked_rows.clear()
        self.compare.setVisible(bill is not None)
        self.reason.setVisible(bill is not None)
        if bill is None:
            self.candidates.clear()
            self.club.setText("未找到符合条件的账单" if self.bill_search.text().strip()
                              else f"本月暂无{self.scope.currentText()}")
            return

        model = self.session.model
        self.club.setText(bill.club or "未知球房")
        self.club.setToolTip(self.club.text())
        self.state.setText(bill.payment)
        color = SEMANTIC[{"已付": "success", "未付": "danger"}.get(bill.payment, "warning")]
        self.state.setTextColor(color, color)
        self.reason.setText(model.reasons.get(bill.id) or bill.issue or
                            f"已人工归属 {len(links.get(bill.id, []))} 桌")
        self._style_facts()
        fields = [bill.contract, bill.id, bill.order_no, bill.channel_text, f"{bill.count} 台",
                  f"{bill.pay_count} 台" if bill.pay_count is not None and bill.pay_count >= 0 else "",
                  *[money_text(v) if v else "" for v in (
                      bill.bill_price, bill.discount_amount, bill.bill_payable, bill.payable)]]
        for label, value in zip(self.facts.values(), fields):
            label.setText(value or "—")
            label.setToolTip(value or "")

        # 优先只列涉及冲突的桌台。没有候选时显示同球房，跨球房的选择也要可见。
        self.checked_rows.update(self.drafts.get(bill.id, links.get(bill.id, [])))
        self.related_rows = {n for (n, month), bills in model.conflicts.items()
                             if month == self.month and bill in bills}
        with QSignalBlocker(self.keyword), QSignalBlocker(self.desk_scope):
            self.keyword.clear()
            scope = 0 if self.related_rows and not bill.issue and self.checked_rows <= self.related_rows else 1
            if not bill.club or any(r.club != bill.club and r.row in self.checked_rows
                                    for r in model.rows_for(self.month)):
                scope = 2
            self.desk_scope.setCurrentIndex(scope)
        self._update_selection()
        self._fill_candidates()

    def _update_selection(self):
        bill = self.current_bill()
        if not bill:
            return
        size = len(self.checked_rows)
        self.target_label.setText(f"已选 {size} 桌　最多归属 {bill.allocation_limit} 桌")
        numbers = [r.no for r in self.session.model.rows_for(self.month) if r.row in self.checked_rows]
        names = "、".join(numbers)
        self.chosen.setText(names or "尚未选择桌台")
        self.chosen.setToolTip(names)
        error = ("所选桌台当月标记为免赠，不能分摊账单。"
                 if self.checked_rows & self._gift_rows else bill.allocation_error(size, manual=True))
        self.save_btn.setEnabled(bool(size) and not error)
        destination = "在多台电脑间共享" if self.session.shared else "仅保存在本机"
        self.message.setText(error or f"人工归属{destination}，不修改后台合同和设备绑定。")

    def _fill_candidates(self):
        bill = self.current_bill()
        if bill is None:
            return
        term = self.keyword.text().strip().casefold()
        model = self.session.model
        ledger_rows = model.rows_for(self.month)
        # 原来人工指定给手动版的账单仍能查看和清除，新归属只能选择自动版。
        replaced = model.roster.replaced if self.month >= CUTOVER else {}
        linked = self.session.ledger.manual_links.get(bill.id, ())
        pool = [r for r in ledger_rows if r.row in linked or
                (r.row not in replaced and self.month >= model.billing_start(r))]
        scopes = ([r for r in pool if r.row in self.related_rows], [r for r in pool if r.club == bill.club], pool)
        for i, title in enumerate(("待核候选", "同球房", "全部桌台")):
            self.desk_scope.setItemText(i, f"{title} {len(scopes[i])}")
        pool = scopes[self.desk_scope.currentIndex()]
        only_club = all(r.club == bill.club for r in pool)
        if term:
            pool = [r for r in pool if any(term in s.casefold()
                                         for s in (r.no, r.club, r.venue, r.code))]
        state_rank = {"未付": 0, "无合同": 1, "待核对": 2, "已付": 3}
        bound = self.session.ledger.bridge_by_month.get(self.month, {}).get(bill.contract, ())
        pool.sort(key=lambda r: (r.row not in self.checked_rows, r.row not in self.related_rows,
                                 r.no.upper() not in bound, r.club != bill.club, r.state != "生效中",
                                 state_rank.get(model.payment(r, self.month), 4), r.no))
        self.candidates.setVisible(bool(pool))
        self.no_desks.setVisible(not pool)
        with QSignalBlocker(self.candidates):
            self.candidates.clear()
            for r in pool:
                state = model.payment(r, self.month)
                key = (r.row, self.month)
                assigned = model.matches[key] if key in model.manual_matched else None
                source = "接口绑定" if r.no.upper() in bound else "待核候选" if r.row in self.related_rows else ""
                if r.row in replaced:
                    source = "手动版已退单"
                elif assigned:
                    source = f"人工归属 {assigned.id}"
                # 收费台数有冲突时仍展示“待核对”，把免赠标记单独放在桌号旁。
                gift = r.row in self._gift_rows
                if gift and state != "免赠":
                    source = f"免赠　{source}".rstrip()
                place = f"{r.club or '未填球房'}　场地 {r.venue or '—'}"
                reference = f"台账参考　{r.state}　{r.code or '无编号'}"
                label = f"{source}　{row_label(r.row)}　{r.no}　{place}　当月接口 {state}　{reference}"
                item = QListWidgetItem(label)
                item.setToolTip(label)
                title = "　".join(s for s in (r.no, source, r.venue if only_club else place) if s)
                item.setData(_LINES, [title, reference, state, row_label(r.row)])
                if (assigned and assigned.id != bill.id) or (gift and r.row not in self.checked_rows):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                else:
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setData(Qt.ItemDataRole.UserRole, r.row)
                item.setCheckState(Qt.CheckState.Checked if r.row in self.checked_rows else Qt.CheckState.Unchecked)
                self.candidates.addItem(item)
            self.candidates.scrollToTop()

    def _item_toggled(self, item):
        number = item.data(Qt.ItemDataRole.UserRole)
        # 旧归属允许取消，取消后不能再次把免赠桌加入收费名单。
        if number in self._gift_rows:
            with QSignalBlocker(self.candidates):
                item.setCheckState(Qt.CheckState.Unchecked)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_rows.add(number)
        else:
            self.checked_rows.discard(number)
        self.drafts[self.current_bill().id] = set(self.checked_rows)
        self._update_selection()

    def _apply(self, bill_id, rows, message):
        if self._applying:
            return
        try:
            ledger = self.session.ledger.with_manual_link(bill_id, rows)
        except ValueError as error:
            self.message.setText(str(error))
            return
        # 草稿一直保留到 changed 通知。共享模式保存期间锁定该窗口，失败后仍可继续编辑。
        self._applying = bill_id
        accepted = self.session.apply_local(ledger, message)
        if not accepted or not self.session.shared:
            self._applying = None
            self.message.setText(message if accepted else self.session.message)
        elif self._applying:
            for widget in (self.splitter, self.save_btn, self.clear_btn):
                widget.setEnabled(False)
            self.message.setText(self.session.message)

    def _apply_finished(self, message):
        if not self._applying:
            return
        self._applying = None
        self.splitter.setEnabled(True)
        bill = self.current_bill()
        self.clear_btn.setEnabled(bill is not None and bill.id in self.session.ledger.manual_links)
        self._update_selection()
        self.message.setText(message)

    def _save_link(self):
        bill = self.current_bill()
        if bill is None:
            return
        if not self.checked_rows:
            self.message.setText("请至少选择一张桌台。")
            return
        self._apply(bill.id, self.checked_rows, f"账单 {bill.id} 已人工归属到 {len(self.checked_rows)} 桌。")

    def _clear_link(self):
        bill = self.current_bill()
        if bill is not None:
            self._apply(bill.id, [], f"已清除账单 {bill.id} 的人工归属。")

    def _export_pending(self):
        from core.utils import show_info_bar
        pending = self.pending
        if not pending:
            self.message.setText("当前没有可导出的待核账单。")
            return
        default = f"待核账单_{self.month}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "导出待核账单", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        header = ["账单 ID", "合同号", "球房", "桌号", "设备数", "收费设备数", "减免后金额",
                  "接口支付状态", "付款渠道", "订单 ID", "有人工记录", "原因", "订单号",
                  "本期实际应收", "本期优惠", "本期实际付款", "待核桌号"]
        linked_ids = set(self.session.ledger.manual_links)
        rows = [[b.id, b.contract, b.club, b.no, b.count,
                 b.pay_count if b.pay_count is not None else "", b.payable, b.payment,
                 b.channel_text, b.order, "是" if b.id in linked_ids else "",
                 self.session.model.reasons.get(b.id) or b.issue, b.order_no,
                 b.bill_price, b.discount_amount, b.bill_payable,
                 "、".join(r.no for r in self.session.model.rows_for(self.month)
                          if b in self.session.model.conflicts.get((r.row, self.month), ()))] for b in pending]
        try:
            count = export_xlsx(path, header, rows, sheet_title=f"{self.month}待核")
        except OSError as error:
            self.message.setText(f"导出失败：{error}")
            return
        show_info_bar(f"已导出 {count} 条待核账单", "success", title="导出成功", parent=self)
