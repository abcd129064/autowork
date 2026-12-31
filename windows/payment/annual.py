"""年度收款列表、导出及催款文案共用的月份和桌台明细。"""
from core.payment_ledger import CUTOVER
from windows.payment.common import ROOMS, TRIALS


def coverage(year):
    """跨月付款只补齐部分账单，不能把整月算作已同步。"""
    ledger = year.model.ledger
    full = {m for m in year.months if (m < CUTOVER and ledger.bindings) or m in ledger.snapshots}
    partial = [m for m in year.months if m not in full and ledger.related_bills.get(m)]
    label = f"完整账期 {len(full)}/12"
    if partial:
        label += f"　部分账单 {len(partial)} 个月"
    return label, bool(full or partial)


def _dues(year, group):
    # 一张桌可能只欠某几个月，分月列桌号，避免把全店未付桌号套到每一个月份。
    months = {}
    for row in group:
        for month in year.due_months(row):
            months.setdefault(month, []).append(row)
    return {m: months[m] for m in sorted(months)}


def _month_labels(months, compact):
    # 列表已显示年份，连续月份合并显示。Excel 每行最多四个完整账期，避免在年月中间折行。
    values = list(months)
    if not compact:
        return "\n".join("、".join(values[i:i + 4]) for i in range(0, len(values), 4))
    spans = []
    for month in values:
        number = int(month[-2:])
        if spans and number == spans[-1][1] + 1:
            spans[-1][1] = number
        else:
            spans.append([number, number])
    return "、".join(f"{a}至{b}月" if a != b else f"{a}月" for a, b in spans)


def _breakdown(dues, compact=False):
    lines = []
    for month, rows in dues.items():
        label = f"{int(month[-2:])}月" if compact else month
        lines.append(label + "　" + "、".join(r.no for r in rows))
    return lines


def annual_reminder(year, group):
    dues = _dues(year, group)
    name = group[0].club
    lines = _breakdown(dues)
    draft = "\n".join([f"{name}，您好！以下桌台暂未查到缴费记录。", *lines,
                       "麻烦核对一下。如已付款，请告知付款时间，谢谢。"])
    records = []
    for month, rows in dues.items():
        ids = {r.code if month < CUTOVER else year.model.matches[r.row, month].id for r in rows}
        records.append(f"{month}　" + "、".join(sorted(ids)))
    text = "\n".join([f"{name}　{len(group)} 桌　{len(dues)} 个月", "账单编号", *records, "", "催款文案", draft])
    return text, draft


def annual_headers(year, view):
    if view == ROOMS:
        return ["球房", "场地号", "销售负责人", "未付桌数", "欠费月份", "未付桌号", "分月未付桌号"]
    front = ["球房", "桌号"]
    if view == TRIALS:
        return front + ["销售负责人", "首个已付月", "最近已付月", "已付月份", "试用依据", "收费模式", "付款渠道",
                        "台账状态", "台账编号"]
    return (front + ["已付月数", "未付月数"] + list(reversed(year.months))
            + ["销售负责人", "收费模式", "付款渠道", "合同编号", "合同开始时间", "安装时间", "退单日期"])


def _trial_months(year, row):
    return [m for m in year.model.paid[row.row] if m in year.months]


def annual_cells(year, view, value, *, compact=False):
    if view == ROOMS:
        dues = _dues(year, value)
        owners = "、".join(sorted({r.owner for r in value if r.owner}))
        return [value[0].club, value[0].venue, owners, str(len(value)), _month_labels(dues, compact),
                "、".join(r.no for r in value), "\n".join(_breakdown(dues, compact))]
    row = value
    front = [row.club, row.no]
    if view == TRIALS:
        paid = _trial_months(year, row)
        flag = year.model.trial_flags.get(row.row)
        return front + [row.owner, paid[0], paid[-1], _month_labels(paid, compact),
                        flag[0] + " 账单" if flag else "表格收费模式",
                        year.mode(row), year.channel(row), row.state, row.code]
    meta = year.model.table_fields(row)
    front.extend([str(len(year.paid_months(row))), str(len(year.unpaid_months(row)))])
    return (front + [year.payment(row, m) for m in reversed(year.months)]
            + [row.owner, year.mode(row), year.channel(row), meta["contract_no"], meta["contract_start"],
               meta["install_time"], meta["cancel_date"]])


def annual_sort_value(year, view, item, title):
    if view == ROOMS:
        if title in ("欠费月份", "分月未付桌号"):
            return tuple(_dues(year, item))
        return None
    if title in ("首个已付月", "最近已付月", "已付月份"):
        paid = _trial_months(year, item)
        if title == "已付月份":
            return tuple(paid)
        return paid[0] if title == "首个已付月" else paid[-1]
    if title == "已付月数":
        return len(year.paid_months(item))
    if title == "未付月数":
        return len(year.unpaid_months(item))
    if title == "收费模式":
        return year.mode(item)
    if title == "付款渠道":
        return year.channel(item)
    return None


def annual_export(year, view, data, headers):
    """按当前排序导出全部筛选行，不把某个月的订单或金额当作全年结果。"""
    if view == ROOMS:
        return headers, [annual_cells(year, view, group) for group in data]
    titles = [headers[0], "场地号", *headers[1:]]
    if view != TRIALS:
        titles.extend(["台账状态", "台账编号", "设备 ID"])
    rows = []
    for row in data:
        cells = annual_cells(year, view, row)
        cells.insert(1, row.venue)
        if view != TRIALS:
            if "备注" in headers:
                cells.append(row.remark)
            cells.extend([row.state, row.code, year.model.device(row).get("id", "")])
        rows.append(cells)
    return titles, rows
