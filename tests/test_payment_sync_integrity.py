"""从模拟账单响应到重导后的催款名单。"""
from dataclasses import replace

from core.payment_ledger import Binding, CollectionView, CUTOVER, Ledger
from workers.payment_worker import LeaseClient


def test_deleted_bill_and_reassigned_sheet_row(monkeypatch, formal_meta):
    client = object.__new__(LeaseClient)
    client.api_base = ""
    client.cancelled = lambda: False
    base = dict(year=2026, month=12, id=1, paymentState=0, equipmentNum=1,
                isTrial=0, price=100, leaseOrderId=11)
    deleted = dict(base, id=2, delFlag="2")
    monkeypatch.setattr(client, "_paged", lambda *a, **kw: [base, deleted])
    monkeypatch.setattr(client, "_contract_map", lambda rows: {})
    monkeypatch.setattr(client, "orders", lambda: [{"id": 11}, {"id": 12}])
    details = []

    def get(path):
        if path.startswith("contractInfoList/"):
            return {"data": [base, dict(deleted, delFlag="0")]}
        details.append(path)
        return {"data": {"id": 11, "clubName": "甲", "contractNo": "C"} if path == "11" else {}}

    monkeypatch.setattr(client, "get", get)
    bills = client.fetch(CUTOVER, lambda *_: None)
    assert [(b.id, b.club, b.contract) for b in bills] == [("1", "甲", "C")]
    assert details == ["11"]
    desk = Binding(3, "甲", "V", "N", "C", "", "", "", "", {})
    ledger = Ledger([desk]).synced(CUTOVER, bills).with_manual_link("1", [3])
    assert not CollectionView(ledger).eligible(desk, CUTOVER)
    ledger = ledger.synced(CUTOVER, bills, formal_meta(desk))
    assert CollectionView(ledger).eligible(desk, CUTOVER)
    other = replace(desk, club="乙", venue="W", no="M", code="D")
    view = CollectionView(ledger.imported([other]))
    assert not view.eligible(other, CUTOVER)
    assert view.unmatched[CUTOVER] == bills
