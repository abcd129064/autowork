"""账单冲突核对、人工归属与待核清单导出。"""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView,
                               QListWidgetItem, QTableWidgetItem)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox, FluentIcon, ListWidget,
                            PushButton, SearchLineEdit, TableWidget)

from core.design_tokens import DIALOG_SIZE
from core.payment_ledger import export_xlsx, money_text
from core.payment_roster import row_label
from windows.payment.common import SIZE
from windows.payment.dialogs import PaymentDialog


class ConflictDialog(PaymentDialog):
    """待核与已归属账单共用同一弹窗，每次保存后继续核对下一笔。"""

    def __init__(self, page, month, *, bill_id=None):
        width, height = DIALOG_SIZE["L"]
        super().__init__(page, f"{month} 账单归属", "保存归属", width=width, height=height)
        self.session = page.session
        self.month = month
        self.bills = []
        self.checked_rows = set()
        root = self.viewLayout

        top = QHBoxLayout()
        self.scope = ComboBox(self)
        self.scope.addItems(["待核账单", "人工归属"])
        self.scope.setAccessibleName("账单范围")
        if not self.session.model.unmatched.get(month):
            self.scope.setCurrentIndex(1)
        top.addWidget(self.scope)
        self.bill_search = SearchLineEdit(self)
        self.bill_search.setPlaceholderText("合同号、球房")
        self.bill_search.setAccessibleName("合同号、球房、订单号、账单 ID")
        self.bill_search.setMaximumWidth(SIZE["field_wide"])
        top.addWidget(self.bill_search)
        self.hint = CaptionLabel(self)
        self.hint.setWordWrap(True)
        top.addWidget(self.hint, 1)
        self.export_btn = PushButton(FluentIcon.SAVE, "导出待核", self)
        self.export_btn.clicked.connect(self._export_pending)
        top.addWidget(self.export_btn)
        root.addLayout(top)

        self.bill_table = TableWidget(self)
        self.bill_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bill_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bill_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.bill_table.verticalHeader().hide()
        self.bill_table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
        self.bill_table.setWordWrap(False)
        self.bill_table.setMaximumHeight(SIZE["overview_card"] * 3)
        self.bill_table.itemSelectionChanged.connect(self._bill_selected)
        root.addWidget(self.bill_table, 1)

        self.target_label = BodyLabel(self)
        self.target_label.setWordWrap(True)
        root.addWidget(self.target_label)
        bar = QHBoxLayout()
        self.keyword = SearchLineEdit(self)
        self.keyword.setPlaceholderText("桌号、球房、编号")
        self.same_club = CheckBox("仅看同球房", self)
        self.same_club.setChecked(True)
        self.same_club.toggled.connect(self._fill_candidates)
        self.keyword.textChanged.connect(self._fill_candidates)
        bar.addWidget(self.keyword, 1)
        bar.addWidget(self.same_club)
        root.addLayout(bar)

        self.candidates = ListWidget(self)
        self.candidates.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.candidates.itemChanged.connect(self._item_toggled)
        root.addWidget(self.candidates, 1)
        self.message = CaptionLabel(self)
        self.message.setWordWrap(True)
        root.addWidget(self.message)

        self.clear_btn = PushButton("清除归属", self.buttonGroup)
        self.clear_btn.clicked.connect(self._clear_link)
        self.buttonLayout.insertWidget(0, self.clear_btn)
        self.save_btn = self.yesButton

        self.bill_search.textChanged.connect(self._reload)
        self.scope.currentIndexChanged.connect(self._reload)
        self.session.changed.connect(self._reload)
        self.finished.connect(self._disconnect)
        self._reload()
        if bill_id:
            index = next((i for i, b in enumerate(self.bills) if b.id == bill_id), None)
            if index is not None:
                self.bill_table.setCurrentCell(index, 0)

    def _disconnect(self, *_):
        try:
            self.session.changed.disconnect(self._reload)
        except (RuntimeError, TypeError):
            pass

    def current_bill(self):
        row = self.bill_table.currentRow()
        return self.bills[row] if 0 <= row < len(self.bills) else None

    def _reload(self, *_):
        previous = self.current_bill()
        previous_id = previous.id if previous else None
        # 多桌账单只列一次。已归属和待核分开，避免导出时把已处理的账单带进去。
        model = self.session.model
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
        reasons = model.reasons
        self.bill_table.blockSignals(True)
        self.bill_table.clearContents()
        headers = ["合同号", "球房", "已归属桌台" if manual else "待核原因", "账单支付", "设备数", "收费设备数",
                   "本期实际应收", "本期优惠", "本期实际付款", "付款渠道", "订单号", "账单 ID"]
        self.bill_table.setColumnCount(len(headers))
        self.bill_table.setHorizontalHeaderLabels(headers)
        self.bill_table.setRowCount(len(self.bills))
        self.bill_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.bill_table.horizontalHeader().setStretchLastSection(True)
        for i, b in enumerate(self.bills):
            why = ("、".join(map(row_label, self.session.ledger.manual_links[b.id])) if manual else
                   reasons.get(b.id) or b.issue or "无法唯一对应桌台")
            fields = [b.contract or "未填", b.club or "未知", why, b.payment, str(b.count),
                      str(b.pay_count) if b.pay_count is not None and b.pay_count >= 0 else "—",
                      b.bill_price or "—", b.discount_amount or "—", b.bill_payable or "—",
                      b.channel_text, b.order_no or "—", b.id]
            for j, value in enumerate(fields):
                item = QTableWidgetItem(value)
                if 4 <= j <= 8:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if len(value) > 40:
                    item.setToolTip(value)
                self.bill_table.setItem(i, j, item)
        index = next((i for i, b in enumerate(self.bills) if b.id == previous_id), 0)
        self.bill_table.setCurrentCell(index if self.bills else -1, 0 if self.bills else -1)
        self.bill_table.blockSignals(False)
        self._bill_selected()

    def _bill_selected(self):
        bill = self.current_bill()
        self.message.clear()
        for widget in (self.keyword, self.same_club, self.candidates, self.save_btn):
            widget.setEnabled(bill is not None)
        links = self.session.ledger.manual_links
        self.clear_btn.setEnabled(bill is not None and bill.id in links)
        self.checked_rows.clear()
        if bill is None:
            self.candidates.clear()
            self.target_label.setText("未找到符合条件的账单。" if self.bill_search.text().strip()
                                      else f"本月暂无{self.scope.currentText()}。")
            return

        # 跨球房人工归属也要能看到原有选择，不能让默认筛选把它藏起来。
        self.checked_rows.update(links.get(bill.id, []))
        model = self.session.model
        self.related_rows = {n for (n, month), bills in model.conflicts.items()
                             if month == self.month and bill in bills}
        with QSignalBlocker(self.keyword), QSignalBlocker(self.same_club):
            self.keyword.clear()
            visible = self.checked_rows | self.related_rows
            if any(r.club != bill.club and r.row in visible for r in model.rows_for(self.month)):
                self.same_club.setChecked(False)
        self._update_selection()
        self._fill_candidates()

    def _update_selection(self):
        bill = self.current_bill()
        if bill is not None:
            size = len(self.checked_rows)
            self.target_label.setText(
                f"{bill.club or '未知球房'}　合同 {bill.contract or '未填'}　账单{bill.payment}　"
                f"本期应付 {money_text(bill.payable)}　最多归属 {bill.allocation_limit} 桌　已选 {size} 桌")
            error = bill.allocation_error(size, manual=True)
            self.save_btn.setEnabled(bool(size) and not error)
            self.message.setText(error or "人工归属仅保存在本机，不修改后台合同和设备绑定。")

    def _fill_candidates(self):
        bill = self.current_bill()
        self.candidates.blockSignals(True)
        self.candidates.clear()
        if bill is None:
            self.candidates.blockSignals(False)
            return
        term = self.keyword.text().strip().casefold()
        only_club = self.same_club.isChecked() and bool(bill.club)
        ledger_rows = self.session.model.rows_for(self.month)
        pool = [r for r in ledger_rows if not only_club or r.club == bill.club]
        if term:
            pool = [r for r in pool if any(term in s.casefold()
                                         for s in (r.no, r.club, r.venue, r.code))]
        state_rank = {"未付": 0, "无合同": 1, "待核对": 2, "已付": 3}
        bound = self.session.ledger.bridge_by_month.get(self.month, {}).get(bill.contract, ())
        pool.sort(key=lambda r: (r.row not in self.checked_rows, r.row not in self.related_rows,
                                 r.no.upper() not in bound, r.club != bill.club, r.state != "生效中",
                                 state_rank.get(self.session.model.payment(r, self.month), 4), r.no))
        for r in pool:
            state = self.session.model.payment(r, self.month)
            key = (r.row, self.month)
            assigned = self.session.model.matches[key] if key in self.session.model.manual_matched else None
            manual = f"　人工归属 {assigned.id}" if assigned else ""
            source = "接口绑定　" if r.no.upper() in bound else "待核候选　" if r.row in self.related_rows else ""
            label = (f"{source}{row_label(r.row)}　{r.no}　{r.club or '未填球房'}　场地 {r.venue or '—'}　"
                     f"当月接口 {state}{manual}　台账参考 {r.state} / {r.code or '无编号'}")
            item = QListWidgetItem(label)
            if assigned and assigned.id != bill.id:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setData(Qt.ItemDataRole.UserRole, r.row)
            item.setCheckState(Qt.CheckState.Checked if r.row in self.checked_rows else Qt.CheckState.Unchecked)
            self.candidates.addItem(item)
        self.candidates.blockSignals(False)

    def _item_toggled(self, item):
        number = item.data(Qt.ItemDataRole.UserRole)
        if item.checkState() == Qt.CheckState.Checked:
            self.checked_rows.add(number)
        else:
            self.checked_rows.discard(number)
        self._update_selection()

    def _apply(self, bill_id, rows, message):
        # 会话成功保存后通过 changed 刷新两窗和本对话框，失败时保留当前勾选。
        try:
            ledger = self.session.ledger.with_manual_link(bill_id, rows)
        except ValueError as error:
            self.message.setText(str(error))
            return
        saved = self.session.apply_local(ledger, message)
        self.message.setText(message if saved else self.session.message)

    def validate(self):
        self._save_link()
        return False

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
