"""设备收款的分月边界、分页、匹配和本地预填。"""
from dataclasses import asdict, replace

from openpyxl import Workbook
import pytest

from core.payment_ledger import (Bill, Binding, CUTOVER, HISTORY, Ledger, CollectionView,
                                 is_test_bill, money_text, read_history, table_rent, table_share)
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


def test_payment_export_groups_tables_and_preserves_text(tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from core.payment_ledger import export_xlsx
    from database import backend

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    months = [f"2027-{m:02d}" for m in range(12, 0, -1)]
    header = ["球房", "场地号", "桌号", "合同编号", *months, "未付月数", "待核原因"]
    contract = "000000012345678901234567"
    result = ["已付", "未付", "退单", "待核对"] + ["/"] * 8
    rows = [
        ["甲球房", "01", "004", contract, *result, 0, None],
        ["甲球房", "01", "005", contract, *result, 1, "=1+2"],
        ["甲球房", "02", "006", contract, *result, 1, "#N/A"],
        ["乙球房", "02", "007", contract, *result, 1, "核对合同与绑定桌号" * 8],
    ]
    path = tmp_path / "逐桌明细.xlsx"
    assert export_xlsx(path, header, rows, sheet_title="逐桌明细") == 4
    book = load_workbook(path)
    try:
        # 按场地换底色，逐桌保留原值和顺序，不能用合并后留白的方式分组。
        sheet = book.active
        assert sheet.title == "逐桌明细" and not sheet.merged_cells.ranges
        assert sheet.freeze_panes == "D2" and sheet.auto_filter.ref == "A1:R5"
        assert not sheet.sheet_view.showGridLines and sheet.sheet_view.zoomScale == 85
        assert [cell.value for cell in sheet[1]] == header
        assert [sheet[f"A{i}"].fill.fgColor.rgb for i in range(2, 6)] == [
            "FFFFFFFF", "FFFFFFFF", "FFF2F7FB", "FFFFFFFF"]
        assert [list(row) for row in sheet.values][1:] == [
            [None if v is None else str(v) for v in row] for row in rows]
        for ref in ("C2", "D2", "Q2", "R3", "R4"):
            assert sheet[ref].number_format == "@" and sheet[ref].data_type == "s"

        # 所有账期列等宽，较长的合同号与待核原因分别靠列宽、换行展示。
        title = sheet["A1"]
        assert title.font.name == "微软雅黑" and title.font.sz == 11 and title.font.bold
        assert title.font.color.rgb == "FFFFFFFF" and title.fill.fgColor.rgb == "FF2E5C8A"
        for cell in sheet[4]:
            assert cell.font.sz == 10 and cell.font.color.rgb == "FF1F2937"
            assert cell.alignment.horizontal == cell.alignment.vertical == "center"
            assert cell.alignment.wrap_text and cell.border.bottom.style == "thin"
            assert cell.border.bottom.color.rgb == "FFB4C6E7" and cell.fill.fgColor.rgb == "FFF2F7FB"
        assert sheet.column_dimensions["D"].width >= len(contract)
        assert {sheet.column_dimensions[c.column_letter].width for c in sheet[1][4:16]} == {11}
        assert sheet.row_dimensions[1].height == 30
        assert sheet.row_dimensions[5].height > sheet.row_dimensions[2].height == 28.5
    finally:
        book.close()


@pytest.mark.parametrize("columns, pane", [
    (["球房", "场地号", "销售负责人", "欠费月份", "分月未付桌号"], "C2"),
    (["球房", "场地号", "桌号", "销售负责人", "试用依据"], "D2"),
    (["差异类型", "桌号", "设备 ID", "当前球房", "当前场地号"], "D2"),
    (["账单 ID", "合同号", "球房", "桌号", "原因"], "D2"),
    (["名称", "明细", "账期", "状态", "备注"], "A2"),
])
def test_payment_export_empty_sheet_keeps_header_filter_and_identifiers(tmp_path, monkeypatch, columns, pane):
    from openpyxl import load_workbook
    from core.payment_ledger import export_xlsx
    from database import backend

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    path = tmp_path / "empty.xlsx"
    assert export_xlsx(path, columns, []) == 0
    book = load_workbook(path)
    try:
        sheet = book.active
        assert sheet.freeze_panes == pane and sheet.auto_filter.ref == "A1:E1"
        assert list(sheet.values) == [tuple(columns)]
    finally:
        book.close()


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
    assert [len(g) for g in model.groups("2026-11")] == [3, 2, 0, 1]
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


def test_trial_filter_preserves_historical_labels(formal_meta):
    row = replace(binding(), mode="试用")
    ledger = Ledger([row]).synced(CUTOVER, [entry(trial=True, state="1")])
    assert CollectionView(ledger).groups(CUTOVER)[3] == [row]
    corrected = ledger.synced(CUTOVER, [entry(trial=False, state="1")])
    assert not CollectionView(corrected).groups(CUTOVER)[3]
    zero = ledger.synced(CUTOVER, [entry(trial=True, state="1", payable="0.00")])
    assert not CollectionView(zero).groups(CUTOVER)[3]
    live_trial = Ledger([binding()]).synced(CUTOVER, [entry(trial=True)], formal_meta(binding()))
    assert CollectionView(live_trial).groups("2026-11")[2] == [[binding()]]


@pytest.mark.parametrize("change", [
    {"trial": None}, {"trial": True}, {"count": 2}, {"count": 0}, {"payable": "0.00"},
    {"payable": ""}, {"payable": "-1"}, {"payable": "NaN"}, {"refund": True},
    {"club": "乙球房"}, {"contract": "B2"}, {"state": "9"}, {"no": "009"}, {"pay_count": 0},
])
def test_unsafe_bill_excluded_from_reminders(change, formal_meta):
    model = CollectionView(Ledger([binding()]).synced(CUTOVER, [entry(**change)], formal_meta(binding())))
    assert not model.groups(CUTOVER)[2]


def test_group_and_ambiguous_binding(formal_meta):
    row = binding()
    other = replace(row, row=3, no="002")
    shared = Ledger([row, other]).synced(CUTOVER, [entry(count=2)], formal_meta(row))
    assert CollectionView(shared).groups(CUTOVER)[2] == [[row, other]]
    repeated = shared.imported([row, replace(other, no="001")])
    assert not CollectionView(repeated).groups(CUTOVER)[2]
    conflict = Ledger([row]).synced(CUTOVER, [entry(), entry(id="205")])
    view = CollectionView(conflict)
    assert len(view.unmatched[CUTOVER]) == 2
    assert not view.groups(CUTOVER)[2]


class FakeSession:
    """results 传 list 按调用顺序出队；传 dict 按最长 URL 子串匹配路由（值可为函数接收 params）。"""

    def __init__(self, results):
        from threading import local
        self.mapping = results if isinstance(results, dict) else None
        self.results = None if isinstance(results, dict) else iter(results)
        self.calls = []
        self.headers = {}
        self._tl = local()

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.mapping is not None:
            key = next((k for k in sorted(self.mapping, key=len, reverse=True) if k in url), None)
            if key is None:
                raise AssertionError("unexpected URL: " + url)
            self._tl.pending = self.mapping[key]
        else:
            self._tl.pending = next(self.results)
        self._tl.params = kwargs.get("params") or {}
        return self

    status_code = 200

    def json(self):
        if callable(self._tl.pending):
            return self._tl.pending(self._tl.params)
        return self._tl.pending


def client(session, cancelled=lambda: False):
    return LeaseClient("https://lease.invalid/prod-api", "example", session, cancelled)


def test_shared_bill_across_orders_merges_order_context():
    item = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1,
            "paymentState": 0, "isTrial": False, "payableAmount": 350}
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 1, "rows": [dict(item, id="202", tableNo="002")]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 2, "rows": [
            {"id": 36, "clubName": "甲球房", "tableNo": "001", "paymentState": "REFUNDING"},
            {"id": 37, "clubName": "甲球房分店", "tableNo": "002", "paymentState": "PAY_SUCCESS"},
        ]},
        "contractInfoList/36": {"code": 200, "data": [dict(item, id="202", tableNo="002")]},
        "contractInfoList/37": {"code": 200, "data": [
            dict(item, id="202", clubName="甲球房", tableNo="001", contractNo="B1")]},
        "paymentRecords/": {"code": 200, "data": []},
    })
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert bills == [replace(entry(), contract="B1", no="002", refund=True, order="36", bill_payable="350")]


def test_shared_bill_conflict_quarantines_without_blocking_snapshot(tmp_path, formal_meta):
    item = {"year": 2026, "month": 12, "contractNo": "B1", "clubName": "甲球房",
            "equipmentNum": 1, "isTrial": False, "paymentState": 1}
    row = binding()
    neighbor = replace(row, row=3, no="002", code="B2")
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 2, "rows": [
            dict(item, id="11853", payableAmount=0.01),
            dict(item, id="205", contractNo="B2", paymentState=0, payableAmount=350)]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 2, "rows": [{"id": 866}, {"id": 836}]},
        "contractInfoList/866": {"code": 200, "data": [dict(item, id="11853", payableAmount=0.01)]},
        "contractInfoList/836": {"code": 200, "data": [dict(item, id="11853", payableAmount=0.0)]},
        "paymentRecords/": {"code": 200, "data": []},
    })
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert [b.id for b in bills] == ["11853", "205"]
    bad = bills[0]
    assert "订单 866 与 836" in bad.issue and "减免后金额 0.01 / 0.0" in bad.issue
    ledger = Ledger([row, neighbor]).synced(CUTOVER, bills, formal_meta(row, neighbor))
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
    bill = {"year": 2026, "month": 12, "id": "202", "contractId": 9, "equipmentNum": 1,
            "paymentState": 0, "isTrial": False, "payableAmount": 350}
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 1, "rows": [bill]},
        "contract/list": {"code": 200, "total": 1, "rows": [
            {"id": 9, "contractNo": "B1", "clubName": "甲球房"}]},
        "leaseOrder/list": {"code": 200, "rows": [{"id": 19, "months": "2026-10,2026-11"}], "total": 2},
        "contractInfoList/36": {"code": 200, "data": [
            dict(bill, month=11), dict(bill, contractId=9), dict(bill, year=2027), dict(bill, contractId=9)]},
    })
    # 第一页只给订单 19（不覆盖 12 月），总数 2 触发第二页才拉到订单 36。
    p1 = {"id": 19, "months": "2026-10,2026-11"}
    p2 = {"id": 36, "payOrderId": 333, "orderTime": "2026-11-30", "months": "2026-11,2026-12"}
    session.mapping["leaseOrder/list"] = lambda params: (
        {"code": 200, "total": 2, "rows": [p1]} if params.get("pageNum") == 1 else
        {"code": 200, "total": 2, "rows": [p2]})
    assert client(session).fetch(CUTOVER, lambda *_: None) == [entry(bill_payable="350")]
    order_list_calls = [kw for url, kw in session.calls if url.endswith("leaseOrder/list")]
    assert order_list_calls[0]["params"] == {"pageNum": 1, "pageSize": 1000}
    assert [u for u, _ in session.calls if "contractInfoList/" in u] == [
        "https://lease.invalid/prod-api/system/leaseOrder/contractInfoList/36"]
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

    session = Session({
        "/captchaImage": {"code": 200, "uuid": "fake", "img": "aGk="},
        "/login": {"code": 200, "token": "test-token"},
        "contractInfo/list": {"code": 200, "total": 0, "rows": []},
    })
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
        "/captchaImage", "/login", "/system/contractInfo/list")]
    assert session.calls[2][1]["headers"]["Authorization"] == "Bearer test-token"
    assert all(kw["allow_redirects"] is False for _, kw in session.calls)


def test_paid_bill_with_pay_num_difference_requires_assignment():
    rows = [replace(binding(), row=i + 2, no=f"00{i}") for i in range(5)]
    bill = entry(count=5, pay_count=4, state="1")
    model = CollectionView(Ledger(rows).synced(CUTOVER, [bill]))
    assert all(model.payment(r, CUTOVER) == "待核对" for r in rows)
    assert model.unmatched[CUTOVER] == [bill]
    assert "收费 4 台" in model.reasons[bill.id]
    assert not model.groups(CUTOVER)[2]


def test_channel_from_success_records_unpaid_skipped_and_fallback():
    bill_paid = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1, "contractNo": "B1",
                 "clubName": "甲球房", "paymentState": 1, "isTrial": False, "payableAmount": 350,
                 "leaseOrderId": 11}
    routes_base = {
        "contractInfo/list": {"code": 200, "total": 2, "rows": [
            dict(bill_paid, id="203", paymentState=0, contractNo="B9", leaseOrderId=None), bill_paid]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 2, "rows": [
            {"id": 10, "months": "2026-10", "paymentState": "WAIT_PAY", "paymentMethod": "WX_PAY"},
            {"id": 11, "months": "2026-12", "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"},
        ]},
        "contractInfoList/11": {"code": 200, "data": [bill_paid]},
        "paymentRecords/11": {"code": 200, "data": [
            {"paymentState": "WAIT_PAY", "paymentMethod": "WX_PAY"},
            {"paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"},
        ]},
    }
    session = FakeSession(dict(routes_base))
    bills = {b.id: b for b in client(session).fetch(CUTOVER, lambda *_: None)}
    assert bills["202"].channel == "MANUAL" and bills["202"].channel_text == "手动"
    assert bills["203"].state == "0"
    routes = [url.split("leaseOrder/")[1] for url, _ in session.calls if "leaseOrder/" in url]
    assert "paymentRecords/11" in routes and "paymentRecords/10" not in routes

    fb = dict(routes_base)
    fb["paymentRecords/11"] = {"code": 500, "msg": "err"}
    paid_only = next(b for b in client(FakeSession(fb)).fetch(CUTOVER, lambda *_: None) if b.id == "202")
    assert paid_only.channel == "WX_PAY"


def test_shared_bill_channel_difference_merges_without_issue():
    item = {"year": 2026, "month": 12, "id": "202", "equipmentNum": 1,
            "paymentState": 1, "isTrial": False, "payableAmount": 350,
            "contractNo": "B1", "clubName": "甲球房"}
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 1, "rows": [item]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 2, "rows": [
            {"id": 36, "months": "2026-12", "paymentMethod": "WX_PAY"},
            {"id": 37, "months": "2026-12", "paymentMethod": "MANUAL"}]},
        "contractInfoList/36": {"code": 200, "data": [item]},
        "contractInfoList/37": {"code": 200, "data": [item]},
        "paymentRecords/36": {"code": 200, "data": [{"paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
        "paymentRecords/37": {"code": 200, "data": [{"paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"}]},
    })
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert len(bills) == 1 and bills[0].issue == ""
    assert bills[0].channel == "MANUAL+WX_PAY" and bills[0].channel_text == "手动+微信"


def test_manual_link_persists_but_cannot_override_bill_issue(tmp_path):
    row = replace(binding(), code="", state="未绑合同")
    bill = entry(state="1", issue="订单 866 与 836 返回值不一致（减免后金额 0.01 / 0.0）")
    ledger = Ledger([row]).synced(CUTOVER, [bill])
    model = CollectionView(ledger)
    assert model.payment(row, CUTOVER) == "无合同"
    assert model.unmatched[CUTOVER] == [bill]

    linked = ledger.with_manual_link(bill.id, [row.row])
    view = CollectionView(linked)
    assert view.payment(row, CUTOVER) == "待核对" and view.unmatched[CUTOVER] == [bill]
    assert not view.manual_matched and view.reasons[bill.id] == bill.issue

    path = tmp_path / "cache.json"
    linked.save(path)
    reloaded = Ledger.load(path)
    assert reloaded.manual_links == {bill.id: [row.row]}
    assert CollectionView(reloaded).payment(row, CUTOVER) == "待核对"
    corrected = CollectionView(reloaded.synced(CUTOVER, [replace(bill, issue="")]))
    assert corrected.payment(row, CUTOVER) == "已付" and (row.row, CUTOVER) in corrected.manual_matched

    cleared = reloaded.with_manual_link(bill.id, [])
    assert cleared.manual_links == {} and CollectionView(cleared).unmatched[CUTOVER] == [bill]


def test_dec_reminders_follow_interface_not_excel_code_or_state(formal_meta):
    row = replace(binding(), code="", state="未绑合同", mode="月收",
                  history={**{m: "未付" for m in HISTORY}, "2026-11": "已付"})
    bill = entry(state="0", trial=False, payable="350", pay_count=1)
    # 人工归属仍须按账单合同核实起租日，历史表的空编号不影响当期核对。
    meta = formal_meta(bill)
    linked = Ledger([row]).synced(CUTOVER, [bill], meta).with_manual_link(bill.id, [row.row])
    view = CollectionView(linked)
    assert view.payment(row, CUTOVER) == "未付"
    assert view.groups(CUTOVER)[2] == [[row]]
    # 历史月仍按 Excel 原规则（未填编号不进催款），不受 12 月接口口径回灌。
    assert view.payment(row, "2026-11") == "已付"
    assert view.groups("2026-11")[2] == []

    # 人工确认可少选，催款仍要求非试用、正金额且没有退款标记。
    part = entry(state="0", trial=False, payable="350", count=5, pay_count=4)
    part_linked = Ledger([row]).synced(CUTOVER, [part], meta).with_manual_link(part.id, [row.row])
    assert CollectionView(part_linked).groups(CUTOVER)[2] == [[row]]
    for override in ({"trial": True}, {"payable": "0"}, {"refund": True}):
        bad = replace(part, **override)
        led = Ledger([row]).synced(CUTOVER, [bad], meta).with_manual_link(bad.id, [row.row])
        assert CollectionView(led).groups(CUTOVER)[2] == []


def test_bill_order_amount_fields_and_per_table_helpers(tmp_path):
    bill_row = {"year": 2026, "month": 12, "id": "202", "clubName": "甲球房", "leaseOrderId": 36,
                "equipmentNum": 5, "payNum": 5, "paymentState": 1, "isTrial": False,
                "rent": 350, "totalRent": 1750, "payableAmount": 1750}
    order_row = {"id": 36, "orderNo": "DD202612001", "originalPrice": 5250, "price": 5250,
                 "months": "2026-12"}
    detail = {"id": 36, "totalRent": 350, "contractNoList": ["HT1"]}
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 1, "rows": [bill_row]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 1, "rows": [order_row]},
        "contractInfoList/36": {"code": 200, "data": [bill_row]},
        "leaseOrder/36": {"code": 200, "data": detail},
        "paymentRecords/36": {"code": 200, "data": [
            {"paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
    })
    bill = client(session).fetch(CUTOVER, lambda *_: None)[0]
    assert bill.order_no == "DD202612001" and bill.order == "36"
    assert bill.order_original == "5250" and bill.order_price == "5250"
    # 账单 totalRent 只取 item 的 1750，不能用详情里的月度设备金额 350 覆盖
    assert bill.total_rent == "1750" and bill.rent == "350"
    assert money_text("0.01") == "0.01 元" and money_text("350.50") == "350.5 元"
    assert money_text("") == "—" and money_text("bad") == "—"
    assert table_share(bill) == "350 元"
    assert table_rent(bill) == ("350 元", "接口 rent 单台月租")
    fallback, basis = table_rent(replace(bill, rent=""))
    assert fallback == "350 元" and "折算" in basis

    reduced = replace(bill, rent="", count=5, pay_count=4, payable="1400")
    assert table_share(reduced) == table_rent(reduced)[0] == "350 元"

    # 旧快照不反推账单原值。
    legacy = asdict(bill)
    for k in ("order_no", "order_original", "order_price", "rent", "total_rent",
              "bill_price", "discount_amount", "bill_payable"):
        legacy.pop(k)
    ledger = Ledger([binding()]).synced(CUTOVER, [bill])
    import json
    raw = json.loads(json.dumps(ledger, default=lambda o: o.__dict__))
    raw["snapshots"][CUTOVER] = [legacy]
    (tmp_path / "old.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    loaded = Ledger.load(tmp_path / "old.json")
    saved = loaded.snapshots[CUTOVER][0]
    assert saved.order_no == saved.bill_price == saved.discount_amount == saved.bill_payable == ""
    assert table_rent(loaded.snapshots[CUTOVER][0])[0] == "350 元"


def test_unified_payment_detail_end_to_end(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from windows.payment import PaymentHub, PaymentSession, page as mod

    row = replace(binding(), club="147斯诺克俱乐部", no="40-09", code="HT001")
    bill = entry(id="202", contract="HT001", club=row.club, state="1", order="36", count=5, pay_count=5,
                 payable="1750", channel="WX_PAY", order_no="DD202612001",
                 order_original="5250", order_price="5250", rent="350", total_rent="1750")
    ledger = Ledger([row]).synced(CUTOVER, [bill]).with_manual_link(bill.id, [row.row])
    model = CollectionView(ledger)
    md = mod.MonthDetailDialog(None, model, row, CUTOVER)
    row_index = md.month_order.index(CUTOVER)
    assert md.table.item(row_index, 4).text() == "已付"
    assert md.windowTitle() == "40-09　2026-12 详情"
    assert md.value_of("支付状态（接口）") == "已付"
    assert md.value_of("订单编号（orderNo）") == "DD202612001"
    assert md.value_of("合同编号（contractNo）") == "HT001"
    assert md.value_of("订单原价（整笔订单）") == "5250 元"
    assert md.value_of("单台月租") == "350 元"
    assert md.value_of("本桌均摊金额（参考）") == "350 元"
    md._copy_contract()
    assert QApplication.clipboard().text() == "HT001"
    assert md.value_of("支付状态") == ""  # 历史月字段不会混进接口月

    md.table.cellWidget(md.month_order.index("2026-11"), 0).click()
    assert md.value_of("支付状态") == "未付" and md.value_of("订单编号（orderNo）") == ""

    # 双击月份格按列打开，双击桌号和底部按钮都按页面选月打开。
    session = PaymentSession(None, tmp_path / "c.json", tmp_path / "x.xlsx")
    session.sign_in("offline")
    assert session.apply_local(ledger)
    hub = PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables.set_period(CUTOVER)
        tables.table.setCurrentCell(0, 0)
        opened = []
        monkeypatch.setattr(mod.MonthDetailDialog, "present", lambda self: opened.append((self.row.no, self.month)))
        col = next(c for c, m in tables.month_columns.items() if m == "2026-11")
        tables.table.cellDoubleClicked.emit(0, col)
        tables.table.cellDoubleClicked.emit(0, 0)
        tables.details.click()
        assert opened == [("40-09", "2026-11"), ("40-09", CUTOVER), ("40-09", CUTOVER)]
    finally:
        hub.close()
        hub.deleteLater()
        md.close()
        md.deleteLater()


def test_groups_extra_filters():
    r1 = binding()
    r2 = replace(binding(), row=3, no="002", code="B2", state="未绑合同", mode="试用")
    ledger = Ledger([r1, r2]).synced(CUTOVER, [
        entry(state="1", channel="WX_PAY"), entry(id="203", contract="B2", state="0", channel="MANUAL")])
    view = CollectionView(ledger)
    assert view.groups(CUTOVER, pay_state="未付")[0] == [r2]
    assert view.groups(CUTOVER, channel="微信")[0] == [r1]
    assert view.groups(CUTOVER, pay_state="未付", channel="手动")[0] == [r2]


def test_conflict_dialog_and_export_end_to_end(tmp_path, monkeypatch):
    from database import backend
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from windows.payment import PaymentHub, PaymentSession, page as mod

    unbound = replace(binding(), code="", state="未绑合同")
    neighbor = replace(binding(), row=3, no="002", code="B2", state="生效中")
    bill = entry(state="1", channel="WX_PAY")
    session = PaymentSession(None, tmp_path / "cache.json", tmp_path / "none.xlsx")
    session.sign_in("offline")
    session.ledger = Ledger([unbound, neighbor]).synced(CUTOVER, [bill])
    session.model = CollectionView(session.ledger)
    hub = PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables.set_period(CUTOVER)
        assert tables.model.unmatched[CUTOVER] == [bill]

        dialog = mod.ConflictDialog(tables, CUTOVER)
        assert dialog.bill_table.rowCount() == 1
        assert dialog.candidates.count() >= 1
        assert "当月接口" in dialog.candidates.item(0).text()
        assert "台账参考" in dialog.candidates.item(0).text()
        assert not hasattr(tables, "bill_state")
        assert not any(dialog.candidates.item(i).flags() & Qt.ItemFlag.ItemIsUserCheckable
                       for i in range(dialog.candidates.count()))
        assert not session.cache.exists()

        # 旧快照仍能查看已存的人工归属，核对页不提供改绑和清除操作。
        previous = session.ledger.with_manual_link(bill.id, [unbound.row])
        assert session.apply_local(previous)
        assert tables.model.payment(unbound, CUTOVER) == "已付"
        assert tables.model.groups(CUTOVER, pay_state="已付")[0] == [unbound]
        assert dialog.bill_table.rowCount() == 0
        assert not tables.pending.isHidden() and tables.pending.text() == "人工归属"
        assert not dialog.export_btn.isEnabled()
        dialog.scope.setCurrentIndex(1)
        assert dialog.current_bill() == bill and "001" in dialog.reason.text()
        assert "沿用" in dialog.reason.text()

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

        reopened = mod.ConflictDialog(tables, CUTOVER)
        assert reopened.current_bill() == bill
        assert not hasattr(reopened, "clear_btn") and not hasattr(reopened, "save_btn")
        reopened.close()
        assert Ledger.load(session.cache) == previous
        dialog.deleteLater()
    finally:
        hub.close()
        hub.deleteLater()


def test_previous_manual_record_and_new_binding_are_both_visible(tmp_path, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from database import backend
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    QApplication.instance() or QApplication([])
    from windows.payment import PaymentHub, PaymentSession
    from windows.payment.assignment import ConflictDialog

    # 退单日期接口降级时仍可对照旧归属与另一笔待核账单。
    row = binding()
    other = replace(row, no="002", row=3)
    linked, pending = entry(), entry(id="203", issue="支付状态不一致")
    session = PaymentSession(None, tmp_path / "cache.json", tmp_path / "absent.xlsx")
    session.sign_in("offline")
    session.ledger = Ledger([row, other], {CUTOVER: [linked, pending]},
                            manual_links={linked.id: [row.row]}, table_meta={"warning": "HTTP 500"})
    session.model = CollectionView(session.ledger)
    hub = PaymentHub(session=session)
    page = hub.tables_page
    page.set_period(CUTOVER)
    dialog = ConflictDialog(page, CUTOVER)
    try:
        assert page.origin.text() == "接口账单"
        assert "退单日期" in page.info.text() and "HTTP" not in page.info.text()
        assert dialog.current_bill() == pending
        items = {dialog.candidates.item(i).data(Qt.ItemDataRole.UserRole): dialog.candidates.item(i)
                 for i in range(dialog.candidates.count())}
        assert "人工归属" in items[row.row].text()
        assert all(item.data(Qt.ItemDataRole.CheckStateRole) is None for item in items.values())

        # 后台改绑后，旧桌号保留在人工记录中，付款只计入本期已核实的设备。
        devices = [dict(id=i, name=r.no, roomName=r.club, roomCode=r.venue, tableType=i,
                        status=0, feeStatus=0) for i, r in enumerate((row, other), 1)]
        meta = {"roster": devices, "equipments": [
            dict(contractNo=linked.contract, clubName=linked.club, tableNo=other.no)]}
        paid = replace(linked, pay_count=1, state="1")
        updated = session.ledger.synced(CUTOVER, [paid], meta)
        assert session.apply_local(updated)
        assert not page.pending.isHidden() and not session.model.manual_matched
        dialog.locate(linked.id)
        assert dialog.current_bill() == paid and dialog.scope.currentIndex() == 1
        assert "按后台绑定" in dialog.reason.text() and row.no in dialog.reason.text()
        assert other.no in dialog.binding_label.text()
        assert session.model.payment(other, CUTOVER) == "已付"
        assert session.model.payment(row, CUTOVER) != "已付"
        assert dialog.candidates.count() == 2
        assert "手动版" in dialog.candidates.item(0).text() and "设备 ID 2" in dialog.candidates.item(0).text()
        assert "原人工归属" in dialog.candidates.item(1).text()
        assert Ledger.load(session.cache).manual_links == {paid.id: [row.row]}
    finally:
        dialog.close()
        hub.close()
        hub.deleteLater()


def test_test_bills_filtered_on_sync_and_cached_view():
    # 英文单词内含 test（如 Protest/Contest）不算测试球房，AIM Snooker 夹号也不能被误过滤。
    assert not is_test_bill(entry(contract="202607011", club="AIM Snooker"))
    assert not is_test_bill(entry(contract="HT-PROTEST", club="Protest Snooker Club"))
    for contract, club in [("test-1128", "1128test"), ("000000000009(test)", "0630两个合同1"),
                           ("20260804测试001(test)", "测试080401"), ("内部测试-过期4天消息(test)", "某真实球房"),
                           ("第一批数据", "1212多批数据"), ("测试-1223", "1212多批数据")]:
        assert is_test_bill(entry(contract=contract, club=club)), (contract, club)

    def item(i, contract, club, state):
        return {"year": 2026, "month": 12, "id": str(i), "contractNo": contract, "clubName": club,
                "equipmentNum": 1, "payNum": 1, "paymentState": state, "isTrial": False,
                "payableAmount": 700 if state == "1" else 0.01}

    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": 5, "rows": [
            item(1, "test-1128", "1128test", 0), item(2, "第一批数据", "1212多批数据", 1),
            dict(item(3, "202607011", "AIM Snooker", 1), leaseOrderId=72),
            item(4, "内部测试-7天消息(test)", "内部测试-7天消息", 0),
            item(5, "000000000009（test）", "0630两个合同1", 1)]},
        "contract/list": {"code": 200, "total": 0, "rows": []},
        "leaseOrder/list": {"code": 200, "total": 3, "rows": [
            {"id": 71, "months": "2026-10"}, {"id": 72, "months": "2026-12"}, {"id": 73, "months": "2026-10"}]},
        "contractInfoList/72": {"code": 200, "data": [item(3, "202607011", "AIM Snooker", 1)]},
        "paymentRecords/72": {"code": 200, "data": [
            {"paymentMethod": "WX_PAY", "paymentState": "PAY_SUCCESS"}]},
    })
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert [(b.id, b.contract) for b in bills] == [("3", "202607011")]
    called_urls = [u for u, _ in session.calls]
    assert [u.rsplit("/", 1)[-1] for u in called_urls if "paymentRecords/" in u] == ["72"]

    # 旧本地快照已存有测试单，且误人工归属过真实桌台：视图层也应直接过滤，不污染桌台状态。
    cached = Ledger([binding()]).synced(CUTOVER, [
        entry(id="t1", contract="000000000009(test)", club="0630两个合同1", state="1", payable="0.01"),
        entry(id="r1", contract="B1", club="甲球房", state="1", payable="350"),
    ]).with_manual_link("t1", [binding().row])
    model = CollectionView(cached)
    assert model.unmatched[CUTOVER] == [] and model.reasons == {}
    assert model.payment(binding(), CUTOVER) == "已付"
    assert (binding().row, CUTOVER) not in model.manual_matched
    assert model.matches[binding().row, CUTOVER].id == "r1"


def test_payment_table_compact_and_global_sort_reference_room_page(tmp_path, formal_meta):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QHeaderView
    QApplication.instance() or QApplication([])
    from windows.management.common import _FIXED_ROW_HEIGHT, _SortableTableWidget
    from windows.payment import PaymentHub, PaymentSession

    rows, bills = [], []
    for i in range(120):
        no = f"{120 - i:03}"
        code = f"C{i:03}" if i < 60 else ""
        club = "乙球房" if i < 30 else ("甲球房" if i < 60 else "丙球房")
        rows.append(Binding(1000 + i, club, "01", no, code, "小王", "月收", "生效中", "普通",
                            {m: "未付" for m in HISTORY}))
        if i < 30:
            bills.append(entry(id=str(500 + i), contract=code, club=club, state="0", count=1, pay_count=1))
        elif i < 60:
            bills.append(entry(id=str(500 + i), contract=code, club=club, state="1", count=1, pay_count=1))

    session = PaymentSession(None, tmp_path / "c.json", tmp_path / "x.xlsx")
    session.sign_in("offline")
    session.ledger = Ledger(rows).synced(CUTOVER, bills)
    session.model = CollectionView(session.ledger)
    hub = PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables._set_data(session.ledger, session.model)
        tables.month.setCurrentText(CUTOVER)
        table = tables.table
        header = table.horizontalHeader()
        # 和球桌管理共用行高与 QFW 表头，按字段记宽度。
        assert isinstance(table, _SortableTableWidget)
        assert table.verticalHeader().defaultSectionSize() == table.rowHeight(0) == _FIXED_ROW_HEIGHT
        assert header.defaultAlignment() & Qt.AlignHCenter
        assert table.horizontalHeaderItem(0).data(Qt.TextAlignmentRole) is None
        assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
        assert table.columnWidth(1) == 88

        # 默认排序按桌号自然升序（1, 2, ... 10 而非 1, 10, 100）
        assert [r.no for r in tables.filtered_rows[:3]] == ["001", "002", "003"]
        assert [r.no for r in tables.group_rows[:5]] == ["001", "002", "003", "004", "005"]

        # 手动拖宽列后排序不丢列宽；排序作用于全部 120 条而非当前 30 条
        table.setColumnWidth(0, 300)
        tables.size_combo.setCurrentText("30 条/页")
        tables.page = 1
        col_club = tables.headers.index("球房")
        header.sectionClicked.emit(col_club)
        assert table.columnWidth(0) == 300
        clubs = [r.club for r in tables.filtered_rows]
        assert clubs == sorted(clubs) and len(clubs) == 120
        assert [r.row for r in tables.group_rows] == [r.row for r in tables.filtered_rows[30:60]]
        assert header.isSortIndicatorShown() and header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder

        # 再点同一列切降序，第三下还原默认桌号自然序并隐藏箭头
        header.sectionClicked.emit(col_club)
        assert [r.club for r in tables.filtered_rows] == sorted(clubs, reverse=True)
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        header.sectionClicked.emit(col_club)
        assert tables._sort_key == "" and not header.isSortIndicatorShown()
        assert [r.no for r in tables.group_rows[:3]] == ["031", "032", "033"]  # page=1 未被排序改动

        # 月份表头单击按状态档位排（未付在最前），不切换账期；双击才切换账期
        col_dec = next(c for c, m in tables.month_columns.items() if m == CUTOVER)
        header.sectionClicked.emit(col_dec)
        assert tables.month.currentText() == CUTOVER and tables._sort_key == CUTOVER
        states = [tables.model.payment(r, CUTOVER) for r in tables.filtered_rows]
        assert states == ["未付"] * 30 + ["无合同"] * 60 + ["已付"] * 30

        col_nov = next(c for c, m in tables.month_columns.items() if m == "2026-11")
        header.sectionDoubleClicked.emit(col_nov)
        assert tables.month.currentText() == "2026-11"

        # 催款球房页「未付桌数」按数值大小排，不按字符串排
        many = []
        for v, n in (("VA", 12), ("VB", 2), ("VC", 30)):
            for k in range(n):
                many.append(Binding(len(many) + 2000, f"球房{v}", v, f"{v}{k:02}", f"CD{v}{k}",
                                    "小王", "月收", "生效中", "普通", {m: "未付" for m in HISTORY}))
        many_bills = [entry(id=f"M{i}", contract=r.code, club=r.club, count=1, pay_count=1)
                      for i, r in enumerate(many)]
        r_session = PaymentSession(None, tmp_path / "rc.json", tmp_path / "x.xlsx")
        r_session.ledger = Ledger(many).synced(CUTOVER, many_bills, formal_meta(*many_bills))
        r_session.model = CollectionView(r_session.ledger)
        rooms_page = hub.rooms_page
        rooms_page._set_data(r_session.ledger, r_session.model)
        rooms_page.month.setCurrentText(CUTOVER)
        rooms_page.table.horizontalHeader().sectionClicked.emit(3)
        assert [len(g) for g in rooms_page.filtered_rows] == [2, 12, 30]
    finally:
        hub.close()
        hub.deleteLater()


def test_december_interface_first_auto_match():
    from windows.payment.common import _match_kind

    # 球房名错字不改变付款展示。台账多挂一桌时无法确定是哪两桌已付。
    rows = [
        replace(binding(), row=10, no="260-19", club="康溪盛世台球俱乐部", code="xq1"),
        replace(binding(), row=11, no="260-20", club="康溪盛世台球俱乐部", code="xq1"),
        replace(binding(), row=12, no="87-01", club="OUR SNOOKER", code="HT2"),
        replace(binding(), row=13, no="87-02", club="OUR SNOOKER", code="HT2"),
        replace(binding(), row=14, no="87-03", club="OUR SNOOKER", code="HT2"),
    ]
    bills = [
        entry(id="b1", contract="xq1", club="康熙盛世台球俱乐部", state="1", count=2, pay_count=2),
        entry(id="b2", contract="HT2", club="OUR SNOOKER", state="1", count=2, pay_count=2),
    ]
    model = CollectionView(Ledger(rows).synced(CUTOVER, bills))
    assert model.unmatched[CUTOVER] == [bills[1]]
    assert all(model.payment(r, CUTOVER) == "已付" for r in rows[:2])
    assert all(model.payment(r, CUTOVER) == "待核对" for r in rows[2:])
    assert _match_kind(model, 10, CUTOVER) == "合同匹配"

    # 台账未填新合同号时，同球房未被其他合同认领的空闲行数等于设备数且同场地才兜底。
    unbound = [
        replace(binding(), row=20, no="435-10", club="争锋", code="OLD1"),
        replace(binding(), row=21, no="435-11", club="争锋", code="OLD1"),
        replace(binding(), row=22, no="501-V10", club="FY台球", code=""),
        replace(binding(), row=23, no="501-V5", club="FY台球", code=""),
    ]
    ub_bills = [
        entry(id="u1", contract="NEW_ZF", club="争锋", state="1", count=2, pay_count=2),
        entry(id="u2", contract="FY_MANUAL", club="FY台球", state="1", count=1, pay_count=1),
    ]
    view = CollectionView(Ledger(unbound).synced(CUTOVER, ub_bills))
    assert [b.id for b in view.unmatched[CUTOVER]] == ["u2"]
    assert view.payment(unbound[0], CUTOVER) == "已付"
    assert view.payment(unbound[1], CUTOVER) == "已付"
    assert (20, CUTOVER) in view.club_matched and (21, CUTOVER) in view.club_matched
    assert _match_kind(view, 20, CUTOVER) == "球房匹配"
    # 球房兜底行展示接口状态，但未进 strict_matched，不自动进催款组。
    assert all((r.row, CUTOVER) not in view.strict_matched for r in unbound[:2])
    # 账单只收一台，球房的两台空闲桌都保留待核。
    assert view.payment(unbound[2], CUTOVER) == "待核对"
    assert view.payment(unbound[3], CUTOVER) == "待核对"

    # 同一球房只有 1 笔账单且空闲桌数对得上时，即使状态是未付也直接按接口显示未付。
    unpaid_ub = CollectionView(Ledger(unbound[:2]).synced(
        CUTOVER, [entry(id="u3", contract="NEW_UNPAID", club="争锋", state="0", count=2, pay_count=2)]))
    assert unpaid_ub.unmatched[CUTOVER] == []
    assert all(unpaid_ub.payment(r, CUTOVER) == "未付" for r in unbound[:2])
    assert unpaid_ub.groups(CUTOVER)[2] == []


def test_payment_pager_size_options_and_jump(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import CaptionLabel, LineEdit, PrimaryPushButton
    from database import backend
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    QApplication.instance() or QApplication([])
    from windows.payment import PaymentHub, PaymentSession
    from windows.payment.dialogs import JumpDialog

    rows = [replace(binding(), row=100 + i, no=f"T{i:03}", club=f"分页球房{i:03}", code=f"C{i:03}")
            for i in range(205)]
    session = PaymentSession(None, tmp_path / "cache.json", tmp_path / "none.xlsx")
    session.sign_in("offline")
    session.ledger = Ledger(rows)
    session.model = CollectionView(session.ledger)
    hub = PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables._set_data(session.ledger, session.model)
        assert [tables.size_combo.itemText(i) for i in range(tables.size_combo.count())] == [
            "30 条/页", "60 条/页", "100 条/页", "200 条/页"]
        assert tables.size_combo.currentText() == "200 条/页"
        assert tables.jump_btn.text() == "跳页"
        # 205 条按默认 200/页 → 2 页；切到 30/页 → 7 页且回到第 1 页。
        assert tables.pager.text() == "1 / 2" and len(tables.group_rows) == 200
        tables.size_combo.setCurrentText("30 条/页")
        assert tables.page_size == 30 and tables.page == 0
        assert tables.pager.text() == "1 / 7" and len(tables.group_rows) == 30
        assert tables.prev.isEnabled() is False and tables.next.isEnabled() is True

        tables._move(1)
        assert tables.page == 1 and tables.pager.text() == "2 / 7" and len(tables.group_rows) == 30
        assert tables._go_page("7") is True and tables.page == 6 and len(tables.group_rows) == 25
        assert tables._go_page("8") is False and tables.page == 6
        assert tables._go_page("abc") is False and tables._go_page("0") is False
        tables._move(1)
        assert tables.page == 6

        assert not tables._go_page("²") and not tables._go_page("9" * 5000)
        # 跳页弹窗：非法输入留在弹窗内提示，合法输入跳页并关闭。
        hub.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        hub.show()
        tables._jump_page()
        dlg = hub.findChild(JumpDialog)
        edit = dlg.findChild(LineEdit)
        ok = next(b for b in dlg.findChildren(PrimaryPushButton) if b.text() == "跳转")
        error = dlg.findChild(CaptionLabel, "jumpError")
        assert error.isHidden()
        edit.setText("99")
        ok.click()
        assert dlg.isVisible() and not dlg.result() and not error.isHidden() and tables.page == 6
        edit.setText("3")
        ok.click()
        assert not dlg.isVisible()
        assert tables.page == 2 and tables.pager.text() == "3 / 7"

        # 切回 200 条/页回到第 1 页；导出仍按全量筛选结果而非当前页。
        tables.size_combo.setCurrentText("200 条/页")
        assert tables.page == 0 and tables.pager.text() == "1 / 2" and len(tables.filtered_rows) == 205
    finally:
        hub.close()
        hub.deleteLater()


def test_buyout_and_return_states_carry_forward_when_unmatched(tmp_path, monkeypatch, formal_meta):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    hist_tui = {m: ("退单" if m >= "2026-10" else "已付") for m in HISTORY}
    hist_mai = {m: ("买断" if m >= "2026-08" else "已付") for m in HISTORY}
    r_tui = replace(binding(), row=10, no="13-04", code="", history=hist_tui)
    r_mai = replace(binding(), row=11, no="14-01", mode="买断", code="", history=hist_mai)
    r_paid = replace(binding(), row=12, no="15-01", history={m: "已付" for m in HISTORY})

    # 1) 未同步时：11 月买断/退单延续到 12 月和 2027-01，普通桌仍是待同步。
    empty_model = CollectionView(Ledger([r_tui, r_mai, r_paid]))
    assert empty_model.payment(r_tui, CUTOVER) == "退单"
    assert empty_model.payment(r_tui, "2027-01") == "退单"
    assert empty_model.payment(r_mai, CUTOVER) == "买断"
    assert empty_model.payment(r_mai, "2027-01") == "买断"
    assert empty_model.payment(r_paid, CUTOVER) == "待同步"
    assert empty_model.payment(r_paid, "2027-01") == "待同步"

    # 2) 12 月已同步但这些桌未匹配：买断/退单延续显示，也不进未付与催款；可按状态筛选。
    ledger = Ledger([r_tui, r_mai, r_paid]).synced(
        CUTOVER, [entry(id="b-other", contract="OTHER", club="别家球房")])
    model = CollectionView(ledger)
    assert model.payment(r_tui, CUTOVER) == "退单"
    assert model.payment(r_mai, CUTOVER) == "买断"
    assert model.payment(r_paid, CUTOVER) == "无合同"
    assert model.payment(r_tui, "2027-01") == "退单" and model.payment(r_paid, "2027-01") == "待同步"
    all_rows, unpaid, rooms, _ = model.groups(CUTOVER)
    assert unpaid == [] and rooms == []
    assert model.groups(CUTOVER, pay_state="买断")[0] == [r_mai]
    assert model.groups(CUTOVER, pay_state="退单")[0] == [r_tui]

    # 3) 若中间月份真的匹配到接口账单或被争用（ambiguous），接口/待核对优先，后续不沿用买断。
    rebind_tui = replace(r_tui, code="B-TUI")
    bill_tui = entry(id="b-tui", contract="B-TUI", club="甲球房", state="0", pay_count=1)
    ledger2 = Ledger([rebind_tui, r_mai]).synced(CUTOVER, [bill_tui], formal_meta(bill_tui))
    m2 = CollectionView(ledger2)
    assert m2.payment(rebind_tui, CUTOVER) == "未付" and m2.eligible(rebind_tui, CUTOVER)
    # 11 月是买断，但 12 月已按接口结清未付账单，2027-01 未匹配时不继续延续买断。
    assert m2.payment(rebind_tui, "2027-01") == "待同步"

    # 4) 单月详情弹窗明确标注为「前月自动延续」，不误标为接口状态。
    from windows.payment.details import MonthDetailDialog
    dlg = MonthDetailDialog(None, model, r_mai, CUTOVER)
    try:
        assert dlg.value_of("支付状态") == "买断"
        assert "自动延续" in dlg.value_of("来源")
        assert dlg.value_of("支付状态（接口）") == ""
    finally:
        dlg.close()
        dlg.deleteLater()


def test_unpaid_month_bill_without_order_is_fetched_and_matched():
    # 锦屹场景：合同生效中，12 月账单已生成但未下单支付（leaseOrderId 为 null），
    # leaseOrder/list 里只有 5~11 月已付订单；账单表与合同表仍能完整拼出合同号、金额与未付状态。
    dec_bill = {
        "id": 1222, "contractId": 89, "contractNo": None, "clubName": None, "leaseOrderId": None,
        "year": 2026, "month": 12, "startTime": "2026-12-15", "endTime": "2027-01-14",
        "equipmentNum": 2, "payNum": 2, "rent": 350, "totalRent": 700, "price": 700,
        "payableAmount": None, "paymentState": 0, "isTrial": 0, "delFlag": "0",
    }
    paid_nov = dict(dec_bill, id=1221, leaseOrderId=705, month=11, paymentState=1, payableAmount=700)
    session = FakeSession({
        "contractInfo/list": lambda params: (
            {"code": 200, "total": 1, "rows": [dec_bill]}
            if params.get("year") == 2026 and params.get("month") == 12 else
            {"code": 200, "total": 0, "rows": []}),
        "contract/list": {"code": 200, "total": 1, "rows": [
            {"id": 89, "contractNo": "xq20250815000039", "clubName": "锦屹桌球俱乐部", "equipmentNum": 2,
             "totalRent": 700, "startTime": "2025-08-15", "contractState": "EFFECTIVE"}]},
        "leaseOrder/list": {"code": 200, "total": 1, "rows": [
            {"id": 705, "months": "2026-11", "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
        "contractInfoList/705": {"code": 200, "data": [paid_nov]},
    })
    bills = client(session).fetch(CUTOVER, lambda *_: None)
    assert len(bills) == 1
    b = bills[0]
    assert (b.id, b.contract, b.club, b.state, b.payment, b.count, b.payable) == (
        "1222", "xq20250815000039", "锦屹桌球俱乐部", "0", "未付", 2, "700")
    assert b.rent == "350" and b.total_rent == "700" and b.positive and b.order == ""
    assert not b.channel and b.order_original == "700"

    r1 = replace(binding(), row=1265, no="35-04", club="锦屹桌球俱乐部", code="xq20250815000039",
                 venue="35号")
    r2 = replace(r1, row=1266, no="35-01")
    meta = {"contracts": {"89": session.mapping["contract/list"]["rows"][0]}}
    model = CollectionView(Ledger([r1, r2]).synced(CUTOVER, bills, meta))
    assert model.payment(r1, CUTOVER) == "未付" and model.payment(r2, CUTOVER) == "未付"
    assert model.unmatched[CUTOVER] == []
    assert model.groups(CUTOVER)[2] == [[r1, r2]]


def test_free_grant_carries_forward_and_venue_blank_row_still_matches():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    hist_mz = {m: ("免赠" if m >= "2026-09" else "已付") for m in HISTORY}
    r_mz = replace(binding(), row=20, no="05-01", code="", history=hist_mz)
    # 免赠桌若当月真匹配到接口已付账单，仍按接口显示已付（真实缓存中 22 行已付即如此）
    r_mz_paid = replace(r_mz, row=21, no="05-02", code="C-MZ")
    b_paid = entry(id="b-mz", contract="C-MZ", club="甲球房", state="1")
    ledger = Ledger([r_mz, r_mz_paid]).synced(CUTOVER, [b_paid])
    model = CollectionView(ledger)
    assert model.payment(r_mz, CUTOVER) == "免赠"
    assert model.payment(r_mz, "2027-01") == "免赠"
    assert model.payment(r_mz_paid, CUTOVER) == "已付"
    # 2027-01 未匹配：上一月 12 月 r_mz_paid 是已付而非免赠，延续中断显示待同步
    assert model.payment(r_mz_paid, "2027-01") == "待同步"

    from windows.payment.details import MonthDetailDialog
    dlg = MonthDetailDialog(None, model, r_mz, CUTOVER)
    try:
        assert dlg.value_of("支付状态") == "免赠" and "自动延续" in dlg.value_of("来源")
    finally:
        dlg.close()
        dlg.deleteLater()

    # 博威凯顺场景：合同号精确匹配两行，其中一行 venue/club 在 Excel 留空，不再拦截状态写入
    r1 = replace(binding(), row=1154, club="博威凯顺台球培训中心", no="69-04", venue="69号", code="2026082601")
    r2 = replace(binding(), row=1155, club="", no="69-01", venue="", code="2026082601")
    b_unpaid = entry(id="3774", contract="2026082601", club="博威凯顺台球培训中心", state="0", count=2, pay_count=2)
    m2 = CollectionView(Ledger([r1, r2]).synced(CUTOVER, [b_unpaid]))
    assert m2.unmatched[CUTOVER] == []
    assert m2.payment(r1, CUTOVER) == "未付" and m2.payment(r2, CUTOVER) == "未付"
    assert (1154, CUTOVER) in m2.strict_matched and (1155, CUTOVER) not in m2.strict_matched

    # 无合同号也无球房名的孤儿账单不进冲突列表
    orphan = entry(id="9398", contract="", club="", state="1", count=5)
    m3 = CollectionView(Ledger([r1]).synced(CUTOVER, [orphan]))
    assert m3.unmatched[CUTOVER] == [] and m3.matches == {}


def test_fetch_skips_expired_unpaid_and_orphan_bills():
    bills_rows = [
        {"id": 1, "contractId": 10, "year": 2026, "month": 12, "equipmentNum": 1, "paymentState": 0, "price": 350, "isTrial": 0},
        {"id": 2, "contractId": 11, "year": 2026, "month": 12, "equipmentNum": 5, "paymentState": 0, "price": 1750, "isTrial": 0},
        {"id": 3, "contractId": 11, "year": 2026, "month": 12, "equipmentNum": 5, "paymentState": 1, "price": 1750, "isTrial": 0, "leaseOrderId": 50},
        {"id": 4, "contractId": 455, "clubId": 473, "year": 2026, "month": 12, "equipmentNum": 5, "paymentState": 1, "price": 1400, "isTrial": 0},
    ]
    cmap_rows = [
        {"id": 10, "contractNo": "B-OK", "clubName": "生效球房", "contractState": "EFFECTIVE"},
        {"id": 11, "contractNo": "B-EXP", "clubName": "换签旧合同", "contractState": "EXPIRED"},
    ]
    session = FakeSession({
        "contractInfo/list": {"code": 200, "total": len(bills_rows), "rows": bills_rows},
        "contract/list": {"code": 200, "total": len(cmap_rows), "rows": cmap_rows},
        "contract/455": {"code": 200, "data": {"id": 455, "contractNo": None, "clubName": None}},
        "leaseOrder/list": {"code": 200, "total": 1, "rows": [{"id": 50, "months": "2026-12", "paymentState": "PAY_SUCCESS", "paymentMethod": "WX_PAY"}]},
        "contractInfoList/50": {"code": 200, "data": [bills_rows[2]]},
        "paymentRecords/50": {"code": 200, "data": [{"paymentState": "PAY_SUCCESS", "paymentMethod": "MANUAL"}]},
    })
    got = {b.id: b for b in client(session).fetch(CUTOVER, lambda *_: None)}
    assert set(got) == {"1", "3"}
    assert got["1"].state == "0" and got["1"].contract == "B-OK"
    assert got["3"].state == "1" and got["3"].channel == "MANUAL"


def test_table_meta_fields_sort_export_and_persistence(tmp_path, monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    r1 = replace(binding(), row=10, club="甲球房", no="35-01", venue="35号", code="C-EXCEL1")
    r2 = replace(r1, row=11, no="35-02", venue="35号", code="")
    r3 = replace(r1, row=12, club="乙球房", no="76-01", venue="76号", code="C-EXCEL2")
    meta = {
        "equipments": [
            {"id": 1, "tableNo": "35-01", "clubName": "甲球房", "contractId": 139, "contractNo": "C-1",
             "installTime": "2026-10-01", "createTime": "2026-10-01 10:00"},
            {"id": 2, "tableNo": "35-02", "clubName": "甲球房", "contractId": None, "contractNo": "",
             "installTime": "2026-10-03", "createTime": "2026-10-01 10:00"},
            {"id": 3, "tableNo": "76-01", "clubName": "乙球房", "contractId": 88, "contractNo": "C-88",
             "installTime": "2026-08-15", "createTime": "2026-08-15 09:00"},
        ],
        "contracts": {
            "139": {"contractNo": "C-CONTRACT1", "startTime": "2026-04-01"},
            "88": {"contractNo": "C-88", "startTime": "2026-08-01"},
        },
        "cancel_dates": [{"name": "76-01", "roomName": "乙球房", "roomCode": "76号", "cancelOrderDate": "2026-11-20"}],
    }
    ledger = Ledger([r1, r2, r3]).synced(CUTOVER, [entry()], meta)
    path = tmp_path / "cache.json"
    ledger.save(path)
    loaded = Ledger.load(path)
    assert loaded.table_meta["contracts"]["139"]["startTime"] == "2026-04-01"
    # 不重新传 table_meta 的 synced / with_manual_link 保留元数据
    assert loaded.synced("2027-01", [entry()]).table_meta == loaded.table_meta
    assert loaded.with_manual_link("b1", [10]).table_meta == loaded.table_meta

    from windows.payment.detail_widgets import DetailValue
    from windows.payment import PaymentHub, PaymentSession, page as mod
    model = CollectionView(loaded)
    f1 = model.table_fields(r1)
    assert f1 == {"install_time": "2026-10-01", "contract_start": "2026-04-01",
                  "contract_no": "C-CONTRACT1", "cancel_date": ""}
    # r2 设备未绑合同，保留安装时间。
    f2 = model.table_fields(r2)
    assert f2["install_time"] == "2026-10-03" and f2["contract_no"] == ""
    f3 = model.table_fields(r3)
    assert f3["cancel_date"] == "2026-11-20" and f3["contract_start"] == "2026-08-01"

    session = PaymentSession(None, tmp_path / "c.json", tmp_path / "none.xlsx")
    session.sign_in("offline")
    session.ledger = loaded
    session.model = model
    hub = PaymentHub(session=session)
    try:
        tables = hub.tables_page
        tables._set_data(loaded, model)
        tables._render()
        for col_title in ("合同编号", "合同开始时间", "安装时间", "退单日期"):
            assert col_title in tables.headers
        cells = {tables.headers[c]: tables.table.item(0, c).text() for c in range(len(tables.headers))}
        # 默认桌号自然序：35-01 行展示安装时间与合同编号，空日期显示为 —
        assert cells["安装时间"] == "2026-10-01" and cells["合同编号"] == "C-CONTRACT1"
        assert cells["退单日期"] == "—"
        # 点「安装时间」表头降序排序，最新安装日期排最前
        col_idx = tables.headers.index("安装时间")
        tables.table.horizontalHeader().sectionClicked.emit(col_idx)
        tables.table.horizontalHeader().sectionClicked.emit(col_idx)
        assert tables._sort_desc and tables.table.item(0, col_idx).text() == "2026-10-03"

        captured = {}
        monkeypatch.setattr(mod, "export_xlsx", lambda p, header, rows, **kw: captured.update(h=header, r=rows) or len(rows))
        monkeypatch.setattr(mod.QFileDialog, "getSaveFileName", lambda *a, **k: (str(tmp_path / "out.xlsx"), ""))
        tables._export()
        for col_title in ("合同编号", "合同开始时间", "安装时间", "退单日期"):
            assert col_title in captured["h"]
        ci = captured["h"].index("退单日期")
        assert any(row[ci] == "2026-11-20" for row in captured["r"])

        dlg = mod.MonthDetailDialog(hub, model, r3, CUTOVER)
        try:
            fields = {w.accessibleName(): w.raw for w in dlg.archive.body.findChildren(DetailValue)}
            assert fields["安装时间"] == f3["install_time"]
            assert fields["退单日期"] == "2026-11-20" and fields["合同开始"] == "2026-08-01"
        finally:
            dlg.close()
            dlg.deleteLater()
    finally:
        hub.close()
        hub.deleteLater()


def test_lease_client_table_meta_and_fetch_bills_with_meta(monkeypatch):
    import workers.payment_worker as wmod
    from workers.table_worker import BASE_URL as LX_URL

    eqs = [{"id": i, "tableNo": f"10-{i:02d}", "clubName": "测试排除" if i == 99 else "甲球房",
            "contractId": 139 if i == 1 else (500 if i == 2 else None), "contractNo": "",
            "installTime": "2026-10-01", "createTime": "2026-10-01 08:00", "delFlag": "0"}
           for i in (1, 2)] + [{"id": 99, "tableNo": "10-99", "clubName": "test", "delFlag": "2"}]
    session = FakeSession({
        "equipment/list": {"code": 200, "total": len(eqs), "rows": eqs},
        "trialContract/list": {"code": 200, "total": 0, "rows": []},
        "contract/list": {"code": 200, "total": 1, "rows": [
            {"id": 139, "contractNo": "C-139", "clubName": "甲球房", "startTime": "2026-04-01"}]},
        "contract/500": {"code": 200, "data": {"id": 500, "contractNo": "C-500", "startTime": "2026-05-01"}},
        "listext": {"code": 200, "data": {"count": 3, "lists": [
            {"name": "10-01", "roomName": "甲球房", "roomCode": "10号", "cancelOrderDate": "2026-11-01"},
            {"name": "10-03", "roomName": "甲球房", "roomCode": "10号", "cancelOrderDate": "2026-11-02"},
            {"name": "10-04", "roomName": "甲球房", "roomCode": "10号", "cancelOrderDate": None}]}},
    })
    monkeypatch.setattr(wmod.requests, "Session", lambda: session)

    client_ = wmod.LeaseClient(service_url(), "tok", session, lambda: False)
    meta = client_.table_meta()
    assert len(meta["equipments"]) == 2  # delFlag=2 已剔除
    assert meta["contracts"]["500"]["startTime"] == "2026-05-01"  # 并发补查非主合同 500 成功
    assert meta["contracts"]["139"]["contractNo"] == "C-139"
    assert len(meta["cancel_dates"]) == 2 and meta["warning"] == ""

    # listext 接口故障时降级保留主设备/合同数据并写 warning
    session_fail = FakeSession(dict(session.mapping, **{"listext": {"code": 500, "msg": "down"}}))
    client_fail = wmod.LeaseClient(service_url(), "tok", session_fail, lambda: False)
    meta2 = client_fail.table_meta()
    assert meta2["cancel_dates"] == [] and meta2["warning"]
def test_contract_bridge_matches_unrecorded_code_and_keeps_no_equipment_fallback():
    # 星秀场景：接口合同 2026091002 绑了 07-01（接口球房名星秀台球房），台账里球房叫 MK台球俱乐部、
    # code 为空，同球房还有买断行凑不齐同球房空闲数，靠合同绑定桌号命中唯一行。
    rows = [
        replace(binding(), row=1418, no="07-04", club="MK台球俱乐部", venue="07号", code="", kind="拆除"),
        replace(binding(), row=1419, no="07-03", club="MK台球俱乐部", venue="07号", code="",
                history={**binding().history, "2026-11": "买断"}),
        replace(binding(), row=1420, no="07-02", club="MK台球俱乐部", venue="07号", code="",
                history={**binding().history, "2026-11": "买断"}),
        replace(binding(), row=1421, no="07-01", club="MK台球俱乐部", venue="07号", code="", kind="月收"),
        # 八号基地场景：合同 20261210 在合同表存在，但一台设备都没绑，Excel code 为空，仍走同球房兜底。
        *[replace(binding(), row=538 + i, no=f"274-{21 - i}", club="八号基地·竞技馆", venue="274号",
                  code="", kind="试用") for i in range(5)],
    ]
    meta = {
        "contracts": {"305": {"contractNo": "2026091002", "startTime": "2026-09-01"},
                      "624": {"contractNo": "20261210", "startTime": "2026-10-01"}},
        "equipments": [
            {"id": 1558, "tableNo": "07-01", "clubName": "星秀台球房", "contractId": 305, "contractNo": "2026091002"},
            {"id": 1556, "tableNo": "07-03", "clubName": "星秀台球房", "contractId": None, "contractNo": ""},
            {"id": 1557, "tableNo": "07-02", "clubName": "星秀台球房", "contractId": None, "contractNo": ""},
        ],
        "cancel_dates": [],
    }
    bills = [
        entry(id="6405", contract="2026091002", club="星秀台球房", state="0", count=1, pay_count=None),
        entry(id="11601", contract="20261210", club="八号基地·竞技馆", state="1", count=5, pay_count=5),
    ]
    ledger = Ledger(rows, table_meta=meta).synced(CUTOVER, bills)
    view = CollectionView(ledger)
    assert view.unmatched[CUTOVER] == []
    assert view.payment(rows[3], CUTOVER) == "未付"
    assert (1421, CUTOVER) in view.bridge_matched
    assert (1421, CUTOVER) not in view.strict_matched
    assert view.eligible(rows[3], CUTOVER) is False
    assert view.payment(rows[0], CUTOVER) == "无合同"
    assert view.payment(rows[1], CUTOVER) == "买断"
    assert view.payment(rows[2], CUTOVER) == "买断"
    assert all(view.payment(rows[4 + i], CUTOVER) == "已付" for i in range(5))
    assert all((r.row, CUTOVER) in view.club_matched for r in rows[4:])

    from windows.payment.common import _match_kind
    assert _match_kind(view, 1421, CUTOVER) == "合同设备匹配"
    assert _match_kind(view, 1421, CUTOVER, detailed=True) == "合同绑定设备自动归属"

    # 桌数与绑定设备数对不上时不走桥接，避免只挂部分桌台；无 table_meta 时行为完全照旧。
    mismatched = Ledger(rows[:4], table_meta=meta).synced(
        CUTOVER, [entry(id="6405", contract="2026091002", club="星秀台球房", state="0", count=2)])
    mv = CollectionView(mismatched)
    assert mv.matches == {} and [b.id for b in mv.unmatched[CUTOVER]] == ["6405"]
    no_meta = CollectionView(Ledger(rows[:4]).synced(
        CUTOVER, [entry(id="6405", contract="2026091002", club="星秀台球房", state="0", count=1)]))
    assert no_meta.matches == {} and no_meta.bridge_matched == set()
