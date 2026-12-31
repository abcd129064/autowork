"""离线验证收款台账拆表、回读及无效数据拦截。"""

import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import pytest

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger, _BillingStart
from database import backend
from database.payment_codec import PRIMARY_KEYS, TABLE_COLUMNS, decode, encode, pack_meta


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)


def binding(number=2):
    history = {m: "/" for m in HISTORY}
    history.update({"2026-09": "", "2026-10": "已付（转账）", "2026-11": "未付 "})
    return Binding(number, "甲球房", "001", "01-A", "C1\nC2", "小陈", "月收", "生效中", "普通",
                   history, "01-B", "01-C", "8", "01-B 改为 01-A")


def bill(key="001", **changes):
    return replace(Bill(key, "C1", "甲球房", "01-A", 2, "1", False, "350.00", "0005"), **changes)


def roundtrip(ledger):
    # 模拟关系表乱序返回、JSON 对象重排和 TINYINT 转为整数。
    meta = json.loads(json.dumps(pack_meta(ledger), sort_keys=True))
    rows = encode(ledger)
    assert rows.keys() == PRIMARY_KEYS.keys() == TABLE_COLUMNS.keys()
    for table, values in rows.items():
        values.reverse()
        for i, args in enumerate(values):
            assert len(args) == len(TABLE_COLUMNS[table])
            values[i] = tuple(int(v) if isinstance(v, bool) else v for v in args)
    for i, args in enumerate(rows["payment_bills"]):
        rows["payment_bills"][i] = (*args[:-1], json.dumps(json.loads(args[-1]), sort_keys=True))
    restored = decode(meta, rows)
    assert restored == ledger
    return restored


def test_sources_history_and_billing_starts_roundtrip():
    primary = bill("z", trial=True, order_no="000092", issue="数量异常", pay_count=-1, channel="WX_PAY")
    ledger = Ledger(
        bindings=[binding(), replace(binding(33), no="02-A")],
        snapshots={CUTOVER: [primary, bill("a", trial=None)], "2027-01": [bill("z")]},
        updated={CUTOVER: "2026-12-30 00:05", "2027-01": "2027-01-10 15:45:00"},
        table_meta={"contracts": {"C1": {}}, "warning": "", "equipments": [{"id": "003"}]},
        bridge_by_month={CUTOVER: {"C1": ["B", "A"], "C2": ["A"], "C3": []}, "2027-01": {}},
        related_bills={CUTOVER: [bill("z", refund=True)], "2026-11": [bill("补缴")]},
        billing_starts={"C1": _BillingStart("甲球房", "001", "2027-01", {"8": "01-A", "9": "02-A"})},
    )
    stored = encode(ledger)
    assert stored["payment_months"][1] == (CUTOVER, 1, 1, datetime(2026, 12, 30, 0, 5))
    assert len(stored["payment_history"]) == 2 * len(HISTORY)
    restored = roundtrip(ledger)
    assert restored.snapshots[CUTOVER][0].trial is True
    assert restored.bills_for(CUTOVER)[0].refund is True
    assert restored.bills_for("2027-01")[0].refund is False
    assert "_payment_codec" not in ledger.table_meta


def test_empty_periods_are_distinct_from_missing_periods():
    assert roundtrip(Ledger()) == Ledger()
    ledger = Ledger(snapshots={CUTOVER: []}, related_bills={"2027-01": []},
                    bridge_by_month={"2027-02": {}}, updated={"2027-03": ""})
    assert encode(ledger)["payment_months"] == [
        (CUTOVER, 1, 1, None), ("2027-01", 0, 0, None),
        ("2027-02", 0, 1, None), ("2027-03", 0, 0, None),
    ]
    roundtrip(ledger)


def test_invalid_amounts_preserved_without_rounding_or_float_conversion():
    item = bill(payable=" 00350.00 ", order_original="9999999999999999.9999", order_price="",
                rent="非数字", total_rent="1e+16", bill_price="-1.20000",
                discount_amount="0.00001", bill_payable="NaN")
    ledger = Ledger(snapshots={CUTOVER: [item]})
    data = dict(zip(TABLE_COLUMNS["payment_bills"], encode(ledger)["payment_bills"][0]))
    assert data["payable"] == Decimal("350")
    assert data["order_original"] == Decimal(item.order_original)
    assert data["bill_price"] == Decimal("-1.2")
    for name in ("order_price", "rent", "total_rent", "discount_amount", "bill_payable"):
        assert data[name] is None
        assert json.loads(data["raw_amounts"])[name] == getattr(item, name)
    roundtrip(ledger)


def test_manual_desks_keep_signed_rows_and_verify_device_per_period():
    ledger = Ledger(
        bindings=[binding()],
        snapshots={CUTOVER: [bill("A")], "2027-01": [bill("B")]},
        related_bills={"2026-11": [bill("C")]},
        manual_links={"A": [2, -9], "B": [2], "C": [2], "失效": []},
        table_meta={"roster": [
            {"id": 8, "name": "01-A", "roomName": "甲球房", "roomCode": "001"},
            {"id": 9, "name": "01-D", "roomName": "甲球房", "roomCode": "001"},
        ]},
    )
    rows = encode(ledger)
    assert set(rows["payment_manual_desks"]) == {
        ("A", CUTOVER, 2, 8), ("A", CUTOVER, -9, 9),
        ("B", "2027-01", 2, 8), ("C", "2026-11", 2, None),
    }
    assert ("失效", None) in rows["payment_manual_links"]
    roundtrip(ledger)


def test_ambiguous_manual_links_do_not_give_first_claim_priority():
    ledger = Ledger(
        snapshots={CUTOVER: [bill(key) for key in "ABCDE"], "2027-01": [bill("A")]},
        manual_links={"A": [1], "B": [2, 3], "C": [2], "D": [], "E": [-55], "失联": [-7]},
    )
    rows = encode(ledger)
    assert rows["payment_manual_desks"] == [("E", CUTOVER, -55, 55)]
    assert dict(rows["payment_manual_links"]) == {
        "A": None, "B": CUTOVER, "C": CUTOVER, "D": CUTOVER, "E": CUTOVER, "失联": None,
    }
    roundtrip(ledger)


@pytest.mark.parametrize("ledger", [
    Ledger([binding(0)]),
    Ledger([replace(binding(), history={})]),
    Ledger([replace(binding(), remark="长" * 22000)]),
    Ledger(snapshots={"2026-13": []}),
    Ledger(snapshots={CUTOVER: [bill(), bill()]}),
    Ledger(snapshots={CUTOVER: [bill("A"), bill("A ")]}),
    Ledger(snapshots={CUTOVER: [bill(order_no="0" * 129)]}),
    Ledger(snapshots={CUTOVER: [bill(pay_count=2**31)]}),
    Ledger(bridge_by_month={CUTOVER: {"x": ["a", "a"]}}),
    Ledger(billing_starts={"C1": _BillingStart("甲", "1", CUTOVER, {"001": "A"})}),
])
def test_encode_rejects_values_not_representable_in_mysql(ledger):
    with pytest.raises(ValueError):
        encode(ledger)


def test_decode_rejects_incomplete_or_mixed_records():
    ledger = Ledger(bindings=[binding()], snapshots={CUTOVER: [bill()]},
                    manual_links={"001": [2]}, billing_starts={
                        "C1": _BillingStart("甲", "1", CUTOVER, {"8": "A", "9": "B"})})
    rows = encode(ledger)
    for table in ("payment_history", "payment_months", "payment_manual_links"):
        with pytest.raises(ValueError):
            decode({}, {**rows, table: []})
    starts = rows["payment_billing_starts"]
    starts[0] = (*starts[0][:-1], "2027-01")
    with pytest.raises(ValueError, match="起收月"):
        decode({}, rows)
    with pytest.raises(ValueError, match="保留字段"):
        pack_meta(Ledger(table_meta={"_payment_codec": "已占用"}))
