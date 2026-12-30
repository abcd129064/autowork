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
    """本桌当月减免后均摊金额（整笔减免后金额除以账单设备数）。"""
    base = _decimal(bill.payable)
    if base is None or bill.count <= 0:
        return "—"
    return money_text(base / bill.count)


def table_rent(bill):
    """本桌单台金额与口径说明：优先接口 rent 单价，缺失时按减免后金额或账单总额均摊折算。"""
    rent = _decimal(bill.rent)
    if rent is not None and rent >= 0:
        return money_text(rent), "接口 rent 单台月租"
    if bill.count > 0:
        for raw, label in ((bill.payable, "按减免后金额均摊"), (bill.total_rent, "按账单总额均摊")):
            base = _decimal(raw)
            if base is not None:
                return money_text(base / bill.count), f"{label}（{bill.count} 桌折算，非接口 rent 原值）"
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

    def __post_init__(self):
        # 旧缓存只有一份设备资料。先按原有资料固定每个月的归属，避免下次同步改写旧月份。
        missing = self.snapshots.keys() - self.bridge_by_month.keys()
        if missing:
            tables = _contract_tables(self.table_meta)
            self.bridge_by_month = {**self.bridge_by_month, **dict.fromkeys(missing, tables)}

    def imported(self, rows):
        if not self.manual_links:
            return replace(self, bindings=rows)

        # 表格排序、插行后，只有新旧两边都唯一的绑定才能沿用人工归属。
        old = {r.row: (r.club, r.key) for r in self.bindings}
        counts = Counter(old.values())
        targets = defaultdict(list)
        for row in rows:
            targets[row.club, row.key].append(row.row)
        moved = {n: targets[key][0] for n, key in old.items()
                 if counts[key] == 1 and len(targets[key]) == 1}

        # 空列表保留待核记录。丢掉账单 ID 会让这笔账单重新参与自动匹配。
        links = {key: sorted(moved[n] for n in nums) if all(n in moved for n in nums) else []
                 for key, nums in self.manual_links.items()}
        return replace(self, bindings=rows, manual_links=links)

    def synced(self, period, bills, table_meta=None):
        if month_key(*period.split("-")) != period or period < CUTOVER:
            raise ValueError("历史月份仅使用表格预填。")
        if not bills and self.snapshots.get(period):
            raise ValueError("本次返回空账单，保留原有快照。")
        # 设备安装信息按最新资料展示，参与账单归属的合同和桌号按账期保存。
        meta = self.table_meta if table_meta is None else table_meta
        tables = self.bridge_by_month.get(period) if table_meta is None else None
        if tables is None:
            tables = _contract_tables(meta)
        return replace(self, snapshots={**self.snapshots, period: bills},
                       updated={**self.updated, period: datetime.now().strftime("%Y-%m-%d %H:%M")},
                       table_meta=meta, bridge_by_month={**self.bridge_by_month, period: tables})

    def with_manual_link(self, bill_id, rows):
        links = self.manual_links.copy()
        wanted = {int(r) for r in rows}
        if not bill_id or not wanted:
            links.pop(bill_id, None)
            return replace(self, manual_links=links)

        # 同桌可跨月收款，同月只能人工指定给一笔账单。
        if wanted.difference(r.row for r in self.bindings):
            raise ValueError("选中的桌台行已不存在，请重新选择。")
        for month, bills in self.snapshots.items():
            if not any(b.id == bill_id for b in bills):
                continue
            for other in bills:
                if other.id == bill_id or is_test_bill(other) or not (other.contract or other.club):
                    continue
                overlap = wanted.intersection(links.get(other.id, ()))
                if overlap:
                    raise ValueError(f"{month} 第 {min(overlap)} 行已人工归属到账单 {other.id}。")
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
            valid = isinstance(nums, list) and all(str(n).isdecimal() for n in nums)
            links[str(key)] = sorted({int(n) for n in nums}) if valid else []
        meta = data.get("table_meta")
        return cls(rows, snapshots, data.get("updated", {}), links, meta if isinstance(meta, dict) else {},
                   data.get("bridge_by_month") or {})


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

    def __init__(self, bindings):
        self.by_row = {r.row: r for r in bindings}
        self.by_contract = defaultdict(list)
        self.by_no = defaultdict(list)
        self.by_club = defaultdict(list)
        for row in bindings:
            self.by_no[row.no.upper()].append(row)
            self.by_club[row.club].append(row)
            for code in {s.strip() for s in re.split("[、,，]", row.code)}:
                if code:
                    self.by_contract[code].append(row)

    def candidates(self, bills, links, tables):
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

        # 同一优先级的账单共用一份可用行。两笔合同都指向同一设备时交给后面统一判重。
        # 指定设备已有人工或合同归属时，不能再把账单转给同球房的其他桌台。
        reserved = {r.row for _, rows in plans.values() for r in rows}
        for bill in bills:
            if bill.id in plans or bill.issue:
                continue
            numbers = tables.get(bill.contract)
            if not numbers or len(numbers) != bill.count:
                continue
            rows = [r for no in numbers for r in self.by_no.get(no, ())
                    if not bill.no or r.no.upper() == bill.no.upper()]
            if any(r.row in reserved for r in rows):
                plans[bill.id] = "bridge", []
            elif len(rows) == bill.count and len({r.venue for r in rows}) == 1:
                plans[bill.id] = "bridge", rows

        # 设备未绑定时可用同球房、同场地的空闲桌兜底。账单指定的桌号仍须一致。
        reserved.update(r.row for _, rows in plans.values() for r in rows)
        for bill in bills:
            if bill.id in plans:
                continue
            rows = []
            if bill.club and not bill.issue:
                rows = [r for r in self.by_club.get(bill.club, ())
                        if r.row not in reserved and (not bill.no or r.no.upper() == bill.no.upper())]
                if len(rows) != bill.count or len({r.venue for r in rows}) != 1:
                    rows = []
            plans[bill.id] = "club", rows
        return plans


class CollectionView:
    """按绑定生成逐桌视图。合同号优先自动匹配，无法确定归属的单据保留在待核清单。"""

    def __init__(self, ledger):
        self.ledger = ledger
        self.matches = {}
        self.unmatched = defaultdict(list)
        self.reasons = {}
        self.ambiguous = set()
        self.manual_matched = set()
        self.club_matched = set()
        self.bridge_matched = set()
        self.strict_matched = set()
        self.trial_flags = {}
        self.table_fields_cache = self._build_table_fields(ledger.table_meta)
        self.repeats = Counter(r.no.upper() for r in ledger.bindings)
        self.rooms = defaultdict(set)
        index = _BindingIndex(ledger.bindings)
        for row in ledger.bindings:
            self.rooms[row.venue].add(row.club)

        # 按账期顺序更新试用标记。测试账单和已删合同的孤立账单不占用桌台。
        for month, bills in sorted(ledger.snapshots.items()):
            bills = [b for b in bills if not is_test_bill(b) and (b.contract or b.club)]
            plans = index.candidates(bills, ledger.manual_links, ledger.bridge_by_month[month])
            claims = Counter(r.row for _, rows in plans.values() for r in rows)
            for bill in bills:
                kind, rows = plans[bill.id]
                reason = self._conflict_reason(bill, kind, rows, claims)
                if reason:
                    # 部分争用时，余下的桌数可能恰好等于设备数。整笔待核，避免误入催款。
                    self.unmatched[month].append(bill)
                    self.reasons[bill.id] = reason
                    self.ambiguous.update((r.row, month) for r in rows)
                    continue

                for row in rows:
                    key = row.row, month
                    self.matches[key] = bill
                    if bill.trial is not None:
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
        self._carry_end = {}
        for keys in (self.matches, self.ambiguous):
            for number, period in keys:
                if period >= CUTOVER:
                    self._carry_end[number] = min(period, self._carry_end.get(number, period))
        self.paid = {}
        periods = (*HISTORY, *sorted(ledger.snapshots))
        for row in ledger.bindings:
            self.paid[row.row] = [m for m in periods if self.payment(row, m) == "已付"
                                  and (m < CUTOVER or self.matches[row.row, m].positive)]

    def _conflict_reason(self, bill, kind, rows, claims):
        # 旧缓存可能有重叠归属，或一笔账单指向的桌台只有部分还在表中。
        shared = [str(r.row) for r in rows if claims[r.row] > 1]
        if kind == "manual":
            if not rows or len(rows) != len(self.ledger.manual_links[bill.id]):
                return "人工归属的桌台已变更或无法唯一对应，请重新指定"
            if shared:
                return f"第 {'、'.join(shared)} 行重复人工归属，请重新指定"
            return ""

        if bill.issue:
            return bill.issue
        if not rows:
            if kind == "contract":
                return "合同号匹配行已被人工归属占用"
            if kind == "bridge":
                return "合同绑定设备已归属其他账单"
            if bill.no:
                return f"账单指定的桌号 {bill.no} 无法唯一对应空闲桌台"
            if not bill.contract:
                return "接口账单未提供合同号"
            return "Excel 未录入此合同号，且同球房空闲桌数与设备数对不上"
        if any(self.repeats[r.no.upper()] > 1 for r in rows):
            return "桌号重复"
        if shared:
            return f"第 {'、'.join(shared)} 行匹配到多笔账单"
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
        for r in self.ledger.bindings:
            pool = eq_by_no.get(r.no.strip().upper(), [])
            exact = [e for e in pool if club_hit(text(e.get("clubName")), r.club)]
            chosen_pool = exact or pool
            eq = (sorted(chosen_pool, key=lambda e: (text(e.get("createTime")), int(e.get("id") or 0)),
                         reverse=True)[0] if chosen_pool else None)
            cid = eq.get("contractId") if eq else None
            info = contracts.get(str(cid)) if cid is not None else None
            contract_no = (text((info or {}).get("contractNo")) or text(eq.get("contractNo"))) if eq else ""
            contract_start = text((info or {}).get("startTime"))
            # 设备未绑合同时，用台账填写的合同编号去合同表补合同开始时间与标准编号。
            if not contract_no and r.code and r.code in by_contract_no:
                info_by_code = by_contract_no[r.code]
                contract_no = text(info_by_code.get("contractNo"))
                contract_start = contract_start or text(info_by_code.get("startTime"))
            elif contract_no and not contract_start and contract_no in by_contract_no:
                contract_start = text(by_contract_no[contract_no].get("startTime"))

            cands = cancel_by_no.get(r.no.strip().upper(), [])
            if len(cands) > 1:
                narrowed = [c for c in cands if c.get("roomCode") and c["roomCode"] == r.venue]
                if not narrowed:
                    narrowed = [c for c in cands if club_hit(text(c.get("roomName")), r.club)]
                cands = narrowed or cands
            cancel_date = text(cands[0]["cancelOrderDate"]) if cands else ""
            result[r.row] = {
                "install_time": text(eq.get("installTime")) if eq else "",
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
        if month < CUTOVER:
            return status(row.history.get(month))
        if (row.row, month) in self.ambiguous:
            return "待核对"
        bill = self.matches.get((row.row, month))
        if bill:
            return bill.payment
        end = self._carry_end.get(row.row)
        if end is None or month < end:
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
                    and len(self.rooms[row.venue]) == 1
                    and self.repeats[row.no.upper()] == 1
                    and row.state == "生效中" and row.mode in RENT)
        # 2026-12 起统一按接口数据：人工归属豁免 payNum 与严格匹配限制；自动归属中只有合同号、
        # 球房、桌数都对得上的 strict_matched 直接进催款，球房兜底或放宽匹配的仍展示接口状态但先不催。
        bill = self.matches[row.row, month]
        manual = (row.row, month) in self.manual_matched
        if not (row.club and row.venue) or self.repeats[row.no.upper()] > 1:
            return False
        if not manual and (len(self.rooms[row.venue]) != 1
                           or (row.row, month) not in self.strict_matched
                           or (bill.pay_count is not None and bill.pay_count != bill.count)):
            return False
        return bill.trial is False and bill.positive

    def groups(self, month, keyword="", owner="", mode="", *, pay_state="", channel="", bill_state=""):
        term = keyword.strip().casefold()
        rows = [r for r in self.ledger.bindings if (not owner or r.owner == owner)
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
