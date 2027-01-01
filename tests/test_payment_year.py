"""核对跨来源的年度桌台、逐月欠费和筛选范围。"""
from dataclasses import replace

import pytest

from core.payment_ledger import Bill, Binding, CollectionView, CUTOVER, HISTORY, Ledger
from core.payment_year import PaymentYear
from database import backend


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(backend, "create_mysql_connection", lambda: pytest.fail("年度查询不能连接 MySQL"))


def desk(n, **changes):
    row = Binding(n, "甲球房", "01", f"01-{n}", f"C{n}", "小王", "月收", "生效中", "普通",
                  dict.fromkeys(HISTORY, "/"))
    return replace(row, **changes)


def bill(n, state="0", **changes):
    entry = Bill(f"B{n}", f"C{n}", "甲球房", "", 1, state, False, "350", "", pay_count=1)
    return replace(entry, **changes)


def test_cutover_combines_sources_by_binding_and_preserves_old_months():
    # 旧表缺场地的第一桌已补齐，第二桌只在旧表。清单里另有本月新增的第三桌。
    first, removed = desk(2, venue=""), desk(3)
    first.history["2026-11"] = "未付"
    removed.history["2026-10"] = "未付"
    roster = [{"id": n, "name": f"01-{n}", "roomName": "甲球房", "roomCode": "01", "status": "0"}
              for n in (2, 4)]
    model = CollectionView(Ledger([first, removed]).synced(CUTOVER, [bill(2, "1")], {"roster": roster}))
    year = PaymentYear(model, "2026")
    assert year.months == [*HISTORY, CUTOVER]
    rows = {r.row: r for r in year.rows}
    assert set(rows) == {2, 3, -4} and rows[2].venue == "01"
    assert year.payment(removed, CUTOVER) == year.payment(rows[-4], "2026-11") == "/"
    assert year.paid_months(rows[2]) == [CUTOVER]
    assert year.unpaid_months(rows[2]) == ["2026-11"]
    assert year.unpaid_months(removed) == ["2026-10"]
    assert not year.due_months(rows[2]) and not year.due_months(removed)
    assert not year.groups()[2]
    assert {r.row for r in PaymentYear(model, "2027").rows} == {2, -4}


def test_year_groups_count_desks_once_and_exclude_settled_months(formal_meta):
    a, b = desk(2), desk(3)
    branch = desk(4, club="甲球房（东店）", venue="02", no="02-4")
    for row in (a, b, branch):
        row.history["2026-11"] = "未付"
    a.history["2026-09"] = "未付"
    a.history["2026-10"] = "未付"
    extra = {"2026-10": [bill(2, "1", id="R2", channel="WX_PAY")]}
    ledger = Ledger([a, b, branch], {CUTOVER: [bill(2), bill(3, trial=True)]},
                    table_meta=formal_meta(a, b, branch), related_bills=extra)
    view = PaymentYear(CollectionView(ledger), "2026")
    assert view.groups() == ([a, b, branch], [a, b, branch], [[a, b], [branch]], [])
    assert view.paid_months(a) == ["2026-10"]
    assert view.due_months(a) == ["2026-09", "2026-11", CUTOVER]
    assert view.unpaid_months(b) == ["2026-11", CUTOVER]
    assert view.due_months(b) == ["2026-11"]
    assert view.groups(keyword="01-2", pay_state="未付", channel="微信") == ([], [], [], [])
    assert not view.due_months(a)
    assert view.groups(owner="小王", mode="月收", channel="微信") == ([a], [a], [], [])
    assert view.due_months(a) == [] and view.channel(a) == "微信"
    assert view.groups()[2] == [[a, b], [branch]] and view.due_months(a)[-1] == CUTOVER


def test_year_filter_keeps_the_month_of_each_device_match_private_to_its_page(formal_meta):
    # 同一桌次月改绑另一份合同，按旧合同查催款只应列出一月。
    row = desk(2, code="")
    ledger = Ledger([row])
    for month, n in (("2027-01", 2), ("2027-02", 3)):
        equipment = {"tableNo": row.no, "contractNo": f"C{n}", "clubName": row.club}
        meta = formal_meta(bill(2), bill(3), equipments=[equipment])
        ledger = ledger.synced(month, [bill(n)], meta).with_manual_link(f"B{n}", [row.row])
    model = CollectionView(ledger)
    left, right = PaymentYear(model, "2027"), PaymentYear(model, "2027")
    assert left.groups(keyword="C2")[2] == [[row]]
    assert left.due_months(row) == ["2027-01"]
    assert left.groups(keyword="C3")[2] == [[row]]
    assert left.due_months(row) == ["2027-02"]
    assert right.due_months(row) == ["2027-01", "2027-02"]
    assert left.unpaid_months(row) == right.unpaid_months(row)


def test_payment_evidence_requires_selected_year_and_positive_amount_for_trial():
    rows = [desk(i, mode="试用") for i in range(2, 5)]
    rows[-1].history["2026-11"] = "已付"
    model = CollectionView(Ledger(rows, {"2027-01": [bill(2, "1", trial=True, channel="WX_PAY"),
                                                    bill(3, "1", trial=True, payable="0")]}))
    year = PaymentYear(model, "2027")
    assert year.groups()[3] == [rows[0]]
    assert year.paid_months(rows[1]) == ["2027-01"]
    assert PaymentYear(model, "2026").groups()[3] == [rows[-1]]
    assert year.payment(rows[0], "2026-11") == "/"
    next_year = PaymentYear(model, "2028")
    assert next_year.groups() == (rows, [], [], [])
    assert next_year.states == {"待同步"} and next_year.channel(rows[0]) == ""
    assert PaymentYear(CollectionView(Ledger()), "2026").groups() == ([], [], [], [])


def test_fees_channels_and_conflicts_use_the_corresponding_month():
    a, b = desk(2), desk(3, code="C2")
    data = {"roster": [{"id": r.row, "name": r.no, "roomName": r.club, "roomCode": r.venue, "status": 0,
                        "feeStatus": 50 if r is b else 0} for r in (a, b)],
            "equipments": [{"contractNo": r.code, "tableNo": r.no, "clubName": r.club} for r in (a, b)]}
    jan = bill(2, "1", count=2, channel="WX_PAY")
    feb = replace(jan, id="F2", pay_count=2, channel="ALI_PAY")
    mar = replace(jan, id="M2", state="0", channel="")
    ledger = Ledger([a, b]).synced("2027-01", [jan], data)
    data["roster"][1]["feeStatus"] = 0
    ledger = ledger.synced("2027-02", [feb], data).synced("2027-03", [mar], data)
    year = PaymentYear(CollectionView(ledger), "2027")
    assert year.mode(b) == "免赠、月收" and year.modes == {"月收", "免赠"}
    assert year.channel(a) == "微信、支付宝" and year.channel(b) == "支付宝"
    assert year.states == {"已付", "免赠", "待核对", "待同步"}
    assert year.groups(mode="免赠", channel="支付宝")[0] == []
    assert year.groups(pay_state="免赠")[0] == [b]
    assert year.groups(pay_state="待核对")[:3] == ([a, b], [], [])


def test_year_excludes_retired_or_missing_desks_from_current_trials():
    retired, missing, active = [desk(i, mode="试用") for i in range(2, 5)]
    active = replace(active, club="", venue="")
    for row in (retired, missing, active):
        row.history["2026-11"] = "已付"
    roster = [{"id": n, "name": f"01-{n}", "roomName": "甲球房", "roomCode": "01", "status": 0}
              for n in (2, 4, 5)]
    roster[0].update(status=2, cancelOrderDate="2026-12-07")
    roster[2].update(createTime="2027-03-08")
    model = CollectionView(Ledger([retired, missing, active]).synced(CUTOVER, [], {"roster": roster}))
    year = PaymentYear(model, "2026")
    assert [r.row for r in year.groups()[3]] == [4]
    assert {r.row for r in year.groups(keyword="甲球房", pay_state="已付")[0]} == {2, 3, 4}
    assert year.payment(retired, CUTOVER) == "退单"
    assert year.payment(missing, CUTOVER) == "/"
    new = next(r for r in year.rows if r.row == -5)
    assert year.payment(new, CUTOVER) == model.payment(new, "2027-02") == "/"
