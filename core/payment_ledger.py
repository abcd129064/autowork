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
HISTORY_STATES = ("已付", "未付", "试用", "买断", "免赠", "退单", "无合同", "未填", "/")
RENT = ("月收", "季收", "年收")


def text(value):
    return "" if value is None else str(value).strip()


def month_key(year, month):
    return date(int(year), int(month), 1).isoformat()[:7]


def _prev_month(period):
    year, mon = int(period[:4]), int(period[5:7])
    return f"{year - 1 if mon == 1 else year:04d}-{12 if mon == 1 else mon - 1:02d}"


def sync_months(period):
    """围绕所选账期取相邻月份，历史台账不请求月度接口。"""
    if period < CUTOVER or month_key(*period.split("-")) != period:
        raise ValueError("历史月份不请求接口。")
    year, month = map(int, period.split("-"))
    following = month_key(year + month // 12, month % 12 + 1)
    return tuple(m for m in (_prev_month(period), period, following) if m >= CUTOVER)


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
    previous_no: str = ""
    moved_from: str = ""
    renamed_id: str = ""
    remark: str = ""

    @property
    def key(self):
        return (self.venue, (self.previous_no or self.no).upper(), self.code)

    @property
    def is_new_or_renumbered(self):
        """改号沿用历史行号，和新增桌一样需要按当前桌号核实合同。"""
        return self.row < 0 or bool(self.previous_no)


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


def _device_count_text(count):
    if count is None:
        return "未提供"
    return "无效" if count < 0 else f" {count} 台"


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


def _formal_start(info):
    """只采用能核实的正式合同生效日期。"""
    if not info or text(info.get("delFlag")) == "2" or text(info.get("contractState")) not in ("", "EFFECTIVE"):
        return ""
    try:
        return date.fromisoformat(text(info.get("startTime"))[:10]).isoformat()
    except ValueError:
        return ""


def _contract_index(records):
    """球房和合同号都相同的重复档案不能用于自动匹配。"""
    index = {}
    for info in records.values():
        if not isinstance(info, dict):
            continue
        key = text(info.get("clubName")), text(info.get("contractNo"))
        if all(key):
            index[key] = info if key not in index else None
    return index


def _bound_contracts(meta):
    """逐台核实球桌清单和租赁设备，供试用转正和退单后重新起租共用。"""
    contracts = meta.get("contracts") or {}
    formal_by_no = _contract_index(contracts)
    trials = meta.get("trial_contracts") or {}
    trial_by_no = _contract_index(trials)
    devices = defaultdict(list)
    for d in meta.get("roster") or []:
        devices[text(d.get("roomName")), text(d.get("name")).upper()].append(text(d.get("id")))
    rentals = defaultdict(list)
    for eq in meta.get("equipments") or []:
        rentals[text(eq.get("clubName")), text(eq.get("tableNo")).upper()].append(eq)

    # 正式合同与试用合同可能共用数字 ID。只用明确的试用 ID 或同球房合同编号识别试用。
    for (club, no), group in rentals.items():
        ids = devices.get((club, no), [])
        if not club or not no or len(group) != 1 or (devices and len(ids) != 1):
            continue
        device = ids[0] if ids else ""
        eq = group[0]
        formal = contracts.get(text(eq.get("contractId"))) or {}
        code = text(eq.get("contractNo")) or text(formal.get("contractNo"))
        trial_code = text(eq.get("trialContractNo")) or code
        trial = trials.get(text(eq.get("trialContractId"))) or trial_by_no.get((club, trial_code))
        if text(formal.get("contractNo")) != code:
            formal = formal_by_no.get((club, code))
        if not code or (club, code) in trial_by_no or text((formal or {}).get("clubName")) not in ("", club):
            formal = None
        yield club, no, device, eq, trial, formal


def _trial_bindings(meta, previous):
    """按设备保留试用合同的起始时间和转正月份，过期或解绑不清空原记录。"""
    if not meta.get("trial_contracts") and not previous:
        return []

    # 旧月份仍需展示转正前的试用合同。重新同步时不能修改上次快照里的记录。
    records = defaultdict(dict)
    for entry in previous:
        records[entry["club"], entry["no"], entry["device"]][entry["code"]] = dict(entry)
    for club, no, device, eq, trial, formal in _bound_contracts(meta):
        if trial and text(trial.get("clubName")) == club:
            trial_no = text(trial.get("contractNo"))
            start = text(trial.get("startTime"))
            if trial_no:
                known = records[club, no, device].get(trial_no, {})
                records[club, no, device][trial_no] = dict(
                    club=club, no=no, device=device, code=trial_no,
                    start=start or known.get("start") or text(eq.get("installTime")), until=known.get("until", ""))

        # 同店其他桌已转正不影响本桌。只有该设备实际绑定的正式合同能截断试用期。
        if not formal:
            continue
        code = text(formal.get("contractNo"))
        stop = _formal_start(formal)[:7]
        for record in records.get((club, no, device), {}).values():
            if stop and record["start"][:7] <= stop and record["code"] != code and not record["until"]:
                record["until"] = stop
    return [entry for group in records.values() for entry in group.values()]


def _cancellation_periods(meta, previous):
    """按清单设备 ID 记录退单日和重新起租月，换机后同桌号不继承原设备的退单。"""
    periods = {key: dict(terms) for key, terms in previous.items()}
    active = set()
    for device in meta.get("roster") or ():
        key = text(device.get("id"))
        if not key:
            continue
        if text(device.get("status")) == "0":
            active.add(key)
        raw = text(device.get("cancelOrderDate"))
        if not raw or text(device.get("status")) not in ("2", ""):
            continue
        try:
            start = date.fromisoformat(raw[:10]).isoformat()
        except ValueError:
            continue
        periods.setdefault(key, {}).setdefault(start, "")

    # 恢复在用不等于重新签约，只有绑定到这台设备的新正式合同才能结束退单区间。
    if active.intersection(periods):
        for _, _, key, _, _, formal in _bound_contracts(meta):
            if key not in active or key not in periods:
                continue
            start = _formal_start(formal)
            for cancelled, until in periods[key].items():
                if not until and start > cancelled:
                    periods[key][cancelled] = start[:7]
    return periods


def _period_fees(meta, period):
    """按设备 ID 固定球桌管理的收费标记，租赁设备只用于核实合同绑定。"""
    rentals = defaultdict(list)
    contracts = meta.get("contracts") or {}
    singles = defaultdict(list)
    for info in contracts.values():
        if info.get("contractState") == "EFFECTIVE":
            singles[text(info.get("clubName"))].append(info)
    for item in meta.get("equipments") or []:
        rentals[text(item.get("tableNo")).upper()].append(item)

    # 个别旧合同没有绑定桌号。仅在两套清单、有效合同和账单均为一对一时允许核对旧桌迁出。
    managed = [d for d in meta.get("roster") or [] if text(d.get("status")) == "0"]
    totals = Counter(text(d.get("roomName")) for d in managed)
    rental_totals = Counter(text(e.get("clubName")) for group in rentals.values() for e in group)
    result = {}
    for device in managed:
        fee = text(device.get("feeStatus"))
        no, club = text(device.get("name")).upper(), text(device.get("roomName"))
        if not fee or not no or not club or text(device.get("createTime"))[:7] > period:
            continue
        record = {"no": no, "club": club, "venue": text(device.get("roomCode")), "fee": fee}
        result[text(device["id"])] = record
        entries = rentals.get(no, ())
        if len(entries) != 1 or text(entries[0].get("clubName")) != club:
            continue
        eq = entries[0]
        cid, code = text(eq.get("contractId")), text(eq.get("contractNo"))
        linked = text(contracts.get(cid, {}).get("contractNo"))
        if (code and linked and code != linked) or text(eq.get("installTime"))[:7] > period:
            continue
        if code or linked:
            record["bound"] = code or linked
        elif not cid and totals[club] == rental_totals[club] == len(singles[club]) == 1:
            active = singles[club][0]
            if (text(active.get("equipmentNum")) == text(active.get("payNum")) == "1"
                    and text(active.get("startTime"))[:7] <= period):
                record["single"] = text(active.get("contractNo"))
    return result


def confirmed_contracts(meta, period, groups, *, trial=False):
    """逐一核实生效合同、设备数量和租赁设备上的合同 ID。"""
    if not groups:
        return

    # 绑定表会合并相同桌号，另查租赁原始记录，防止重复设备或合同重号被掩盖。
    contracts = defaultdict(list)
    rentals = defaultdict(list)
    records = meta.get("trial_contracts" if trial else "contracts") or {}
    for cid, info in records.items():
        if isinstance(info, dict):
            contracts[text(info.get("contractNo"))].append((text(cid), info))
    for eq in meta.get("equipments") or ():
        if isinstance(eq, dict):
            rentals[text(eq.get("tableNo")).upper()].append(eq)

    for code, nos in groups.items():
        if len(contracts[code]) != 1 or any(len(rentals[n]) != 1 for n in nos):
            continue
        cid, info = contracts[code][0]
        owner = text(info.get("clubName"))
        start = text(info.get("startTime"))
        if (not owner or not cid or info.get("contractState") != "EFFECTIVE"
                or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", start[:7]) or start[:7] > period
                or text(info.get("equipmentNum")) != str(len(nos))):
            continue
        # 试用绑定有独立字段，也可能沿用普通合同字段。编号和 ID 必须来自同一组字段。
        for no in nos:
            eq = rentals[no][0]
            explicit = trial and (text(eq.get("trialContractId")) or text(eq.get("trialContractNo")))
            prefix = "trialContract" if explicit else "contract"
            if (text(eq.get(prefix + "Id")) != cid or text(eq.get(prefix + "No")) != code
                    or text(eq.get("clubName")) != owner or text(eq.get("installTime"))[:7] > period):
                break
        else:
            yield code, cid, info, rentals


def _shared_contracts(meta, period, tables, fees):
    """核实统一登记在签约球房名下的多店设备，按账期保留合同依据。"""
    if not tables or not fees:
        return {}
    desks = defaultdict(list)
    for record in fees.values():
        desks[record["no"]].append(record)
    groups = {code: nos for code, nos in tables.items()
              if len({d["venue"] for no in nos for d in desks[no]}) > 1}
    result = {}
    for code, cid, info, _ in confirmed_contracts(meta, period, groups):
        nos = groups[code]
        if any(len(desks[n]) != 1 for n in nos):
            continue
        owner = text(info.get("clubName"))
        # 至少一处是签约球房。门店名称仅用于排除异店误绑，不能靠名称相似分配账单。
        records = [desks[n][0] for n in nos]
        branch = re.compile(re.escape(owner) + r"[(（][^()（）]+店[)）]")
        sites = {(d["venue"], d["club"]) for d in records}
        if (len(sites) != len({d["venue"] for d in records}) or not any(d["club"] == owner for d in records)
                or any(not d["venue"] or (d["club"] != owner and not branch.fullmatch(d["club"]))
                       for d in records)):
            continue
        charged = sum(d["fee"] != "50" for d in records)
        if charged and text(info.get("payNum")) == str(charged):
            result[code] = {"club": owner, "cid": cid, "count": len(nos), "charged": charged}
    return result


def _retired_tables(meta, period, tables, fees, bills, history):
    """账单仍列旧设备数时，仅采纳同合同、已退单且租赁端已解绑的差额。"""
    if not fees or not meta.get("roster") or meta.get("roster_warning"):
        return {}
    pending = {b.contract: b for b in bills if b.contract and not b.issue and not b.no
               and 0 < (b.pay_count or 0) < b.count and len(tables.get(b.contract, ())) == b.pay_count}
    if not pending:
        return {}

    # 旧快照只存了当月的绑定和收费标记。当前合同已换桌时，不能拿新资料解释原月差额。
    current = _contract_tables(meta)
    groups = {code: tables[code] for code in pending if current.get(code) == tables[code]}
    devices = defaultdict(list)
    for device in meta["roster"]:
        devices[text(device.get("name")).upper()].append(device)
    prior = defaultdict(list)
    for row in history:
        if row.code in groups:
            prior[row.code].append(row)
    bound = {no for numbers in tables.values() for no in numbers}

    result = {}
    for code, _, info, rentals in confirmed_contracts(meta, period, groups):
        bill = pending[code]
        rows = prior[code]
        numbers = {r.no.upper() for r in rows}
        if (text(info.get("payNum")) != str(bill.pay_count) or text(info.get("clubName")) != bill.club
                or len(rows) != bill.count or len(numbers) != bill.count or not numbers.issuperset(groups[code])
                or len({r.venue for r in rows}) != 1 or any(r.club != bill.club or not r.venue for r in rows)):
            continue

        # 退单时仍绑定、同号复用、只有退单标识或当月还有收费记录，都不能从账单中扣掉。
        removed = {}
        for no in numbers.difference(groups[code]):
            if no in bound or len(devices[no]) != 1 or len(rentals[no]) != 1:
                break
            device, rental = devices[no][0], rentals[no][0]
            device_id = text(device.get("id"))
            if (not device_id or device_id in fees or text(device.get("status")) != "2"
                    or text(device.get("roomName")) != bill.club or text(device.get("roomCode")) != rows[0].venue
                    or text(rental.get("clubName")) != bill.club or text(rental.get("contractId"))
                    or text(rental.get("contractNo"))):
                break
            try:
                cancelled = date.fromisoformat(text(device.get("cancelOrderDate"))[:10]).isoformat()
            except ValueError:
                break
            if cancelled[:7] > period or cancelled < text(info.get("startTime"))[:10]:
                break
            removed[no] = {"id": device_id, "date": cancelled}
        else:
            result[code] = removed
    return result


@dataclass(frozen=True)
class _BillingStart:
    club: str
    venue: str
    month: str
    devices: dict[str, str]

    def __post_init__(self):
        if (not self.club or not self.venue or not self.devices or self.month < CUTOVER
                or not re.fullmatch(r"[1-9]\d{3}-(0[1-9]|1[0-2])", self.month)
                or len(set(self.devices.values())) != len(self.devices)):
            raise ValueError("起收月、球房、场地或设备清单无效。")


@dataclass(frozen=True)
class _ContractReview:
    found: bool = False
    equipment_count: int | None = None
    numbers: tuple[str, ...] | None = None


@dataclass
class Ledger:
    bindings: list[Binding] = field(default_factory=list)
    snapshots: dict[str, list[Bill]] = field(default_factory=dict)
    updated: dict[str, str] = field(default_factory=dict)
    manual_links: dict[str, list[int]] = field(default_factory=dict)
    table_meta: dict = field(default_factory=dict)
    bridge_by_month: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    related_bills: dict[str, list[Bill]] = field(default_factory=dict)
    billing_starts: dict[str, _BillingStart] = field(default_factory=dict)

    def bills_for(self, month):
        """跨月订单按账单 ID 补充所选月，其他账单仍取原快照。"""
        bills = {bill.id: bill for bill in self.snapshots.get(month, ())}
        bills.update((bill.id, bill) for bill in self.related_bills.get(month, ()))
        return list(bills.values())

    def contract_sources(self):
        """返回有同期合同依据的完整账期。旧版多月缓存无法确定合同属于哪次同步。"""
        groups = self.table_meta.get("contract_sources")
        if groups is None and len(self.snapshots) == 1:
            month = next(iter(self.snapshots))
            return {month: self._contract_source(self.table_meta)}
        return {month: group["source"] for group in groups or () for month in group["months"]
                if month in self.snapshots and month >= CUTOVER}

    @staticmethod
    def _contract_source(meta):
        return {k: meta[k] for k in ("contracts", "trial_contracts", "equipments", "roster", "roster_warning")
                if k in meta}

    def _updated_contract_sources(self, period, meta):
        # 同次获取的三个月共用一份资料。只替换重新同步的月份，后续换桌不能改写旧账期。
        sources = self.contract_sources()
        sources[period] = self._contract_source(meta)
        groups = []
        for month, source in sorted(sources.items()):
            if groups and source == groups[-1]["source"]:
                groups[-1]["months"].append(month)
            else:
                groups.append({"months": [month], "source": source})
        return groups

    def contract_review(self, month, bill):
        """设备数和绑定桌号优先取同一账期的资料。"""
        code = bill.contract
        if not code:
            return _ContractReview()

        # 合同号重名时用球房区分档案。设备数缺失不影响判断是否查到合同。
        source = self.contract_sources().get(month, self.table_meta)
        contracts = source.get("contracts") or {}
        records = [c for c in contracts.values() if isinstance(c, dict) and text(c.get("contractNo")) == code]
        matches = [c for c in records if not bill.club or text(c.get("clubName")) in ("", bill.club)]
        found = len(matches) == 1
        raw = text(matches[0].get("equipmentNum")) if found else ""
        count = int(raw) if raw.isdecimal() else None

        # 绑定快照只按合同号索引。历史补缴、旧缓存缺清单或重号时，不能把缺失显示成零台。
        tables = self.bridge_by_month.get(month)
        numbers = None
        if month >= CUTOVER and tables and len(records) <= 1:
            numbers = tuple(dict.fromkeys(text(no).upper() for no in tables.get(code, ()) if text(no)))
        return _ContractReview(found, count, numbers)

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
        if self.table_meta.get("roster") and "cancellation_periods" not in self.table_meta:
            periods = _cancellation_periods(self.table_meta, {})
            if periods:
                self.table_meta = {**self.table_meta, "cancellation_periods": periods}
        if self.table_meta.get("trial_contracts") and "trial_bindings" not in self.table_meta:
            bindings = _trial_bindings(self.table_meta, ())
            self.table_meta = {**self.table_meta, "trial_bindings": bindings}
        # 旧缓存只有一份设备资料。先按原有资料固定每个月的归属，避免下次同步改写旧月份。
        missing = self.snapshots.keys() - self.bridge_by_month.keys()
        if missing:
            tables = _contract_tables(self.table_meta)
            self.bridge_by_month = {**self.bridge_by_month, **dict.fromkeys(missing, tables)}

    def roster(self):
        from core.payment_roster import DeviceRoster

        return DeviceRoster(self.bindings, self.table_meta.get("roster"),
                            self.table_meta.get("difference_resolutions", ()))

    def _shared_periods(self):
        # 旧版只保存最近一次合同档案。仅有一个完整账期时可直接核验，多月旧数据等各月重同步。
        periods = dict(self.table_meta.get("shared_by_month", {}))
        if ("shared_by_month" not in self.table_meta and len(self.snapshots) == 1
                and not self.table_meta.get("roster_warning")):
            month = next(iter(self.snapshots))
            fees = self.table_meta.get("fee_by_month", {}).get(month, {})
            shared = _shared_contracts(self.table_meta, month, self.bridge_by_month.get(month, {}), fees)
            if shared:
                periods[month] = shared
        return periods

    def _retired_periods(self):
        # 旧版有多期完整账单。逐月对照已存绑定，不能用一月的退单倒推十二月。
        if "retired_by_month" in self.table_meta:
            return dict(self.table_meta["retired_by_month"])
        fees = self.table_meta.get("fee_by_month", {})
        return {month: _retired_tables(self.table_meta, month, self.bridge_by_month.get(month, {}),
                                       fees.get(month), bills, self.bindings)
                for month, bills in self.snapshots.items()}

    @staticmethod
    def _resolution_meta(meta, records):
        meta = dict(meta)
        if records:
            meta["difference_resolutions"] = records
        else:
            meta.pop("difference_resolutions", None)
        return meta

    def with_difference_resolution(self, entry, note=""):
        """确认历史台账多录或同场地更名，传入 None 撤销。"""
        return self.with_difference_resolutions([entry], note)

    def with_difference_resolutions(self, entries, note=""):
        """同一组更名一次保存，原有人工归属跟随同一设备迁移。"""
        entries = list(entries)
        records = self.roster().review(entries, note)
        if not entries[0].can_correct_name:
            return replace(self, table_meta=self._resolution_meta(self.table_meta, records))
        return self._replace_sources(self.bindings, self.table_meta, resolutions=records)

    def _billing_rows(self, roster):
        # 重新预填会改变行号。换桌或换场后，原设备的起收月不能跟着旧桌号走。
        if not self.billing_starts:
            return {}
        by_id = {key: rule for rule in self.billing_starts.values() for key in rule.devices}
        result = {}
        for number, device in roster.devices.items():
            key = text(device["id"])
            rule = by_id.get(key)
            if (rule and number not in roster.flags and number not in roster.replaced
                    and text(device.get("roomName")) == rule.club and text(device.get("roomCode")) == rule.venue
                    and text(device.get("name")).upper() == rule.devices[key]):
                result[number] = rule
        return result

    def with_billing_start(self, club, venue, contract, month, devices):
        """按已确认的设备 ID 和桌号记录合同起收月，保留历史账单和原表。"""
        contract = text(contract)
        numbers = {text(key): text(no).upper() for key, no in devices.items()}
        rule = _BillingStart(text(club), text(venue), text(month), numbers)
        if (not contract or len(numbers) != len(devices)
                or any(numbers.keys() & other.devices.keys() for code, other in self.billing_starts.items()
                       if code != contract)):
            raise ValueError("起收合同未填或设备重复。")
        # 指定的每台设备都要能在当前清单唯一定位，缺一台就保留原约定。
        updated = replace(self, billing_starts={**self.billing_starts, contract: rule})
        active = updated._billing_rows(self.roster())
        if sum(item is rule for item in active.values()) != len(numbers):
            raise ValueError("起收设备与球桌清单的设备 ID、桌号或场地不符。")
        return updated

    def _replace_sources(self, rows, meta, *, resolutions=None):
        from core.payment_roster import DeviceRoster

        # 备注和历史修正由收款台账维护，接口刷新设备资料时不返回这些字段。
        if meta is not self.table_meta:
            meta = {**meta, **{k: self.table_meta[k] for k in ("desk_remarks", "history_edits")
                               if k in self.table_meta}}

        # 单独刷新清单和整批同步都要保留退单区间，避免重新签约后旧月份又出现欠款。
        previous = self.table_meta.get("cancellation_periods")
        if previous and meta is not self.table_meta:
            meta = {**meta, "cancellation_periods": _cancellation_periods(meta, previous)}

        # 接口返回的是设备资料，处理记录来自收款台账。重新配对后只保留仍唯一命中的旧行。
        records = self.table_meta.get("difference_resolutions", ()) if resolutions is None else resolutions
        if records or self.manual_links:
            current = DeviceRoster(rows, meta.get("roster"), records)
        if records or "difference_resolutions" in meta:
            meta = self._resolution_meta(meta, current.resolution_records() if records else ())
        updated = replace(self, bindings=rows, table_meta=meta)
        if not self.manual_links:
            return updated

        # 清单已启用时按设备 ID 和场地核对。重新预填使设备从清单独有变成已配对时，人工归属跟着转到新行。
        previous = self.roster()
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
        # 失效的归属保留原桌号供核对，不能把费用自动分给剩下的桌台。
        invalid = dict(self.table_meta.get("invalid_manual", {}))
        old_desks = {r.row: r for r in previous.rows}
        old_history = {r.row: r for r in self.bindings}
        for key, nums in self.manual_links.items():
            moved = past if key in past_ids else live
            updated.manual_links[key] = sorted(moved[n] for n in nums) if all(n in moved for n in nums) else []
            if nums and not updated.manual_links[key]:
                source = old_history if key in past_ids else old_desks
                invalid[key] = [{"row": n, "no": source[n].no if n in source else "",
                                 "device": "" if key in past_ids else text(previous.devices.get(n, {}).get("id"))}
                                for n in nums]
        if invalid:
            updated.table_meta = {**meta, "invalid_manual": invalid}
        return updated

    def renumbered(self, history_row, device_id):
        """按已确认的设备 ID 更正收款台账桌号，不改原表和后台。"""
        roster = self.roster()
        old = next((d.history for d in roster.differences
                    if d.kind == "仅历史台账" and d.history.row == history_row), None)
        new = next((r for r in roster.rows if text(roster.devices[r.row]["id"]) == text(device_id)
                    and r.row not in roster.flags), None)
        if (not old or not new or old.remark or new.remark or (old.club, old.venue) != (new.club, new.venue)
                or sum(r.no.upper() == old.no.upper() for r in self.bindings) != 1
                or sum(r.no.upper() == new.no.upper() for r in roster.rows) != 1):
            raise ValueError("改号需要同一球房、同一场地的唯一历史桌号和清单设备。")

        # 新号已有独立台账时，两行的历史状态可能不同，只标注移机，不合并合同或收款。
        remark = f"{old.no} 改为 {new.no}"
        if new.row < 0:
            changes = {old.row: dict(no=new.no, previous_no=old.no, renamed_id=text(device_id), remark=remark)}
        else:
            changes = {old.row: dict(remark=remark),
                       new.row: dict(moved_from=old.no, renamed_id=text(device_id), remark=remark)}
        rows = [replace(r, **changes[r.row]) if r.row in changes else r for r in self.bindings]
        return self._replace_sources(rows, self.table_meta)

    def imported(self, rows):
        # 原表不会随现场改号更新。重新预填时按原桌号和场地恢复备注，不能依赖行号。
        corrected = {(r.club, r.venue, (r.previous_no or r.no).upper()): r for r in self.bindings if r.remark}
        if corrected:
            counts = Counter(r.no.upper() for r in rows)
            rows = list(rows)
            for i, row in enumerate(rows):
                prior = corrected.get((row.club, row.venue, row.no.upper()))
                if prior and counts[row.no.upper()] == 1 and not (prior.previous_no and counts[prior.no.upper()]):
                    rows[i] = replace(row, no=prior.no, previous_no=prior.previous_no, moved_from=prior.moved_from,
                                      renamed_id=prior.renamed_id, remark=prior.remark)
        return self._replace_sources(rows, self.table_meta)

    def with_roster(self, devices):
        """单独更新球桌清单，不改动各月账单和合同设备归属依据。"""
        if not devices:
            raise ValueError("球桌清单为空，保留原数据。")
        meta = {**self.table_meta, "roster": devices, "roster_updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "cancel_dates": [r for r in devices if r.get("cancelOrderDate")], "warning": "", "roster_warning": False}
        # 旧版单月缓存只有一份清单，先保留同步时的资料再把新清单交给逐桌明细。
        if "contract_sources" not in meta and len(self.snapshots) == 1:
            meta["contract_sources"] = self._updated_contract_sources(next(iter(self.snapshots)), self.table_meta)
        if self.snapshots and "retired_by_month" not in meta:
            meta["retired_by_month"] = self._retired_periods()
        if not self.table_meta.get("roster") and meta.get("trial_contracts"):
            meta["trial_bindings"] = _trial_bindings(meta, meta.get("trial_bindings", ()))
        return self._replace_sources(self.bindings, meta)

    def synced_window(self, batches, table_meta):
        """分月核对绑定和跨月付款，返回一次性保存的整批结果。"""
        meta = dict(table_meta)
        related = meta.pop("related_bills", {})
        # 未来账单可能尚未生成。空主表不能清掉上次同步的账单或已有的跨月实付。
        kept = [m for m, bills in batches.items() if not bills and self.bills_for(m)]
        if kept:
            meta["kept_months"] = kept
        months = [m for m, bills in batches.items() if bills or (m not in kept and m not in related)]
        if not months:
            # 整批都没有可替换的主表时仍可接收核实过的退单日期。
            if not meta.get("roster"):
                raise ValueError("本次返回空账单，保留原有快照。")
            result = self.with_roster(meta["roster"])
            result.table_meta["kept_months"] = kept
            return result
        result = self
        for month in months:
            result = result.synced(month, batches[month], {**meta, "related_bills": related})
            related = {}
        return result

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
        # 免赠按整月同步时的设备 ID 和合同固定。刷新清单或同步其他账期不倒推原月。
        periods = dict(self.table_meta.get("fee_by_month", {}))
        if table_meta is not None and meta.get("roster"):
            fees = _period_fees(meta, period)
            if fees:
                periods[period] = fees
            else:
                periods.pop(period, None)
        if periods:
            meta["fee_by_month"] = periods
        # 新账期的合同档案不能替代旧账期的跨店绑定依据。
        if table_meta is not None:
            shared = self._shared_periods()
            current = _shared_contracts(meta, period, tables, periods.get(period, {})) if meta.get("roster") else {}
            shared.pop(period, None)
            if current:
                shared[period] = current
            # 空结果也要记录，防止随后只刷新清单时用上次收费标记重新放行本月。
            meta["shared_by_month"] = shared
            retired = self._retired_periods()
            retired[period] = _retired_tables(meta, period, tables, periods.get(period), bills, self.bindings)
            meta["retired_by_month"] = retired
        # 清单接口独立于租赁账单。取数失败时用上次完整清单，不能把总数退回旧表。
        if "roster" in meta and not meta["roster"]:
            meta = {**meta, "roster_warning": True}
        if not meta.get("roster") and self.table_meta.get("roster"):
            meta = {**meta, "roster": self.table_meta["roster"],
                    "roster_updated": self.table_meta.get("roster_updated", self.table_meta.get("updated", ""))}
        if table_meta is not None:
            meta["contract_sources"] = self._updated_contract_sources(period, meta)
        if table_meta is not None and (meta.get("trial_contracts") or self.table_meta.get("trial_bindings")):
            meta["trial_bindings"] = _trial_bindings(meta, self.table_meta.get("trial_bindings", ()))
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
        meta = self.table_meta
        if bill_id in meta.get("invalid_manual", {}):
            meta = {**meta, "invalid_manual": dict(meta["invalid_manual"])}
            del meta["invalid_manual"][bill_id]
            if not meta["invalid_manual"]:
                del meta["invalid_manual"]
        wanted = {int(r) for r in rows}
        if not bill_id or not wanted:
            links.pop(bill_id, None)
            return replace(self, manual_links=links, table_meta=meta)

        # 同桌可跨月收款，同月只能人工指定给一笔账单。
        historical = any(b.id == bill_id for m, group in self.related_bills.items() if m < CUTOVER for b in group)
        roster = self.roster() if not historical else None
        candidates = roster.rows if roster else self.bindings
        if roster and (wanted - set(links.get(bill_id, ()))) & roster.replaced.keys():
            raise ValueError("手动版已退单，不能新增账单归属。")
        if wanted.difference(r.row for r in candidates):
            raise ValueError("选中的桌台行已不存在，请重新选择。")
        starts = self._billing_rows(roster or self.roster()) if self.billing_starts else {}
        for month in self.snapshots.keys() | self.related_bills.keys():
            bills = self.bills_for(month)
            bill = next((b for b in bills if b.id == bill_id), None)
            if not bill:
                continue
            if any(month < starts[n].month for n in wanted if n in starts):
                raise ValueError("账期早于桌台起收月，不能人工归属。")
            if roster and any(self._fee(row, roster, month).get("fee") == "50"
                              for row in candidates if row.row in wanted):
                raise ValueError("所选桌台当月标记为免赠，不能分摊账单。")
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
        return replace(self, manual_links=links, table_meta=meta)

    def _fee(self, row, roster, month):
        # 不能让同号新设备或换场后的桌台继承旧设备的免赠资格。
        period = self.table_meta.get("fee_by_month", {}).get(month, {})
        record = period.get(text(roster.devices.get(row.row, {}).get("id")))
        if record and (row.no.upper(), row.club, row.venue) == (record["no"], record["club"], record["venue"]):
            return record
        return {}

    def save(self, path):
        """同目录替换，写入失败时旧快照保持完整。"""
        path = Path(path)
        path.parent.mkdir(exist_ok=True, parents=True)
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
        try:
            with handle:
                data = asdict(self)
                for row in data["bindings"]:
                    for field_name in ("previous_no", "moved_from", "renamed_id", "remark"):
                        if not row[field_name]:
                            del row[field_name]
                json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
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
        starts = {code: _BillingStart(**item) for code, item in data.get("billing_starts", {}).items()}
        ledger = cls(rows, snapshots, data.get("updated", {}), links, meta if isinstance(meta, dict) else {},
                     data.get("bridge_by_month") or {}, related, starts)
        # 补齐场地或确认换版后，只迁移同一设备的人工归属，旧手动版的付款不能转给自动版。
        if any(n < 0 for nums in links.values() for n in nums):
            roster = ledger.roster()
            paired = roster.filled | roster.replaced.keys() | roster.upgraded | roster.renamed.keys()
            moved = {-int(roster.devices[n]["id"]): n for n in paired}
            for key, nums in links.items():
                targets = [moved.get(n, n) for n in nums]
                links[key] = sorted(targets) if len(set(targets)) == len(nums) else []
        return ledger


def _export_width(value):
    """按 Excel 列宽估算字符占位，汉字和全角符号各占两格。"""
    from unicodedata import east_asian_width

    return len(value) + sum(east_asian_width(ch) in ("W", "F") for ch in value)


def _export_layout(ws, titles, rows):
    from openpyxl.utils import get_column_letter

    # 各入口的标识列不同。逐桌明细和已付仍试用固定到桌号，催款球房固定到场地号。
    if titles[:3] in (["球房", "场地号", "桌号"], ["账单 ID", "合同号", "球房"], ["差异类型", "桌号", "设备 ID"]):
        ws.freeze_panes = "D2"
    elif titles[:2] == ["球房", "场地号"]:
        ws.freeze_panes = "C2"
    else:
        ws.freeze_panes = "A2"
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = ws.sheet_view.zoomScaleNormal = 85

    # 账期列和球房列沿用支付情况表的宽度。长编号按完整数据估算，备注超宽后换行。
    fixed = {"球房": 28, "当前球房": 28, "历史球房": 28, "场地号": 10, "桌号": 11}
    widths = []
    for i, title in enumerate(titles):
        if re.fullmatch(r"\d{4}-\d{2}", title):
            width = 11
        elif title in fixed:
            width = fixed[title]
        else:
            longest = max((_export_width(str(row[i])) for row in rows if i < len(row) and row[i] is not None),
                          default=0)
            width = min(48, max(11, _export_width(title) + 4, longest + 2))
        ws.column_dimensions[get_column_letter(i + 1)].width = width
        widths.append(width)
    return widths


def export_xlsx(path, header, rows, *, sheet_title="设备收款"):
    """按支付情况表的样式导出筛选结果，保留每行的球房、桌号和编号原文。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = str(sheet_title or "设备收款")[:31]
    titles = [str(title) for title in header]
    widths = _export_layout(ws, titles, rows)

    # 全表复用三种样式，避免每个月份单元格都创建字体和四条边框。
    edge = Side(style="thin", color="FFB4C6E7")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for name, fill in (("收款表头", "FF2E5C8A"), ("收款明细", "FFFFFFFF"), ("收款分组", "FFF2F7FB")):
        heading = name == "收款表头"
        font = Font(name="微软雅黑", size=11 if heading else 10, bold=heading,
                    color="FFFFFFFF" if heading else "FF1F2937")
        wb.add_named_style(NamedStyle(name=name, font=font, fill=PatternFill("solid", fgColor=fill),
                                      alignment=alignment, border=border, number_format="@"))
    ws.row_dimensions[1].height = 30
    for col, title in enumerate(titles, 1):
        cell = ws.cell(1, col, title)
        cell.data_type = "s"
        cell.style = "收款表头"

    # 同一场地连续多桌共用底色。每行都保留标识，筛选或排序后仍可单独核对。
    group = [titles.index(k) for k in ("球房", "场地号", "当前球房", "当前场地号", "历史球房", "历史场地号")
             if k in titles]
    previous, shaded = None, False
    for r, values in enumerate(rows, 2):
        key = tuple(values[i] for i in group if i < len(values))
        if previous is not None and (not any(key) or key != previous):
            shaded = not shaded
        previous = key
        style = "收款分组" if shaded else "收款明细"
        lines = 1
        for c, value in enumerate(values, 1):
            # 合同号、桌号和形似公式或错误码的原值都按文本写入。
            raw = "" if value is None else str(value)
            cell = ws.cell(r, c, raw)
            cell.data_type = "s"
            cell.style = style
            width = widths[c - 1] - 2 if c <= len(widths) else 9
            if len(raw) * 2 > width or "\n" in raw:
                lines = max(lines, sum(max(1, (_export_width(part) + width - 1) // width)
                                       for part in raw.split("\n")))
        ws.row_dimensions[r].height = min(409, max(28.5, 15 * lines + 2))
    if titles:
        ws.auto_filter.ref = ws.dimensions
    wb.save(path)
    return len(rows)


class _BindingIndex:
    """先核对当月完整绑定，再查旧归属、台账合同和球房。"""

    def __init__(self, bindings, changed_clubs=(), absent_codes=(), replaced=(), *, historical=False, renamed=()):
        self.by_row = {r.row: r for r in bindings}
        self.by_contract = defaultdict(list)
        self.by_no = defaultdict(list)
        self.by_club = defaultdict(list)
        self.changed_clubs = changed_clubs
        self.absent_codes = absent_codes
        self.renamed = renamed
        for row in bindings:
            # 换版前已人工确认的账单仍按原设备查找，按桌号自动匹配时只找在用设备。
            if row.row in replaced:
                continue
            self.by_no[row.no.upper()].append(row)
            if historical and row.previous_no:
                self.by_no[row.previous_no.upper()].append(row)
            self.by_club[row.club].append(row)
            # 更名只确认设备身份，旧台账编号不能替代接口月的合同绑定。
            if row.row in renamed:
                continue
            for code in {s.strip() for s in re.split("[、,，]", row.code)}:
                if code:
                    self.by_contract[code].append(row)

    def candidates(self, bills, links, tables, *, historical=False, verified=None, trials=()):
        # 当月后台已经逐台核实的绑定优先。旧人工记录只作对照，不再占用原桌或改写存档。
        plans = {}
        for bill in bills:
            bound = (verified or {}).get(bill.id)
            prior = [self.by_row[n] for n in links.get(bill.id, ()) if n in self.by_row]
            if bound:
                # 同一合同可以同时绑定多家店，旧归属落在这些场地之外时仍要核对。
                sites = {(r.club, r.venue) for r in bound}
                direct = self.by_contract.get(bill.contract, ())
                other = [r for r in prior or direct if (r.club, r.venue) not in sites]
                if other:
                    plans[bill.id] = "site_conflict", bound + other
                elif len(sites) > 1:
                    plans[bill.id] = "shared", bound
                elif bill.id not in links and {r.row for r in direct} == {r.row for r in bound}:
                    plans[bill.id] = "contract", bound
                else:
                    plans[bill.id] = "bridge", bound
            elif bill.id in links:
                plans[bill.id] = "manual", prior
        manual = {r.row for kind, rows in plans.values() if kind == "manual" for r in rows}
        for bill in bills:
            if bill.id in plans:
                continue
            direct = [r for r in self.by_contract.get(bill.contract, ())
                      if not bill.no or r.no.upper() == bill.no.upper()
                      or (historical and r.previous_no.upper() == bill.no.upper())]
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
            if any((r.row < 0 or r.row in self.renamed) and (not r.club or bill.club != r.club or not r.venue)
                   for r in rows):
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
                        if r.row not in reserved and (r.no.upper() == bill.no.upper() if bill.no
                                                      else r.row not in trials)]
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
        self.gifts = {}
        self._retired = set()
        self.unmatched = defaultdict(list)
        self.reasons = {}
        self.conflicts = defaultdict(list)
        self.contract_issues = {}
        self.contract_alerts = defaultdict(list)
        self.reminder_blocks = set()
        self._missing_bills = set()
        # 疑似转正只供核对，不进入 conflicts，避免把试用桌改成待核对或转入催款。
        self.trial_reviews = defaultdict(list)
        self.manual_matched = set()
        self.manual_records = {}
        self.club_matched = set()
        self.bridge_matched = set()
        self.strict_matched = set()
        self.trial_flags = {}
        self._latest_fee_month = max(ledger.table_meta.get("fee_by_month", {}), default="")
        # 历史行保持原样。接口月只在管理清单内匹配，缺失或换场的旧桌不再参与分配。
        self.roster = ledger.roster()
        self.differences = self.roster.differences
        self.resolved_differences = self.roster.resolved_differences
        self._starts = ledger._billing_rows(self.roster)
        # 手工确认过起收月的设备沿用确认记录，历史表的试用标记不覆盖它。
        self.current = [replace(r, mode="") if r.row in self._starts and r.mode == "试用" else r
                        for r in self.roster.rows]
        removed = [r for r in ledger.bindings if self.roster.devices and r.row not in self.roster.devices]
        self.all_rows = [*self.current, *removed]
        # 行号会随预填变化。历史修正跟随原表绑定，清单备注按设备和场地识别。
        self._history_keys = self._unique_keys({r.row: (r.club, *r.key) for r in ledger.bindings})
        self._remarks = self._edits("desk_remarks")
        self._remark_keys = {}
        for r in self.all_rows:
            device = self.device(r)
            original = ("", *self._history_keys[r.row]) if r.row in self._history_keys else None
            if device:
                key = (text(device["id"]), r.club, r.venue, r.no.upper())
                # 首次拉取清单前写在台账上的备注仍随原绑定展示。
                self._remark_keys[r.row] = original if original in self._remarks and key not in self._remarks else key
            elif original:
                self._remark_keys[r.row] = original
        self._history_edits = self._edits("history_edits")
        self.repeats = Counter(r.no.upper() for r in self.current if r.row not in self.roster.replaced)
        self._latest_month = max(ledger.snapshots, default="")
        self._trials = self._trial_index()
        shared_periods = ledger._shared_periods()
        retired_periods = ledger._retired_periods()
        self.shared_periods = shared_periods
        self.retired_periods = retired_periods
        self.table_fields_cache, unbound = self._build_table_fields(ledger.table_meta, shared_periods)
        self.history_repeats = Counter(r.no.upper() for r in ledger.bindings)
        self.rooms = defaultdict(set)
        self.history_rooms = defaultdict(set)
        for row in ledger.bindings:
            self.history_rooms[row.venue].add(row.club)
        for row in self.current:
            self.rooms[row.venue].add(row.club)
        self._removed_by_contract = _BindingIndex(removed).by_contract
        changed = {r.club for r in removed} | {r.club for r in self.current
                                               if r.is_new_or_renumbered or r.row in self.roster.upgraded}
        changed.update(self.roster.renamed.values())
        changed.update(r.club for r in self.current if r.row in self.roster.renamed)
        live_index = _BindingIndex(self.current, changed, self._removed_by_contract, self.roster.replaced,
                                   renamed=self.roster.renamed)
        past_index = (_BindingIndex(ledger.bindings, historical=True)
                      if any(m < CUTOVER for m in ledger.related_bills) else live_index)

        # 旧快照保留每笔跨月明细。历史月只向页面提供已确认归属的补缴，接口月仍展示全部跨月账单。
        self.supplements = {m: bills for m, bills in ledger.related_bills.items() if m >= CUTOVER and bills}
        months = ledger.snapshots.keys() | ledger.related_bills.keys()
        for month in sorted(months):
            historical = month < CUTOVER
            index = past_index if historical else live_index
            bills = [b for b in ledger.bills_for(month) if not is_test_bill(b) and (b.contract or b.club)]
            if historical:
                bills = [b for b in bills if b.payment == "已付" and b.positive and not b.issue]
            else:
                self.manual_records[month] = [b for b in bills if b.id in ledger.manual_links]
            tables = ledger.bridge_by_month.get(month, {})
            fees = {}
            if not historical and ledger.table_meta.get("fee_by_month", {}).get(month):
                fees = {r.row: ledger._fee(r, self.roster, month) for r in self.current}
            shared = shared_periods.get(month, {})
            retired = retired_periods.get(month, {})
            bindings = self._verified_bindings(index, bills, tables, fees, shared, retired) if fees else {}
            # 只有同店和台数相符时，不能把其他桌的正式账单分给仍在试用的设备。
            trials = {n for n in self._trials if self._trial_at(n, month)}
            plans = index.candidates(bills, ledger.manual_links, tables, historical=historical,
                                     verified=bindings, trials=trials)
            clubs = Counter(b.club for b in bills)
            for bill in bills:
                kind, rows = plans[bill.id]
                if kind != "club_changed" or rows or bill.issue or bill.no or clubs[bill.club] != 1:
                    continue
                candidate = self._removed_contract_candidate(bill, index, month)
                if (candidate and bill.contract and bill.count == bill.pay_count == 1
                        and fees.get(candidate.row, {}).get("single") == bill.contract):
                    plans[bill.id] = "club", [candidate]
            claims = Counter(r.row for _, rows in plans.values() for r in rows)
            early = {n for n, rule in self._starts.items() if month < rule.month}
            for bill in bills:
                kind, rows = plans[bill.id]
                numbers = tables.get(bill.contract, ())
                rule = ledger.billing_starts.get(bill.contract)
                gifts = {r.row for r in rows if fees.get(r.row, {}).get("fee") == "50"}
                complete = bill.id in bindings and {r.row for r in rows} == {r.row for r in bindings[bill.id]}
                # 起收前的未付单不形成欠款，实付和退款仍留在待核清单供追溯。
                if (any(r.row in early for r in rows)
                        or (not rows and rule and bill.club == rule.club and month < rule.month)):
                    if (bill.payment == "未付" and not bill.issue
                            and all(r.row in early and r.club == bill.club for r in rows)):
                        continue
                    reason = "账期早于桌台起收月"
                elif not historical and kind == "contract" and len({r.venue for r in rows if r.venue}) > 1:
                    reason = bill.issue or "合同绑定涉及不同球房或场地，需核对收费桌台"
                elif gifts and (not complete or kind == "manual"):
                    bound_rows = [r for no in numbers for r in index.by_no.get(no, ())]
                    if bill.issue:
                        reason = bill.issue
                    elif (len({r.venue for r in rows + bound_rows}) > 1
                          or any(r.club != bill.club for r in rows + bound_rows)):
                        reason = "合同绑定涉及不同球房或场地，需核对收费桌台"
                    else:
                        reason = self._quantity_reason(month, bill, kind, rows, gifts=len(gifts))
                else:
                    reason = self._conflict_reason(bill, kind, rows, claims, numbers, month, complete=complete)
                # 历史补缴无法落实到具体桌台时，沿用人工表格的状态，不产生待核账单和候选桌。
                if historical:
                    if reason:
                        continue
                    self.supplements.setdefault(month, []).append(bill)
                elif reason:
                    # 部分争用时，余下的桌数可能恰好等于设备数。整笔待核，避免误入催款。
                    self.unmatched[month].append(bill)
                    self.reasons[bill.id] = reason
                    # 台账与设备接口可能指向不同的桌。额外候选不能盖掉其他账单的明确归属。
                    affected = {r.row for r in rows}
                    # 一笔账单占用了桌台时，另一笔冲突账单可能没有候选行。保留已匹配的记录，
                    # 但在查清这笔收费前，指定桌号及明确绑定的同一桌台不能继续催款。
                    claimed = (bill.no.upper(),) if bill.no else numbers
                    for no in claimed:
                        for candidate in index.by_no.get(no, ()):
                            if not bill.club or candidate.club == bill.club:
                                self.reminder_blocks.add((candidate.row, month))
                    if kind == "contract":
                        affected.update(r.row for no in numbers for r in index.by_no.get(no, ())
                                        if not claims[r.row])
                    elif kind == "club_changed" and not rows and not bill.issue and not bill.no:
                        # 旧合同的桌号已移出时，只给同场地唯一在用桌提示冲突，不参与账单分配。
                        candidate = self._removed_contract_candidate(bill, index, month)
                        if candidate and not claims[candidate.row]:
                            affected.add(candidate.row)
                            self.reasons[bill.id] = bill.allocation_error(1) or reason
                    for number in affected - early:
                        self.conflicts[number, month].append(bill)
                    continue

                # 后台纠正的旧归属可按新桌催款。仅靠绑定补齐缺行的账单沿用原来的催款限制。
                corrected = complete and (bill.id in ledger.manual_links or any(
                    r.no.upper() not in numbers for r in index.by_contract.get(bill.contract, ())))
                verified = rule and bill.pay_count == bill.count and not ledger.table_meta.get("roster_warning")
                # 同一台设备次月重新启用时，保留原账期核实过的退单状态。
                if complete and bill.count > len(rows):
                    self._retired.update((index.by_no[no][0].row, month) for no in retired[bill.contract])
                for row in rows:
                    key = row.row, month
                    if row.row in gifts:
                        self.gifts[key] = bill
                        continue
                    self.matches[key] = bill
                    if not historical and bill.trial is not None:
                        self.trial_flags[row.row] = month, bill.trial
                    if kind == "manual":
                        self.manual_matched.add(key)
                    elif kind == "shared":
                        # 催款名单按场地分组，统一结算的账单不能拆成两条催款。
                        self.bridge_matched.add(key)
                    elif kind == "bridge":
                        self.bridge_matched.add(key)
                        if verified or (corrected and not rule):
                            self.strict_matched.add(key)
                    elif kind == "club":
                        self.club_matched.add(key)
                    elif ((not rule or verified) and (len(rows) == bill.count or gifts)
                          and row.club and row.club == bill.club and row.venue):
                        self.strict_matched.add(key)

        # 首次出现接口账单或归属冲突后，历史买断、退单和免赠不再延续。
        self.ambiguous = set(self.conflicts)
        self.edited_months = {m for r in ledger.bindings
                              for m in self._history_edits.get(self._history_keys.get(r.row), {})
                              if self.can_edit_history(r, m)}
        self._without_contract = self._unbound_installations(unbound)
        self._audit_contracts()
        self._carry_end = {}
        for keys in (self.matches, self.ambiguous, self.gifts):
            for number, period in keys:
                if period >= CUTOVER:
                    self._carry_end[number] = min(period, self._carry_end.get(number, period))
        # 试用期的实付仍需在“已付仍试用”核对，逐桌状态则等设备转正后再改。
        self.paid = {}
        live_months = sorted(m for m in months if m >= CUTOVER)
        for row in self.all_rows:
            paid = [m for m in HISTORY if self.payment(row, m) == "已付"]
            for month in live_months:
                bill = self.matches.get((row.row, month))
                if (bill and bill.payment == "已付" and bill.positive
                        and self.payment(row, month) in ("已付", "试用")):
                    paid.append(month)
            self.paid[row.row] = paid

    def _audit_contracts(self):
        from core.payment_contracts import audit_contracts

        # 合同没有出账也要核对。只读同期资料，不拿当前合同数量推算其他账期。
        by_bill = defaultdict(set)
        for (number, month), bill in self.matches.items():
            by_bill[month, bill.id].add(number)
        for month, source in self.ledger.contract_sources().items():
            if month < CUTOVER or not source:
                continue
            issues = audit_contracts(self, month, source)
            if not issues and not any(k in source for k in ("contracts", "trial_contracts", "equipments")):
                continue
            self.contract_issues[month] = issues
            for issue in issues:
                numbers = set(issue.row_numbers)
                for bid in issue.bill_ids:
                    numbers.update(by_bill[month, bid])
                for number in numbers:
                    key = number, month
                    self.contract_alerts[key].append(issue)
                    if issue.level == "严重" or issue.name_only:
                        self.reminder_blocks.add(key)
                    if issue.missing_bill and number in issue.row_numbers:
                        self._missing_bills.add(key)

    def rows_for(self, month):
        return self.current if month >= CUTOVER else self.ledger.bindings

    def device(self, row):
        return self.roster.devices.get(row.row, {})

    @staticmethod
    def _unique_keys(keys):
        counts = Counter(keys.values())
        return {n: key for n, key in keys.items() if counts[key] == 1}

    def _edits(self, field):
        return {tuple(item["identity"]): item["value"] for item in self.ledger.table_meta.get(field, ())}

    def _with_edit(self, field, key, value):
        # 空备注也要保存，只有恢复原值时才移除覆盖记录。
        edits = self._edits(field)
        if value is None:
            edits.pop(key, None)
        else:
            edits[key] = value
        meta = dict(self.ledger.table_meta)
        if edits:
            meta[field] = [{"identity": list(k), "value": v} for k, v in edits.items()]
        else:
            meta.pop(field, None)
        return replace(self.ledger, table_meta=meta)

    def remark(self, row):
        """没有手写备注时展示原备注，主动清空也不删除台账里的改号记录。"""
        return self._remarks.get(self._remark_keys.get(row.row), row.remark)

    def with_remark(self, row, value):
        """按桌台保存各账期共用的备注，返回新台账。"""
        key = self._remark_keys.get(row.row)
        if not key:
            raise ValueError("台账中有多条相同记录，无法确定要修改的桌台。")
        value = value.strip()
        if value == self.remark(row):
            return self.ledger

        # 原备注参与改号和重新预填，编辑、清空都只改变显示值。
        if len(value) > 32767 or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value):
            raise ValueError("备注含无效字符或超过 Excel 单元格的 32767 字上限。")
        return self._with_edit("desk_remarks", key, None if value == row.remark else value)

    def can_edit_history(self, row, month):
        """只允许修正能唯一定位且没有确认补缴的历史账期。"""
        return (month in HISTORY and row.row in self._history_keys
                and month >= self.billing_start(row) and (row.row, month) not in self.matches)

    def history_edit(self, row, month):
        """返回保留的手工修正，最终显示仍由 payment 按账单优先级决定。"""
        return self._history_edits.get(self._history_keys.get(row.row), {}).get(month)

    def history_source(self, row, month):
        if (row.row, month) in self.matches:
            return "接口补缴"
        return "人工修正" if self.history_edit(row, month) and self.can_edit_history(row, month) else "表格预填"

    def with_history_edit(self, row, month, value):
        """修正单桌单月的支付状态，传入 None 恢复表格原值。"""
        if not self.can_edit_history(row, month):
            raise ValueError("只能修改有唯一台账记录且未确认接口补缴的历史月份。")
        if value is not None and value not in HISTORY_STATES:
            raise ValueError("请选择历史支付状态。")
        key = self._history_keys[row.row]
        changes = self._history_edits.get(key, {}).copy()
        if value == status(row.history.get(month)):
            value = None
        if value == changes.get(month):
            return self.ledger
        if value is None:
            changes.pop(month)
        else:
            changes[month] = value
        return self._with_edit("history_edits", key, changes or None)

    def difference_note(self, entry):
        return self.roster.difference_note(entry)

    def billing_start(self, row):
        """返回该设备已确认的起收月，未确认时为空。"""
        rule = self._starts.get(row.row)
        return rule.month if rule else ""

    def _trial_index(self):
        # 同一桌号换机、移场后不能带走原设备的试用合同。
        terms = defaultdict(list)
        records = self.ledger.table_meta.get("trial_bindings", ())
        if not records:
            return terms
        by_device = {(r.club, r.no.upper(), text(self.device(r).get("id"))): r for r in self.current
                     if self.repeats[r.no.upper()] == 1 and r.row not in self.roster.replaced
                     and r.row not in self._starts and r.row not in self.roster.flags}
        for entry in sorted(records, key=lambda e: e["start"], reverse=True):
            row = by_device.get((entry["club"], entry["no"], entry["device"]))
            if row:
                terms[row.row].append(entry)
        return terms

    def _trial_at(self, number, month):
        if month < CUTOVER:
            return None
        return next((entry for entry in self._trials.get(number, ())
                     if entry["start"][:7] <= month and (not entry["until"] or month < entry["until"])), None)

    def _trial_removed(self, row, month):
        device = self.device(row)
        if row.row in self._cancelled:
            return bool(self.cancellation_date(row, month))
        return (text(device.get("status")) == "2" or row.kind == "拆除" or row.state in ("拆除", "退单")
                or row.mode in ("拆除", "退单") or status(row.history.get(HISTORY[-1])) in ("拆除", "退单"))

    def trial_contract(self, row, month):
        """返回所选账期仍适用的试用合同，未同步月份不预判支付状态。"""
        if row.row not in self._trials or month not in self.ledger.snapshots:
            return None
        if self._trial_removed(row, month) or text(self.device(row).get("createTime"))[:7] > month:
            return None
        return self._trial_at(row.row, month)

    def _removed_contract_candidate(self, bill, index, month):
        previous = self._removed_by_contract.get(bill.contract)
        current = index.by_club.get(bill.club, ())
        if not previous or not bill.club or len(current) != 1:
            return None
        row = current[0]
        device = self.device(row)
        if (not row.venue or self.repeats[row.no.upper()] != 1 or len(self.rooms[row.venue]) != 1
                or any((r.club, r.venue) != (row.club, row.venue) for r in previous)
                or text(device.get("status")) != "0" or text(device.get("createTime"))[:7] > month
                or status(row.history.get(HISTORY[-1])) in ("买断", "退单", "免赠")):
            return None
        return row

    def is_gift(self, row, month):
        """当期清单已标记免赠的桌台不能再人工分摊费用。"""
        return month >= CUTOVER and self.ledger._fee(row, self.roster, month).get("fee") == "50"

    def charge_mode(self, row, month):
        """列表、筛选和导出共用当月的免赠和试用依据，原台账保留旧值。"""
        if self.is_gift(row, month):
            return "免赠"
        return "试用" if self.trial_contract(row, month) else row.mode

    def _verified_bindings(self, index, bills, tables, fees, shared, retired):
        """校验全量绑定、场地和逐桌收费标记，不按台数差值推断哪桌免赠。"""
        usage = Counter(no for numbers in tables.values() for no in numbers)
        contracts = Counter(b.contract for b in bills)
        result = {}
        for bill in bills:
            numbers = tables.get(bill.contract)
            if not numbers or contracts[bill.contract] != 1 or bill.issue or (bill.pay_count or 0) <= 0:
                continue
            if bill.no and set(numbers) != {bill.no.upper()}:
                continue
            if any(usage[no] != 1 or len(index.by_no[no]) != 1 for no in numbers):
                continue
            rows = [index.by_no[no][0] for no in numbers]
            if not bill.club or any(not r.venue for r in rows):
                continue
            marks = [fees.get(r.row, {}) for r in rows]
            if any(d.get("fee") not in ("0", "40", "50", "80", "90") for d in marks):
                continue
            if len({r.venue for r in rows}) > 1:
                group = shared.get(bill.contract)
                if (not group or group["club"] != bill.club or group["count"] != len(rows)
                        or group["charged"] != bill.pay_count or bill.count != len(rows)
                        or any(r.row in self.roster.flags or r.previous_no or r.row in self.roster.upgraded
                               for r in rows)
                        or any(d.get("bound") not in (None, bill.contract) for d in marks)):
                    continue
            elif any(r.club != bill.club for r in rows) or any(d.get("bound") != bill.contract for d in marks):
                continue
            # 有些账单设备数包含免赠，有些只列收费设备。两种都必须核齐全部非免赠桌。
            charged = sum(d["fee"] != "50" for d in marks)
            if charged != bill.pay_count:
                continue
            if bill.count in (charged, len(rows)):
                result[bill.id] = rows
                continue

            # 保留账单原始设备数。超出绑定的每一台都必须能还原为这份合同已解绑的退单桌。
            removed = retired.get(bill.contract)
            if not removed or charged != len(rows) or bill.count != charged + len(removed):
                continue
            prior = index.by_contract.get(bill.contract, ())
            extra = [r for r in prior if r.no.upper() not in numbers]
            if (len(prior) == bill.count and len(extra) == len(removed)
                    and all(r.club == bill.club and r.venue == rows[0].venue and r.row not in self.roster.flags
                            and not r.previous_no and r.row not in self.roster.upgraded for r in prior)
                    and all(len(index.by_no[r.no.upper()]) == 1
                            and removed.get(r.no.upper(), {}).get("id") == text(self.device(r).get("id"))
                            for r in extra)):
                result[bill.id] = rows
        return result

    def _quantity_reason(self, month, bill, kind, rows, *, gifts=0):
        """解释台数差异，不按买断和免赠台数反推本期收费桌号。"""
        if not gifts:
            error = bill.allocation_error(len(rows))
        elif bill.pay_count is None or bill.pay_count < 0:
            error = "含免赠桌，账单收费台数缺失或无效"
        else:
            error = f"候选 {len(rows)} 台，免赠 {gifts} 台，账单收费 {bill.pay_count} 台，需核对归属"
        if not error or month < CUTOVER or kind not in ("club", "club_changed", "contract"):
            return error
        review = self.ledger.contract_review(month, bill)
        if not review.found or review.numbers:
            return error

        # 同球房或历史台账只能提供候选范围，合同设备数和账单收费数各取自己的来源。
        binding = "本期未绑定球桌" if review.numbers == () else "本期绑定情况不明"
        source = "台账候选" if kind == "contract" else "同球房候选"
        lines = [f"已查到合同，{binding}，需核对收费归属。",
                 f"{source} {len(rows)} 台，合同设备数{_device_count_text(review.equipment_count)}，"
                 f"账单收费设备数{_device_count_text(bill.pay_count)}。"]
        buyouts = sum(status(r.history.get(HISTORY[-1])) == "买断" for r in rows)
        notes = [f"历史买断 {buyouts} 台"] if buyouts else []
        if gifts:
            notes.append(f"本期免赠 {gifts} 台")
        if notes:
            lines.append("候选球桌中，" + "，".join(notes) + "。")
        return "\n".join(lines)

    def _unbound_reason(self, month, bill, claims):
        """没有可分配的桌台时，单独列出同球房仍绑试用合同的设备。"""
        review = self.ledger.contract_review(month, bill)
        if not review.found:
            return "未找到可唯一对应的合同档案和同球房空闲桌台，需核对归属。"
        if review.numbers is None:
            return "已查到合同，本期绑定情况不明，需核对收费归属。"
        counts = (f"合同设备数{_device_count_text(review.equipment_count)}，"
                  f"账单收费设备数{_device_count_text(bill.pay_count)}，实际绑定 0 台。")
        reason = f"已查到合同，本期未绑定球桌，同球房没有可匹配的空闲桌台。\n{counts}"
        start, club = self._formal_starts.get(bill.contract, ("", ""))
        if (not start or start[:7] > month or not club or club != bill.club or bill.trial is True
                or (club, bill.contract) in self._trial_codes or bill.refund or not bill.allocation_limit):
            return reason

        # 过期或解绑后还会保留试用历史。只提示本期确有试用绑定且未被其他账单占用的桌台。
        tables = self.ledger.bridge_by_month[month]
        candidates = []
        for row in self.current:
            if row.club != club or claims[row.row] or self.is_gift(row, month):
                continue
            trial = self.trial_contract(row, month)
            if not trial or row.no.upper() not in tables.get(trial["code"], ()):
                continue
            self.trial_reviews[row.row, month].append(bill)
            candidates.append((row.no, trial["code"]))
        if not candidates:
            return reason
        note = f"同球房有 {len(candidates)} 台仍绑定试用合同"
        if len(candidates) == 1:
            no, code = candidates[0]
            note = f"同球房有 1 台仍为试用，桌号 {no}，试用合同 {code}"
        return f"正式合同未绑定球桌，疑似试用转正后未更新绑定，需核对。\n{counts}\n{note}。"

    def _conflict_reason(self, bill, kind, rows, claims, numbers, month, *, complete=False):
        # 旧缓存可能有重叠归属，或一笔账单指向的桌台只有部分还在表中。
        from core.payment_roster import row_label
        shared = [row_label(r.row) for r in rows if claims[r.row] > 1]
        # 原人工归属只说明这笔账曾对应哪些桌，不能消除接口新返回的支付或身份矛盾。
        if bill.issue:
            return bill.issue
        if kind == "manual":
            if not rows or len(rows) != len(self.ledger.manual_links[bill.id]):
                old = self.ledger.table_meta.get("invalid_manual", {}).get(bill.id, [])
                if old:
                    names = "、".join(d["no"] or row_label(d["row"]) for d in old)
                    return f"原人工归属 {names}，桌台已变更，当前绑定待核对"
                return "原人工归属的桌台已变更或无法唯一对应"
            if shared:
                return f"{'、'.join(shared)}存在重复的人工归属记录"
            if month >= CUTOVER and (
                    (bill.club and any(r.club and bill.club != r.club for r in rows))
                    or (bill.no and any(r.no.upper() != bill.no.upper() for r in rows))):
                return "账单指定的球房或桌号与原人工归属不符"
            if len(rows) > bill.allocation_limit:
                return f"原人工归属 {len(rows)} 桌，超过本期可收费台数"
            return bill.allocation_error(len(rows), manual=True)

        if kind == "site_conflict":
            return "原桌台与当月合同绑定的球房或场地不一致"
        if kind == "history_conflict":
            return "补缴账单的合同号和桌号与历史台账不符"
        # 完整绑定已逐桌核过收费数、免赠和退单。其余匹配仍须与原账单台数一致。
        if rows and not complete:
            error = self._quantity_reason(month, bill, kind, rows)
            if error:
                return error
        historical = month < CUTOVER
        if historical:
            if not rows:
                return "补缴账单未找到对应的历史合同或桌号"
            if (not bill.club or any(r.club != bill.club or not r.venue for r in rows)
                    or len({r.venue for r in rows}) != 1):
                return "补缴账单与历史球房或场地无法唯一对应"
        if kind == "bridge_conflict":
            return f"合同绑定 {len(numbers)} 台，账单设备 {bill.count} 台，无法唯一对应同一场地"
        # 已核实的合同要逐台核对当月绑定。换机、换场或绑定缺失时不能靠球房总数归属。
        rule = self.ledger.billing_starts.get(bill.contract)
        if rule and not historical and rows:
            tables = self.ledger.bridge_by_month.get(month, {})
            bound = set(numbers)
            if (bill.club != rule.club or len(rows) != len(rule.devices) or bound != set(rule.devices.values())
                    or any(self._starts.get(r.row) is not rule for r in rows)
                    or any(not bound.isdisjoint(nos) for code, nos in tables.items() if code != bill.contract)):
                return "合同绑定与已确认的起收设备不符"
        # 换版后同桌号可能指向旧合同，只按账期保存的绑定核对，不能拿最新资料改写旧账。
        if not historical and kind in ("contract", "bridge"):
            for row in rows:
                if row.row not in self.roster.upgraded:
                    continue
                if month < text(self.device(row).get("createTime"))[:7]:
                    return "账期早于自动版建档月份"
                tables = self.ledger.bridge_by_month.get(month, {})
                if row.code != bill.contract or any(row.no.upper() in nos for code, nos in tables.items()
                                                    if code != bill.contract):
                    return "换版后设备绑定的合同与台账编号不符"
        # 补齐场地或识别换版都不能代替账单核对。
        if not historical and any(r.previous_no or r.row in self.roster.filled or r.row in self.roster.upgraded
                                  for r in rows):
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
            if bill.contract in self._removed_by_contract:
                return "合同对应的历史桌台不在当前清单或场地不符"
            if bill.no:
                return f"账单指定的桌号 {bill.no} 无法唯一对应空闲桌台"
            if not bill.contract:
                return "接口账单未提供合同号"
            return self._unbound_reason(month, bill, claims)
        repeats = self.history_repeats if historical else self.repeats
        if any(repeats[r.no.upper()] > 1 for r in rows):
            return "桌号重复"
        if shared:
            return f"{'、'.join(shared)}匹配到多笔账单"
        return ""

    def _build_table_fields(self, meta, shared_periods):
        """预计算安装、合同和退单信息，找出可以按账期判断合同绑定的桌台。"""
        meta = meta if isinstance(meta, dict) else {}
        contracts = {str(k): v for k, v in (meta.get("contracts") or {}).items() if isinstance(v, dict)}
        by_contract_no = {}
        for info in contracts.values():
            cno = text(info.get("contractNo"))
            if cno:
                by_contract_no[cno] = info if cno not in by_contract_no else None

        # 只有编号唯一的正式合同能用于催款。旧快照缺少档案时，索引为空。
        self._formal_starts = {code: (_formal_start(info), text(info.get("clubName")))
                               for code, info in by_contract_no.items() if info}
        self._trial_codes = {(text(t.get("clubName")), text(t.get("contractNo")))
                             for t in (meta.get("trial_contracts") or {}).values()}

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
        unbound = []
        self._cancelled = {}
        cancellations = meta.get("cancellation_periods", {})
        for r in self.all_rows:
            device = self.device(r)
            cands = cancel_by_no.get(r.no.strip().upper(), [])
            if len(cands) > 1:
                narrowed = [c for c in cands if c.get("roomCode") and c["roomCode"] == r.venue]
                if not narrowed:
                    narrowed = [c for c in cands if club_hit(text(c.get("roomName")), r.club)]
                cands = narrowed or cands
            cancel_date = text(cands[0]["cancelOrderDate"]) if cands else ""
            if self.roster.devices:
                cancel_date = text(device.get("cancelOrderDate"))
            terms = cancellations.get(text(device.get("id")))
            if terms:
                self._cancelled[r.row] = terms
            elif not self.roster.devices and cancel_date and len(cands) == 1 and self.repeats[r.no.upper()] == 1:
                source = cands[0]
                if text(source.get("roomName")) == r.club and text(source.get("roomCode")) == r.venue:
                    try:
                        self._cancelled[r.row] = {date.fromisoformat(cancel_date[:10]).isoformat(): ""}
                    except ValueError:
                        pass

            rentals = eq_by_no.get(r.no.strip().upper(), [])
            pool = rentals
            if self.roster.devices:
                unique = device and r.row not in self.roster.replaced and self.roster.flags.get(r.row) != "重复桌号"
                pool = [e for e in pool if unique and text(e.get("clubName")) == r.club]
                # 分店的租赁设备登记在签约球房名下。只展示仍绑定同一合同、同一设备的档案。
                if unique and not pool and len(rentals) == 1:
                    rental = rentals[0]
                    code = text(rental.get("contractNo"))
                    for month, groups in shared_periods.items():
                        group = groups.get(code)
                        if (group and group["cid"] == text(rental.get("contractId"))
                                and group["club"] == text(rental.get("clubName"))
                                and r.no.upper() in self.ledger.bridge_by_month.get(month, {}).get(code, ())
                                and self.ledger._fee(r, self.roster, month)):
                            pool = rentals
                            break
            exact = [e for e in pool if club_hit(text(e.get("clubName")), r.club)]
            chosen_pool = exact or pool
            eq = (sorted(chosen_pool, key=lambda e: (text(e.get("createTime")), int(e.get("id") or 0)),
                         reverse=True)[0] if chosen_pool else None)
            cid = eq.get("contractId") if eq else None
            info = contracts.get(str(cid)) if cid is not None else None
            contract_no = (text((info or {}).get("contractNo")) or text(eq.get("contractNo"))) if eq else ""
            contract_start = text((info or {}).get("startTime"))
            # 台账编号只供账单核对。设备未绑合同时，不能用历史编号补成当前设备绑定。
            if contract_no and not contract_start and by_contract_no.get(contract_no):
                contract_start = text(by_contract_no[contract_no].get("startTime"))
            trial = self.trial_contract(r, self._latest_month)
            if trial:
                contract_no, contract_start = trial["code"], trial["start"]

            # 租赁设备同号、缺档或只返回合同 ID 时仍需核对。后续新签合同只影响起租月及以后。
            if (r.is_new_or_renumbered and r.row not in self.roster.flags and r.row not in self._starts
                    and text(device.get("status")) == "0" and eq and len(rentals) == 1):
                if not text(cid) and not contract_no:
                    unbound.append((r, ""))
                elif contract_no and re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", contract_start[:7]):
                    unbound.append((r, contract_start[:7]))

            result[r.row] = {
                "install_time": (text(eq.get("installTime")) if eq else "") or text(device.get("createTime")),
                "contract_start": contract_start,
                "contract_no": contract_no,
                "cancel_date": cancel_date,
            }
        return result, unbound

    def table_fields(self, row):
        """返回该桌预计算好的安装/合同/退单附加字段字典（空值给空字符串）。"""
        return self.table_fields_cache.get(row.row, {
            "install_time": "", "contract_start": "", "contract_no": "", "cancel_date": ""})

    def _unbound_installations(self, candidates):
        """排除本期仍有合同或待核账单的新增桌和改号桌。"""
        if not candidates:
            return set()

        # 仍有未分配的生效合同或当月绑定记录时，不能凭当前设备的空合同号排除旧账。
        contracts = [c for c in (self.ledger.table_meta.get("contracts") or {}).values()
                     if isinstance(c, dict) and c.get("contractState") == "EFFECTIVE"]
        result = set()
        for month in self.ledger.snapshots:
            tables = self.ledger.bridge_by_month.get(month, {})
            reserved = {no for numbers in tables.values() for no in numbers}
            pending = {text(c.get("clubName")) for c in contracts if text(c.get("startTime"))[:7] <= month
                       and not tables.get(text(c.get("contractNo")))}
            # 异常账单可能没有候选桌，按指定桌号或球房保留待核。
            for bill in self.unmatched.get(month, ()):
                if bill.no:
                    reserved.add(bill.no.upper())
                else:
                    pending.add(bill.club)
            result.update((r.row, month) for r, start in candidates
                          if (not start or month < start) and r.no.upper() not in reserved and r.club not in pending
                          and self.table_fields(r)["install_time"][:7] <= month)
        return result

    def cancellation_date(self, row, month):
        """返回覆盖本账期的退单日期，历史预填月份仍保留表格原值。"""
        if month < CUTOVER or row.row not in self._cancelled:
            return ""
        return max((day for day, until in self._cancelled[row.row].items()
                    if day[:7] <= month and (not until or month < until)), default="")

    def payment(self, row, month):
        if month < self.billing_start(row):
            return "/"
        if month >= CUTOVER and self.roster.devices and row.row not in self.roster.devices:
            return "/"
        if (row.row, month) in self.ambiguous:
            return "待核对"
        if (row.row, month) in self.gifts:
            return "免赠"
        bill = self.matches.get((row.row, month))
        # 退单后已缓存的未付单不再形成欠款，保留实付、退款和待核记录供追溯。
        if (not bill or bill.payment == "未付") and self.cancellation_date(row, month):
            return "退单"
        trial = self.trial_contract(row, month)
        if trial and (not bill or bill.payment in ("未付", "已付")):
            return "试用"
        if bill:
            return bill.payment
        if month < CUTOVER:
            return self.history_edit(row, month) or status(row.history.get(month))
        device = self.device(row)
        # 仅清单中新增的设备，安装前没有对应账单的月份不参与核对。
        if row.row < 0 and month < text(device.get("createTime"))[:7]:
            return "/"
        cancelled = text(device.get("cancelOrderDate"))[:7]
        if (row.row, month) in self._retired:
            return "退单"
        # 手动版可能只有退单标识。换版前的账期不倒推退单日期，明确账单仍优先。
        if row.row in self.roster.replaced and not cancelled:
            auto = self.roster.devices[self.roster.replaced[row.row]]
            if text(auto.get("createTime"))[:7] <= month:
                return "退单"
        synced_trial = row.row in self._trials and month in self.ledger.snapshots
        if synced_trial and self._trial_removed(row, month):
            return "退单"
        if (row.row, month) in self._missing_bills:
            return "未出账"
        if synced_trial and any(e["until"] and e["until"] <= month for e in self._trials[row.row]):
            return "待核对"
        if row.is_new_or_renumbered and month in self.ledger.snapshots:
            return "无合同" if (row.row, month) in self._without_contract else "待核对"
        if row.row in self.roster.upgraded:
            if month < text(device.get("createTime"))[:7]:
                return "/"
            fields = self.table_fields(row)
            if (row.mode == "试用" and month in self.ledger.snapshots
                    and fields["contract_no"] == row.code and fields["install_time"]
                    and fields["install_time"][:7] <= month < fields["contract_start"][:7]):
                return "试用"
        end = self._carry_end.get(row.row)
        if (row.row not in self._starts and row.row not in self.roster.filled and row.row not in self.roster.renamed
                and (end is None or month < end)):
            prior = status(row.history.get(HISTORY[-1]))
            if prior in ("买断", "退单", "免赠"):
                return prior
        return "无合同" if month in self.ledger.snapshots else "待同步"

    def trial(self, row):
        # 历史付款仍保留，已拆除或已从当前清单移出的桌台无须再核对试用状态。
        device = self.device(row)
        if self.roster.devices and (not device or text(device.get("status")) == "2"):
            return False
        if row.row in self.roster.replaced:
            return False
        latest = self.trial_flags.get(row.row)
        if (not latest or self._latest_fee_month >= latest[0]) and self.is_gift(row, self._latest_fee_month):
            return False
        if row.row in self._trials:
            if self.trial_contract(row, self._latest_month):
                return True
            if not latest or latest[0] < self._latest_month:
                return False
        return self.trial_flags.get(row.row, ("表格", row.row not in self._starts and row.mode == "试用"))[1]

    def trial_source(self, row):
        if self.trial_contract(row, self._latest_month):
            return "试用合同"
        flag = self.trial_flags.get(row.row)
        return flag[0] + " 账单" if flag else "表格收费模式"

    def eligible(self, row, month):
        if (row.row, month) in self.reminder_blocks or self.payment(row, month) != "未付":
            return False

        # 按该账期的编号核实正式合同，不能拿桌台后来换签的合同替代。
        historical = month < CUTOVER
        bill = self.matches.get((row.row, month))
        if not historical and not bill:
            return False
        code = row.code if historical else bill.contract
        start, club = self._formal_starts.get(code, ("", ""))
        if not start or start[:7] > month or start > date.today().isoformat():
            return False
        if (club and club != row.club) or (row.club, code) in self._trial_codes:
            return False

        if historical:
            return (bool(row.club and row.venue)
                    and len(self.history_rooms[row.venue]) == 1
                    and self.history_repeats[row.no.upper()] == 1
                    and row.state == "生效中" and row.mode in RENT)
        # 归属时已核对收费数。催款只收人工确认或合同、球房和场地均能核实的桌台。
        if (text(self.device(row).get("status")) == "2" or self.trial_contract(row, month)
                or "拆除" in (row.state, row.kind, row.mode, status(row.history.get(HISTORY[-1])))):
            return False
        manual = (row.row, month) in self.manual_matched
        if not (row.club and row.venue) or self.repeats[row.no.upper()] > 1:
            return False
        if not manual and (len(self.rooms[row.venue]) != 1 or (row.row, month) not in self.strict_matched):
            return False
        return bill.trial is False and bill.positive

    def groups(self, month, keyword="", owner="", mode="", *, pay_state="", channel=""):
        term = keyword.strip().casefold()

        # 分店的台账编号可能为空。按合同查找时也要带上该月的收费桌和免赠桌。
        def matches_term(row):
            fields = (row.club, row.no, row.previous_no, row.venue, row.code)
            if month >= CUTOVER:
                key = row.row, month
                bill = self.matches.get(key) or self.gifts.get(key)
                fields += (row.moved_from, self.table_fields(row)["contract_no"], bill.contract if bill else "")
            return any(term in value.casefold() for value in fields)

        rows = [r for r in self.rows_for(month) if (not owner or r.owner == owner)
                and (not mode or self.charge_mode(r, month) == mode)
                and (not pay_state or self.payment(r, month) == pay_state)
                and (not channel or (self.matches.get((r.row, month)) is not None
                                     and self.matches[r.row, month].channel_text == channel))
                and (not term or matches_term(r))]
        unpaid = [r for r in rows if self.payment(r, month) == "未付"]
        rooms = defaultdict(list)
        for row in unpaid:
            if self.eligible(row, month):
                rooms[row.venue].append(row)
        trials = [r for r in rows if month >= self.billing_start(r) and self.trial(r) and self.paid[r.row]]
        return rows, unpaid, sorted(rooms.values(), key=lambda a: (-len(a), a[0].club)), trials
