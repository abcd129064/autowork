"""设备收款按账期分源，历史标签与接口账单各自保留。"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import tempfile

CUTOVER = "2026-12"
HISTORY = tuple(f"2026-{n:02}" for n in range(1, 12))
RENT = ("月收", "季收", "年收")


def text(value):
    return "" if value is None else str(value).strip()


def month_key(year, month):
    return date(int(year), int(month), 1).isoformat()[:7]


def _prev_month(period):
    year, mon = int(period[:4]), int(period[5:7])
    return f"{year - 1 if mon == 1 else year:04d}-{12 if mon == 1 else mon - 1:02d}"


def period_of(record):
    """账期由账单年月确定，缺失时才看账期开始日。"""
    try:
        if record.get("year") is not None and record.get("month") is not None:
            return month_key(record["year"], record["month"])
        match = re.match(r"^(\d{4})[-/](\d{1,2})(?:[-/]|$)", text(record.get("startTime")))
        if match:
            return month_key(*match.groups())
    except (ValueError, TypeError, OverflowError):
        pass
    raise ValueError("账单缺少合法账期，保留原数据。")


def status(raw):
    value = text(raw)
    if value in ("/", "\\"):
        return "/"
    if "孙" in value and value.startswith(("已付", "已收")):
        return "已付"
    if value.startswith("买断"):
        return "买断"
    return value or "未填"


# 测试球房特征：名称/合同带「测试」、独立 test 词（兼容 test-1128 / 1128test，避开 Protest 等英文词），
# 以及内部批量测试球房「1212多批数据」（其下合同名为第一批数据/第二批/第三批）。
TEST_CLUB_RE = re.compile(
    r"测试|\(\s*test\s*\)|（\s*test\s*）|(?<![a-z])test(?![a-z])|多批数据", re.IGNORECASE)


def is_test_text(*values):
    return bool(TEST_CLUB_RE.search(" ".join(text(v) for v in values)))


def is_test_bill(bill):
    return is_test_text(bill.contract, bill.club)


@dataclass
class Binding:
    row: int
    club: str
    venue: str
    no: str
    code: str
    owner: str
    mode: str
    state: str
    kind: str
    history: dict

    @property
    def key(self):
        return (self.venue, self.no.upper(), self.code)


CHANNEL_LABELS = {"WX_PAY": "微信", "MANUAL": "手动", "ALI_PAY": "支付宝"}


def channel_label(raw):
    parts = [p for p in text(raw).split("+") if p]
    return "+".join(CHANNEL_LABELS.get(p, p) for p in parts) if parts else "—"


@dataclass(frozen=True)
class Bill:
    id: str
    contract: str
    club: str
    no: str
    count: int
    state: str
    trial: bool | None
    payable: str
    order: str
    refund: bool = False
    pay_count: int | None = None
    issue: str = ""
    channel: str = ""
    order_no: str = ""
    order_original: str = ""
    order_price: str = ""
    rent: str = ""
    total_rent: str = ""
    bill_price: str = ""
    discount_amount: str = ""
    bill_payable: str = ""

    @property
    def allocation_limit(self):
        """人工归属不得超过账单的设备数和收费数。"""
        if self.pay_count is None:
            return max(0, self.count)
        return max(0, min(self.count, self.pay_count))

    def allocation_error(self, size, *, manual=False):
        # 收费数缺失的旧账单沿用设备数。明确为零或无法解析时，不能当成缺失。
        if self.pay_count is not None and self.pay_count < 0:
            return "收费设备数无效，需核对原账单。"
        if manual:
            if size > self.allocation_limit:
                return f"已选 {size} 桌，本期最多可人工归属 {self.allocation_limit} 桌。"
        elif size != self.count or (self.pay_count is not None and size != self.pay_count):
            charged = f"收费 {self.pay_count} 台，" if self.pay_count is not None else ""
            return f"账单设备 {self.count} 台，{charged}匹配 {size} 台，数量不一致"
        return ""

    @property
    def payment(self):
        if self.refund:
            return "退款待核"
        return {"0": "未付", "1": "已付"}.get(self.state, "待核")

    @property
    def channel_text(self):
        return channel_label(self.channel)

    @property
    def positive(self):
        try:
            amount = Decimal(self.payable)
            return amount.is_finite() and amount > 0
        except InvalidOperation:
            return False


def _decimal(value):
    try:
        d = value if isinstance(value, Decimal) else Decimal(text(value))
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def money_text(value):
    """金额格式化为「350 元」「0.01 元」，空值或非法值显示横线。"""
    d = _decimal(value)
    if d is None:
        return "—"
    s = str(int(d)) if d == d.to_integral_value() else format(d.normalize(), "f")
    return f"{s} 元"


def table_share(bill):
    """按收费台数计算本期均摊，不代表单台实际到账。"""
    base = _decimal(bill.payable)
    count = bill.pay_count if bill.pay_count is not None else bill.count
    if base is None or count <= 0:
        return "—"
    return money_text(base / count)


def table_rent(bill):
    """本桌单台金额与口径说明：优先接口 rent 单价，缺失时按减免后金额或账单总额均摊折算。"""
    rent = _decimal(bill.rent)
    if rent is not None and rent >= 0:
        return money_text(rent), "接口 rent 单台月租"
    charged = bill.pay_count if bill.pay_count is not None else bill.count
    for raw, count, label in ((bill.payable, charged, "按减免后金额均摊"),
                              (bill.total_rent, bill.count, "按账单总额均摊")):
        base = _decimal(raw)
        if base is not None and count > 0:
            return money_text(base / count), f"{label}（{count} 桌折算，非接口 rent 原值）"
    return "—", "接口未返回 rent 单价"


def read_history(path):
    """只展开支付情况表内的纵向合并，按表头提取切换月以前的标签。"""
    from openpyxl import load_workbook

    with Path(path).open("rb") as stream:
        book = load_workbook(stream, data_only=True, keep_links=False)
    try:
        if "支付情况" not in book.sheetnames:
            raise ValueError("缺少“支付情况”工作表，请选择设备支付状态表。")
        sheet = book["支付情况"]
        if sheet.max_row > 50000 or sheet.max_column > 256:
            raise ValueError("工作表范围过大，请检查末行和末列。")
        headers = [text(cell.value) for cell in sheet[1]]
        fields = ("俱乐部名称", "场地号", "桌号", "账单编号", "销售", "付款方式", "账单状态", "账单类型")
        columns = {}
        for field_name in fields:
            if headers.count(field_name) != 1:
                raise ValueError(f"主表缺列或重名，{field_name}")
            columns[field_name] = headers.index(field_name) + 1

        # 月份允许两位或四位年份。不能用列位置推测缺失的月份。
        for i, cell in enumerate(sheet[1], 1):
            value = cell.value
            if isinstance(value, (date, datetime)):
                value = value.strftime("%Y-%m")
            match = re.fullmatch(r"(?:20)?26[-/.年](\d{1,2})月?", text(value))
            if not match or not 1 <= int(match[1]) < 12:
                continue
            period = month_key(2026, match[1])
            if period in columns:
                raise ValueError(f"月份列重复，{period}")
            columns[period] = i
        missing = [m for m in HISTORY if m not in columns]
        if missing:
            raise ValueError("历史月份缺列，" + "、".join(missing))

        merged = {}
        for area in sheet.merged_cells.ranges:
            col = area.min_col
            if col != area.max_col or col not in columns.values() or area.min_row < 2:
                continue
            value = sheet.cell(area.min_row, col).value
            for n in range(area.min_row + 1, area.max_row + 1):
                merged[n, col] = value

        result = []
        for n in range(2, sheet.max_row + 1):
            values = {k: text(merged.get((n, col), sheet.cell(n, col).value))
                      for k, col in columns.items()}
            if (not values["桌号"] or values["销售"] == "测试销售"
                    or is_test_text(values["俱乐部名称"], values["销售"])):
                continue
            result.append(Binding(n, *(values[k] for k in fields),
                                  {m: values[m] for m in HISTORY}))
        if not result:
            raise ValueError("表中没有可用的桌台绑定。")
        return result
    finally:
        book.close()


def _contract_tables(meta):
    """只保留当期匹配需要的合同号和桌号。"""
    if not isinstance(meta, dict):
        return {}
    contracts = meta.get("contracts") or {}
    tables = defaultdict(set)
    for eq in meta.get("equipments") or []:
        if not isinstance(eq, dict):
            continue
        contract = text(eq.get("contractNo"))
        if not contract:
            info = contracts.get(str(eq.get("contractId"))) or {}
            contract = text(info.get("contractNo"))
        no = text(eq.get("tableNo")).upper()
        if contract and no:
            tables[contract].add(no)
    return {key: sorted(numbers) for key, numbers in tables.items()}


@dataclass
class Ledger:
    bindings: list[Binding] = field(default_factory=list)
    snapshots: dict[str, list[Bill]] = field(default_factory=dict)
    updated: dict[str, str] = field(default_factory=dict)
    manual_links: dict[str, list[int]] = field(default_factory=dict)
    table_meta: dict = field(default_factory=dict)
    bridge_by_month: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    related_bills: dict[str, list[Bill]] = field(default_factory=dict)

    def bills_for(self, month):
        """跨月订单按账单 ID 补充所选月，其他账单仍取原快照。"""
        bills = {bill.id: bill for bill in self.snapshots.get(month, ())}
        bills.update((bill.id, bill) for bill in self.related_bills.get(month, ()))
        return list(bills.values())

    def _merge_related(self, period, incoming):
        # 完整同步过的当月以主表为准。其他月份只更新订单里明确出现的账单。
        result = {key: value for key, value in self.related_bills.items() if key != period}
        for month, entries in incoming.items():
            if month == period or month < HISTORY[0] or month_key(*month.split("-")) != month:
                continue
            base = {b.id: b for b in self.snapshots.get(month, ())}
            known = {b.id: b for b in result.get(month, ())}
            for bill in entries:
                if not bill.id or is_test_bill(bill):
                    continue
                previous = known.get(bill.id)
                if bill.state == "1" and not bill.refund and bill.positive and (bill.contract or bill.club):
                    known[bill.id] = bill
                    continue
                if previous and previous.order != bill.order:
                    continue
                known.pop(bill.id, None)
                # 同一订单已退款或撤销时，不能再次显示整月快照中旧的“已付”。
                original = base.get(bill.id)
                if original and original.order == bill.order and original.payment == "已付":
                    if bill.refund:
                        known[bill.id] = replace(original, refund=True)
                    else:
                        known[bill.id] = replace(original, state="", issue="原订单付款记录已变更，需核对该月账单")
            if known:
                result[month] = list(known.values())
            else:
                result.pop(month, None)
        return result

    def __post_init__(self):
        # 旧缓存只有一份设备资料。先按原有资料固定每个月的归属，避免下次同步改写旧月份。
        missing = self.snapshots.keys() - self.bridge_by_month.keys()
        if missing:
            tables = _contract_tables(self.table_meta)
            self.bridge_by_month = {**self.bridge_by_month, **dict.fromkeys(missing, tables)}

    def roster(self):
        from core.payment_roster import DeviceRoster

        return DeviceRoster(self.bindings, self.table_meta.get("roster"))

    def _replace_sources(self, rows, meta):
        updated = replace(self, bindings=rows, table_meta=meta)
        if not self.manual_links:
            return updated

        # 清单已启用时按设备 ID 和场地核对。重新预填使设备从清单独有变成已配对时，人工归属跟着转到新行。
        previous, current = self.roster(), updated.roster()
        use_ids = bool(previous.devices and current.devices)

        def identity(row, roster):
            if use_ids:
                return (text(roster.devices[row.row]["id"]), row.club, row.venue, row.no.upper())
            return row.club, row.key

        def mapping(before, after, historical=False):
            old = {r.row: (r.club, r.key) if historical else identity(r, previous) for r in before}
            counts = Counter(old.values())
            targets = defaultdict(list)
            for row in after:
                key = (row.club, row.key) if historical else identity(row, current)
                targets[key].append(row.row)
            return {n: targets[key][0] for n, key in old.items()
                    if counts[key] == 1 and len(targets[key]) == 1}

        # 历史补缴按原台账行归属，已移出设备清单的桌也能保留。空列表阻止失效记录重新自动匹配。
        past_ids = {b.id for m, bills in self.related_bills.items() if m < CUTOVER for b in bills}
        live = mapping(previous.rows, current.rows)
        past = mapping(self.bindings, rows, True) if past_ids else {}
        updated.manual_links = {}
        for key, nums in self.manual_links.items():
            moved = past if key in past_ids else live
            updated.manual_links[key] = sorted(moved[n] for n in nums) if all(n in moved for n in nums) else []
        return updated

    def imported(self, rows):
        return self._replace_sources(rows, self.table_meta)

    def with_roster(self, devices):
        """单独更新球桌清单，不改动各月账单和合同设备归属依据。"""
        if not devices:
            raise ValueError("球桌清单为空，保留原数据。")
        meta = {**self.table_meta, "roster": devices, "roster_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "cancel_dates": [r for r in devices if r.get("cancelOrderDate")], "warning": "", "roster_warning": False}
        return self._replace_sources(self.bindings, meta)

    def synced(self, period, bills, table_meta=None):
        if month_key(*period.split("-")) != period or period < CUTOVER:
            raise ValueError("历史月份仅使用表格预填。")
        if not bills and self.bills_for(period):
            raise ValueError("本次返回空账单，保留原有快照。")
        # 设备安装信息按最新资料展示，参与账单归属的合同和桌号按账期保存。
        meta = dict(self.table_meta if table_meta is None else table_meta)
        related = self._merge_related(period, meta.pop("related_bills", {}))
        tables = self.bridge_by_month.get(period) if table_meta is None else None
        if tables is None:
            tables = _contract_tables(meta)
        # 清单接口独立于租赁账单。取数失败时用上次完整清单，不能把总数退回旧表。
        if "roster" in meta and not meta["roster"]:
            meta = {**meta, "roster_warning": True}
        if not meta.get("roster") and self.table_meta.get("roster"):
            meta = {**meta, "roster": self.table_meta["roster"],
                    "roster_updated": self.table_meta.get("roster_updated", self.table_meta.get("updated", ""))}
        # 首次收到预付月明细时也要核对设备绑定。已核对过的月份保留当时的资料。
        bridges = {**self.bridge_by_month, period: tables}
        for month in related:
            if month >= CUTOVER:
                bridges.setdefault(month, tables)
        updated = self._replace_sources(self.bindings, meta)
        return replace(updated, snapshots={**self.snapshots, period: bills}, related_bills=related,
                       updated={**self.updated, period: datetime.now().strftime("%Y-%m-%d %H:%M")},
                       bridge_by_month=bridges)

    def with_manual_link(self, bill_id, rows):
        links = self.manual_links.copy()
        wanted = {int(r) for r in rows}
        if not bill_id or not wanted:
            links.pop(bill_id, None)
            return replace(self, manual_links=links)

        # 同桌可跨月收款，同月只能人工指定给一笔账单。
        historical = any(b.id == bill_id for m, group in self.related_bills.items() if m < CUTOVER for b in group)
        candidates = self.bindings if historical else self.roster().rows
        if wanted.difference(r.row for r in candidates):
            raise ValueError("选中的桌台行已不存在，请重新选择。")
        for month in self.snapshots.keys() | self.related_bills.keys():
            bills = self.bills_for(month)
            bill = next((b for b in bills if b.id == bill_id), None)
            if not bill:
                continue
            for other in bills:
                if other.id == bill_id or is_test_bill(other) or not (other.contract or other.club):
                    continue
                overlap = wanted.intersection(links.get(other.id, ()))
                if overlap:
                    from core.payment_roster import row_label
                    raise ValueError(f"{month} {row_label(min(overlap))}已人工归属到账单 {other.id}。")
            error = bill.allocation_error(len(wanted), manual=True)
            if error:
                raise ValueError(error)
        links[bill_id] = sorted(wanted)
        return replace(self, manual_links=links)

    def save(self, path):
        """同目录替换，写入失败时旧快照保持完整。"""
        path = Path(path)
        path.parent.mkdir(exist_ok=True, parents=True)
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with handle:
                json.dump(asdict(self), handle, ensure_ascii=False, separators=(",", ":"))
            os.replace(handle.name, path)
        finally:
            Path(handle.name).unlink(missing_ok=True)

    @classmethod
    def load(cls, path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = [Binding(**item) for item in data["bindings"]]
        if any(set(row.history) != set(HISTORY) for row in rows):
            raise ValueError("历史快照月份不完整。")
        snapshots = {m: [Bill(**item) for item in items]
                     for m, items in data["snapshots"].items() if m >= CUTOVER}
        # 旧缓存中只要有一个无效行号就整笔待核，不能只取剩下的行。
        links = {}
        for key, nums in (data.get("manual_links") or {}).items():
            valid = isinstance(nums, list) and all(re.fullmatch(r"-?[0-9]+", str(n)) for n in nums)
            links[str(key)] = sorted({int(n) for n in nums}) if valid else []
        meta = data.get("table_meta")
        related = {m: [Bill(**item) for item in items] for m, items in data.get("related_bills", {}).items()}
        ledger = cls(rows, snapshots, data.get("updated", {}), links, meta if isinstance(meta, dict) else {},
                     data.get("bridge_by_month") or {}, related)
        # 旧快照用负设备 ID 保存场地缺失桌台的人工归属。补齐场地后，同一台设备改用台账行号。
        if any(n < 0 for nums in links.values() for n in nums):
            roster = ledger.roster()
            moved = {-int(roster.devices[n]["id"]): n for n in roster.filled}
            for key, nums in links.items():
                targets = [moved.get(n, n) for n in nums]
                links[key] = sorted(targets) if len(set(targets)) == len(nums) else []
        return ledger


def export_xlsx(path, header, rows, *, sheet_title="设备收款"):
    """按当前筛选结果导出工作簿，单元格统一按文本写入防止编号被改写。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = str(sheet_title or "设备收款")[:31]
    font = Font(bold=True)
    fill = PatternFill("solid", fgColor="D9F2F4")
    for col, title in enumerate(header, 1):
        cell = ws.cell(row=1, column=col, value=str(title))
        cell.font = font
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r, values in enumerate(rows, 2):
        for c, value in enumerate(values, 1):
            cell = ws.cell(row=r, column=c, value="" if value is None else str(value))
            if cell.data_type == "f":
                cell.data_type = "s"
            cell.number_format = "@"
    for col in range(1, len(header) + 1):
        longest = max([len(str(header[col - 1]))] + [len(str(ws.cell(r, col).value or ""))
                                                    for r in range(2, min(len(rows) + 2, 202))])
        ws.column_dimensions[get_column_letter(col)].width = max(10, min(48, longest * 2 + 4))
    ws.freeze_panes = "A2"
    wb.save(path)
    return len(rows)


class _BindingIndex:
    """按人工、合同号、合同设备、球房的顺序查找候选桌台。"""

    def __init__(self, bindings, changed_clubs=(), absent_codes=()):
        self.by_row = {r.row: r for r in bindings}
        self.by_contract = defaultdict(list)
        self.by_no = defaultdict(list)
        self.by_club = defaultdict(list)
        self.changed_clubs = changed_clubs
        self.absent_codes = absent_codes
        for row in bindings:
            self.by_no[row.no.upper()].append(row)
            self.by_club[row.club].append(row)
            for code in {s.strip() for s in re.split("[、,，]", row.code)}:
                if code:
                    self.by_contract[code].append(row)

    def candidates(self, bills, links, tables, *, historical=False):
        # 人工归属先占用对应行，失效的人工记录留在结果里等待重新指定。
        plans = {b.id: ("manual", [self.by_row[n] for n in links[b.id] if n in self.by_row])
                 for b in bills if b.id in links}
        manual = {r.row for _, rows in plans.values() for r in rows}
        for bill in bills:
            if bill.id in plans:
                continue
            direct = [r for r in self.by_contract.get(bill.contract, ())
                      if not bill.no or r.no.upper() == bill.no.upper()]
            if direct:
                plans[bill.id] = "contract", [r for r in direct if r.row not in manual]

        # 补缴按旧台账核对。没有同号合同时只能采用账单明确指定的桌号，不能按现在的设备清单推算。
        if historical:
            for bill in bills:
                if bill.id in plans:
                    continue
                rows = [r for r in self.by_no.get(bill.no.upper(), ()) if r.row not in manual] if bill.no else []
                # 账单的合同和桌号分别指向不同历史行时，两边都不能直接记为已付。
                other = self.by_contract.get(bill.contract, ())
                if bill.no and (other or any(r.code for r in rows)):
                    plans[bill.id] = "history_conflict", rows + [r for r in other if r.row not in manual]
                else:
                    plans[bill.id] = "historical", rows
            return plans

        # 同一优先级的账单共用一份可用行。两笔合同都指向同一设备时交给后面统一判重。
        # 指定设备已有人工或合同归属时，不能再把账单转给同球房的其他桌台。
        reserved = {r.row for _, rows in plans.values() for r in rows}
        for bill in bills:
            if bill.id in plans or bill.issue:
                continue
            numbers = tables.get(bill.contract)
            if not numbers:
                continue
            rows = [r for no in numbers for r in self.by_no.get(no, ())
                    if not bill.no or r.no.upper() == bill.no.upper()]
            if any(r.row < 0 and (not r.club or bill.club != r.club or not r.venue) for r in rows):
                plans[bill.id] = "device_conflict", []
            elif any(r.row in reserved for r in rows):
                plans[bill.id] = "bridge", []
            elif len(numbers) != bill.count or len(rows) != len(numbers) or len({r.venue for r in rows}) != 1:
                plans[bill.id] = "bridge_conflict", rows
            else:
                plans[bill.id] = "bridge", rows

        # 设备未绑定时可用同球房、同场地的空闲桌兜底。账单指定的桌号仍须一致。
        reserved.update(r.row for _, rows in plans.values() for r in rows)
        for bill in bills:
            if bill.id in plans:
                continue
            rows = []
            if bill.club and not bill.issue and bill.contract not in self.absent_codes:
                rows = [r for r in self.by_club.get(bill.club, ())
                        if r.row not in reserved and (not bill.no or r.no.upper() == bill.no.upper())]
                if len({r.venue for r in rows}) > 1:
                    rows = []
            # 新增或移出的设备只作为待核候选，不能凭剩余桌数自动分配。
            kind = "club_changed" if bill.club in self.changed_clubs else "club"
            plans[bill.id] = kind, rows
        return plans


class CollectionView:
    """按绑定生成逐桌视图。合同号优先自动匹配，无法确定归属的单据保留在待核清单。"""

    def __init__(self, ledger):
        self.ledger = ledger
        self.matches = {}
        self.unmatched = defaultdict(list)
        self.reasons = {}
        self.conflicts = defaultdict(list)
        self.manual_matched = set()
        self.club_matched = set()
        self.bridge_matched = set()
        self.strict_matched = set()
        self.trial_flags = {}
        # 历史行保持原样。接口月只在管理清单内匹配，缺失或换场的旧桌不再参与分配。
        self.roster = ledger.roster()
        self.differences = self.roster.differences
        self.current = self.roster.rows
        removed = [r for r in ledger.bindings if self.roster.devices and r.row not in self.roster.devices]
        self.all_rows = [*self.current, *removed]
        self.table_fields_cache = self._build_table_fields(ledger.table_meta)
        self.repeats = Counter(r.no.upper() for r in self.current)
        self.history_repeats = Counter(r.no.upper() for r in ledger.bindings)
        self.rooms = defaultdict(set)
        self.history_rooms = defaultdict(set)
        for row in ledger.bindings:
            self.history_rooms[row.venue].add(row.club)
        for row in self.current:
            self.rooms[row.venue].add(row.club)
        self._absent_codes = {code.strip() for r in removed for code in re.split("[、,，]", r.code) if code.strip()}
        changed = {r.club for r in removed} | {r.club for r in self.current if r.row < 0}
        live_index = _BindingIndex(self.current, changed, self._absent_codes)
        past_index = _BindingIndex(ledger.bindings) if any(m < CUTOVER for m in ledger.related_bills) else live_index

        # 补缴只改变对应年月的付款结果，不覆盖设备当前的试用标记。
        months = ledger.snapshots.keys() | ledger.related_bills.keys()
        for month in sorted(months):
            historical = month < CUTOVER
            index = past_index if historical else live_index
            bills = [b for b in ledger.bills_for(month) if not is_test_bill(b) and (b.contract or b.club)]
            tables = ledger.bridge_by_month.get(month, {})
            plans = index.candidates(bills, ledger.manual_links, tables, historical=historical)
            claims = Counter(r.row for _, rows in plans.values() for r in rows)
            for bill in bills:
                kind, rows = plans[bill.id]
                numbers = tables.get(bill.contract, ())
                reason = self._conflict_reason(bill, kind, rows, claims, numbers, historical)
                if reason:
                    # 部分争用时，余下的桌数可能恰好等于设备数。整笔待核，避免误入催款。
                    self.unmatched[month].append(bill)
                    self.reasons[bill.id] = reason
                    # 台账与设备接口可能指向不同的桌。额外候选不能盖掉其他账单的明确归属。
                    affected = {r.row for r in rows}
                    if kind == "contract":
                        affected.update(r.row for no in numbers for r in index.by_no.get(no, ())
                                        if not claims[r.row])
                    for number in affected:
                        self.conflicts[number, month].append(bill)
                    continue

                for row in rows:
                    key = row.row, month
                    self.matches[key] = bill
                    if not historical and bill.trial is not None:
                        self.trial_flags[row.row] = month, bill.trial
                    if kind == "manual":
                        self.manual_matched.add(key)
                    elif kind == "bridge":
                        self.bridge_matched.add(key)
                    elif kind == "club":
                        self.club_matched.add(key)
                    elif len(rows) == bill.count and row.club and row.club == bill.club and row.venue:
                        self.strict_matched.add(key)

        # 首次出现接口账单或归属冲突后，历史买断、退单和免赠不再延续。
        self.ambiguous = set(self.conflicts)
        self._carry_end = {}
        for keys in (self.matches, self.ambiguous):
            for number, period in keys:
                if period >= CUTOVER:
                    self._carry_end[number] = min(period, self._carry_end.get(number, period))
        self.paid = {}
        periods = sorted(set(HISTORY) | months)
        for row in self.all_rows:
            self.paid[row.row] = [m for m in periods if self.payment(row, m) == "已付"
                                  and (m < CUTOVER or self.matches[row.row, m].positive)]

    def rows_for(self, month):
        return self.current if month >= CUTOVER else self.ledger.bindings

    def device(self, row):
        return self.roster.devices.get(row.row, {})

    def _conflict_reason(self, bill, kind, rows, claims, numbers, historical):
        # 旧缓存可能有重叠归属，或一笔账单指向的桌台只有部分还在表中。
        from core.payment_roster import row_label
        shared = [row_label(r.row) for r in rows if claims[r.row] > 1]
        if kind == "manual":
            if not rows or len(rows) != len(self.ledger.manual_links[bill.id]):
                return "人工归属的桌台已变更或无法唯一对应，请重新指定"
            if shared:
                return f"{'、'.join(shared)}重复人工归属，请重新指定"
            return bill.allocation_error(len(rows), manual=True)

        if bill.issue:
            return bill.issue
        if kind == "history_conflict":
            return "补缴账单的合同号和桌号与历史台账不符"
        # 合同号命中不代表每桌都计费。拦截整笔，避免把一台的付款分给多台。
        if rows:
            error = bill.allocation_error(len(rows))
            if error:
                return error
        if historical:
            if not rows:
                return "补缴账单未找到对应的历史合同或桌号"
            if (not bill.club or any(r.club != bill.club or not r.venue for r in rows)
                    or len({r.venue for r in rows}) != 1):
                return "补缴账单与历史球房或场地无法唯一对应"
        if kind == "bridge_conflict":
            return f"合同绑定 {len(numbers)} 台，账单设备 {bill.count} 台，无法唯一对应同一场地"
        # 补齐的场地只能确认桌台位置。旧合同属于其他球房，或只凭球房名分摊时，仍须核对。
        if not historical and any(r.row in self.roster.filled for r in rows):
            if any(r.club != bill.club for r in rows):
                return "账单球房与设备当前场地不符"
            if kind == "club" and not bill.no:
                return "球房设备清单有变化，需核对当月收费桌台"
        if kind == "contract" and rows and numbers and set(numbers) != {r.no.upper() for r in rows}:
            return f"合同绑定 {len(numbers)} 台，台账匹配 {len(rows)} 台，桌号不一致"
        if kind == "club_changed" and rows:
            return "球房设备清单有变化，需核对当月收费桌台"
        if not rows:
            if kind == "device_conflict":
                return "账单球房与设备当前场地不符"
            if kind == "contract":
                return "合同号匹配行已被人工归属占用"
            if kind == "bridge":
                return "合同绑定设备已归属其他账单"
            if bill.contract in self._absent_codes:
                return "合同对应的历史桌台不在当前清单或场地不符"
            if bill.no:
                return f"账单指定的桌号 {bill.no} 无法唯一对应空闲桌台"
            if not bill.contract:
                return "接口账单未提供合同号"
            return "Excel 未录入此合同号，且同球房空闲桌数与设备数对不上"
        repeats = self.history_repeats if historical else self.repeats
        if any(repeats[r.no.upper()] > 1 for r in rows):
            return "桌号重复"
        if shared:
            return f"{'、'.join(shared)}匹配到多笔账单"
        return ""

    def _build_table_fields(self, meta):
        """预计算每台桌的安装时间、绑定合同编号/开始时间与 listext 退单日期。"""
        meta = meta if isinstance(meta, dict) else {}
        contracts = {str(k): v for k, v in (meta.get("contracts") or {}).items() if isinstance(v, dict)}
        by_contract_no = {}
        for info in contracts.values():
            cno = text(info.get("contractNo"))
            if cno and cno not in by_contract_no:
                by_contract_no[cno] = info

        eq_by_no = defaultdict(list)
        for e in meta.get("equipments") or []:
            if isinstance(e, dict) and text(e.get("tableNo")):
                eq_by_no[text(e["tableNo"]).upper()].append(e)
        cancel_by_no = defaultdict(list)
        for c in meta.get("cancel_dates") or []:
            if isinstance(c, dict) and text(c.get("name")) and text(c.get("cancelOrderDate")):
                cancel_by_no[text(c["name"]).upper()].append(c)

        def club_hit(a, b):
            return bool(a and b) and (a == b or a in b or b in a)

        result = {}
        for r in self.all_rows:
            device = self.device(r)
            pool = eq_by_no.get(r.no.strip().upper(), [])
            if self.roster.devices:
                unique = device and self.roster.flags.get(r.row) != "重复桌号"
                pool = [e for e in pool if unique and text(e.get("clubName")) == r.club]
            exact = [e for e in pool if club_hit(text(e.get("clubName")), r.club)]
            chosen_pool = exact or pool
            eq = (sorted(chosen_pool, key=lambda e: (text(e.get("createTime")), int(e.get("id") or 0)),
                         reverse=True)[0] if chosen_pool else None)
            cid = eq.get("contractId") if eq else None
            info = contracts.get(str(cid)) if cid is not None else None
            contract_no = (text((info or {}).get("contractNo")) or text(eq.get("contractNo"))) if eq else ""
            contract_start = text((info or {}).get("startTime"))
            # 台账编号只供账单核对。设备未绑合同时，不能用历史编号补成当前设备绑定。
            if contract_no and not contract_start and contract_no in by_contract_no:
                contract_start = text(by_contract_no[contract_no].get("startTime"))

            cands = cancel_by_no.get(r.no.strip().upper(), [])
            if len(cands) > 1:
                narrowed = [c for c in cands if c.get("roomCode") and c["roomCode"] == r.venue]
                if not narrowed:
                    narrowed = [c for c in cands if club_hit(text(c.get("roomName")), r.club)]
                cands = narrowed or cands
            cancel_date = text(cands[0]["cancelOrderDate"]) if cands else ""
            if self.roster.devices:
                cancel_date = text(device.get("cancelOrderDate"))
            result[r.row] = {
                "install_time": (text(eq.get("installTime")) if eq else "") or text(device.get("createTime")),
                "contract_start": contract_start,
                "contract_no": contract_no,
                "cancel_date": cancel_date,
            }
        return result

    def table_fields(self, row):
        """返回该桌预计算好的安装/合同/退单附加字段字典（空值给空字符串）。"""
        return self.table_fields_cache.get(row.row, {
            "install_time": "", "contract_start": "", "contract_no": "", "cancel_date": ""})

    def payment(self, row, month):
        if month >= CUTOVER and self.roster.devices and row.row not in self.roster.devices:
            return "/"
        if (row.row, month) in self.ambiguous:
            return "待核对"
        bill = self.matches.get((row.row, month))
        if bill:
            return bill.payment
        if month < CUTOVER:
            return status(row.history.get(month))
        device = self.device(row)
        cancelled = text(device.get("cancelOrderDate"))[:7]
        if text(device.get("status")) == "2" and cancelled and cancelled <= month:
            return "退单"
        if row.row < 0 and month in self.ledger.snapshots:
            return "待核对"
        end = self._carry_end.get(row.row)
        if row.row not in self.roster.filled and (end is None or month < end):
            prior = status(row.history.get(HISTORY[-1]))
            if prior in ("买断", "退单", "免赠"):
                return prior
        return "无合同" if month in self.ledger.snapshots else "待同步"

    def trial(self, row):
        return self.trial_flags.get(row.row, ("表格", row.mode == "试用"))[1]

    def eligible(self, row, month):
        if self.payment(row, month) != "未付":
            return False
        if month < CUTOVER:
            return (bool(row.club and row.venue and row.code)
                    and len(self.history_rooms[row.venue]) == 1
                    and self.history_repeats[row.no.upper()] == 1
                    and row.state == "生效中" and row.mode in RENT)
        # 归属时已核对收费数。催款只收人工确认或合同、球房和场地均能核实的桌台。
        if text(self.device(row).get("status")) == "2":
            return False
        bill = self.matches[row.row, month]
        manual = (row.row, month) in self.manual_matched
        if not (row.club and row.venue) or self.repeats[row.no.upper()] > 1:
            return False
        if not manual and (len(self.rooms[row.venue]) != 1 or (row.row, month) not in self.strict_matched):
            return False
        return bill.trial is False and bill.positive

    def groups(self, month, keyword="", owner="", mode="", *, pay_state="", channel="", bill_state=""):
        term = keyword.strip().casefold()
        rows = [r for r in self.rows_for(month) if (not owner or r.owner == owner)
                and (not mode or r.mode == mode) and (not bill_state or r.state == bill_state)
                and (not pay_state or self.payment(r, month) == pay_state)
                and (not channel or (self.matches.get((r.row, month)) is not None
                                     and self.matches[r.row, month].channel_text == channel))
                and (not term or any(term in x.casefold() for x in (r.club, r.no, r.venue, r.code)))]
        unpaid = [r for r in rows if self.payment(r, month) == "未付"]
        rooms = defaultdict(list)
        for row in unpaid:
            if self.eligible(row, month):
                rooms[row.venue].append(row)
        trials = [r for r in rows if self.trial(r) and self.paid[r.row]]
        return rows, unpaid, sorted(rooms.values(), key=lambda a: (-len(a), a[0].club)), trials
