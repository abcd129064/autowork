"""按自然年汇总逐桌付款和可催款月份，沿用各月的台账与接口归属。"""
from collections import defaultdict

from core.payment_ledger import CUTOVER, CollectionView


class PaymentYear:
    """一个收款快照的一年。每个页签独立保留当前筛选下的催款月份。"""

    def __init__(self, model: CollectionView, year: str):
        self.model = model
        self.year = str(year)
        self.months = [f"{self.year}-{n:02}" for n in range(1, 13)]

        # 历史台账和球桌清单可能各有独有桌号。用绑定行去重，保留同桌号的不同设备。
        rows = {}
        self._states = defaultdict(dict)
        self._paid = defaultdict(list)
        self._unpaid = defaultdict(list)
        self._all_due = defaultdict(list)
        modes = defaultdict(dict)
        channels = defaultdict(dict)
        for month in self.months:
            for row in model.rows_for(month):
                key = row.row
                rows[key] = row
                state = model.payment(row, month)
                self._states[key][month] = state
                if state == "已付":
                    self._paid[key].append(month)
                elif state == "未付":
                    self._unpaid[key].append(month)
                    if model.eligible(row, month):
                        self._all_due[key].append(month)

                # 免赠和付款渠道都可能按月变化，保留本年实际出现的各项。
                mode = model.charge_mode(row, month)
                if mode:
                    modes[key][mode] = None
                bill = model.matches.get((key, month))
                if bill and bill.channel:
                    channels[key][bill.channel_text] = None

        self._by_row = rows
        self.rows = list(rows.values())
        self.modes = {mode for values in modes.values() for mode in values}
        self.states = {state for values in self._states.values() for state in values.values() if state}
        self._modes = {key: "、".join(values) for key, values in modes.items()}
        self._channels = {key: "、".join(values) for key, values in channels.items()}
        self._due = self._all_due
        self._filters = None

    def payment(self, row, month):
        return self._states.get(row.row, {}).get(month, "/")

    def mode(self, row):
        return self._modes.get(row.row, "")

    def channel(self, row):
        return self._channels.get(row.row, "")

    def paid_months(self, row):
        return self._paid.get(row.row, [])

    def unpaid_months(self, row):
        return self._unpaid.get(row.row, [])

    def due_months(self, row):
        return self._due.get(row.row, [])

    def _matches_term(self, term, row, month):
        # 使用列表已补齐的场地。合同改绑后，旧月欠费只能按当期合同查出。
        display = self._by_row[row.row]
        fields = (display.club, display.venue, display.no, display.previous_no, display.moved_from)
        key = row.row, month
        bill = self.model.matches.get(key) or self.model.gifts.get(key)
        if bill:
            fields += (bill.contract,)
        elif month < CUTOVER:
            fields += (row.code,)
        else:
            fields += (row.code, self.model.table_fields(row)["contract_no"])
        return any(term in value.casefold() for value in fields)

    def groups(self, keyword="", owner="", mode="", *, pay_state="", channel="", bill_state=""):
        """逐桌明细保留命中任一月份的桌，催款仅列同月命中全部条件的欠费。"""
        filters = keyword, owner, mode, pay_state, channel, bill_state
        if filters == self._filters:
            return self._result

        # 直接复用逐月筛选，避免将一个月的付款渠道和另一个月的欠款拼在一起。
        if any(filters):
            matched = set()
            term = keyword.strip().casefold()
            self._due = defaultdict(list)
            for month in self.months:
                found, _, _, _ = self.model.groups(
                    month, owner=owner, mode=mode, pay_state=pay_state, channel=channel, bill_state=bill_state)
                for row in found:
                    if term and not self._matches_term(term, row, month):
                        continue
                    matched.add(row.row)
                    if month in self._all_due.get(row.row, ()):
                        self._due[row.row].append(month)
            rows = [r for r in self.rows if r.row in matched]
        else:
            rows = self.rows
            self._due = self._all_due

        # 一桌有多个月未付也只列一次。试用核对沿用有效付款记录，零元已付不算收款。
        unpaid = [r for r in rows if self.unpaid_months(r)]
        rooms_by_site = defaultdict(list)
        for row in unpaid:
            if self.due_months(row):
                rooms_by_site[row.venue, row.club].append(row)
        rooms = sorted(rooms_by_site.values(), key=lambda group: (-len(group), group[0].club, group[0].venue))
        trials = [r for r in rows if self.model.trial(r)
                  and any(m in self.months for m in self.model.paid.get(r.row, ()))]
        self._filters = filters
        self._result = rows, unpaid, rooms, trials
        return self._result
