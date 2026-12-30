"""跨库写入和全量同步的离线回归。"""
import sqlite3
from contextlib import closing

import pytest

from database import aftersale_db, backend, ledger_db, schema, table_db, worklog_db
from database.record_identity import write_ref
from workers.table_worker import TableFetchWorker


@pytest.fixture
def db(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as conn:
        monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
        monkeypatch.setattr(table_db, "get_conn", lambda: conn)
        for table in ("ledger_records", "aftersale_records", "worklog_records"):
            conn.executescript(schema.to_sqlite_ddl(table))
            if table != "worklog_records":
                conn.execute(f"INSERT INTO {table}(id, record_uuid) VALUES (7, 'B')")
        conn.commit()
        yield conn


def test_route_change_rejects_unrelated_id(db):
    ref = write_ref({"id": 7, "record_uuid": "A"})
    for fn, args in (
        (ledger_db.delete_record, (ref,)),
        (ledger_db.delete_records, ([(7, "B"), ref],)),
        (ledger_db.update_record, (7, {"kind": "other", "record_uuid": "A"})),
        (aftersale_db.update_record, ({"id": 7, "record_uuid": "A"},)),
        (ledger_db.update_record, (ref, {"kind": "other"})),
        (aftersale_db.delete_record, (ref,)),
        (aftersale_db.delete_records, ([(7, "B"), ref],)),
        (aftersale_db.mark_resolved_batch, ([ref],)),
        (aftersale_db.restore_resolved, ({ref: "是"},)),
    ):
        with pytest.raises(ValueError):
            fn(*args)
        assert not db.in_transaction
    for table in ("ledger_records", "aftersale_records"):
        assert db.execute(f"SELECT deleted FROM {table}").fetchone() == (0,)


def test_same_uuid_different_id(db):
    assert ledger_db.delete_record((99, "B"))
    assert aftersale_db.mark_resolved_batch([(99, "B")]) == 1
    assert aftersale_db.restore_resolved({(99, "B"): "否"}) == 1


def test_degrade_during_connect(db, monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_ONLINE)
    with pytest.raises(RuntimeError):
        worklog_db.insert_record({"title": "work"})
    assert db.execute("SELECT count(*) FROM worklog_records").fetchone() == (0,)


@pytest.mark.parametrize("pages", [
    [{"lists": [{"id": 1}]}],
    [{"count": 2, "lists": [{"id": 1}]}, {"lists": []}],
    [{"count": 2, "lists": [{"id": 1}, {"id": "01"}]}],
    [{"count": 2, "lists": [{"id": 1}]}, {"count": 3, "lists": [{"id": 2}]}],
    [{"count": 2, "lists": [{"id": 1}]}],
])
def test_incomplete_pages_not_published(pages):
    worker = TableFetchWorker()
    worker._MAX_PAGES = len(pages)
    worker._fetch_page = lambda n: pages[n - 1]
    rows, errors = [], []
    worker.error.connect(errors.append)
    worker.result_ready.connect(rows.append)
    worker.run()
    assert errors and not rows


def test_complete_pages_and_storage_guard(monkeypatch):
    worker = TableFetchWorker()
    worker._fetch_page = lambda n: {"count": "2", "lists": [{"id": n}]}
    result = []
    worker.result_ready.connect(result.append)
    worker.run()
    assert result == [[{"id": 1}, {"id": 2}]]
    monkeypatch.setattr(table_db, "_get_conn", lambda: pytest.fail("unexpected write"))
    for rows in ([], [{"id": 1}, {"id": 1}], [{}]):
        with pytest.raises(ValueError):
            table_db.save_all(rows)


def test_page_carries_identity_into_edit(db, monkeypatch):
    monkeypatch.setattr(aftersale_db, "_record_cycle", lambda occurred, created: created[:10])
    db.execute("UPDATE aftersale_records SET created_at='2026-12-01' WHERE id=7")
    db.commit()
    assert aftersale_db.update_record({"id": 99, "record_uuid": "B", "problem": "updated"})
    assert db.execute("SELECT cycle_start FROM aftersale_records").fetchone() == ("2026-12-01",)
    _, rows = ledger_db.query_page(1, 10)
    assert write_ref(rows[0]) == (7, "B")
    assert ledger_db.update_record((99, "B"), {"kind": "updated"})
    assert db.execute("SELECT kind FROM ledger_records").fetchone() == ("updated",)


def test_cancel_on_last_page_does_not_emit_snapshot(monkeypatch):
    worker = TableFetchWorker()
    interrupted = iter([False, True])
    monkeypatch.setattr(worker, "isInterruptionRequested", lambda: next(interrupted))
    worker._fetch_page = lambda page: {"count": 1, "lists": [{"id": 1}]}
    successes, errors = [], []
    worker.result_ready.connect(successes.append)
    worker.error.connect(errors.append)
    worker.run()
    assert not successes and "取消" in errors[0]
