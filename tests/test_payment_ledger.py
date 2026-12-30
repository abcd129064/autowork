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


def test_shared_bill_conflict_quarantines_without_blocking_snapshot(tmp_path):
    item = {"year": 2026, "month": 12, "contractNo": "B1", "clubName": "甲球房",
            "equipmentNum": 1, "isTrial": False, "paymentState": 1}
    row = binding()
    neighbor = replace(row, row=3, no="002", code="B2")
    session = FakeSession([
        {"code": 200, "total": 2, "rows": [{"id": 866}, {"id": 836}]},
        {"code": 200, "data": [dict(item, id="11853", payableAmount=0.01),
                              dict(item, id="205", contractNo="B2", paymentState=0, payableAmount=350)]},
        {"code": 200, "data": [dict(item, id="11853", payableAmount=0.0)]},
    ])
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert [b.id for b in bills] == ["11853", "205"]
    bad = bills[0]
    assert "订单 866 与 836" in bad.issue and "减免后金额 0.01 / 0.0" in bad.issue
    ledger = Ledger([row, neighbor]).synced(CUTOVER, bills)
    model = CollectionView(ledger)
    assert model.payment(row, CUTOVER) == "待核对"
    assert model.payment(neighbor, CUTOVER) == "未付"
    assert model.unmatched[CUTOVER] == [bad]
    assert model.groups(CUTOVER)[2] == [[neighbor]]
    path = tmp_path / "cache.json"
    ledger.save(path)
    assert CollectionView(Ledger.load(path)).unmatched[CUTOVER] == [bad]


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


def test_paid_bill_with_pay_num_difference_still_matches():
    rows = [replace(binding(), row=i + 2, no=f"00{i}") for i in range(5)]
    bill = entry(count=5, pay_count=4, state="1")
    model = CollectionView(Ledger(rows).synced(CUTOVER, [bill]))
    assert all(model.payment(r, CUTOVER) == "已付" for r in rows)
    assert model.unmatched[CUTOVER] == []
    assert not model.groups(CUTOVER)[2]


def test_channel_from_success_records_unpaid_skipped_and_fallback():
    bill_paid = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1, "contractNo": "B1",
                 "clubName": "甲球房", "paymentState": 1, "isTrial": False, "payableAmount": 350}
    session = FakeSession([
        {"code": 200, "total": 2, "rows": [
            {"id": 10, "paymentState": "WAIT_PAY", "paymentMethod": "WX_PAY"},
            {"id": 11, "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"},
        ]},
        {"code": 200, "data": [dict(bill_paid, id="203", paymentState=0, contractNo="B9")]},
        {"code": 200, "data": [bill_paid]},
        {"code": 200, "data": [
            {"paymentState": "WAIT_PAY", "paymentMethod": "WX_PAY"},
            {"paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"},
        ]},
    ])
    bills = {b.id: b for b in client(session).fetch(CUTOVER, lambda *_: None)}
    assert bills["202"].channel == "MANUAL" and bills["202"].channel_text == "手动"
    assert bills["203"].state == "0"
    routes = [url.split("leaseOrder/")[1] for url, _ in session.calls]
    assert "paymentRecords/11" in routes and "paymentRecords/10" not in routes

    fallback = FakeSession([
        {"code": 200, "total": 1, "rows": [
            {"id": 11, "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
        {"code": 200, "data": [bill_paid]},
        {"code": 500, "msg": "err"},
    ])
    assert client(fallback).fetch(CUTOVER, lambda *_: None)[0].channel == "WX_PAY"


def test_shared_bill_channel_difference_merges_without_issue():
    item = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1,
            "paymentState": 1, "isTrial": False, "payableAmount": 350}
    session = FakeSession([
        {"code": 200, "total": 2, "rows": [
            {"id": 36, "paymentMethod": "WX_PAY"}, {"id": 37, "paymentMethod": "MANUAL"}]},
        {"code": 200, "data": [dict(item, contractNo="B1", clubName="甲球房")]},
        {"code": 200, "data": [dict(item, contractNo="B1", clubName="甲球房")]},
        {"code": 200, "data": [{"paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
        {"code": 200, "data": [{"paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"}]},
    ])
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert len(bills) == 1 and bills[0].issue == ""
    assert bills[0].channel == "MANUAL+WX_PAY" and bills[0].channel_text == "手动+微信"


def test_manual_link_binds_unbound_row_and_persists(tmp_path):
    row = replace(binding(), code="", state="未绑合同")
    bill = entry(state="1", issue="订单 866 与 836 返回值不一致（减免后金额 0.01 / 0.0）")
    ledger = Ledger([row]).synced(CUTOVER, [bill])
    model = CollectionView(ledger)
    assert model.payment(row, CUTOVER) == "未匹配"
    assert model.unmatched[CUTOVER] == [bill]

    linked = ledger.with_manual_link(bill.id, [row.row])
    view = CollectionView(linked)
    assert view.payment(row, CUTOVER) == "已付" and view.unmatched[CUTOVER] == []
    assert (row.row, CUTOVER) in view.manual_matched

    path = tmp_path / "cache.json"
    linked.save(path)
    reloaded = Ledger.load(path)
    assert reloaded.manual_links == {bill.id: [row.row]}
    assert CollectionView(reloaded).payment(row, CUTOVER) == "已付"

    cleared = reloaded.with_manual_link(bill.id, [])
    assert cleared.manual_links == {} and CollectionView(cleared).unmatched[CUTOVER] == [bill]


def test_groups_extra_filters():
    r1 = binding()
    r2 = replace(binding(), row=3, no="002", code="B2", state="未绑合同", mode="试用")
    ledger = Ledger([r1, r2]).synced(CUTOVER, [
        entry(state="1", channel="WX_PAY"), entry(id="203", contract="B2", state="0", channel="MANUAL")])
    view = CollectionView(ledger)
    assert view.groups(CUTOVER, pay_state="未付")[0] == [r2]
    assert view.groups(CUTOVER, channel="微信")[0] == [r1]
    assert view.groups(CUTOVER, bill_state="未绑合同")[0] == [r2]
    assert view.groups(CUTOVER, pay_state="未付", channel="手动")[0] == [r2]


def test_conflict_dialog_and_export_end_to_end(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from windows.management import payment_page as mod

    unbound = replace(binding(), code="", state="未绑合同")
    neighbor = replace(binding(), row=3, no="002", code="B2", state="生效中")
    bill = entry(state="1", channel="WX_PAY")
    session = mod.PaymentSession(None, tmp_path / "cache.json", tmp_path / "none.xlsx")
    session.ledger = Ledger([unbound, neighbor]).synced(CUTOVER, [bill])
    session.model = CollectionView(session.ledger)
    hub = mod.PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables._set_data(session.ledger, session.model)
        assert tables.model.unmatched[CUTOVER] == [bill]

        dialog = mod.ConflictDialog(tables, CUTOVER)
        assert dialog.bill_table.rowCount() == 1
        assert dialog.candidates.count() >= 1
        for i in range(dialog.candidates.count()):
            item = dialog.candidates.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == unbound.row:
                item.setCheckState(Qt.CheckState.Checked)
        dialog._save_link()
        assert session.ledger.manual_links == {bill.id: [unbound.row]}
        assert tables.model.payment(unbound, CUTOVER) == "已付"
        assert dialog.bill_table.rowCount() == 0

        saved = []
        target = tmp_path / "export.xlsx"
        monkeypatch.setattr(mod.QFileDialog, "getSaveFileName",
                            lambda *a, **k: (str(target), "Excel 工作簿 (*.xlsx)"))
        monkeypatch.setattr(mod, "export_xlsx", lambda path, h, r, **kw: saved.append((h, r)) or len(r))
        tables.copy_filters()
        tables.pay_state.setCurrentIndex(tables.pay_state.findText("已付"))
        tables._export()
        assert len(saved) == 1 and len(saved[0][1]) == 1
        assert "付款渠道" in saved[0][0] and "微信" in saved[0][1][0]
        assert target  # export mocked above, real writer checked below

        from core.payment_ledger import export_xlsx
        real_path = tmp_path / "real.xlsx"
        export_xlsx(real_path, saved[0][0], saved[0][1])
        from openpyxl import load_workbook
        wb = load_workbook(real_path)
        ws = wb.active
        assert ws.max_row == 2 and "微信" in [c.value for c in ws[2]]
        wb.close()
        dialog.close()
        dialog.deleteLater()
    finally:
        hub.close()
        hub.deleteLater()
