"""桌台历史与单月账单详情。"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLayout, QSizePolicy,
                               QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (CaptionLabel, FluentIcon, IconWidget, PushButton, StrongBodyLabel, getFont,
                            TransparentToolButton)

from core.design_tokens import DIALOG_SIZE, SEMANTIC, UI_V2, ui_color
from core.payment_ledger import CUTOVER, money_text, table_rent, table_share
from core.theme_qss import set_transparent_bg
from windows.record_widgets import RecordTable
from windows.payment.common import SPACE, SIZE, TRIALS, _match_kind, _missing_money, available_months, selectable_text
from windows.payment.detail_widgets import (DetailPanel, DetailScrollArea, DetailValue, Disclosure,
                                            PaymentBadge, detail_link, field_grid)
from windows.payment.dialogs import DeskEditDialog, PaymentDialog


class MonthDetailDialog(PaymentDialog):
    """在同一扇窗口里查看桌台档案、各月支付记录和所选账单。"""

    def __init__(self, parent, model, row, month, *, on_conflict=None):
        super().__init__(parent, f"{row.no}　{month} 详情", "复制合同编号", width=DIALOG_SIZE["M"][0])
        self.model = model
        self.session = getattr(parent, "session", None)
        self.row = row
        self.on_conflict = on_conflict
        self.copy_table = PushButton("复制桌号", self.buttonGroup)
        self.copy_table.setMinimumWidth(SIZE["button_min_w"])
        self.copy_table.clicked.connect(self._copy_table)
        self.buttonLayout.insertWidget(0, self.copy_table)
        if self.session:
            self.edit_remark = PushButton("编辑备注", self.buttonGroup)
            self.edit_remark.clicked.connect(lambda: self._edit())
            self.buttonLayout.insertWidget(1, self.edit_remark)
        self._setup_body(parent, month)
        if on_conflict:
            self.accepted.connect(self._resolve_conflict)

    def _edit(self, month=None):
        if not self.session.check_access():
            return
        dialog = DeskEditDialog(self, self.model, self.row, month)
        dialog.accepted.connect(self._refresh_edit)
        dialog.present()

    def _refresh_edit(self):
        if self._finished or self.model is self.session.model:
            return
        # 保存后沿用打开的账期和折叠状态，更新档案、付款月份和原表说明。
        self.model = self.session.model
        self.paid = [m for m in self.model.paid.get(self.row.row, ()) if m in self.month_order]
        self.archive_values["已付月份"].set_value("　".join(self.paid) or "暂无")
        self.archive_values["备注"].set_value(self.model.remark(self.row))
        self._fill_history(self.table)
        self._select_month(self.month)

    def _copy_table(self):
        QApplication.clipboard().setText(self.row.no)
        self.copy_table.setText("已复制")
        if not (self.pending and self.on_conflict):
            self.yesButton.setText("复制合同编号")

    def _resolve_conflict(self):
        if self.pending:
            self.on_conflict(self.month, self.pending[0].id)

    def _review_trial(self, bill_id):
        # 未归属账单单独跳转，原来的复制按钮始终对应试用合同。
        self.accept()
        self.on_conflict(self.month, bill_id)

    def _review_contract(self):
        # 合同核对可以没有账单，不能触发原有的待核账单跳转。
        self.reject()
        self.on_conflict(self.month, contracts=True, table_no=self.row.no)

    def validate(self):
        if self.pending and self.on_conflict:
            return True
        self._copy_contract()
        return False

    def _setup_body(self, parent, month):
        # 标题和操作区固定，单月明细、档案和支付记录随内容滚动。
        inset = SPACE["md"]
        self.viewLayout.setContentsMargins(inset, inset, inset, inset)
        self.buttonLayout.setContentsMargins(SPACE["md"], SPACE["sm"], SPACE["md"], SPACE["sm"])
        self.buttonGroup.setFixedHeight(SIZE["control"] + 2 * SPACE["sm"])
        self.viewLayout.removeWidget(self.titleLabel)
        heading = QHBoxLayout()
        selectable_text(self.titleLabel)
        self.titleLabel.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        heading.addWidget(self.titleLabel)
        heading.addStretch()
        close = TransparentToolButton(FluentIcon.CLOSE, self.widget)
        close.setAccessibleName(self.cancelButton.text())
        close.clicked.connect(self.reject)
        heading.addWidget(close)
        self.viewLayout.addLayout(heading)

        self.scroll = DetailScrollArea(self.widget)
        self.body = QWidget()
        self.content = QVBoxLayout(self.body)
        self.content.setContentsMargins(0, 0, SPACE["sm"], 0)
        self.content.setSpacing(SPACE["sm"])
        self.content.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.scroll.setWidget(self.body)
        set_transparent_bg(self.scroll)
        self.viewLayout.addWidget(self.scroll, 1)

        # 已付月份沿用试用核对的实付口径，年度入口只保留所选年的记录。
        annual = getattr(parent, "annual", None)
        months = annual.months if annual else available_months(self.model.ledger)
        self.month_order = sorted({*months, month}, reverse=True)
        self.paid = [m for m in self.model.paid.get(self.row.row, ()) if m in self.month_order]
        self.archive = Disclosure(self.body, "设备档案与备注", self._archive(),
                                  expanded=getattr(parent, "view", None) == TRIALS)
        self.table = self._history_table()
        self.timeline = Disclosure(self.body, f"{len(self.month_order)} 个月支付记录",
                                   self.table, expanded=True)
        self.content.addWidget(self.archive)
        self.content.addWidget(self.timeline)
        self.content.addStretch()
        self.summary = None
        self._select_month(month)

    def _select_month(self, month):
        # 在原遮罩内切换，复制和冲突核对都必须指向新账期。
        self.month = month
        self.setWindowTitle(f"{self.row.no}　{month} 详情")
        self.titleLabel.setText(self.windowTitle())
        self.bill = self.model.matches.get((self.row.row, month))
        self.pending = self.model.conflicts.get((self.row.row, month), ())
        self.contract_alerts = self.model.contract_alerts.get((self.row.row, month), ())
        self.state = self.model.payment(self.row, month)
        self.trial = self.model.trial_contract(self.row, month) if self.state == "试用" else None
        self.contract = self.trial["code"] if self.trial else self.bill.contract if self.bill else ""
        self.pairs = self._build_pairs()
        remark = self.model.remark(self.row)
        if remark:
            self.pairs.append(("备注", remark))
        can_review = bool(self.pending and self.on_conflict)
        self.copy_table.setText("复制桌号")
        self.yesButton.setText("冲突核对" if can_review else "复制合同编号")
        self.yesButton.setEnabled(can_review or bool(self.contract))

        if self.summary is not None:
            self.content.removeWidget(self.summary)
            self.summary.hide()
            self.summary.deleteLater()
        self.summary = self._summary()
        self.content.insertWidget(0, self.summary)
        self.summary.show()
        self.scroll.updateGeometry()
        self.table.setCurrentCell(self.month_order.index(month), 0)
        self.scroll.verticalScrollBar().setValue(0)

    def _archive(self):
        row = self.row
        meta = self.model.table_fields(row)
        fields = [("台账编号", row.code), ("台账类型", row.kind),
                  ("台账状态", row.state), ("台账模式", row.mode),
                  ("当前合同", meta["contract_no"]), ("合同开始", meta["contract_start"]),
                  ("安装时间", meta["install_time"]), ("起收月", self.model.billing_start(row))]
        latest = self.model.trial_flags.get(row.row)
        if latest:
            fields.append(("试用标记", f"{latest[0]}　{'是' if latest[1] else '否'}"))
        for name, value in (("原桌号", row.previous_no or row.moved_from), ("退单日期", meta["cancel_date"])):
            if value:
                fields.append((name, value))

        # 同号桌换版或球房更名后，保留清单里这台设备的身份和变更记录。
        device = self.model.device(row)
        roster = self.model.roster
        if device:
            fields.append(("设备 ID", str(device["id"])))
            if row.row in roster.renamed:
                fields.append(("球房更名", f"{roster.renamed[row.row]} 改为 {device['roomName']}"))
            elif row.row in roster.replaced:
                fields.append(("设备变更", "手动版已退单"))
            elif row.row in roster.upgraded:
                fields.append(("设备变更", "自动版"))
            elif row.row not in roster.flags:
                fields.append(("设备来源", "球桌管理清单") if row.row < 0 else ("设备匹配", "台账一致"))
        if row.row in roster.flags:
            fields.append(("设备差异", roster.flags[row.row]))

        archive = QWidget(self.body)
        layout = QVBoxLayout(archive)
        layout.setContentsMargins(SPACE["sm"], 0, SPACE["sm"], SPACE["sm"])
        layout.setSpacing(SPACE["sm"])
        layout.addLayout(field_grid(archive, fields))
        self.archive_values = {}
        for name, text in (("已付月份", "　".join(self.paid) or "暂无"), ("备注", self.model.remark(row))):
            layout.addWidget(CaptionLabel(name, archive))
            value = DetailValue(text, archive)
            value.setAccessibleName(name)
            layout.addWidget(value)
            self.archive_values[name] = value
        return archive

    def _history_table(self):
        table = RecordTable(self.body, row_height=SIZE["table_row"])
        table.setAccessibleName("支付记录")
        titles = ("账期", "合同编号", "付款渠道", "本期实付", "支付状态")
        table.set_columns([(t, t, SIZE["field_narrow"]) for t in titles], expand=("合同编号",))
        table.setRowCount(len(self.month_order))
        table.setFixedHeight(table.horizontalHeader().sizeHint().height()
                             + SIZE["table_row"] * min(6, table.rowCount()) + 2 * table.frameWidth())
        self._fill_history(table)
        table.cellActivated.connect(lambda r, _: self._select_month(self.month_order[r]))
        return table

    def _fill_history(self, table):
        digits = getFont(UI_V2["type"]["body"]["size"])
        if hasattr(QFont, "Tag"):
            digits.setFeature(QFont.Tag.fromString("tnum"), 1)

        # 每月只显示一项支付状态。整单可能跨月，不能用订单实付填补缺失的月账单金额。
        for i, month in enumerate(self.month_order):
            state = self.model.payment(self.row, month)
            bill = self.model.matches.get((self.row.row, month))
            paid = money_text(bill.bill_payable) if bill and bill.payment == "已付" and state in ("已付", "试用") else "—"
            trial = self.model.trial_contract(self.row, month) if state == "试用" else None
            code = trial["code"] if trial else bill.contract if bill else ""
            values = (month, code, bill.channel_text if bill else "", paid, state)
            for col, value in enumerate(values):
                value = value or "—"
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 3:
                    item.setFont(digits)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                # 账期和状态由控件显示，单元格仍保留文本供 Ctrl+C 复制整行。
                if col in (0, 4):
                    item.setForeground(Qt.GlobalColor.transparent)
                table.setItem(i, col, item)
            link = detail_link(month, table)
            link.clicked.connect(lambda _, period=month: self._select_month(period))
            table.setCellWidget(i, 0, link)
            cell = QWidget(table)
            cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout = QHBoxLayout(cell)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(PaymentBadge(state, cell))
            table.setCellWidget(i, 4, cell)

    def _summary(self):
        row, bill = self.row, self.bill
        box = QWidget(self.body)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE["sm"])
        club = StrongBodyLabel(box)
        selectable_text(club)
        club.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        club.setText(row.club or "未知球房")
        club.setAccessibleName("球房")
        club.setWordWrap(True)
        identity = QHBoxLayout()
        identity.addWidget(club, 1)
        if self.paid and self.model.trial(row):
            warning = CaptionLabel("已有已付记录，试用状态待后台核实。", box)
            color = QColor(SEMANTIC["warning"])
            warning.setTextColor(color.darker(140), color.lighter(145))
            identity.addWidget(warning)
        layout.addLayout(identity)

        # 左侧只放单桌信息。合同金额和支付状态都属于本期账单。
        pair = QHBoxLayout()
        pair.setSpacing(SPACE["sm"])
        left = DetailPanel(box, "桌台信息")
        fields = [("桌号", row.no), ("场地号", row.venue), ("销售负责人", row.owner),
                  ("收费模式", self.model.charge_mode(row, self.month))]
        if bill:
            fields += [("单台月租", self.value_of("单台月租")),
                       ("均摊参考", self.value_of("本桌均摊金额（参考）"))]
        left.content.addLayout(field_grid(left, fields))
        pair.addWidget(left, 1)

        right = DetailPanel(box, "本期账单", self.state)
        if self.month < CUTOVER and bill:
            right.content.addWidget(DetailValue("接口已确认补缴，支付状态以接口为准。", right))
            if self.value_of("人工修正"):
                right.content.addLayout(field_grid(right, [("表格原值", self.value_of("Excel 原值")),
                                                           ("此前人工修正", self.value_of("人工修正"))]))
        if self.pending:
            right.content.addWidget(DetailValue(self.value_of("待核原因"), right))
            right.content.addLayout(field_grid(right, self._candidate_fields(self.pending[0])))
        elif bill and not self.trial and self.state != "退单":
            right.content.addLayout(field_grid(right, [
                ("合同编号", self.value_of("合同编号（contractNo）")), ("账单 ID", bill.id),
                ("本期应收", self.value_of("本期实际应收（账单 price）")),
                ("本期优惠", self.value_of("本期优惠（账单 discountAmount）")),
                ("本期实付" if self.state == "已付" else "本期应付",
                 self.value_of("本期实际付款（账单 payableAmount）")),
                ("设备数量", f"{bill.count} 台"),
            ]))
        else:
            reason = self.value_of("说明") or self.value_of("来源") or "本月没有关联账单。"
            if self.value_of("人工修正"):
                reason = f"已人工修正，表格原值为“{self.value_of('Excel 原值')}”。"
            right.content.addWidget(DetailValue(reason, right))
            if self.session and self.model.can_edit_history(row, self.month):
                link = detail_link("修改支付状态", right)
                link.clicked.connect(lambda: self._edit(self.month))
                right.content.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
            extra = [(k, v) for k, v in self.pairs if k in
                     ("起收月", "设备 ID", "设备差异", "退单日期", "合同编号", "合同开始时间", "接口匹配情况")]
            if extra:
                right.content.addLayout(field_grid(right, extra))
            reviews = self.model.trial_reviews.get((row.row, self.month), ())
            if self.trial and reviews:
                right.content.addWidget(DetailValue("疑似试用转正，同球房的正式账单尚未归属本桌。", right))
                for candidate in reviews:
                    if self.on_conflict:
                        link = detail_link(f"核对正式合同 {candidate.contract}", right)
                        link.clicked.connect(lambda _, key=candidate.id: self._review_trial(key))
                        right.content.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
                    else:
                        right.content.addWidget(DetailValue(f"待核正式合同 {candidate.contract}", right))
        pair.addWidget(right, 1)
        layout.addLayout(pair)

        # 试用和实付记录保留各自的状态，核对原因单独显示，避免把合同疑点当成未付。
        held = self.state == "未付" and (row.row, self.month) in self.model.reminder_blocks
        if self.contract_alerts or held:
            warning = DetailPanel(box, "本月暂停催款" if held else "合同核对")
            for reason in dict.fromkeys(issue.reason for issue in self.contract_alerts):
                warning.content.addWidget(DetailValue(reason, warning))
            if not self.contract_alerts:
                warning.content.addWidget(DetailValue("本桌另有待核账单，请先核实收费归属。", warning))
            elif self.on_conflict:
                link = detail_link("查看合同核对", warning)
                link.clicked.connect(self._review_contract)
                warning.content.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(warning)

        # 首笔候选与冲突核对入口对应，其余候选各自保留原因和付款依据。
        for candidate in self.pending[1:]:
            details = QWidget(box)
            inner = QVBoxLayout(details)
            inner.addWidget(DetailValue(self.model.reasons[candidate.id], details))
            inner.addLayout(field_grid(details, self._candidate_fields(candidate)))
            layout.addWidget(Disclosure(box, f"候选账单 {candidate.id}", details))
        if bill and not self.pending:
            self._order(box, layout)
        return box

    @staticmethod
    def _candidate_fields(bill):
        return [("候选合同号", bill.contract), ("候选订单号", bill.order_no),
                ("账单 ID", bill.id), ("账单支付", bill.payment),
                ("付款渠道", bill.channel_text), ("应付参考", money_text(bill.payable))]

    def _order(self, parent, layout):
        bill = self.bill
        bar = DetailPanel(parent)
        icon = IconWidget(FluentIcon.DOCUMENT, bar)
        icon.setFixedSize(SPACE["md"], SPACE["md"])
        bar.content.addWidget(icon)
        order = DetailValue(bill.order_no or ("订单号未获取" if bill.order else "未生成支付订单"), bar)
        order.setAccessibleName("订单编号")
        bar.content.addWidget(order, 1)
        if bill.channel_text != "—":
            channel = DetailValue(bill.channel_text, bar)
            channel.setAccessibleName("付款渠道")
            channel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            bar.content.addWidget(channel)
        paid = self.value_of("订单实付金额（整笔订单）")
        amount = StrongBodyLabel(f"整单实付 {paid}" if bill.payment == "已付" else paid, bar)
        bar.content.addWidget(amount)
        show_bill = detail_link("账单详情", bar)
        show_bill.setCheckable(True)
        bar.content.addWidget(show_bill)
        records = detail_link("支付记录", bar)
        records.clicked.connect(self._show_records)
        bar.content.addWidget(records)
        layout.addWidget(bar)

        details = QWidget(parent)
        fields = [("系统订单 ID", self.value_of("系统订单 ID")),
                  ("整单原价", self.value_of("订单原价（整笔订单）")),
                  ("本期总额", self.value_of("本期账单总金额（整笔 totalRent）")),
                  ("收费设备数", f"{bill.pay_count} 台" if bill.pay_count is not None else "—"),
                  ("试用标记", self.value_of("试用标记（接口 isTrial）")),
                  ("归属方式", self.value_of("归属方式"))]
        if self.value_of("本期应付参考"):
            fields.append(("应付参考", self.value_of("本期应付参考")))
        if self.trial or self.state == "退单":
            fields.extend([("账单合同编号", bill.contract), ("账单 ID", bill.id),
                           ("账单支付状态", bill.payment), ("本期实付", money_text(bill.bill_payable)
                            if bill.payment == "已付" else "—")])
        details.setLayout(field_grid(details, fields))
        details.hide()
        show_bill.toggled.connect(details.setVisible)
        layout.addWidget(details)

        if bill.issue:
            layout.addWidget(DetailValue(bill.issue, parent))
        note = CaptionLabel("订单可含多月、多桌。均摊金额仅供参考，无法据此确认单桌实收。", parent)
        note.setTextColor(ui_color("secondary"), ui_color("secondary", True))
        note.setWordWrap(True)
        layout.addWidget(note)

    def _show_records(self):
        self.timeline.button.setChecked(True)
        self.table.scrollToItem(self.table.item(self.month_order.index(self.month), 0))
        # 支付记录在最下方，等折叠区重新排版后再滚到表头。
        bar = self.scroll.verticalScrollBar()
        QTimer.singleShot(0, self, lambda: bar.setValue(bar.maximum()))

    def _build_pairs(self):
        model, row, month, bill = self.model, self.row, self.month, self.bill
        start = model.billing_start(row)
        if month < start:
            pairs = [("支付状态", "/"), ("起收月", start), ("说明", "起收月之前不计费。")]
            if month < CUTOVER and row.row > 0:
                pairs.append(("Excel 原值", row.history.get(month) or "未填"))
            return pairs
        # 补缴只改变核对结果，台账原值和行号留在同一页方便追溯。
        pairs = []
        if month < CUTOVER:
            if row.row < 0:
                return [("支付状态", "/"), ("来源", "历史台账没有可唯一对应的记录。")]
            source = model.history_source(row, month)
            if source == "表格预填":
                source = "《设备支付状态.xlsx》支付情况表（预填历史）"
            pairs = [
                ("支付状态", self.state),
                ("Excel 原值", row.history.get(month) or "未填"),
                ("来源", source),
                ("台账行号", str(row.row)),
                ("台账编号 / 收费模式", f"{row.code or '未填'} / {row.mode or '未填'}"),
            ]
            if model.history_edit(row, month):
                pairs.append(("人工修正", model.history_edit(row, month)))
            if bill is None:
                return pairs
        if self.pending:
            pairs = [("支付状态", "待核对")]
            for candidate in self.pending:
                pairs.extend([
                    ("待核原因", model.reasons[candidate.id]),
                    ("候选合同号", candidate.contract or "—"),
                    ("候选订单号", candidate.order_no or "—"),
                    ("账单 ID", candidate.id),
                    ("账单支付状态", candidate.payment),
                    ("账单付款渠道", candidate.channel_text),
                    ("本期应付参考", money_text(candidate.payable)),
                ])
            return pairs
        cancelled = model.cancellation_date(row, month)
        if self.state == "退单" and cancelled:
            pairs = [("支付状态", self.state), ("退单日期", cancelled), ("来源", "球桌管理退单记录")]
            if not bill:
                return pairs
            pairs.extend([("说明", "退单当月起不计未付，原账单保留供核对。"),
                          ("合同编号", bill.contract), ("支付状态（接口）", bill.payment)])
        if self.trial:
            pairs = [("支付状态", self.state), ("来源", "试用合同"),
                     ("合同编号", self.trial["code"]), ("合同开始时间", self.trial["start"])]
            if not bill:
                return pairs
            pairs.append(("支付状态（接口）", bill.payment))
        if bill is None:
            if (row.row, month) in model.gifts:
                return [("支付状态", self.state), ("来源", "球桌管理标记免赠，已与本月合同绑定和收费台数核对")]
            if row.row < 0:
                pairs = [("支付状态", self.state), ("设备 ID", str(-row.row)), ("来源", "球桌管理清单")]
                if row.row in model.roster.flags:
                    pairs.append(("设备差异", model.roster.flags[row.row]))
                elif self.state == "待核对":
                    pairs.append(("说明", "当月没有匹配到该桌的账单。"))
                return pairs
            if model.roster.devices and not model.device(row):
                return [("支付状态", "/"), ("来源", "历史台账与当前清单没有唯一对应关系。")]
            if self.state == "退单" and row.row in model.roster.replaced:
                return [("支付状态", self.state), ("来源", "球桌管理手动版退单标识"),
                        ("设备 ID", str(model.device(row)["id"])),
                        ("退单日期", model.table_fields(row)["cancel_date"] or "未提供")]
            if self.state == "试用":
                fields = model.table_fields(row)
                return [("支付状态", self.state), ("来源", "台账标记试用，当月尚未起租且无对应账单。"),
                        ("合同编号", fields["contract_no"]), ("合同开始时间", fields["contract_start"])]
            if self.state in ("买断", "退单", "免赠"):
                return [
                    ("支付状态", self.state),
                    ("来源", "球桌管理退单记录" if self.state == "退单" and model.device(row).get("status") == "2"
                     else f"前月「{self.state}」自动延续（买断/退单/免赠无付费情况，未匹配到接口账单时不按欠款处理）"),
                    ("接口匹配情况", "当月接口账单中无对应记录" if month in model.ledger.snapshots else "该账期尚未同步接口账单"),
                    ("台账行号", str(row.row)),
                    ("台账编号 / 收费模式", f"{row.code or '未填'} / {row.mode or '未填'}"),
                ]
            # 有冲突账单时上方已列出候选。这里说明桌号和合同的核实结果，避免引导用户查找不存在的账单。
            why = {
                "待同步": "该账期尚未同步接口账单。",
                "未出账": "本桌已绑定生效合同，本月尚未查到账单。",
                "待核对": "本月没有匹配到该桌的账单，请在后台核实桌号和合同绑定。",
                "无合同": (f"桌号已由 {row.previous_no} 改为 {row.no}，本月未绑定合同。"
                        if row.previous_no else "当月未匹配到合同账单。"),
            }.get(self.state, "该月暂无对应接口账单。")
            return [("支付状态（接口）", self.state), ("说明", why)]

        rent_value, rent_basis = table_rent(bill)
        rent_display = rent_value
        if rent_value != "—" and rent_basis != "接口 rent 单台月租":
            rent_display = f"{rent_value}（{rent_basis.partition('（')[0]}）"
        no_order_tip = "未生成支付订单（账单未下单支付）"
        no_order_money = "退款待核" if bill.refund else "暂无已付订单金额"
        if not pairs:
            pairs.append(("支付状态（接口）", bill.payment))
        pairs.extend([
            ("订单编号（orderNo）", bill.order_no or (no_order_tip if not bill.order else "未获取（重新同步账单后显示）")),
            ("系统订单 ID", bill.order or (no_order_tip if not bill.order else "—")),
            ("合同编号（contractNo）", bill.contract or "未填"),
            ("订单原价（整笔订单）", _missing_money(bill.order_original)),
            ("订单实付金额（整笔订单）", money_text(bill.order_price) if bill.payment == "已付" else no_order_money),
            ("单台月租", rent_display),
            ("本桌均摊金额（参考）", table_share(bill)),
            ("本期账单总金额（整笔 totalRent）", _missing_money(bill.total_rent)),
            ("本期实际应收（账单 price）", money_text(bill.bill_price)),
            ("本期优惠（账单 discountAmount）", money_text(bill.discount_amount)),
            ("本期实际付款（账单 payableAmount）", money_text(bill.bill_payable)),
            ("设备数量 / 收费设备数（接口 equipmentNum / payNum）", f"{bill.count} 台 / {bill.pay_count if bill.pay_count is not None else '—'} 台"),
            ("付款渠道", bill.channel_text),
            ("试用标记（接口 isTrial）", "是（试用）" if bill.trial is True else ("否" if bill.trial is False else "未提供")),
            ("账单 ID", bill.id),
            ("归属方式", _match_kind(model, row.row, month, detailed=True)),
        ])
        if not bill.bill_payable and bill.payable:
            pairs.append(("本期应付参考", money_text(bill.payable)))
        if bill.issue:
            pairs.append(("跨订单差异记录", bill.issue))
        return pairs

    def value_of(self, key):
        return next((v for k, v in self.pairs if k == key), "")

    def _copy_contract(self):
        if self.contract:
            QApplication.clipboard().setText(self.contract)
            self.copy_table.setText("复制桌号")
            self.yesButton.setText("已复制")
