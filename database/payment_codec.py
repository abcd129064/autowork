"""在设备收款台账和 MySQL 明细行之间转换，不建立数据库连接。"""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger, _BillingStart, _decimal


# 顺序按外键依赖排列，写入时先建主记录，删除时倒序处理。
TABLE_COLUMNS = {
    "payment_bindings": (
        "binding_row", "club_name", "venue_code", "table_no", "ledger_code", "sales_owner",
        "charge_mode", "ledger_state", "billing_kind", "previous_no", "moved_from",
        "renamed_device_id", "remark",
    ),
    "payment_history": ("binding_row", "bill_month", "raw_status"),
    "payment_months": ("bill_month", "has_snapshot", "has_bridge", "synced_at"),
    "payment_bills": (
        "bill_month", "bill_source", "bill_id", "sort_order", "contract_no", "club_name",
        "table_no", "equipment_count", "pay_count", "payment_state", "is_trial", "payable",
        "order_id", "is_refund", "issue", "channel", "order_no", "order_original", "order_price",
        "rent", "total_rent", "bill_price", "discount_amount", "bill_payable", "raw_amounts",
    ),
    "payment_contract_tables": ("bill_month", "contract_no", "table_no"),
    "payment_manual_links": ("bill_id", "bill_month"),
    "payment_manual_desks": ("bill_id", "bill_month", "binding_row", "device_id"),
    "payment_billing_starts": (
        "device_id", "contract_no", "club_name", "venue_code", "table_no", "start_month",
    ),
}
PRIMARY_KEYS = {
    "payment_bindings": ("binding_row",),
    "payment_history": ("binding_row", "bill_month"),
    "payment_months": ("bill_month",),
    "payment_bills": ("bill_month", "bill_source", "bill_id"),
    "payment_contract_tables": ("bill_month", "contract_no", "table_no"),
    "payment_manual_links": ("bill_id",),
    "payment_manual_desks": ("bill_id", "binding_row"),
    "payment_billing_starts": ("device_id",),
}
_META = "_payment_codec"
_AMOUNTS = ("payable", "order_original", "order_price", "rent", "total_rent",
            "bill_price", "discount_amount", "bill_payable")
_MONTH = re.compile(r"[1-9][0-9]{3}-(0[1-9]|1[0-2])")
_SYNC_FORMAT = "%Y-%m-%d %H:%M"
_TEXT_LIMITS = {
    "club_name": 255, "sales_owner": 255, "charge_mode": 64, "ledger_state": 64,
    "renamed_device_id": 64, "payment_state": 64, "venue_code": 128, "table_no": 128,
    "billing_kind": 128, "previous_no": 128, "moved_from": 128, "bill_id": 128,
    "contract_no": 128, "order_id": 128, "channel": 128, "order_no": 128,
}


def _amount(raw):
    # DECIMAL(20,4) 只存能精确表示的值，原文另存，避免数据库四舍五入或截断。
    value = _decimal(raw)
    if value is None:
        return None
    if not value:
        return Decimal(0)
    if value.adjusted() >= 16 or value.adjusted() < -4:
        return None
    fixed = value.quantize(Decimal("0.0001"))
    return fixed if value == fixed else None


def _bill_row(month, source, index, bill):
    raw = {name: getattr(bill, name) for name in _AMOUNTS}
    values = [_amount(value) for value in raw.values()]
    return (month, source, bill.id, index, bill.contract, bill.club, bill.no, bill.count,
            bill.pay_count, bill.state, bill.trial, values[0], bill.order, bill.refund,
            bill.issue, bill.channel, bill.order_no, *values[1:],
            json.dumps(raw, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


def _read_bill(row):
    d = dict(zip(TABLE_COLUMNS["payment_bills"], row, strict=True))
    raw = d["raw_amounts"]
    if isinstance(raw, (str, bytes, bytearray)):
        raw = json.loads(raw)
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("账单金额原文格式错误。")

    # MySQL 读回 JSON 时可能重新排列键，缺少原文的旧记录才从金额列还原。
    amounts = {}
    for name in _AMOUNTS:
        value = d[name]
        amounts[name] = (raw or {}).get(name, "" if value is None else str(value))
    trial = d["is_trial"]
    return Bill(d["bill_id"], d["contract_no"], d["club_name"], d["table_no"],
                d["equipment_count"], d["payment_state"], None if trial is None else bool(trial),
                order=d["order_id"], refund=bool(d["is_refund"]), pay_count=d["pay_count"],
                issue=d["issue"] or "", channel=d["channel"], order_no=d["order_no"], **amounts)


def _manual(ledger):
    """只给账期唯一、当月归属无重叠的账单写桌台明细，冲突保留整笔供复核。"""
    periods = defaultdict(set)
    for source in (ledger.snapshots, ledger.related_bills):
        for month, bills in source.items():
            for bill in bills:
                periods[bill.id].add(month)
    devices = ledger.roster().devices if ledger.manual_links else {}
    headers, details, pending = [], [], {}
    claims = Counter()
    for key, numbers in ledger.manual_links.items():
        months = periods[key]
        month = next(iter(months)) if len(months) == 1 else None
        headers.append((key, month))
        if not numbers:
            continue
        if any(type(n) is not int or not -(2**63) <= n < 2**63 for n in numbers):
            raise ValueError("人工归属行号超出范围。")
        if month is None or 0 in numbers or len(set(numbers)) != len(numbers):
            pending[key] = numbers
            continue
        for number in numbers:
            # 历史账期不沿用今天的设备绑定。负行号本身记录了设备 ID。
            device = None
            if number < 0:
                device = -number
            elif month >= CUTOVER and number in devices:
                device = int(devices[number]["id"])
            details.append((key, month, number, device))
            claims[month, "row", number] += 1
            if device is not None:
                claims[month, "device", device] += 1

    # 同月同桌和同月同设备均有唯一索引，不能把先遇到的那笔当成已解决。
    for key, month, number, device in details:
        if claims[month, "row", number] > 1 or claims[month, "device", device] > 1:
            pending[key] = ledger.manual_links[key]
    return headers, [row for row in details if row[0] not in pending], pending


def _sync_time(value):
    if value is None:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return stamp if stamp.year >= 1000 and stamp.tzinfo is None and not stamp.microsecond else None


def pack_meta(ledger: Ledger) -> dict:
    """在设备清单副本内保留关系表无法单独表达的空集和待核记录。"""
    if _META in ledger.table_meta:
        raise ValueError("设备清单包含收款存储保留字段。")
    extra = {}
    order = [item.row for item in ledger.bindings]
    if order != sorted(order):
        extra["binding_order"] = order
    _, _, pending = _manual(ledger)
    if pending:
        extra["pending"] = pending
    for key, numbers in ledger.manual_links.items():
        if key not in pending and numbers != sorted(numbers):
            extra.setdefault("manual_order", {})[key] = numbers
    empty = [month for month, bills in ledger.related_bills.items() if not bills]
    if empty:
        extra["empty_related"] = empty
    for month, tables in ledger.bridge_by_month.items():
        for code, numbers in tables.items():
            if not numbers or numbers != sorted(numbers):
                extra.setdefault("bridge_order", {}).setdefault(month, {})[code] = numbers
    for month, value in ledger.updated.items():
        stamp = _sync_time(value)
        if stamp is None or value != stamp.strftime(_SYNC_FORMAT):
            extra.setdefault("updated", {})[month] = value
    return {**ledger.table_meta, _META: extra} if extra else dict(ledger.table_meta)


def encode(ledger: Ledger) -> dict[str, list[tuple]]:
    """按 TABLE_COLUMNS 的列顺序生成八张表的参数行。"""
    rows = {name: [] for name in TABLE_COLUMNS}
    for item in ledger.bindings:
        if item.row <= 0 or set(item.history) != set(HISTORY):
            raise ValueError("历史台账行号无效或月份不完整。")
        rows["payment_bindings"].append((
            item.row, item.club, item.venue, item.no, item.code, item.owner, item.mode,
            item.state, item.kind, item.previous_no, item.moved_from, item.renamed_id, item.remark,
        ))
        rows["payment_history"].extend((item.row, m, item.history[m]) for m in HISTORY)

    # 无账单的已同步月份、只有跨月账单的月份和未同步月份要分别保留。
    months = (ledger.snapshots.keys() | ledger.bridge_by_month.keys()
              | ledger.related_bills.keys() | ledger.updated.keys())
    for month in sorted(months):
        if not _MONTH.fullmatch(month) or (month in ledger.snapshots and month < CUTOVER):
            raise ValueError("收款账期格式错误。")
        rows["payment_months"].append((month, month in ledger.snapshots,
                                       month in ledger.bridge_by_month, _sync_time(ledger.updated.get(month))))
        for source, collection in (("snapshot", ledger.snapshots), ("related", ledger.related_bills)):
            for index, bill in enumerate(collection.get(month, ())):
                rows["payment_bills"].append(_bill_row(month, source, index, bill))
        for code, numbers in ledger.bridge_by_month.get(month, {}).items():
            rows["payment_contract_tables"].extend((month, code, n) for n in numbers)

    rows["payment_manual_links"], rows["payment_manual_desks"], _ = _manual(ledger)
    for code, rule in ledger.billing_starts.items():
        for device, number in rule.devices.items():
            if not re.fullmatch("[1-9][0-9]*", device) or int(device) >= 2**64:
                raise ValueError("起收月设备编号无效。")
            rows["payment_billing_starts"].append((int(device), code, rule.club, rule.venue, number, rule.month))
    _check_keys(rows)
    _check_limits(rows)
    return rows


def _check_keys(rows):
    for name, keys in PRIMARY_KEYS.items():
        indexes = [TABLE_COLUMNS[name].index(key) for key in keys]
        # utf8mb4_bin 主键比较忽略尾部空格，原值保留给写库使用。
        unique = {tuple(row[i].rstrip(" ") if isinstance(row[i], str) else row[i]
                        for i in indexes) for row in rows[name]}
        if len(unique) != len(rows[name]):
            raise ValueError(f"收款数据主键重复，涉及表 {name}。")


def _check_limits(rows):
    # 即使连接未打开严格模式，也不能让 MySQL 截断超长文本或越界数字。
    for name, records in rows.items():
        for row in records:
            for key, value in zip(TABLE_COLUMNS[name], row, strict=True):
                if key in _TEXT_LIMITS:
                    valid = isinstance(value, str) and len(value) <= _TEXT_LIMITS[key]
                elif key in ("raw_status", "remark", "ledger_code", "issue"):
                    valid = isinstance(value, str) and len(value.encode("utf-8")) <= 65535
                elif key in ("equipment_count", "pay_count") and value is not None:
                    valid = type(value) is int and -(2**31) <= value < 2**31
                elif key == "binding_row":
                    valid = type(value) is int and -(2**63) <= value < 2**63
                elif key == "device_id" and value is not None:
                    valid = 0 < value < 2**64
                else:
                    continue
                if not valid:
                    raise ValueError(f"收款字段 {name}.{key} 格式错误或超出范围。")


def _read_bindings(rows):
    history = defaultdict(dict)
    for number, month, status in rows["payment_history"]:
        history[number][month] = status
    result = []
    for row in sorted(rows["payment_bindings"], key=lambda r: r[0]):
        payments = history.pop(row[0], {})
        if row[0] <= 0 or set(payments) != set(HISTORY):
            raise ValueError("历史台账行号无效或月份不完整。")
        result.append(Binding(*row[:9], {m: payments[m] for m in HISTORY}, *row[9:12], row[12] or ""))
    if history:
        raise ValueError("收款历史缺少对应的台账行。")
    return result


def _read_starts(rows):
    grouped = {}
    for device, code, club, venue, number, month in rows["payment_billing_starts"]:
        values = grouped.setdefault(code, (club, venue, month, {}))
        if values[:3] != (club, venue, month) or device <= 0:
            raise ValueError("同一合同的起收月或设备资料不一致。")
        values[3][str(device)] = number
    return {code: _BillingStart(*args) for code, args in grouped.items()}


def decode(table_meta: dict, rows: dict[str, list[tuple]]) -> Ledger:
    """按来源和原始顺序还原台账，独立于 MySQL 返回行的顺序。"""
    _check_keys(rows)
    meta = dict(table_meta)
    extra = meta.pop(_META, {})
    snapshots, bridges, updated, related = {}, {}, {}, {}
    months = set()
    for month, snapshot, bridge, stamp in rows["payment_months"]:
        months.add(month)
        if snapshot and not bridge:
            raise ValueError("已同步月份缺少合同绑定记录。")
        if snapshot:
            snapshots[month] = []
        if bridge:
            bridges[month] = {}
        if stamp is not None:
            if isinstance(stamp, str):
                stamp = datetime.fromisoformat(stamp)
            updated[month] = stamp.strftime(_SYNC_FORMAT + (":%S" if stamp.second else ""))
    updated.update(extra.get("updated", {}))
    for month in extra.get("empty_related", []):
        related[month] = []
    for row in sorted(rows["payment_bills"], key=lambda r: r[3]):
        month, source = row[:2]
        if source == "snapshot" and month in snapshots:
            snapshots[month].append(_read_bill(row))
        elif source == "related" and month in months:
            related.setdefault(month, []).append(_read_bill(row))
        else:
            raise ValueError("账单来源或账期与同步记录不符。")

    # 合同可绑定多桌，也允许多份合同指向同一桌，由业务层判定冲突。
    for month, code, number in sorted(rows["payment_contract_tables"]):
        if month not in bridges:
            raise ValueError("合同绑定缺少对应账期。")
        bridges[month].setdefault(code, []).append(number)
    for month, tables in extra.get("bridge_order", {}).items():
        for code, numbers in tables.items():
            if month not in bridges or sorted(numbers) != bridges[month].get(code, []):
                raise ValueError("合同绑定桌号与原始清单不符。")
            bridges[month][code] = numbers

    periods = dict(rows["payment_manual_links"])
    links = {key: [] for key in periods}
    for key, month, number, _ in sorted(rows["payment_manual_desks"]):
        if not month or periods.get(key) != month or not number:
            raise ValueError("人工归属缺少对应账期或桌台。")
        links[key].append(number)
    for key, numbers in extra.get("pending", {}).items():
        if key not in links or links[key]:
            raise ValueError("待核人工归属与桌台明细不符。")
        links[key] = numbers
    for key, numbers in extra.get("manual_order", {}).items():
        if sorted(numbers) != links.get(key):
            raise ValueError("人工归属桌号与原始清单不符。")
        links[key] = numbers

    bindings = _read_bindings(rows)
    if "binding_order" in extra:
        if sorted(extra["binding_order"]) != [row.row for row in bindings]:
            raise ValueError("历史台账行号与原始清单不符。")
        by_number = {item.row: item for item in bindings}
        bindings = [by_number[n] for n in extra["binding_order"]]
    return Ledger(bindings, snapshots, updated, links, meta, bridges, related, _read_starts(rows))
