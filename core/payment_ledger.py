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
    manual_links: dict[str, list[int]] = field(default_factory=dict)

    def imported(self, rows):
        return Ledger(rows, self.snapshots, self.updated, self.manual_links)

    def synced(self, period, bills):
        if month_key(*period.split("-")) != period or period < CUTOVER:
            raise ValueError("历史月份仅使用表格预填。")
        if not bills and self.snapshots.get(period):
            raise ValueError("本次返回空账单，保留原有快照。")
        return Ledger(self.bindings, {**self.snapshots, period: bills},
                      {**self.updated, period: datetime.now().strftime("%Y-%m-%d %H:%M")},
                      self.manual_links)

    def with_manual_link(self, bill_id, rows):
        links = {k: list(v) for k, v in self.manual_links.items()}
        rows = sorted({int(r) for r in rows})
        if bill_id and rows:
            links[bill_id] = rows
        else:
            links.pop(bill_id, None)
        return Ledger(self.bindings, self.snapshots, self.updated, links)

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
        links = {str(k): [int(x) for x in v if str(x).lstrip("-").isdigit()]
                 for k, v in (data.get("manual_links") or {}).items() if isinstance(v, list)}
        return cls(rows, snapshots, data.get("updated", {}), links)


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


class CollectionView:
    """按绑定生成逐桌视图。无法确定归属的单据保留在待核清单。"""

    def __init__(self, ledger):
        self.ledger = ledger
        self.matches = {}
        self.unmatched = defaultdict(list)
        self.reasons = {}
        self.ambiguous = set()
        self.manual_matched = set()
        self.trial_flags = {}
        self.repeats = Counter(r.no.upper() for r in ledger.bindings)
        self.rooms = defaultdict(set)
        codes = defaultdict(list)
        by_number = {r.row: r for r in ledger.bindings}
        for row in ledger.bindings:
            self.rooms[row.venue].add(row.club)
            for key in set(re.split("[、,，]", row.code)):
                if key.strip():
                    codes[key.strip()].append(row)

        # 一份合同可覆盖多桌。账单 paymentState 代表整笔结清，payNum 差异只影响未付催款拦截。
        # 人工确认过的账单与目标行退出自动匹配，直接按人工归属写入，避免重复争用。
        for month, bills in sorted(ledger.snapshots.items()):
            manual_bills = {b.id: b for b in bills if b.id in ledger.manual_links}
            manual_rows = {n for b_id in manual_bills for n in ledger.manual_links[b_id]
                           if n in by_number}
            auto_bills = [b for b in bills if b.id not in manual_bills]
            by_row = defaultdict(list)
            deferred = {}
            for bill in auto_bills:
                candidates = codes.get(bill.contract, [])
                rows = [r for r in candidates if r.row not in manual_rows and bill.club
                        and r.club == bill.club and (not bill.no or r.no.upper() == bill.no.upper())]
                blockers = []
                if bill.issue:
                    blockers.append(bill.issue)
                if not bill.contract:
                    blockers.append("接口账单未提供合同号")
                elif not candidates:
                    blockers.append("Excel 账单编号中无此合同号（未绑账单/未绑合同或台账未录入）")
                if candidates and not rows:
                    blockers.append("球房名称与 Excel 不一致，或对应行已被人工归属")
                if rows and len(rows) != bill.count:
                    blockers.append(f"Excel 匹配行数 {len(rows)} 与账单设备数 {bill.count} 不一致")
                if rows and len({r.venue for r in rows}) != 1:
                    blockers.append("匹配行跨多个场地号")
                if bill.state != "1" and bill.pay_count is not None and bill.pay_count != bill.count:
                    blockers.append(f"未付账单实付桌数 {bill.pay_count} 与设备数 {bill.count} 不一致")
                if any(not r.venue or self.repeats[r.no.upper()] > 1 for r in rows):
                    blockers.append("桌号重复或场地号为空")
                if blockers:
                    self.unmatched[month].append(bill)
                    self.reasons[bill.id] = "；".join(dict.fromkeys(blockers))
                    self.ambiguous.update((r.row, month) for r in rows)
                    continue
                for row in rows:
                    by_row[row.row].append(bill)
                deferred[bill.id] = bill
            settled = set()
            for key, choices in by_row.items():
                if len(choices) != 1 or (key, month) in self.ambiguous:
                    self.ambiguous.add((key, month))
                    for b in choices:
                        if id(b) not in settled:
                            self.unmatched[month].append(b)
                            settled.add(id(b))
                        prev = self.reasons.get(b.id, "")
                        self.reasons[b.id] = (prev + "；" if prev else "") + f"桌台 {key} 匹配到多笔账单或存在归属歧义"
                    continue
                self.matches[key, month] = bill = choices[0]
                if bill.trial is not None:
                    self.trial_flags[key] = month, bill.trial

            for b_id, bill in manual_bills.items():
                wanted = {n for n in ledger.manual_links[b_id] if n in manual_rows}
                if not wanted:
                    self.unmatched[month].append(bill)
                    self.reasons[bill.id] = "人工归属的行号在当前台账中不存在，请重新指定"
                    continue
                for n in wanted:
                    self.matches[n, month] = bill
                    self.ambiguous.discard((n, month))
                    self.manual_matched.add((n, month))
                    if bill.trial is not None:
                        self.trial_flags[n] = month, bill.trial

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
        if bill.pay_count is not None and bill.pay_count != bill.count:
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
