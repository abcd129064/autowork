"""用内存数据库和项目 MySQL 适配器验证收款事务与双端版本检查。"""

import re
import sqlite3
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger
from database import backend, payment_db
from database.payment_codec import PRIMARY_KEYS, TABLE_COLUMNS


def _params(values):
    # SQLite 无原生 Decimal 类型，金额以文本传入，保留分位精度。
    return tuple(str(v) if isinstance(v, (datetime, Decimal)) else v for v in values)


class _Cursor(sqlite3.Cursor):
    def _sql(self, sql):
        self.connection.store.calls.append(sql)
        if sql == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ":
            return "PRAGMA read_uncommitted=0"
        sql = re.sub(r"\s+FOR (?:UPDATE|SHARE)\b", "", sql, flags=re.I)
        return sql.replace("%s", "?")

    def execute(self, sql, params=()):
        return super().execute(self._sql(sql), _params(params))

    def executemany(self, sql, params):
        return super().executemany(self._sql(sql), map(_params, params))


class _Connection(sqlite3.Connection):
    def cursor(self):
        return super().cursor(factory=_Cursor)

    def begin(self):
        self.execute("BEGIN")

    def close(self):
        self.store.closed += 1
        super().close()

    def rollback(self):
        self.store.rollbacks += 1
        super().rollback()


@pytest.fixture
def server(monkeypatch):
    # 每次调用新建独立连接，共享的内存库由测试持有到断言结束。
    uri = f"file:payments_{uuid4().hex}?mode=memory&cache=shared"
    keeper = sqlite3.connect(uri, uri=True, isolation_level=None)
    db = SimpleNamespace(sql=keeper, calls=[], opened=0, closed=0, rollbacks=0, enabled=True, generation=1)
    keeper.execute("CREATE TABLE payment_ledger_state (state_id INTEGER PRIMARY KEY, revision INTEGER,"
                   "schema_version INTEGER DEFAULT 1, table_meta TEXT NOT NULL)")
    constraints = {
        "payment_history": "FOREIGN KEY(binding_row) REFERENCES payment_bindings(binding_row)",
        "payment_bills": "FOREIGN KEY(bill_month) REFERENCES payment_months(bill_month)",
        "payment_contract_tables": "FOREIGN KEY(bill_month) REFERENCES payment_months(bill_month)",
        "payment_manual_links": "UNIQUE(bill_month, bill_id)",
        "payment_manual_desks": "FOREIGN KEY(bill_month, bill_id) REFERENCES payment_manual_links(bill_month, bill_id)",
    }
    for table, fields in TABLE_COLUMNS.items():
        pk = ", ".join(PRIMARY_KEYS[table])
        suffix = f", {constraints[table]}" if table in constraints else ""
        keeper.execute(f"CREATE TABLE {table} ({', '.join(fields)}, PRIMARY KEY ({pk}){suffix})")
    keeper.execute("CREATE UNIQUE INDEX desk_row ON payment_manual_desks (bill_month, binding_row)")
    keeper.execute("CREATE UNIQUE INDEX desk_device ON payment_manual_desks (bill_month, device_id)")

    def connect():
        db.opened += 1
        conn = sqlite3.connect(uri, uri=True, isolation_level=None, factory=_Connection)
        conn.store = db
        conn.execute("PRAGMA foreign_keys=ON")
        return backend.MysqlConnectionAdapter(conn)

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: db.enabled)
    monkeypatch.setattr(backend, "mysql_settings_generation", lambda: db.generation)
    monkeypatch.setattr(backend, "create_mysql_connection", connect)
    yield db
    keeper.close()
    assert db.opened == db.closed


def _ledger():
    row = Binding(2, "甲球房", "1", "01", "C1", "小陈", "月收", "生效中", "普通",
                  {month: "未付" for month in HISTORY})
    bill = Bill("001", "C1", "甲球房", "", 1, "1", False, "350.00", "0009", rent="350")
    return Ledger([row, replace(row, row=3, no="02")], {CUTOVER: [bill]},
                  updated={CUTOVER: "2027-01-01 00:12"}, table_meta={"warning": ""})


def _writes(server):
    return {match.group(1) for sql in server.calls
            if (match := re.match(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+`?(payment_\w+)", sql, re.I))}


def test_empty_store_needs_explicit_initialization(server):
    assert payment_db.enabled()
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.load()
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.revision()
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.initialize(Ledger())
    ledger = _ledger()
    assert payment_db.initialize(ledger) == 1
    assert payment_db.load() == (ledger, 1)
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.initialize(replace(ledger, table_meta={"warning": "旧电脑"}))
    assert payment_db.load() == (ledger, 1)


def test_unversioned_data_cannot_be_overwritten_by_initialization(server):
    server.sql.execute("INSERT INTO payment_bindings (binding_row) VALUES (99)")
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.initialize(_ledger())
    assert server.sql.execute("SELECT binding_row FROM payment_bindings").fetchall() == [(99,)]
    assert server.sql.execute("SELECT COUNT(*) FROM payment_ledger_state").fetchone() == (0,)


def test_revision_conflict_preserves_newer_changes_and_history(server):
    payment_db.initialize(_ledger())
    home, old = payment_db.load()
    office, version = payment_db.load()
    updated = office.with_manual_link("001", [2])
    server.calls.clear()
    assert payment_db.save(updated, version) == 2
    assert _writes(server) == {"payment_ledger_state", "payment_manual_links", "payment_manual_desks"}
    assert any("FOR UPDATE" in stmt.upper() for stmt in server.calls)
    assert payment_db.revision() == 2
    with pytest.raises(payment_db.RevisionConflict):
        payment_db.save(home.with_manual_link("001", [3]), old)
    assert payment_db.load() == (updated, 2)

    # 再次保存同一快照不应发写操作，也不应使另一端误判版本有变化。
    server.calls.clear()
    assert payment_db.save(updated, 2) == 2
    assert not _writes(server)
    assert payment_db.save(office, 2) == 3
    assert payment_db.load() == (office, 3)


def test_damaged_or_empty_history_cannot_replace_server_data(server):
    original = _ledger()
    payment_db.initialize(original)
    for invalid in (Ledger(), replace(original, bindings=[replace(original.bindings[0], history={})])):
        with pytest.raises(payment_db.PaymentStoreError):
            payment_db.save(invalid, 1)
    assert payment_db.load() == (original, 1)
    server.sql.execute("DELETE FROM payment_history WHERE binding_row=2 AND bill_month='2026-04'")
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.load()


def test_failed_write_rolls_back_all_changed_tables(server):
    original = _ledger()
    payment_db.initialize(original)
    server.sql.execute("CREATE TRIGGER fail_desk BEFORE INSERT ON payment_manual_desks "
                       "BEGIN SELECT RAISE(ABORT, 'desk failed'); END")
    changed = replace(original.with_manual_link("001", [2]), table_meta={"warning": "待核"})
    before = server.rollbacks
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.save(changed, 1)
    assert server.rollbacks > before
    assert payment_db.load() == (original, 1)
    assert not server.sql.execute("SELECT * FROM payment_manual_links").fetchall()


def test_disabled_mode_never_opens_a_connection(server):
    server.enabled = False
    assert not payment_db.enabled()
    for operation in (payment_db.revision, payment_db.load, lambda: payment_db.initialize(_ledger()),
                      lambda: payment_db.save(_ledger(), 1)):
        with pytest.raises(payment_db.PaymentStoreError):
            operation()
    assert server.opened == 0


def test_generation_change_during_save_aborts_commit(server, monkeypatch):
    original = _ledger()
    payment_db.initialize(original)
    execute = _Cursor._sql

    def change_settings(cursor, sql):
        if "INSERT" in sql.upper() and "payment_manual_desks" in sql:
            server.generation += 1
        return execute(cursor, sql)

    monkeypatch.setattr(_Cursor, "_sql", change_settings)
    with pytest.raises(payment_db.PaymentStoreError):
        payment_db.save(original.with_manual_link("001", [3]), 1)
    assert server.generation > 1
    assert payment_db.load() == (original, 1)


def test_probe_only_reads_revision_and_rejects_unknown_schema(server):
    payment_db.initialize(_ledger())
    server.calls.clear()
    assert payment_db.revision() == 1
    queries = [sql.lower() for sql in server.calls if sql.upper().startswith("SELECT")]
    assert len(queries) == 1 and "payment_ledger_state" in queries[0] and "table_meta" not in queries[0]
    server.sql.execute("UPDATE payment_ledger_state SET schema_version=99")
    for operation in (payment_db.load, payment_db.revision, lambda: payment_db.save(_ledger(), 1)):
        with pytest.raises(payment_db.PaymentStoreError):
            operation()


def test_readback_mismatch_aborts_first_migration_and_allows_retry(server):
    # 模拟数据库接受了写入但字段发生截断，第一次迁移不能留下半份快照。
    server.sql.execute("CREATE TRIGGER truncate_history AFTER INSERT ON payment_history "
                       "BEGIN UPDATE payment_history SET raw_status=''; END")
    ledger = _ledger()
    with pytest.raises(payment_db.PaymentStoreError, match="回读"):
        payment_db.initialize(ledger)
    for table in ("payment_ledger_state", *TABLE_COLUMNS):
        assert server.sql.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
    server.sql.execute("DROP TRIGGER truncate_history")
    assert payment_db.initialize(ledger) == 1
    assert payment_db.load() == (ledger, 1)


def test_replace_bound_history_and_sync_month_in_foreign_key_order(server):
    ledger = _ledger()
    payment_db.initialize(ledger)
    changed = replace(ledger, bindings=[replace(ledger.bindings[0], remark="改号")],
                      snapshots={**ledger.snapshots, "2027-01": []},
                      bridge_by_month={CUTOVER: {"C1": ["02"]}, "2027-01": {}})
    assert payment_db.save(changed, 1) == 2
    assert payment_db.load() == (changed, 2)
    assert payment_db.save(ledger, 2) == 3
    assert payment_db.load() == (ledger, 3)


def test_connection_failure_hides_driver_details(server, monkeypatch):
    def fail():
        raise RuntimeError("sensitive driver details")

    monkeypatch.setattr(backend, "create_mysql_connection", fail)
    with pytest.raises(payment_db.PaymentStoreError) as error:
        payment_db.load()
    assert "sensitive" not in str(error.value)
