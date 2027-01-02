"""按接口账期交叉核对合同、租赁绑定、球桌清单和账单。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date

from core.payment_ledger import CUTOVER, confirmed_contracts, is_test_text, text


@dataclass(frozen=True)
class ContractIssue:
    month: str
    club: str
    contract: str
    kind: str
    level: str
    reason: str
    equipment_count: int | None = None
    pay_count: int | None = None
    bound_count: int | None = None
    bill_count: int | None = None
    bill_pay_count: int | None = None
    tables: tuple[str, ...] = ()
    bill_ids: tuple[str, ...] = ()
    row_numbers: tuple[int, ...] = ()
    missing_bill: bool = False
    name_only: bool = False


def _count(raw):
    value = text(raw)
    return int(value) if value.isdecimal() else None


def _month(raw):
    try:
        return date.fromisoformat(text(raw)[:10]).isoformat()[:7]
    except ValueError:
        return ""


@dataclass(eq=False)
class _Contract:
    club: str
    code: str
    kind: str
    info: dict = field(default_factory=dict)
    bound: set = field(default_factory=set)
    claimed: set = field(default_factory=set)
    bills: list = field(default_factory=list)
    reasons: dict = field(default_factory=dict)
    name_desks: set = field(default_factory=set)

    def __post_init__(self):
        self.start = _month(self.info.get("startTime"))
        self.end = _month(self.info.get("endTime"))

    def note(self, reason, level="严重"):
        self.reasons[reason] = level

    def matches_trial(self, trial):
        # 补查设备合同时可能取回试用档案。正式列表的空收费数在试用列表里会省略。
        if not self.club or not self.start or not self.end or _count(self.info.get("equipmentNum")) is None:
            return False
        if text(self.info.get("payNum")) or text(trial.get("payNum")):
            return False
        return all(text(self.info.get(k)) == text(trial.get(k)) for k in self.info.keys() | trial.keys())

    def effective(self, month):
        return bool(self.start) and self.info.get("contractState") == "EFFECTIVE" and self.in_period(month)

    def in_period(self, month):
        if self.start > month or self.end and month > self.end:
            return False
        state = self.info.get("contractState")
        return state in (None, "", "EFFECTIVE") or state == "EXPIRED" and bool(self.end)

    def overlaps(self, other):
        # 同月内可能先结束旧合同再起租，只有起止日期明确时才排除重叠。
        return not ((self.end and other.start and text(self.info["endTime"])[:10] < text(other.info["startTime"])[:10])
                    or (other.end and self.start and text(other.info["endTime"])[:10] < text(self.info["startTime"])[:10]))


class _Audit:
    def __init__(self, model, month, meta):
        self.model = model
        self.month = month
        self.today = date.today().isoformat()
        self.meta = meta
        self.groups = {}
        self.deleted = set()
        self.shared = model.shared_periods.get(month, {})
        self.retired = model.retired_periods.get(month, {})
        self.by_no = defaultdict(list)
        self.active = Counter()
        self.active_tables = defaultdict(set)
        self.uncertain = set()
        self.devices = defaultdict(list)
        self.known_roster = bool(meta.get("roster")) and not meta.get("roster_warning")
        self.has_bindings = isinstance(meta.get("equipments"), (list, tuple))
        self.converted = defaultdict(set)
        self.unavailable = set()

        # 清单中的旧手动版不会参与新版合同。换机后即使桌号相同，也不能拦住新设备的催款。
        replaced = {text(model.roster.devices[n]["id"]) for n in model.roster.replaced}
        duplicated = defaultdict(list)
        if self.known_roster:
            for d in meta["roster"]:
                no, club = text(d.get("name")).upper(), text(d.get("roomName"))
                if not no or text(d.get("id")) in replaced:
                    continue
                self.devices[no].append(d)
                if text(d.get("status")) == "0" and _month(d.get("createTime")) <= month:
                    self.active[club] += 1
                    self.active_tables[club].add(no)
                    if d.get("duplicate_group"):
                        duplicated[d["duplicate_group"]].append(no)
                elif text(d.get("status")) == "2":
                    cancelled = _month(d.get("cancelOrderDate"))
                    if cancelled and cancelled <= month:
                        self.active.setdefault(club, 0)
                    else:
                        self.uncertain.add(club)
                else:
                    self.uncertain.add(club)
        self.duplicate_desks = {no: numbers for numbers in duplicated.values() if len(numbers) > 1
                                for no in numbers}
        for row in model.current:
            if row.row not in model.roster.replaced:
                self.by_no[row.no.upper()].append(row)

        # 已出账的合同仍要核对重号，跨月补缴也算当期账单。
        self.bills = [b for b in model.ledger.bills_for(month) if b.contract and not is_test_text(b.contract, b.club)]
        self.billed = {(b.club, b.contract) for b in self.bills}
        self.formal = self._contracts("contracts", "正式")
        self.trials = self._contracts("trial_contracts", "试用")
        for record in model.ledger.table_meta.get("trial_bindings", ()):
            if record.get("until") and record["until"] <= month:
                self.converted[record["club"], record["code"]].add(record["no"].upper())

    def _contracts(self, field_name, kind):
        result = {}
        for cid, info in (self.meta.get(field_name) or {}).items():
            if not isinstance(info, dict):
                continue
            cid = text(cid)
            code, club = text(info.get("contractNo")), text(info.get("clubName"))
            if not code or is_test_text(club, code):
                continue
            key = club, code
            if text(info.get("delFlag")) == "2":
                self.deleted.add(key)
                continue
            group = self.groups.get(key)
            if group is None:
                group = self.groups[key] = _Contract(club, code, kind, info)
            elif (kind == "试用" and group.kind == "正式" and key not in self.billed and not group.reasons
                  and cid and self.formal.get(cid) is group and group.matches_trial(info)):
                # 两个接口的 ID 都指向同一份试用档案，设备只填 contractId 时仍能找到它。
                group.kind = "试用"
            else:
                group.note("同球房存在重复合同编号，需核对合同 ID")
            result[cid] = group
        return result

    def _group(self, club, code):
        key = club, code
        if key not in self.groups:
            self.groups[key] = _Contract(club, code, "设备")
        return self.groups[key]

    def _rental(self, eq, club, no):
        code = text(eq.get("contractNo"))
        formal = self.formal.get(text(eq.get("contractId")))
        trial = self.trials.get(text(eq.get("trialContractId")))
        trial_no = text(eq.get("trialContractNo"))
        if trial and trial_no and trial_no != trial.code:
            trial.note(f"{no} 的试用合同 ID 对应 {trial.code}，设备记录却为 {trial_no}")
        trial = trial or self.groups.get((club, trial_no))
        direct = self.groups.get((club, code))
        if direct and direct.kind == "试用":
            return direct
        if (formal and formal.club and club and formal.club != club and code in ("", formal.code)
                and formal.code not in self.shared):
            formal.note(f"{no} 租赁设备登记在{club}，合同 ID 对应{formal.club}")
            return formal
        if formal and code and code != formal.code and formal.in_period(self.month):
            message = f"{no} 的合同 ID 对应 {formal.code}，设备记录却为 {code}"
            self._group(club, code).note(message)
            formal.note(message)
            formal.claimed.add(no)
        # 租赁记录可能漏填球房。合同 ID 和编号一致时沿用档案球房，不能凭空多出一份未绑合同。
        if formal and not club and code == formal.code:
            club = formal.club
        target = self._group(club, code) if code else formal
        if trial and target and target.kind == "正式" and target.effective(self.month):
            self.converted[trial.club, trial.code].add(no)
        if trial and target and not target.in_period(self.month):
            return trial
        return target or trial

    def collect(self):
        # 只取账单明确指定或算法实际分配的桌号。同球房候选不代表该合同占用了整家店。
        rows = {r.row: r for r in self.model.current}
        used = defaultdict(set)
        for matches in (self.model.matches, self.model.gifts):
            for (number, period), bill in matches.items():
                if period == self.month and number in rows:
                    used[bill.id].add(rows[number].no.upper())
        self.gift_counts = Counter(bill.id for (_, period), bill in self.model.gifts.items() if period == self.month)
        self.suggested = defaultdict(set)
        for (number, period), bills in self.model.trial_reviews.items():
            if period == self.month and number in rows:
                for bill in bills:
                    self.suggested[bill.id].add(rows[number].no.upper())
        charged = defaultdict(set)
        for bill in self.bills:
            group = self._group(bill.club, bill.contract)
            group.bills.append(bill)
            if not group.info and (bill.club, bill.contract) in self.deleted and bill.payment == "未付":
                group.note("未付账单对应的合同已删除，请核对收费依据")
            if bill.no:
                used[bill.id].add(bill.no.upper())
            group.claimed.update(used[bill.id])
            for no in used[bill.id]:
                charged[no].add(group)

        # 租赁表按原始记录核对。先按桌号去重再统计会掩盖同桌多条绑定。
        owners = defaultdict(list)
        installed = {}
        for eq in self.meta.get("equipments") or ():
            no, club = text(eq.get("tableNo")).upper(), text(eq.get("clubName"))
            if not no or is_test_text(club, eq.get("contractNo")) or text(eq.get("delFlag")) == "2":
                continue
            group = self._rental(eq, club, no)
            if group:
                group.bound.add(no)
                if not group.in_period(self.month):
                    continue
            owners[no].append(group)
            installed[no] = max(installed.get(no, ""), _month(eq.get("installTime")))
        for no in sorted(owners.keys() | charged.keys() | self.duplicate_desks.keys()):
            self._desk(no, owners[no], charged[no], installed.get(no, ""))

    def _desk(self, no, rentals, billed, installed):
        owners = {g for g in rentals if g and no not in self.converted.get((g.club, g.code), ())}
        groups = owners | billed
        # 先核实这几张桌在同一账期均已安装。单纯改号、退单后换桌不用暂停新桌。
        if no in self.duplicate_desks:
            numbers = self.duplicate_desks[no]
            if not groups:
                groups = {self._group(text(d.get("roomName")), "") for d in self.devices[no]}
            for group in groups:
                group.claimed.add(no)
                group.note(f"在用桌号 {'、'.join(sorted(numbers))} 的设备编码重复，请核对实际设备")
        overlap = {g for g in owners if any(g is not other and g.overlaps(other) for other in owners)}
        if overlap:
            codes = "、".join(sorted(g.code for g in overlap))
            for group in overlap:
                group.note(f"{no} 同时绑定多份合同 {codes}")
        elif len(rentals) > 1 and len(set(rentals)) == 1:
            if not groups:
                club = text(self.devices[no][0].get("roomName")) if self.devices[no] else ""
                groups = {self._group(club, "")}
            for group in groups:
                group.claimed.add(no)
                group.note(f"{no} 有 {len(rentals)} 条重复租赁记录")
        for group in billed - owners:
            binding = [g for g in owners if g.overlaps(group)]
            same = {g.club for g in binding if g.code == group.code}
            if same:
                names = "、".join(sorted(same))
                group.note(f"{no} 账单球房为{group.club}，同号合同绑定在{names}")
            elif binding:
                codes = "、".join(sorted(g.code for g in binding))
                group.note(f"{no} 账单合同为 {group.code}，设备绑定 {codes}")

        # 退单已解绑的桌不在本期收费范围。未注明退单日期时不向历史账期倒推。
        devices = self.devices[no]
        device = devices[0] if len(devices) == 1 else {}
        installed = max(installed, _month(device.get("createTime")))
        cancelled = _month(device.get("cancelOrderDate")) if text(device.get("status")) == "2" else ""
        if installed > self.month or text(device.get("status")) == "2" and (not cancelled or cancelled <= self.month):
            self.unavailable.add(no)
        for group in groups:
            if group.bills and installed > self.month:
                group.note(f"{no} 在 {installed} 安装，晚于账单月份")
            if cancelled and cancelled <= self.month and no not in self.retired.get(group.code, {}):
                group.note(f"{no} 在 {cancelled} 退单，本月仍有绑定或账单", "严重" if group.bills else "核对")
            if (group.code not in self.shared and group.club and text(device.get("roomName"))
                    and text(device["roomName"]) != group.club):
                group.name_desks.add(no)
                group.note(f"{no} 清单球房为{device['roomName']}，合同球房为{group.club}")

    def _same_history_desk(self, row):
        # 只认原表的唯一桌号，不能用改号或接口补齐后的记录证明归属。
        no = row.no.upper()
        if (row.is_new_or_renumbered or self.model.history_repeats[no] != 1 or not row.venue
                or no in self.unavailable or len(self.devices[no]) != 1):
            return False
        device = self.devices[no][0]
        return (text(device.get("status")) == "0" and text(device.get("roomName")) == row.club
                and text(device.get("roomCode")) == row.venue)

    def _verified_name_differences(self):
        # 整份合同只能对应一家球房。跨店重号或只有部分桌名称不同，仍按原级别核对。
        codes = Counter(g.code for g in self.groups.values())
        candidates = {g.code: g for g in self.groups.values() if g.name_desks and g.name_desks == g.bound
                      and codes[g.code] == 1 and g.effective(self.month)}
        if not candidates:
            return
        history = defaultdict(list)
        for row in self.model.ledger.bindings:
            if row.code in candidates:
                history[row.code].append(row)

        # 租赁记录、合同档案和原表的桌号集合必须完全一致，不能只比台数。
        for kind in ("正式", "试用"):
            tables = {code: g.bound for code, g in candidates.items() if g.kind == kind}
            for code, _, _, _ in confirmed_contracts(self.meta, self.month, tables, trial=kind == "试用"):
                rows = history[code]
                if ({r.no.upper() for r in rows} == tables[code] and len({(r.club, r.venue) for r in rows}) == 1
                        and all(self._same_history_desk(r) for r in rows)):
                    yield candidates[code]

    def _rows(self, group, numbers):
        for no in sorted(numbers):
            if len(self.by_no[no]) != 1:
                continue
            row = self.by_no[no][0]
            if group.club and group.club != row.club and group.code not in self.shared:
                continue
            devices = self.devices[no]
            if devices and not any(text(d.get("id")) == text(self.model.device(row).get("id")) for d in devices):
                continue
            yield row

    def _capacity(self, group, count, bound, level, verified_gifts):
        # 每份合同单独核对。转正可能沿用同一批设备，试用与正式约定数不能相加。
        club, code = group.club, group.code
        converted = self.converted.get((club, code), set()) if group.kind == "试用" else set()
        known = club in self.active and club not in self.uncertain and code not in self.shared
        if count is not None:
            parts = [f"合同约定 {count} 台"]
            if known and count > self.active[club] and not converted:
                parts.append(f"同球房在用仅 {self.active[club]} 台")
            if bound and bound not in (count, count + verified_gifts) and len(group.bound | converted) != count:
                parts.append(f"实际绑定 {bound} 台")
            if len(parts) > 1:
                group.note("，".join(parts), level)
        if group.kind == "试用" and bound == 0 and group.effective(self.month):
            group.note("生效试用合同未绑定球桌", "核对")
        if group.kind != "正式" or bound is None:
            return
        if not bound and group.in_period(self.month):
            reason = "正式合同未绑定球桌"
            candidates = {no for b in group.bills for no in self.suggested.get(b.id, ())}
            if len(candidates) == 1:
                no, = candidates
                group.claimed.add(no)
                reason += f"，{no} 仍为试用，仅作转正候选"
            elif club in self.trial_clubs:
                reason += "，同球房仍有试用桌"
            if candidates or club in self.trial_clubs:
                reason += "，疑似转正后漏绑"
            group.note(reason, level)
        if (known and group.effective(self.month) and count and bound < count
                and self.totals[club] > max(count, self.active[club])):
            group.note(f"同球房生效正式合同合计 {self.totals[club]} 台，在用 {self.active[club]} 台", level)

    def _paid_single_desk(self, group, bill, rows):
        # 账单指定的桌号和转正候选也会进入 claimed。只有逐桌明细已经匹配的实付才算确认。
        if (not bill or bill.payment != "已付" or not bill.positive or bill.issue or bill.trial
                or bill.count != 1 or bill.pay_count != 1 or len(group.claimed) != 1 or len(rows) != 1):
            return False
        row, = rows
        key = row.row, self.month
        if (self.model.matches.get(key) != bill or key in self.model.ambiguous or key in self.model.reminder_blocks
                or self.model.trial_contract(row, self.month) or self.model.is_gift(row, self.month)
                or self.model.cancellation_date(row, self.month)):
            return False

        # 同期清单须能确认同场地唯一在用设备，换机、退单和重复桌号保留原级别。
        no = row.no.upper()
        devices = self.devices[no]
        return (len(devices) == 1 and no in self.active_tables[group.club] and no not in self.unavailable
                and row.row not in self.model.roster.flags and bool(row.venue)
                and row.venue == text(devices[0].get("roomCode")))

    def review(self, group):
        club, code = group.club, group.code
        bills = group.bills
        bill = bills[0] if len(bills) == 1 else None
        count = _count(group.info.get("equipmentNum"))
        pay = _count(group.info.get("payNum"))
        bound = len(group.bound) if self.has_bindings else None
        rule = self.model.ledger.billing_starts.get(code)
        if rule and rule.club == club and self.month < rule.month and all(b.payment == "未付" for b in bills):
            return None
        active = group.effective(self.month)
        trial = group.kind == "试用"
        if not bills and not group.reasons:
            if not active and not (trial and bound and group.in_period(self.month)):
                return None
            # 旧试用合同可能仍标生效，已转正的原桌不再欠这份试用绑定。
            if trial and not bound and (self.converted.get((club, code))
                                        or self.formal_only.get(club, "") >= text(group.info["startTime"])[:10]):
                return None

        level = "严重" if bills else "核对"
        if bills and group.start > self.month:
            group.note("账单早于合同起租月份")
        elif bills and group.end and group.end < self.month:
            group.note("账单晚于合同截止月份")
        if count is not None and pay is not None and pay > count:
            group.note(f"合同收费 {pay} 台，超过合同设备 {count} 台")

        # 收费数只在每台收费标记齐全时推算。账单设备数可只列收费桌，也可含已核实的解绑退单桌。
        marks = {no: text(self.devices[no][0].get("feeStatus")) for no in group.bound if len(self.devices[no]) == 1}
        complete = bound and len(marks) == bound and set(marks.values()) <= {"0", "40", "50", "80", "90"}
        charged = bound - sum(fee == "50" for fee in marks.values()) if complete else None

        # 有些合同设备数只列收费桌。只认可同笔账单已逐桌确认的免赠，其他异常照常核对。
        verified_gifts = 0
        if (bill and group.kind == "正式" and charged and count == pay == bill.pay_count == charged
                and group.claimed == group.bound and bill.count in (bound, charged)):
            verified_gifts = self.gift_counts[bill.id]
        self._capacity(group, count, bound, level, verified_gifts)
        facts = [("合同收费", pay), ("账单收费", bill.pay_count if bill else None),
                 ("绑定中非免赠", None if trial else charged)]
        if len({n for _, n in facts if n is not None}) > 1:
            group.note("，".join(f"{name} {n} 台" for name, n in facts if n is not None), level)
        if bill:
            expected = count if count is not None else bound
            retired = self.retired.get(code, {})
            if (expected and bill.count not in (expected, bound, charged)
                    and not (retired and bill.count == expected + len(retired))):
                group.note(f"账单设备 {bill.count} 台，与合同或绑定数量不符")

        # 预拉的未来月份尚未出账，季付或年付也不应直接记为欠费。
        missing = False
        check_bill = (active and not trial and bound and not bills and pay != 0 and charged != 0
                      and self.month <= self.today[:7] and text(group.info["startTime"])[:10] <= self.today
                      and "严重" not in group.reasons.values())
        if not check_bill and not group.reasons:
            return None
        tables = group.bound | group.claimed
        rows = list(self._rows(group, tables))
        if check_bill:
            # 买断桌不按月出账，同一合同里的其他桌仍要检查。
            available = {no for no in group.bound - self.unavailable if marks.get(no) != "60"}
            pending = [r for r in rows if r.no.upper() in available
                       and not self.model.is_gift(r, self.month)
                       and not self.model.cancellation_date(r, self.month)
                       and self.model.billing_start(r) <= self.month]
            if pending or (not rows and available):
                group.note("生效合同已绑定球桌，本月未查到账单，请核对出账周期", "提醒")
                missing = True
                rows = pending
        if not group.reasons:
            return None
        level = min(group.reasons.values(), key=("严重", "核对", "提醒").index)
        # 收费、重复绑定等检查全部完成后才调整级别，保留原始原因和催款限制。
        bill_matches = (not trial and bill is not None and not bill.issue and bill.count == count
                        and group.claimed == group.bound)
        name_only = (group in self.verified_names and len(group.reasons) == len(group.name_desks)
                     and (bill_matches or (trial and not bills)))
        reason = "。".join(group.reasons) + "。"
        if name_only:
            level = "核对"
        # 旧合同即使后来到期，只要覆盖付款账期，仍按该月的设备和实付记录核对。
        elif (group.kind == "正式" and group.in_period(self.month) and bound == 0 and count == pay == 1
              and len(group.reasons) == 1 and self._paid_single_desk(group, bill, rows)):
            level = "核对"
            reason = ("本期账单已付，正式合同尚未绑定球桌。\n"
                      f"合同设备 {count} 台，收费设备 {pay} 台，实际绑定 {bound} 台。")
        return ContractIssue(self.month, club, code, group.kind, level, reason,
                             count, pay, bound, bill.count if bill else None, bill.pay_count if bill else None,
                             tuple(sorted(tables)), tuple(sorted(b.id for b in bills)),
                             tuple(r.row for r in rows), missing, name_only)

    def results(self):
        self.collect()
        self.verified_names = set(self._verified_name_differences())
        self.trial_clubs = {g.club for g in self.groups.values() if g.kind == "试用" and g.bound}
        # 分店统一结算的合同不计入单店容量。超出总量只提示少绑的合同，其他已核实账单正常催收。
        self.totals = Counter()
        formal_tables = defaultdict(dict)
        for group in self.groups.values():
            if group.kind == "正式" and group.effective(self.month) and group.code not in self.shared:
                self.totals[group.club] += _count(group.info.get("equipmentNum")) or 0
                for no in group.bound:
                    formal_tables[group.club][no] = text(group.info["startTime"])[:10]
        self.formal_only = {club: min(starts.values()) for club, starts in formal_tables.items()
                            if self.active[club] == len(starts) and self.active_tables[club] == starts.keys()
                            and club not in self.uncertain}
        return [issue for g in self.groups.values() if (issue := self.review(g))]


def audit_contracts(model, month, meta) -> list[ContractIssue]:
    """只审查本期快照，不用后续换绑情况倒推未同步月份。"""
    if month < CUTOVER or month not in model.ledger.snapshots:
        return []
    return _Audit(model, month, meta).results()
