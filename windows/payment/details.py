"""桌台历史与单月账单详情。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QHeaderView, QTableWidgetItem
from qfluentwidgets import BodyLabel, CaptionLabel, PushButton, TableWidget, TextEdit, TransparentPushButton

from core.design_tokens import DIALOG_SIZE
from core.payment_ledger import CUTOVER, money_text, table_rent, table_share
from core.table_shortcuts import bind_table_copy_shortcut
from windows.payment.common import SPACE, SIZE, _match_kind, _state_color_item, _missing_money
from windows.payment.dialogs import PaymentDialog


class TableDetailDialog(PaymentDialog):
    """单台桌子的总览弹窗，逐月列出状态并为每个月提供「查看详情」入口。"""

    def __init__(self, parent, model, row, months, initial_month=None):
        super().__init__(parent, f"{row.no} 桌台详情", "复制桌号",
                         width=DIALOG_SIZE["M"][0], height=DIALOG_SIZE["L"][1])
        self.model = model
        self.row = row
        self.month_order = list(reversed(months))
        self.month_buttons = {}
        root = self.viewLayout

        paid = [month for month in model.paid[row.row] if month in months]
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
        device = model.device(row)
        if model.billing_start(row):
            lines.insert(1, f"起收月　{model.billing_start(row)}")
        if row.remark:
            lines.insert(1, f"备注　{row.remark}")
        if device:
            identity = model.roster.flags.get(row.row, "球桌管理清单" if row.row < 0 else "台账一致")
            if row.row in model.roster.renamed:
                old = model.roster.renamed[row.row]
                identity = f"球房更名　{old} 改为 {device['roomName']}"
            elif row.row in model.roster.replaced:
                identity = "手动版已退单"
            elif row.row in model.roster.upgraded:
                identity = "自动版"
            lines.insert(1, f"设备 ID　{device['id']}　{identity}")
        if latest:
            lines.append(f"{latest[0]} 接口试用标记　{'是' if latest[1] else '否'}")
        if model.trial(row) and paid:
            lines.append("已有已付记录，试用状态待后台核实。")
        summary = TextEdit(self)
        summary.setReadOnly(True)
        summary.setPlainText("\n".join(lines))
        summary.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        root.addWidget(summary, 2)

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
            btn = TransparentPushButton("查看详情", self.month_table)
            btn.clicked.connect(lambda _, period=m: self.open_month(period))
            self.month_table.setCellWidget(i, 2, btn)
            self.month_buttons[m] = btn
            if m == initial_month:
                self.month_table.setCurrentCell(i, 0)
        self.month_table.cellDoubleClicked.connect(
            lambda r, _c: self.open_month(self.month_order[r]))
        root.addWidget(self.month_table, 3)

    def validate(self):
        QApplication.clipboard().setText(self.row.no)
        self.yesButton.setText("已复制")
        return False

    def open_month(self, month):
        MonthDetailDialog(self, self.model, self.row, month, back_to_table=True).present()


class MonthDetailDialog(PaymentDialog):
    """单桌单月详情：接口订单号、合同号、合同总金额与本桌金额。"""

    def __init__(self, parent, model, row, month, *, back_to_table=False, on_open_table=None,
                 on_conflict=None):
        super().__init__(parent, f"{row.no}　{month} 详情", "复制合同编号",
                         cancel="返回整台详情" if back_to_table else "关闭",
                         width=DIALOG_SIZE["M"][0], height=DIALOG_SIZE["L"][1])
        self.model = model
        self.row = row
        self.month = month
        self.bill = model.matches.get((row.row, month))
        self.pending = model.conflicts.get((row.row, month), ())
        self.resolve = False
        self.state = model.payment(row, month)
        self.pairs = self._build_pairs()
        if row.remark:
            self.pairs.append(("备注", row.remark))
        root = self.viewLayout
        head = BodyLabel(f"{row.club or '未知球房'}　{self.state}", self.widget)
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
            value_item.setToolTip(value)
            self.table.setItem(i, 0, key_item)
            self.table.setItem(i, 1, value_item)
        bind_table_copy_shortcut(self.table)
        self.table.cellDoubleClicked.connect(self._copy_value)
        root.addWidget(self.table, 1)

        if self.bill:
            note = CaptionLabel("本期金额取自月账单。订单可含多月、多桌，均摊金额仅供参考，无法据此确认单桌实收。", self.widget)
            note.setWordWrap(True)
            root.addWidget(note)

        # 从列表直达单月时，等当前遮罩关闭再开整台详情，避免两个窗口同时抢焦点。
        if not back_to_table and on_open_table is not None:
            table_btn = PushButton("整台详情", self.buttonGroup)
            table_btn.clicked.connect(self.accept)
            self.accepted.connect(lambda: on_open_table(row) if not self.resolve else None)
            self.buttonLayout.insertWidget(0, table_btn)
        self.copy_contract = self.yesButton
        self.copy_contract.setEnabled(bool(self.bill and self.bill.contract))
        if self.pending and on_conflict:
            self.yesButton.setText("冲突核对")
            self.yesButton.setEnabled(True)
            self.accepted.connect(lambda: on_conflict(month, self.pending[0].id) if self.resolve else None)

    def validate(self):
        if self.pending:
            self.resolve = True
            return True
        self._copy_contract()
        return False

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
            source = "《设备支付状态.xlsx》支付情况表（预填历史）"
            if self.pending:
                source = "接口补缴待核对"
            elif bill:
                source = "接口补缴"
            pairs = [
                ("支付状态", self.state),
                ("Excel 原值", row.history.get(month) or "未填"),
                ("来源", source),
                ("台账行号", str(row.row)),
                ("台账编号 / 收费模式", f"{row.code or '未填'} / {row.mode or '未填'}"),
            ]
            if not self.pending and bill is None:
                return pairs
        if self.pending:
            if not pairs:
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
            why = {
                "待同步": "该账期尚未同步接口账单，点「同步账单」后再查看。",
                "待核对": "当月账单与桌台无法唯一对应。请在后台网页核对合同绑定和设备类型，更正后重新同步账单。",
                "无合同": "当月未匹配到合同账单。请在后台网页核对合同和设备绑定。",
            }.get(self.state, "该月暂无对应接口账单。")
            return [("支付状态（接口）", self.state), ("说明", why)]

        rent_value, rent_basis = table_rent(bill)
        rent_display = (rent_value if rent_basis == "接口 rent 单台月租"
                        else f"{rent_value}（{rent_basis}）" if rent_value != "—" else rent_basis)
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

    def _copy_value(self, row, _col):
        if 0 <= row < len(self.pairs):
            QApplication.clipboard().setText(self.pairs[row][1])

    def _copy_contract(self):
        if self.bill and self.bill.contract:
            QApplication.clipboard().setText(self.bill.contract)
            self.copy_contract.setText("已复制")
