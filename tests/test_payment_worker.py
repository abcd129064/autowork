"""用离线接口响应核对设备收款的账单合并、渠道和退单日期。"""
from types import SimpleNamespace

import pytest
import requests

from core.payment_ledger import Binding, CollectionView, CUTOVER, HISTORY, Ledger
from workers.payment_worker import LeaseClient, LISTEXT_URL, fetch_roster


def page(*rows):
    return {"code": 200, "total": len(rows), "rows": list(rows)}


def data(*rows):
    return {"code": 200, "data": list(rows)}


def bill(**changes):
    return {"id": 101, "year": 2026, "month": 12, "contractNo": "A", "clubName": "甲球房",
            "equipmentNum": 1, "payNum": 1, "paymentState": 0, "isTrial": False,
            "price": 350, "leaseOrderId": 7, **changes}


@pytest.fixture
def client(monkeypatch):
    from database import backend

    # 所有请求都按路由返回内存数据，未声明的接口会让用例直接失败。
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.delattr(requests.sessions.Session, "request")
    routes = {
        "contractInfo/list": page(bill()),
        "contract/list": page(),
        "trialContract/list": page(),
        "equipment/list": page(),
        "leaseOrder/list": page({"id": 7}),
        "leaseOrder/contractInfoList/7": data(bill()),
        "leaseOrder/paymentRecords/7": data(),
    }
    calls = []

    def get(url, **kwargs):
        key = "listext" if url == LISTEXT_URL else url.split("/system/")[1]
        calls.append(key)
        body = routes[key]
        if callable(body):
            body = body(kwargs["params"])
        if isinstance(body, Exception):
            raise body
        return SimpleNamespace(status_code=body.get("http", 200), json=lambda: body)

    session = SimpleNamespace(get=get, routes=routes, calls=calls)
    return LeaseClient("https://lease.invalid", "example", session, lambda: False)


def fetch(client):
    return client.fetch(CUTOVER, lambda *_: None)


@pytest.mark.parametrize("change, label", [
    ({"paymentState": 1}, "支付状态"),
    ({"isTrial": 1}, "试用标记"),
    ({"equipmentNum": 2}, "设备数"),
    ({"payNum": 0}, "收费设备数"),
    ({"payableAmount": 0}, "减免后金额"),
])
def test_main_and_order_disagreement_cannot_trigger_collection(client, change, label):
    client.session.routes["contractInfo/list"] = page(bill(payableAmount=350))
    client.session.routes["leaseOrder/contractInfoList/7"] = data(bill(**change))
    result, = fetch(client)
    assert "主表" in result.issue and label in result.issue and "7" in result.issue

    row = Binding(1, "甲球房", "01", "001", "A", "", "月收", "生效中", "", dict.fromkeys(HISTORY, ""))
    model = CollectionView(Ledger([row]).synced(CUTOVER, [result]))
    assert model.payment(row, CUTOVER) == "待核对"
    assert model.unmatched[CUTOVER] == [result]
    assert not model.groups(CUTOVER)[2]


@pytest.mark.parametrize("change, label", [
    ({"contractId": 9}, "合同 ID"), ({"contractNo": "B"}, "合同号"),
    ({"clubName": "乙球房"}, "球房"), ({"tableNo": "01-B"}, "桌号"),
])
def test_monthly_bill_identity_disagreement_blocks_reminders(client, change, label, formal_meta):
    # 第一笔订单缺失归属字段，第二笔与主表明确矛盾。金额、支付状态和数量都相同。
    item = bill(contractId=3, tableNo="01-A")
    client.session.routes.update({
        "contractInfo/list": page(item),
        "contract/list": page({"id": 3, "contractNo": "A"}),
        "leaseOrder/list": page({"id": 7}, {"id": 8}),
        "leaseOrder/contractInfoList/7": data(dict(item, **{key: None for key in change})),
        "leaseOrder/contractInfoList/8": data(dict(item, **change)),
    })
    result, = fetch(client)
    assert "主表" in result.issue and "订单 8" in result.issue and label in result.issue
    row = Binding(1, "甲球房", "01", "01-A", "A", "", "月收", "生效中", "", dict.fromkeys(HISTORY, ""))
    model = CollectionView(Ledger([row]).synced(CUTOVER, [result], formal_meta(row)))
    assert model.unmatched[CUTOVER] == [result] and not model.eligible(row, CUTOVER)


def test_matching_identity_accepts_blank_fields_and_table_number_case(client):
    item = bill(contractId=3, tableNo="01-A")
    client.session.routes.update({
        "contractInfo/list": page(item),
        "contract/list": page({"id": 3, "contractNo": "A"}),
        "leaseOrder/list": page({"id": 7}, {"id": 8}),
        "leaseOrder/contractInfoList/7": data(dict(item, contractId="3", tableNo="01-a")),
        "leaseOrder/contractInfoList/8": data(dict(item, contractId=None, tableNo="", clubName=None)),
    })
    assert not fetch(client)[0].issue


def test_main_contract_id_resolves_contract_before_order_enrichment(client):
    client.session.routes.update({
        "contractInfo/list": page(bill(contractId=3, contractNo=None)),
        "contract/list": page({"id": 3, "contractNo": "A"}),
        "leaseOrder/contractInfoList/7": data(bill(contractNo="B")),
    })
    result, = fetch(client)
    assert result.contract == "A" and "合同号 A / B" in result.issue


@pytest.mark.parametrize("state, order_state, expected", [
    (0, "PAY_SUCCESS", "账单未付"), (1, "WAIT_PAY", "账单已付"),
    (0, "WAIT_PAY", ""), (1, None, ""), (1, "REFUNDED", ""),
])
def test_bill_payment_must_agree_with_known_order_state(client, state, order_state, expected):
    item = bill(paymentState=state)
    client.session.routes.update({
        "contractInfo/list": page(item),
        "leaseOrder/list": page({"id": 7, "paymentState": order_state}),
        "leaseOrder/contractInfoList/7": data(item),
    })
    result, = fetch(client)
    if expected:
        assert expected in result.issue and "订单 7" in result.issue
    else:
        assert not result.issue
    assert result.refund == (order_state == "REFUNDED")


@pytest.mark.parametrize("state, deleted, duplicate", [
    ("PAY_SUCCESS", 0, True), ("PAY_SUCCESS", 2, False),
    ("WAIT_PAY", 0, False), ("PAY_FAIL", 0, False),
])
def test_repeated_payments_count_only_distinct_successful_orders(client, state, deleted, duplicate):
    paid = bill(paymentState=1)
    previous = dict(paid, paymentState=int(state == "PAY_SUCCESS"))
    client.session.routes.update({
        "contractInfo/list": page(paid),
        "leaseOrder/list": page({"id": 8, "paymentState": state, "delFlag": deleted},
                                 {"id": 7, "paymentState": "PAY_SUCCESS"}),
        "leaseOrder/contractInfoList/7": data(paid, paid),
        "leaseOrder/contractInfoList/8": data(previous),
        "leaseOrder/paymentRecords/8": data(),
    })
    result, = fetch(client)
    if duplicate:
        assert "7" in result.issue and "8" in result.issue and "重复收款" in result.issue
    else:
        assert not result.issue


@pytest.mark.parametrize("main, detail, expected", [
    ({"discountAmount": 50, "payableAmount": 300}, {"payableAmount": "300.00"}, ("350", "50", "300.00", "300.00")),
    ({"price": 0, "discountAmount": 0, "payableAmount": 0}, {"payableAmount": None}, ("0", "0", "0", "0")),
    ({"price": None}, {"price": 350, "discountAmount": 350, "payableAmount": 0}, ("350", "350", "0", "0")),
    ({"payableAmount": None}, {}, ("350", "", "", "350")),
    ({"price": None}, {"price": None}, ("", "", "", "")),
])
def test_monthly_amounts_keep_raw_values_separate_from_order_price(client, main, detail, expected):
    # 一笔订单可以覆盖多个月，订单实付不能拿来补某个月的缺失金额。
    client.session.routes.update({
        "contractInfo/list": page(bill(**main)),
        "leaseOrder/list": page({"id": 7, "price": 1050}),
        "leaseOrder/contractInfoList/7": data(bill(**detail)),
    })
    result, = fetch(client)
    assert result.order_price == "1050"
    assert (result.bill_price, result.discount_amount, result.bill_payable, result.payable) == expected


@pytest.mark.parametrize("state, deleted, order_state, expected", [
    (1, 0, "PAY_SUCCESS", "已付"),
    (1, 0, "REFUNDED", "退款待核"),
    (1, 2, "PAY_SUCCESS", "退单"),
    (0, 0, "WAIT_PAY", "退单"),
])
def test_expired_contract_after_removal_preserves_valid_payment(client, state, deleted, order_state, expected):
    row = Binding(2, "甲球房", "01", "001", "A", "", "月收", "生效中", "", dict.fromkeys(HISTORY, ""))
    item = bill(contractId=123, paymentState=state, delFlag=deleted, payableAmount=350)
    client.session.routes.update({
        "contractInfo/list": page(item),
        "contract/list": page({"id": 123, "contractState": "EXPIRED", "contractNo": "A"}),
        "leaseOrder/list": page({"id": 7, "paymentState": order_state}),
        "leaseOrder/contractInfoList/7": data(item),
    })
    meta = {"roster": [{"id": "9", "name": row.no, "roomCode": row.venue, "roomName": row.club,
                        "status": "2", "cancelOrderDate": "2026-12-18"}]}
    view = CollectionView(Ledger([row]).synced(CUTOVER, fetch(client), meta))
    assert view.payment(row, CUTOVER) == expected
    assert view.payment(row, "2027-01") == "退单"
    assert view.paid[row.row] == ([CUTOVER] if expected == "已付" else [])
    assert not view.groups(CUTOVER)[2] and not view.groups("2027-01")[2]


@pytest.mark.parametrize("covered", [(9, 10, 11, 12), (9, 11, 12)])
def test_december_order_settles_only_confirmed_sheet_months(client, covered, formal_meta):
    from core.payment_year import PaymentYear

    row = Binding(2, "甲球房", "01", "001", "A", "销售", "月收", "生效中", "",
                  {m: "未付" if m >= "2026-09" else "/" for m in HISTORY})
    ledger = Ledger([row]).synced(CUTOVER, fetch(client), formal_meta(row))
    periods = [*HISTORY[-3:], CUTOVER]
    assert PaymentYear(CollectionView(ledger), "2026").unpaid_months(row) == periods

    # 订单覆盖九至十二月，只有逐月明细确认的款项才能抵扣欠款。
    items = [bill(id=n if n != 12 else 101, month=n, paymentState=1, payableAmount=350) for n in covered]
    client.session.routes.update({
        "contractInfo/list": page(items[-1]),
        "leaseOrder/list": page({"id": 7, "months": ",".join(periods), "paymentState": "PAY_SUCCESS",
                                 "orderNo": "O7", "price": len(items) * 350}),
        "leaseOrder/contractInfoList/7": data(*items),
    })
    bills = fetch(client)
    updated = ledger.synced_window({CUTOVER: bills}, formal_meta(row, related_bills=client.related_bills))
    view = CollectionView(updated)
    year = PaymentYear(view, "2026")
    paid = [f"2026-{n:02}" for n in covered]
    due = [m for m in periods if m not in paid]
    assert year.paid_months(row) == view.paid[row.row] == paid
    assert year.unpaid_months(row) == year.due_months(row) == due
    assert all(not view.groups(m)[2] for m in paid)
    assert not view.unmatched and not view.conflicts
    assert all(updated.bindings[0].history[m] == "未付" for m in HISTORY[-3:])


def test_january_settlement_updates_covered_months_without_rewriting_excel(client):
    # 一月订单补缴十一、十二月。归属按各自的账期更新，保留原始表格值。
    row = Binding(2, "甲球房", "01", "001", "A", "销售", "月收", "生效中", "", {HISTORY[-1]: "未付"})
    original = fetch(client)
    ledger = Ledger([row]).synced(CUTOVER, original)
    paid = [bill(id=100, month=11, paymentState=1, payableAmount=350),
            bill(paymentState=1, payableAmount=350),
            bill(id=102, year=2027, month=1, paymentState=1, payableAmount=350)]
    client.session.routes.update({
        "contractInfo/list": lambda params: page(*(item for item in paid if item["month"] == params["month"])),
        "leaseOrder/list": page({"id": 7, "orderNo": "O7", "price": 1050,
                                 "months": "2026-11,2026-12,2027-01", "orderTime": "2027-01-03"}),
        "leaseOrder/contractInfoList/7": data(*paid),
    })
    january = "2027-01"
    bills = client.fetch(january, lambda *_: None)
    assert [b.id for b in bills] == ["102"]
    assert set(client.related_bills) == {HISTORY[-1], CUTOVER}
    current = ledger.synced(january, bills, {"related_bills": client.related_bills})
    view = CollectionView(current)
    periods = [HISTORY[-1], CUTOVER, january]
    assert [view.payment(row, m) for m in periods] == ["已付"] * 3
    assert view.paid[row.row] == periods
    assert not view.groups(CUTOVER)[2] and not view.groups(HISTORY[-1])[2]
    assert view.matches[row.row, CUTOVER].bill_payable == "350"
    assert view.matches[row.row, january].order_price == "1050"
    assert current.bindings[0].history[HISTORY[-1]] == "未付"
    assert client.session.calls.count("leaseOrder/paymentRecords/7") == 1


@pytest.mark.parametrize("periods", [
    ("2026-09", "2026-10", "2026-11", "2026-12", "2027-01"),
    ("2027-01", "2027-02", "2027-03", "2027-04", "2027-05", "2027-06"),
])
def test_january_order_affects_only_explicit_months(client, periods, tmp_path, formal_meta):
    # 同一付款日，分别付清上年九月至当年一月，或预付当年一至六月。
    january = "2027-01"
    rows = [Binding(n, "甲球房", "01", str(n), code, "", "月收", "生效中", "", dict.fromkeys(HISTORY, "未付"))
            for n, code in ((2, "A"), (3, "B"))]
    items = [bill(id=int(m.replace("-", "")), year=int(m[:4]), month=int(m[5:]), paymentState=1,
                  payableAmount=350) for m in periods]
    client.session.routes.update({
        "contractInfo/list": page(next(item for item in items if item["month"] == 1)),
        "leaseOrder/list": page({"id": 7, "months": ",".join(periods), "paymentState": "PAY_SUCCESS",
                                 "price": len(periods) * 350, "orderNo": "O7", "orderTime": "2027-01-02"}),
        "leaseOrder/contractInfoList/7": data(*items),
    })
    current = client.fetch(january, lambda *_: None)
    meta = formal_meta(*rows, related_bills=client.related_bills)
    ledger = Ledger(rows).synced(january, current, meta).synced(january, current, meta)
    ledger.save(tmp_path / "cache.json")
    view = CollectionView(Ledger.load(tmp_path / "cache.json"))
    assert view.paid[2] == list(periods) and view.paid[3] == []
    assert set(view.ledger.snapshots) == {january}
    assert "related_bills" not in view.ledger.table_meta
    assert view.payment(rows[0], "2026-08") == "未付"
    assert view.payment(rows[1], periods[-1]) == ("待同步" if periods[-1] != january else "无合同")
    for month in HISTORY[-3:]:
        assert view.payment(rows[0], month) == ("已付" if month in periods else "未付")
        assert view.groups(month)[2] == ([rows[1:]] if month in periods else [rows])
        assert view.ledger.bindings[0].history[month] == "未付"
    assert all(view.matches[2, m].bill_payable == "350" for m in periods)


def test_cross_month_prepayment_has_own_bill_fields_and_no_extra_requests(client):
    # 十二月尚未付款，一月的明细只能使用订单已返回的数据。
    future = bill(id=102, year=2027, month="01", paymentState=1, price=350, discountAmount=50, payableAmount=300)
    client.session.routes.update({
        "leaseOrder/list": page({"id": 7, "price": 650, "paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"}),
        "leaseOrder/contractInfoList/7": data(bill(), future, future),
    })
    assert [b.id for b in fetch(client)] == ["101"]
    related, = client.related_bills["2027-01"]
    assert (related.id, related.order_price, related.channel) == ("102", "650", "MANUAL")
    assert (related.bill_price, related.discount_amount, related.bill_payable) == ("350", "50", "300")
    assert client.session.calls == ["contractInfo/list", "contract/list", "leaseOrder/list",
                                    "leaseOrder/contractInfoList/7"]

    # 复用客户端遇到空主表时不能沿用上一次补缴结果。
    client.session.routes["contractInfo/list"] = page()
    assert fetch(client) == [] and client.related_bills == {}


def test_cross_month_requires_explicit_period_and_unique_id(client):
    past = bill(id=100, month=11, paymentState=1)
    client.session.routes["leaseOrder/contractInfoList/7"] = data(
        bill(), dict(past, id=101), dict(past, id=None), dict(past, id=102, month=13),
        dict(past, id=103, year=None, startTime="2026-11-01"), past, dict(past, month=10))
    assert [b.id for b in fetch(client)] == ["101"]
    assert not client.related_bills


def test_cross_month_revocations_are_distinct_from_paid_bills(client):
    past = bill(id=100, month=11, paymentState=1)
    client.session.routes["leaseOrder/contractInfoList/7"] = data(
        bill(), dict(past, delFlag=2), dict(past, id=99, paymentState=0),
        dict(past, id=98, delFlag=2), dict(past, id=98))
    fetch(client)
    history = {b.id: b for b in client.related_bills[HISTORY[-1]]}
    assert {key: b.state for key, b in history.items()} == {"100": "deleted", "99": "0", "98": "1"}

    client.session.routes["leaseOrder/list"] = page({"id": 7, "paymentState": "REFUNDED"})
    client.session.routes["leaseOrder/contractInfoList/7"] = data(bill(), past)
    fetch(client)
    old, = client.related_bills[HISTORY[-1]]
    assert old.refund and old.payment == "退款待核"


def test_cross_month_prefers_success_order_but_keeps_conflicts(client):
    past = bill(id=100, month=11, paymentState=1, payableAmount=350)
    client.session.routes.update({
        "leaseOrder/list": page({"id": 7, "paymentState": "WAIT_PAY"},
                                 {"id": 8, "paymentState": "PAY_SUCCESS", "months": "2026-11,2026-12"}),
        "leaseOrder/contractInfoList/7": data(bill(), past),
        "leaseOrder/contractInfoList/8": data(past),
    })
    fetch(client)
    old, = client.related_bills[HISTORY[-1]]
    assert old.order == "8" and not old.issue
    client.session.routes["leaseOrder/contractInfoList/7"] = data(bill(), dict(past, payableAmount=0))
    fetch(client)
    old, = client.related_bills[HISTORY[-1]]
    assert "减免后金额" in old.issue


def test_duplicate_success_review_does_not_undo_confirmed_sheet_month(client):
    paid = bill(paymentState=1, payableAmount=350)
    past = dict(paid, id=100, month=11)
    client.session.routes.update({
        "contractInfo/list": page(paid),
        "leaseOrder/list": page({"id": 7, "paymentState": "PAY_SUCCESS"}, {"id": 8, "paymentState": "PAY_SUCCESS"}),
        "leaseOrder/contractInfoList/7": data(paid, past),
        "leaseOrder/contractInfoList/8": data(paid, past),
        "leaseOrder/paymentRecords/8": data(),
    })
    result, = fetch(client)
    assert "重复收款" in result.issue
    history, = client.related_bills[HISTORY[-1]]
    assert history.payment == "已付" and not history.issue


def test_window_fetch_shares_lookups_and_keeps_outside_settlements(client, monkeypatch):
    from contextlib import nullcontext
    from workers import payment_worker as worker

    monkeypatch.setattr(worker.requests, "Session", lambda: nullcontext(client.session))
    monkeypatch.setattr(worker, "service_url", lambda: "https://lease.invalid")
    dates = [(2026, 11), (2026, 12), (2027, 1), (2027, 2)]
    entries = [bill(id=i, year=y, month=m, paymentState=1) for i, (y, m) in enumerate(dates, 100)]
    requested, progress = [], []

    def monthly(params):
        key = params["year"], params["month"]
        requested.append(key)
        return page(entries[dates.index(key)])

    client.session.routes.update({
        "contractInfo/list": monthly,
        "leaseOrder/list": page({"id": 7, "orderNo": "O7", "months": "2026-11,2026-12,2027-01,2027-02"}),
        "leaseOrder/contractInfoList/7": data(*entries),
        "listext": listext(1, dict(id=5, name="62-08", roomName="甲球房", roomCode="62", status=0)),
    })
    batches, meta = worker.fetch_bill_window("example", "2027-01", lambda: False,
                                             lambda n, total: progress.append(n / total))
    assert requested == dates[1:]
    assert progress == sorted(progress) and progress[0] == 0 and progress[-1] == 1
    assert [b[0].id for b in batches.values()] == ["101", "102", "103"]
    for route in ("contract/list", "equipment/list", "trialContract/list", "listext", "leaseOrder/list",
                  "leaseOrder/contractInfoList/7", "leaseOrder/paymentRecords/7"):
        assert client.session.calls.count(route) == 1
    saved = Ledger().synced_window(batches, meta)
    assert set(saved.snapshots) == {CUTOVER, "2027-01", "2027-02"}
    assert list(saved.related_bills) == ["2026-11"]
    assert [b.id for b in saved.bills_for("2026-11")] == ["100"]

    # 下次同步必须重新取数。中途取消不能继续请求剩余月份和设备清单。
    requested.clear()
    with pytest.raises(InterruptedError):
        worker.fetch_bill_window("example", "2027-01", lambda: len(requested) >= 2, lambda *_: None)
    assert requested == dates[1:3] and client.session.calls.count("listext") == 1


def test_related_bills_only_attached_to_nonempty_metadata(client, monkeypatch):
    from contextlib import nullcontext
    from workers import payment_worker as worker

    monkeypatch.setattr(worker.requests, "Session", lambda: nullcontext(client.session))
    monkeypatch.setattr(worker.LeaseClient, "table_meta", lambda self: {"contracts": {}})
    _, meta = worker.fetch_bills("example", CUTOVER, lambda: False, lambda *_: None, with_meta=True)
    assert "related_bills" not in meta
    client.session.routes["leaseOrder/contractInfoList/7"] = data(bill(), bill(id=100, month=11, paymentState=1))
    _, meta = worker.fetch_bills("example", CUTOVER, lambda: False, lambda *_: None, with_meta=True)
    assert [b.id for b in meta["related_bills"][HISTORY[-1]]] == ["100"]


def test_order_enrichment_only_uses_same_month_and_same_order(client):
    # 主表缺合同与应付额，两笔订单的金额写法不同，明细还包含上一账期。
    item = bill(contractNo=None, clubName=None, isTrial=None, payableAmount=None)
    entry = dict(item, payableAmount=350, rent=350, totalRent=350, isTrial=0)
    client.session.routes.update({
        "contractInfo/list": page(item),
        "leaseOrder/list": page({"id": 7, "orderNo": "DD7"}, {"id": 8, "orderNo": "DD8"}),
        "leaseOrder/contractInfoList/7": data(dict(entry, month=11, rent=420), entry),
        "leaseOrder/contractInfoList/8": data(dict(entry, payableAmount="350.00")),
        "leaseOrder/7": {"code": 200, "data": {"id": 7, "contractNoList": ["A"], "clubName": "甲球房", "price": 700}},
    })
    result, = fetch(client)
    assert not result.issue and result.trial is False
    assert (result.rent, result.total_rent, result.payable) == ("350", "350", "350")
    assert (result.contract, result.club, result.order, result.order_no, result.order_price) == (
        "A", "甲球房", "7", "DD7", "700")
    assert "leaseOrder/8" not in client.session.calls


def test_other_order_cannot_supply_first_order_amount_or_number(client):
    item = bill(contractNo=None)
    client.session.routes.update({
        "contractInfo/list": page(item),
        "leaseOrder/list": page({"id": 7}, {"id": 8, "orderNo": "DD8"}),
        "leaseOrder/contractInfoList/7": data(item),
        "leaseOrder/contractInfoList/8": data(item),
        "leaseOrder/7": {"code": 500},
        "leaseOrder/8": {"code": 200, "data": {"id": 8, "contractNo": "A", "price": 900}},
    })
    result, = fetch(client)
    assert result.contract == "A" and result.order == "7"
    assert result.order_price == result.order_no == ""


def test_order_fallback_cannot_restore_deleted_monthly_bills(client):
    client.session.routes.update({
        "contractInfo/list": page(bill(delFlag=2), bill(id=102, contractNo="B", leaseOrderId=None)),
        "leaseOrder/contractInfoList/7": data(bill(), bill(id=103, delFlag="2"), bill(id=104, contractNo="C")),
    })
    assert [b.id for b in fetch(client)] == ["102", "104"]


@pytest.mark.parametrize("failure", [
    {"code": 403}, {"http": 401}, {"code": 500},
])
def test_contract_lookup_failure_cannot_drop_one_bill_silently(client, failure):
    client.session.routes.update({
        "contractInfo/list": page(bill(contractId=42, contractNo=None, clubName=None, leaseOrderId=None),
                                  bill(id=102, contractNo="B", leaseOrderId=None)),
        "contract/42": failure,
        "leaseOrder/list": page(),
    })
    with pytest.raises(ValueError):
        fetch(client)


@pytest.mark.parametrize("response", [
    {"code": 200}, {"code": 200, "data": None}, {"code": 200, "data": {}},
    {"code": 200, "data": []}, {"code": 200, "data": ""},
    {"code": 200, "data": {"id": 99, "contractNo": "OTHER", "clubName": "乙球房"}},
])
def test_missing_or_wrong_contract_does_not_block_other_bills(client, response):
    # 同一缺档合同下，一笔没有归属线索，另一笔还能从订单找到球房和合同。
    item = bill(contractId=42, contractNo=None, clubName=None)
    client.session.routes.update({
        "contractInfo/list": page(item, dict(item, id=102, leaseOrderId=None),
                                  bill(id=103, contractNo="B", leaseOrderId=None)),
        "contract/42": response,
        "leaseOrder/contractInfoList/7": data(item),
        "leaseOrder/7": {"code": 200, "data": {"id": 7, "contractNo": "A", "clubName": "甲球房"}},
    })
    got = {b.id: (b.contract, b.club) for b in fetch(client)}
    assert got == {"101": ("A", "甲球房"), "103": ("B", "甲球房")}
    assert client.session.calls.count("contract/42") == 1


@pytest.mark.parametrize("fields", [{}, {"id": None}, {"id": ""}, {"id": 42}, {"id": "42"}])
def test_single_contract_can_supply_fields_without_echoing_id(client, fields):
    client.session.routes.update({
        "contractInfo/list": page(bill(contractId=42, contractNo=None, clubName=None, leaseOrderId=None)),
        "leaseOrder/list": page(),
        "contract/42": {"code": 200, "data": {"contractNo": "C42", "clubName": "甲球房", **fields}},
    })
    result, = fetch(client)
    assert result.contract == "C42" and result.club == "甲球房"


def test_device_contract_gaps_do_not_overwrite_other_contracts(client, monkeypatch):
    # 34 错回主合同 12，35 缺档，36 没有回传 ID，37 正常。四笔补查不能互相影响。
    replies = {
        "34": {"code": 200, "data": {"id": 12, "contractNo": "OTHER"}},
        "35": {"code": 200},
        "36": {"code": 200, "data": {"contractNo": "C36"}},
        "37": {"code": 200, "data": {"id": 37, "contractNo": "C37"}},
    }
    client.session.routes.update({
        "contract/list": page({"id": 12, "contractNo": "C12"}),
        "equipment/list": page(*({"id": n, "tableNo": cid, "contractId": cid}
                                 for n, cid in enumerate(replies, 1))),
        "listext": listext(0),
    })

    def get(url, **kwargs):
        return SimpleNamespace(status_code=200, json=lambda: replies[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(requests, "Session", lambda: SimpleNamespace(headers={}, get=get))
    meta = client.table_meta()
    assert {k: v["contractNo"] for k, v in meta["contracts"].items()} == {
        "12": "C12", "36": "C36", "37": "C37"}
    assert len(meta["equipments"]) == 4


@pytest.mark.parametrize("code", [401, 403, 500])
def test_device_contract_request_failure_still_aborts(client, monkeypatch, code):
    reply = SimpleNamespace(status_code=200, json=lambda: {"code": code})
    monkeypatch.setattr(requests, "Session", lambda: SimpleNamespace(headers={}, get=lambda *a, **kw: reply))
    with pytest.raises(ValueError):
        client._contract_details(["34"])


@pytest.mark.parametrize("failure", [{"code": 401}, {"http": 403}, {"code": "403"}])
@pytest.mark.parametrize("route", ["leaseOrder/7", "leaseOrder/paymentRecords/7"])
def test_optional_lease_endpoints_propagate_access_errors(client, route, failure):
    item = bill(contractNo=None if route == "leaseOrder/7" else "A", paymentState=1)
    client.session.routes.update({
        "contractInfo/list": page(item),
        "leaseOrder/contractInfoList/7": data(item),
        route: failure,
    })
    reason = "登录已失效" if failure.get("code") == 401 else "没有账单权限"
    with pytest.raises(ValueError, match=reason):
        fetch(client)


@pytest.mark.parametrize("records", [data(), {"code": 500}, requests.Timeout()])
def test_pending_attempt_is_not_a_second_payment_channel(client, records):
    paid = bill(paymentState=1)
    success = {"id": 7, "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}
    pending = {"id": 8, "paymentState": "WAIT_PAY", "paymentMethod": "ALI_PAY"}
    client.session.routes.update({
        "contractInfo/list": page(paid),
        "leaseOrder/list": page(success, pending),
        "leaseOrder/contractInfoList/7": data(paid),
        "leaseOrder/contractInfoList/8": data(paid),
        "leaseOrder/paymentRecords/7": records,
        "leaseOrder/paymentRecords/8": data(pending),
    })
    result, = fetch(client)
    assert result.channel == "WX_PAY"


def listext(count, *rows):
    return {"code": 200, "data": {"count": count, "lists": list(rows)}}


def test_contract_review_fields_preserve_zero_counts_and_omit_missing_metadata(client):
    client.session.routes.update({
        "contract/list": page(dict(id=1, contractNo="A", endTime="2027-02-03", delFlag=2),
                              dict(id=2, contractNo="B", endTime=" ", delFlag=None)),
        "trialContract/list": page(dict(id=1, contractNo="T", equipmentNum=2, payNum=0, contractState="EXPIRED",
                                       endTime="2027-01-01"), dict(id=2, contractNo="T2", equipmentNum=None)),
        "listext": listext(0),
    })
    meta = client.table_meta()
    assert meta["contracts"]["1"]["endTime"] == "2027-02-03" and meta["contracts"]["1"]["delFlag"] == "2"
    assert not {"endTime", "delFlag"}.intersection(meta["contracts"]["2"])
    assert meta["trial_contracts"]["1"] == {
        "contractNo": "T", "clubName": "", "startTime": "", "contractState": "EXPIRED",
        "equipmentNum": "2", "payNum": "0", "endTime": "2027-01-01"}
    assert meta["trial_contracts"]["2"] == {"contractNo": "T2", "clubName": "", "startTime": ""}


def test_expired_trial_contracts_are_paged_separately_from_formal_contracts(client):
    # 正式合同有相同的数字 ID，不能把另一家球房的合同编号带到这两桌上。
    trial = dict(id=77, contractNo="20261117002", clubName="甲球房", contractState="EXPIRED",
                 startTime="2026-11-17", endTime="2026-11-30")
    pages = [dict(page(dict(trial, id=76, delFlag="2")), total=2), dict(page(trial), total=2)]
    client.session.routes.update({
        "contract/list": page(dict(id=77, contractNo="F", clubName="乙球房")),
        "trialContract/list": lambda params: pages[params["pageNum"] - 1],
        "equipment/list": page(dict(id=1, tableNo="31-05", clubName="甲球房", contractNo=trial["contractNo"]),
                               dict(id=2, tableNo="31-06", clubName="甲球房", trialContractId=77)),
        "listext": listext(2, *(dict(id=n, name=f"31-0{n}", roomCode="31", roomName="甲球房", status=0)
                                for n in (5, 6))),
    })
    meta = client.table_meta()
    assert client.session.calls.count("trialContract/list") == 2
    assert list(meta["trial_contracts"]) == ["77"] and meta["contracts"]["77"]["contractNo"] == "F"
    model = CollectionView(Ledger([]).synced(CUTOVER, [], meta))
    assert [model.payment(row, CUTOVER) for row in model.current] == ["试用", "试用"]
    assert all(model.table_fields(row)["contract_no"] == trial["contractNo"] for row in model.current)


def test_partial_trial_contract_list_cannot_overwrite_snapshot(client):
    client.session.routes["trialContract/list"] = dict(page(), total=1)
    with pytest.raises(ValueError, match="试用合同"):
        client.table_meta()


def test_cancel_dates_count_rows_without_dates_and_continue_after_short_page(client):
    pages = [listext(2, {"name": "01"}),
             listext(2, {"name": "02", "cancelOrderDate": "2026-12-05"})]
    client.session.routes["listext"] = lambda params: pages[params["pageNo"] - 1]
    meta = client.table_meta()
    assert not meta["warning"] and client.session.calls.count("listext") == 2
    assert not meta["roster"]
    cancel, = meta["cancel_dates"]
    assert cancel["name"] == "02"


def test_cancellation_does_not_become_a_missing_cancel_date_warning(client):
    client.session.routes["listext"] = InterruptedError()
    with pytest.raises(InterruptedError):
        client.table_meta()


@pytest.mark.parametrize("second", [
    listext(2), listext(2, {"id": 1}), listext(1, {"id": 2}), listext(2, {"id": 2}, {"id": 3}),
    {"code": 200, "data": {"lists": []}}, {"code": 500},
])
def test_partial_cancel_data_degrades_with_warning_and_keeps_equipment(client, second):
    first = listext(2, {"id": 1, "name": "01", "cancelOrderDate": "2026-12-05"})
    client.session.routes["equipment/list"] = page({"id": 1, "tableNo": "01"})
    client.session.routes["listext"] = lambda params: first if params["pageNo"] == 1 else second
    meta = client.table_meta()
    assert not meta["cancel_dates"] and meta["warning"]
    assert not meta["roster"]
    assert meta["equipments"][0]["tableNo"] == "01"


def test_roster_detects_reused_device_without_retaining_codes(client):
    # 两页各有一个真实设备编码相同的在用桌。已退、测试和占位记录不参与分组。
    rows = [dict(id=n, name=f"01-{n}", roomName="甲球房", roomCode="01", status=0, code=code)
            for n, code in enumerate(("SN101", "TUIDANSHEBEI", "退单", "SN102", "SN103",
                                      " SN101 ", "TUIDANSHEBEI", "退单", "SN102", "SN103"), 1)]
    rows[-2]["status"] = 2
    rows[-1]["roomName"] = "公司测试"
    pages = [listext(10, *rows[:5]), listext(10, *rows[5:])]
    client.session.routes["listext"] = lambda params: pages[params["pageNo"] - 1]
    meta = client.table_meta()
    assert {r["id"]: r["duplicate_group"] for r in meta["roster"] if "duplicate_group" in r} == {
        "1": "1", "6": "1"}
    assert "SN101" not in str(meta) and all("code" not in r for r in meta["roster"])


def test_same_listext_pages_supply_roster_and_cancel_dates(client, monkeypatch):
    # 球桌管理按设备编号计数。同名桌、手动版本和退单设备都保留，只排除指定内部球房。
    private = {"cameraPassExt": "offline", "remark": "private", "code": "device-code"}
    manual = {"id": 7, "name": "001", "tableType": 2, "status": 0, "roomName": "甲测试球房",
              "roomCode": 11, "sales": "小王", "createTime": "2026-12-01", **private}
    returned = {"id": "8", "name": "001", "roomName": "乙球房", "status": 2,
                "cancelOrderDate": "2026-12-15", **private}
    rooms = (" 公司测试 ", "公司球房测试", "办公室测试", "外借测试")
    internal = [{"id": i, "roomName": name} for i, name in enumerate(rooms, 1)]
    pages = [listext(6, manual, *internal), listext(6, returned)]
    client.session.routes["listext"] = lambda params: pages[params["pageNo"] - 1]
    meta = client.table_meta()
    assert not meta["warning"] and client.session.calls.count("listext") == 2
    assert meta["roster"] == [
        {"id": "7", "name": "001", "roomName": "甲测试球房", "roomCode": "11", "sales": "小王",
         "tableType": "2", "status": "0", "createTime": "2026-12-01", "cancelOrderDate": ""},
        {"id": "8", "name": "001", "roomName": "乙球房", "roomCode": "", "sales": "",
         "tableType": "", "status": "2", "createTime": "", "cancelOrderDate": "2026-12-15"},
    ]
    assert meta["cancel_dates"] == [{"name": "001", "roomName": "乙球房", "roomCode": "",
                                      "cancelOrderDate": "2026-12-15"}]

    # 单独刷新只请求球桌清单，查询口径与同步账单时一致。
    client.session.calls.clear()
    monkeypatch.setattr(requests, "get", client.session.get)
    assert fetch_roster(lambda: False) == meta["roster"]
    assert client.session.calls == ["listext", "listext"]


@pytest.mark.parametrize("reply", [
    listext(0), listext(1, {"id": 0}), listext(1, {"id": -1}), listext(1, {"id": "invalid"}),
    listext(2, {"id": 1}, {"name": "002"}), listext(2, {"id": 1}, {"id": "01"}),
    listext(2, {"id": 1}, {"id": 1, "roomName": "公司测试"}),
    listext(1, {"id": 1, "roomName": "公司测试"}), listext(2, {"id": 1}), {"code": 500},
])
def test_invalid_roster_never_replaces_previous_list_with_partial_data(client, monkeypatch, reply):
    client.session.routes["listext"] = reply
    assert client.table_meta()["roster"] == []
    monkeypatch.setattr(requests, "get", client.session.get)
    with pytest.raises(ValueError):
        fetch_roster(lambda: False)


def test_roster_get_removes_lease_headers_and_cookies_before_sending(client, monkeypatch):
    # 在内存中执行 requests 的会话合并，不建立连接。
    browser = requests.Session()
    browser.trust_env = False
    browser.headers.update(client.headers)
    browser.cookies.set("lease", "offline")
    get = client.session.get
    client.session.routes["listext"] = listext(1, {"id": 1, "name": "001"})

    def anonymous_get(url, **kwargs):
        if url == LISTEXT_URL:
            prepared = browser.prepare_request(requests.Request(
                "GET", url, headers=kwargs["headers"], auth=kwargs.get("auth")))
            assert "Authorization" not in prepared.headers and "Cookie" not in prepared.headers
            assert not kwargs["allow_redirects"]
            assert kwargs["params"]["status"] == kwargs["params"]["tableType"] == ""
        return get(url, **kwargs)

    monkeypatch.setattr(requests, "get", anonymous_get)
    monkeypatch.setattr(client.session, "get", anonymous_get)
    assert fetch_roster(lambda: False) == client.table_meta()["roster"]


def test_cancelled_roster_refresh_never_returns_the_last_page(client, monkeypatch):
    client.session.routes["listext"] = listext(1, {"id": 1})
    monkeypatch.setattr(requests, "get", client.session.get)
    with pytest.raises(InterruptedError):
        fetch_roster(lambda: bool(client.session.calls))
    assert client.session.calls == ["listext"]
