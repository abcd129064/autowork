# -*- coding: utf-8 -*-
"""record_uuid 跨端同源、随机新身份、回填幂等与唯一约束。"""
import sqlite3
import sys
from pathlib import Path

import pytest

from database import record_identity, schema, table_db

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web" / "aftersale_api"))
import sync_core  # noqa: E402


@pytest.mark.parametrize("table,values", [
    ("aftersale_records", ("2026-11-18 09:00:00", "张三", "1号桌", "相同问题")),
    ("ledger_records", ("2026-11-18 09:00:00", "张三", "问题", "丢杆", "a.mp4")),
])
def test_legacy_uuid_is_cross_backend_deterministic(table, values):
    raw = dict(zip(record_identity.LEGACY_KEY_COLS[table], values))
    expected = record_identity.legacy_record_uuid(table, values)
    assert expected == record_identity.legacy_record_uuid(table, raw)
    assert expected == sync_core.legacy_record_uuid(table, raw)
    assert len(expected) == 64


def test_new_records_with_same_business_content_get_distinct_uuid():
    record = {"created_at": "2026-12-20 10:00:00", "creator": "u",
              "table_no": "1", "problem": "same"}
    first = record_identity.ensure_new_uuid("aftersale_records", record)
    second = record_identity.ensure_new_uuid("aftersale_records", record)
    assert first != second and len(first) == len(second) == 32


def _legacy_ddl_without_checks(table):
    """模拟 CHECK 上线前的旧表，保留完整列供后续索引重建验证。"""
    ddl = schema.to_sqlite_ddl(table, include_indexes=False)
    lines = [line for line in ddl.splitlines() if "CONSTRAINT " not in line]
    close_idx = next(i for i, line in enumerate(lines)
                     if line.strip().startswith(")"))
    last_col = close_idx - 1
    lines[last_col] = lines[last_col].rstrip(",")
    return "\n".join(lines)


def test_backfill_is_idempotent_and_unique_index_rejects_duplicate_identity():
    conn = sqlite3.connect(":memory:")
    conn.executescript(_legacy_ddl_without_checks("aftersale_records"))
    conn.executescript(_legacy_ddl_without_checks("ledger_records"))
    values = ("2026-11-18 09:00:00", "u", "1", "p")
    conn.execute("INSERT INTO aftersale_records(record_uuid,created_at,creator,table_no,problem) "
                 "VALUES('',?,?,?,?)", values)
    assert table_db._ensure_record_identities(conn) is None
    rid = record_identity.legacy_record_uuid("aftersale_records", values)
    assert conn.execute("SELECT record_uuid FROM aftersale_records").fetchone()[0] == rid
    assert record_identity.backfill_record_uuids(conn, "aftersale_records") == 0
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO aftersale_records(record_uuid) VALUES(?)", (rid,))


def test_backfill_duplicate_legacy_keys_fails_before_writing():
    conn = sqlite3.connect(":memory:")
    conn.executescript(_legacy_ddl_without_checks("aftersale_records"))
    for _ in range(2):
        conn.execute("INSERT INTO aftersale_records(record_uuid,created_at,creator,table_no,problem) "
                     "VALUES('','2026-11-18 09:00:00','u','1','p')")
    with pytest.raises(RuntimeError, match="重复旧业务键"):
        record_identity.backfill_record_uuids(conn, "aftersale_records")
    assert conn.execute("SELECT COUNT(*) FROM aftersale_records WHERE record_uuid<>''").fetchone()[0] == 0


def test_full_sqlite_legacy_upgrade_backfills_and_preserves_rows(monkeypatch):
    from database import backend
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(table_db, "_initialized", False)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE aftersale_records("
                 "id INTEGER PRIMARY KEY,created_at TEXT,creator TEXT,issue_type TEXT,"
                 "table_no TEXT,room_name TEXT,region TEXT,problem TEXT,cause TEXT,"
                 "resolved TEXT,solution TEXT,resolver TEXT,response_time TEXT,"
                 "snk_code TEXT,device_code TEXT,cycle_start TEXT)")
    conn.execute("CREATE TABLE ledger_records("
                 "id INTEGER PRIMARY KEY,category TEXT,kind TEXT,room_name TEXT,"
                 "video_name TEXT,frame TEXT,description TEXT,repro TEXT,new_program TEXT,"
                 "remark TEXT,signer TEXT,created_at TEXT,updated_at TEXT)")
    conn.execute("INSERT INTO aftersale_records(created_at,creator,table_no,problem) "
                 "VALUES('2026-11-18 09:00:00','u','1','p')")
    conn.execute("INSERT INTO ledger_records(created_at,signer,category,kind,video_name) "
                 "VALUES('2026-11-18 09:00:00','u','A','k','v.mp4')")
    table_db._ensure_initialized(conn)
    after = conn.execute("SELECT record_uuid FROM aftersale_records").fetchone()[0]
    ledger = conn.execute("SELECT record_uuid FROM ledger_records").fetchone()[0]
    assert after == record_identity.legacy_record_uuid(
        "aftersale_records", ("2026-11-18 09:00:00", "u", "1", "p"))
    assert ledger == record_identity.legacy_record_uuid(
        "ledger_records", ("2026-11-18 09:00:00", "u", "A", "k", "v.mp4"))
    assert conn.execute("SELECT COUNT(*) FROM aftersale_records WHERE deleted=0").fetchone()[0] == 1


def test_mysql_unique_index_migration_sql():
    idx = next(i for i in schema.TABLE_INDEXES["aftersale_records"]
               if i.mysql_name == "uk_aftersale_record_uuid")
    assert schema.mysql_create_index_sql("aftersale_records", idx) == (
        "CREATE UNIQUE INDEX uk_aftersale_record_uuid ON aftersale_records (record_uuid)")
