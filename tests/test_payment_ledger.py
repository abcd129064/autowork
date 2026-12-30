"""设备收款的分月边界、分页、匹配和本地预填。"""
from dataclasses import replace

from openpyxl import Workbook
import pytest

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger, CollectionView, read_history
from workers.payment_worker import LeaseClient, captcha, fetch_bills, service_url


def make_sheet(path):
    book = Workbook()
    book.active.title = "总台数"
    sheet = book.create_sheet("支付情况")
    sheet.append(["俱乐部名称", "场地号", "桌号", "账单编号", "销售", "付款方式", "账单状态", "账单类型",
                  "27-01", "26-12"] + [f"26-{i}" for i in range(11, 0, -1)])
    for i, label in enumerate(("已付(孙）", "未付", "未付", "未付")):
        sheet.append(["甲球房", "01", f"00{i}", f"B{i}", "测试销售" if i == 3 else "小王",
                      "试用" if not i else "月收", "生效中", "普通", "未付", "已付", label] + ["/"] * 10)
    sheet.merge_cells("A2:A4")
    sheet.merge_cells("B2:B4")
    book.save(path)
    book.close()


def binding():
    return Binding(2, "甲球房", "01", "001", "B1", "小王", "月收", "生效中", "普通",
                   {m: "未付" for m in HISTORY})


def entry(**kwargs):
    return replace(Bill("202", "B1", "甲球房", "", 1, "0", False, "350", "36"), **kwargs)


def test_excel_never_prefills_december_or_later(tmp_path):
    path = tmp_path / "设备支付状态.xlsx"
    make_sheet(path)
    before = path.read_bytes()
    rows = read_history(path)
    assert len(rows) == 3
    assert rows[1].club == "甲球房" and rows[1].no == "001"
    assert set(rows[0].history) == set(HISTORY)
    assert rows[0].history["2026-11"] == "已付(孙）"
    assert path.read_bytes() == before
    model = CollectionView(Ledger(rows))
    assert [len(g) for g in model.groups("2026-11")] == [3, 2, 1, 1]
    assert [len(g) for g in model.groups(CUTOVER)] == [3, 0, 0, 1]
    assert all(model.payment(r, CUTOVER) == "待同步" for r in rows)
    assert model.payment(rows[0], "2027-01") == "待同步"
    assert model.groups("2026-11", "甲", "小王", "试用")[3] == rows[:1]


def test_round_trip_and_reimport_keep_sources_separate(tmp_path):
    path = tmp_path / "data.json"
    old = Ledger([binding()])
    with pytest.raises(ValueError):
        old.synced("2026-11", [entry()])
    current = old.synced(CUTOVER, [entry(state="1")]).synced("2027-01", [entry(id="203")])
    with pytest.raises(ValueError):
        current.synced(CUTOVER, [])
    current.save(path)
    current = Ledger.load(path).imported([binding()])
    model = CollectionView(current)
    assert model.payment(binding(), "2026-11") == "未付"
    assert model.payment(binding(), CUTOVER) == "已付"
    assert model.payment(binding(), "2027-01") == "未付"
    assert not old.snapshots


def test_trial_filter_preserves_historical_labels():
    row = replace(binding(), mode="试用")
    ledger = Ledger([row]).synced(CUTOVER, [entry(trial=True, state="1")])
    assert CollectionView(ledger).groups(CUTOVER)[3] == [row]
    corrected = ledger.synced(CUTOVER, [entry(trial=False, state="1")])
    assert not CollectionView(corrected).groups(CUTOVER)[3]
    zero = ledger.synced(CUTOVER, [entry(trial=True, state="1", payable="0.00")])
    assert not CollectionView(zero).groups(CUTOVER)[3]
    live_trial = Ledger([binding()]).synced(CUTOVER, [entry(trial=True)])
    assert CollectionView(live_trial).groups("2026-11")[2] == [[binding()]]


@pytest.mark.parametrize("change", [
    {"trial": None}, {"trial": True}, {"count": 2}, {"count": 0}, {"payable": "0.00"},
    {"payable": ""}, {"payable": "-1"}, {"payable": "NaN"}, {"refund": True},
    {"club": "乙球房"}, {"contract": "B2"}, {"state": "9"}, {"no": "009"}, {"pay_count": 0},
])
def test_unsafe_bill_excluded_from_reminders(change):
    model = CollectionView(Ledger([binding()]).synced(CUTOVER, [entry(**change)]))
    assert not model.groups(CUTOVER)[2]


def test_group_and_ambiguous_binding():
    row = binding()
    other = replace(row, row=3, no="002")
    shared = Ledger([row, other]).synced(CUTOVER, [entry(count=2)])
    assert CollectionView(shared).groups(CUTOVER)[2] == [[row, other]]
    repeated = shared.imported([row, replace(other, no="001")])
    assert not CollectionView(repeated).groups(CUTOVER)[2]
    conflict = Ledger([row]).synced(CUTOVER, [entry(), entry(id="205")])
    view = CollectionView(conflict)
    assert len(view.unmatched[CUTOVER]) == 2
    assert not view.groups(CUTOVER)[2]


class FakeSession:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self

    status_code = 200

    def json(self):
        return next(self.results)


def client(session, cancelled=lambda: False):
    return LeaseClient("https://lease.invalid/prod-api", "example", session, cancelled)


def test_shared_bill_across_orders_merges_order_context():
    item = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1,
            "paymentState": 0, "isTrial": False, "payableAmount": 350}
    session = FakeSession([
        {"code": 200, "total": 2, "rows": [
            {"id": 36, "clubName": "甲球房", "tableNo": "001", "paymentState": "REFUNDING"},
            {"id": 37, "clubName": "甲球房分店", "tableNo": "002", "paymentState": "PAY_SUCCESS"},
        ]},
        {"code": 200, "data": [dict(item, tableNo="002")]},
        {"code": 200, "data": {"id": 36, "contractNoList": ["B1"]}},
        {"code": 200, "data": [dict(item, clubName="甲球房", tableNo="001", contractNo="B1")]},
    ])
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert bills == [replace(entry(), contract="B1", no="002", refund=True, order="36")]


def test_shared_bill_real_conflict_names_bill_and_fields():
    item = {"year": 2026, "month": 12, "id": "202", "contractNo": "B1", "clubName": "甲球房",
            "equipmentNum": 1, "isTrial": False, "payableAmount": 350}
    session = FakeSession([
        {"code": 200, "total": 2, "rows": [{"id": 36}, {"id": 37}]},
        {"code": 200, "data": [dict(item, paymentState=0)]},
        {"code": 200, "data": [dict(item, paymentState=1)]},
    ])
    with pytest.raises(ValueError, match="账单 202.*支付状态 0 / 1.*未更新"):
        client(session).fetch(CUTOVER, lambda *_: None)


def test_history_does_not_request_even_an_index():
    session = FakeSession([])
    with pytest.raises(ValueError):
        client(session).fetch("2026-11", lambda *_: None)
    assert not session.calls


def test_month_contract_not_order_time():
    bill = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1,
            "paymentState": 0, "isTrial": False, "payableAmount": 350}
    session = FakeSession([
        {"code": 200, "rows": [{"id": 19, "months": "2026-10,2026-11"}], "total": 2},
        {"code": 200, "rows": [{"id": 36, "payOrderId": 333, "orderTime": "2026-11-30",
                                "months": "2026-11,2026-12"}], "total": 2},
        {"code": 200, "data": [dict(bill, month=11), bill, dict(bill, year=2027), bill]},
        {"code": 200, "data": {"id": 36, "contractNo": "B1", "clubName": "甲球房"}},
    ])
    assert client(session).fetch(CUTOVER, lambda *_: None) == [entry()]
    assert [url.split("leaseOrder/")[1] for url, _ in session.calls] == [
        "list", "list", "contractInfoList/36", "36"]
    assert session.calls[1][1]["params"] == {"pageNum": 2, "pageSize": 1000}
    assert all(not kw["allow_redirects"] for _, kw in session.calls)


@pytest.mark.parametrize("results", [
    [{"code": 401}], [{"code": 200, "rows": []}],
    [{"code": 200, "rows": [{"id": 1}], "total": 2}] * 2,
    [{"code": 200, "rows": [{"id": 1}], "total": 1}, {"code": 200}],
])
def test_partial_and_auth_failure(results):
    with pytest.raises(ValueError):
        client(FakeSession(results)).fetch(CUTOVER, lambda *_: None)


def test_credential_and_cancellation_guards():
    session = FakeSession([])
    with pytest.raises(ValueError):
        LeaseClient("http://lease.invalid", "example", session, lambda: False)
    with pytest.raises(InterruptedError):
        client(session, lambda: True).fetch(CUTOVER, lambda *_: None)
    assert not session.calls


def test_login_and_sync_route(monkeypatch):
    import workers.payment_worker as worker

    class Session(FakeSession):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, **kwargs):
            return self.get(url, **kwargs)

    session = Session([{"code": 200, "uuid": "fake", "img": "aGk="},
                       {"code": 200, "token": "test-token"},
                       {"code": 200, "total": 0, "rows": []}])
    monkeypatch.setattr(worker.requests, "Session", lambda: session)
    monkeypatch.setattr(worker.requests, "get", session.get)
    with pytest.raises(ValueError):
        fetch_bills({}, HISTORY[-1], lambda: False, None)
    assert not session.calls
    assert captcha() == ("fake", b"hi")
    auth = {"username": "test", "password": "example", "code": "hi", "uuid": "fake"}
    assert fetch_bills(auth, CUTOVER, lambda: False, None) == []
    assert service_url() == "https://xqzg.newbv.cn/xqzs/prod-api"
    assert [url for url, _ in session.calls] == [service_url() + suffix for suffix in (
        "/captchaImage", "/login", "/system/leaseOrder/list")]
    assert session.calls[2][1]["headers"]["Authorization"] == "Bearer test-token"
    assert all(kw["allow_redirects"] is False for _, kw in session.calls)
