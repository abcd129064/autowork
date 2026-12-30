"""设备收款按账期分源，历史标签与接口账单各自保留。"""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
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

    @property
    def payment(self):
        if self.refund:
            return "退款待核"
        return {"0": "未付", "1": "已付"}.get(self.state, "待核")

    @property
    def positive(self):
        try:
            amount = Decimal(self.payable)
            return amount.is_finite() and amount > 0
        except InvalidOperation:
            return False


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
            if not values["桌号"] or values["销售"] == "测试销售":
                continue
            result.append(Binding(n, *(values[k] for k in fields),
                                  {m: values[m] for m in HISTORY}))
        if not result:
            raise ValueError("表中没有可用的桌台绑定。")
        return result
    finally:
        book.close()


@dataclass
class Ledger:
    bindings: list[Binding] = field(default_factory=list)
    snapshots: dict[str, list[Bill]] = field(default_factory=dict)
    updated: dict[str, str] = field(default_factory=dict)

    def imported(self, rows):
        return Ledger(rows, self.snapshots, self.updated)

    def synced(self, period, bills):
        if month_key(*period.split("-")) != period or period < CUTOVER:
            raise ValueError("历史月份仅使用表格预填。")
        if not bills and self.snapshots.get(period):
            raise ValueError("本次返回空账单，保留原有快照。")
        return Ledger(self.bindings, {**self.snapshots, period: bills},
                      {**self.updated, period: datetime.now().strftime("%Y-%m-%d %H:%M")})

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
        return cls(rows, snapshots, data.get("updated", {}))


class CollectionView:
    """按绑定生成逐桌视图。无法确定归属的单据保留在待核清单。"""

    def __init__(self, ledger):
        self.ledger = ledger
        self.matches = {}
        self.unmatched = defaultdict(list)
        self.ambiguous = set()
        self.trial_flags = {}
        self.repeats = Counter(r.no.upper() for r in ledger.bindings)
        self.rooms = defaultdict(set)
        codes = defaultdict(list)
        for row in ledger.bindings:
            self.rooms[row.venue].add(row.club)
            for key in set(re.split("[、,，]", row.code)):
                if key.strip():
                    codes[key.strip()].append(row)

        # 一份合同可覆盖多桌。只有设备集合完整，且球房和编号均一致时才挂到账期。
        for month, bills in sorted(ledger.snapshots.items()):
            by_row = defaultdict(list)
            for bill in bills:
                candidates = codes.get(bill.contract, [])
                rows = [r for r in candidates if bill.club and r.club == bill.club
                        and (not bill.no or r.no.upper() == bill.no.upper())]
                if (not rows or len(rows) != bill.count or len({r.venue for r in rows}) != 1
                        or (bill.pay_count is not None and bill.pay_count != bill.count)
                        or any(not r.venue or self.repeats[r.no.upper()] > 1 for r in rows)):
                    self.unmatched[month].append(bill)
                    self.ambiguous.update((r.row, month) for r in rows)
                    continue
                for row in rows:
                    by_row[row.row].append(bill)
            for key, choices in by_row.items():
                if len(choices) != 1 or (key, month) in self.ambiguous:
                    self.ambiguous.add((key, month))
                    self.unmatched[month].extend(choices)
                    continue
                self.matches[key, month] = bill = choices[0]
                if bill.trial is not None:
                    self.trial_flags[key] = month, bill.trial

        self.paid = {}
        periods = (*HISTORY, *sorted(ledger.snapshots))
        for row in ledger.bindings:
            self.paid[row.row] = [m for m in periods if self.payment(row, m) == "已付"
                                  and (m < CUTOVER or self.matches[row.row, m].positive)]

    def payment(self, row, month):
        if month < CUTOVER:
            return status(row.history.get(month))
        if (row.row, month) in self.ambiguous:
            return "待核对"
        bill = self.matches.get((row.row, month))
        if bill:
            return bill.payment
        return "未匹配" if month in self.ledger.snapshots else "待同步"

    def trial(self, row):
        return self.trial_flags.get(row.row, ("表格", row.mode == "试用"))[1]

    def eligible(self, row, month):
        if self.payment(row, month) != "未付":
            return False
        if not (row.club and row.venue and row.code and len(self.rooms[row.venue]) == 1
                and self.repeats[row.no.upper()] == 1):
            return False
        if month < CUTOVER:
            return row.state == "生效中" and row.mode in RENT
        bill = self.matches[row.row, month]
        return bill.trial is False and bill.positive

    def groups(self, month, keyword="", owner="", mode=""):
        term = keyword.strip().casefold()
        rows = [r for r in self.ledger.bindings if (not owner or r.owner == owner)
                and (not mode or r.mode == mode)
                and (not term or any(term in x.casefold() for x in (r.club, r.no, r.venue, r.code)))]
        unpaid = [r for r in rows if self.payment(r, month) == "未付"]
        rooms = defaultdict(list)
        for row in unpaid:
            if self.eligible(row, month):
                rooms[row.venue].append(row)
        trials = [r for r in rows if self.trial(r) and self.paid[r.row]]
        return rows, unpaid, sorted(rooms.values(), key=lambda a: (-len(a), a[0].club)), trials
