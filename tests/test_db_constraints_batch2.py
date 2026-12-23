# -*- coding: utf-8 -*-
"""第二批 P1-3/P1-4：CHECK/NOT NULL/FK 迁移、派生周期与标签关系。"""
import ast
import sqlite3
from pathlib import Path

import pytest

from database import backend, chat_archive_db as cadb, constraints, schema, table_db


def _legacy_ddl(table):
    ddl = schema.to_sqlite_ddl(table, include_indexes=False)
    lines = [line for line in ddl.splitlines() if "CONSTRAINT " not in line]
    close_idx = next(i for i, line in enumerate(lines) if line.strip().startswith(")"))
    lines[close_idx - 1] = lines[close_idx - 1].rstrip(",")
    return "\n".join(lines)


def test_legacy_sqlite_rebuild_adds_checks_fk_and_preserves_rows(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(table_db, "_initialized", False)
    conn = sqlite3.connect(":memory:")
    for t in ("aftersale_records", "ledger_records", "worklog_records", "chat_archive_tags"):
        conn.executescript(_legacy_ddl(t))
    conn.execute("INSERT INTO aftersale_records(created_at,problem,resolved,deleted,record_uuid,deleted_at) "
                 "VALUES('2026-12-20 10:00:00','P',NULL,0,'','')")
    conn.execute("INSERT INTO ledger_records(record_uuid,updated_at) VALUES('legacy-ledger','2026-12-20 10:00:00')")
    conn.execute("INSERT INTO worklog_records(title,work_date,progress,hours) VALUES('T','2026-12-20',10,1)")
    # 旧标签结构无外键；迁移前先建合法父子关系，验证迁移后保留且通过外键。
    conn.executescript(_legacy_ddl("chat_archive_messages"))
    conn.execute("INSERT INTO chat_archive_messages(msg_id,room_id,msg_ts) VALUES('m-old','r','2026-12-20 10:00:00')")
    conn.execute("INSERT INTO chat_archive_tags(msg_id,category,tagged_by) VALUES('m-old','A','rule')")
    conn.commit()

    table_db._ensure_initialized(conn)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("SELECT problem FROM aftersale_records").fetchone()[0] == "P"
    assert conn.execute("SELECT COUNT(*) FROM chat_archive_tags WHERE msg_id='m-old'").fetchone()[0] == 1

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE aftersale_records SET resolved='坏值' WHERE problem='P'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE aftersale_records SET record_uuid=NULL WHERE problem='P'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE aftersale_records SET deleted=0, deleted_at='2026-12-20' WHERE problem='P'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE ledger_records SET deleted=1, deleted_at=NULL WHERE record_uuid='legacy-ledger'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE worklog_records SET progress=101 WHERE title='T'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO chat_archive_tags(msg_id,category,tagged_by) VALUES('ghost','A','rule')")
    conn.close()


def test_legacy_kd_and_log_indexes_wait_until_columns_exist(monkeypatch):
    """第一批索引引用的列在老库尚未存在时，也必须先补列再建索引。"""
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(table_db, "_initialized", False)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE kd_status(id INTEGER PRIMARY KEY, file_path TEXT DEFAULT '')")
    conn.execute("CREATE TABLE submission_log(id INTEGER PRIMARY KEY,created_at TEXT,device_code TEXT,"
                 "table_id TEXT,club_name TEXT,category TEXT,file_name TEXT,file_path_date TEXT,"
                 "collect_ok INT,upload_zip TEXT,upload_ok INT)")
    conn.commit()
    table_db._ensure_initialized(conn)
    names = {r[1] for r in conn.execute("PRAGMA index_list(kd_status)")}
    log_names = {r[1] for r in conn.execute("PRAGMA index_list(submission_log)")}
    assert "uk_kd_file_device_uid" in names
    assert "uk_submission_log_uuid" in log_names
    conn.close()


def test_dirty_legacy_rows_abort_before_any_table_rename():
    conn = sqlite3.connect(":memory:")
    conn.executescript(_legacy_ddl("worklog_records"))
    conn.execute("INSERT INTO worklog_records(title,work_date,progress,hours) VALUES('bad','2026-12-20',180,1)")
    conn.commit()
    with pytest.raises(RuntimeError, match="预检未通过"):
        constraints.ensure_sqlite_constraints(conn)
    assert conn.execute("SELECT progress FROM worklog_records").fetchone()[0] == 180
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name LIKE '%__b2_legacy'").fetchall()
    conn.close()


def test_chat_tag_upsert_distinct_count_cascade_and_orphan_guard(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    for t in ("chat_archive_messages", "chat_archive_tags", "sync_outbox"):
        conn.executescript(schema.to_sqlite_ddl(t))
    monkeypatch.setattr(table_db, "get_conn", lambda: conn)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    cadb.insert_messages([
        {"msg_id": "m1", "room_id": "r", "msg_ts": "2026-12-20 10:00:00"},
        {"msg_id": "m2", "room_id": "r", "msg_ts": "2026-12-20 11:00:00"},
    ])
    id1 = cadb.add_tag("m1", "硬件", matched_rule="r1", confidence=0.5, tagged_by="rule")
    id2 = cadb.add_tag("m1", "硬件", matched_rule="r2", confidence=0.9, tagged_by="rule")
    assert id1 == id2 and len(cadb.tags_for("m1")) == 1
    assert cadb.tags_for("m1")[0]["matched_rule"] == "r2"
    # 人工来源同分类可并存（符合多标签设计），但透视仍只计 1 条消息。
    cadb.add_tag("m1", "硬件", tagged_by="human")
    cadb.add_tag("m2", "硬件", tagged_by="rule")
    assert len(cadb.tags_for("m1")) == 2
    pivot = [r for r in cadb.query_pivot() if r["category"] == "硬件"]
    assert len(pivot) == 1 and pivot[0]["msg_count"] == 2
    with pytest.raises(sqlite3.IntegrityError):
        cadb.add_tag("missing_message", "硬件")
    conn.execute("DELETE FROM chat_archive_messages WHERE msg_id='m1'")
    assert cadb.tags_for("m1") == []
    assert conn.execute("SELECT COUNT(*) FROM chat_archive_tags").fetchone()[0] == 1


def test_desktop_update_recomputes_cycle_from_event_date(monkeypatch):
    from database import aftersale_db as adb
    conn = sqlite3.connect(":memory:")
    conn.executescript(schema.to_sqlite_ddl("aftersale_records"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(adb, "_conn", lambda: conn)
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: {"type": "tue", "start": "", "span": 7})
    rid = adb.insert_record({"table_no": "T", "problem": "P", "occurred_at": "2026-12-01",
                             "snk_code": "s"})
    old_cycle = conn.execute("SELECT cycle_start FROM aftersale_records WHERE id=?", (rid,)).fetchone()[0]
    # 故意传一个旧的非空 cycle_start 且省略 created_at，验证 DAO 自己从库里读原值并重算。
    adb.update_record({"id": rid, "occurred_at": "2026-12-20", "cycle_start": old_cycle,
                       "problem": "P2", "snk_code": "s"})
    got = conn.execute("SELECT cycle_start FROM aftersale_records WHERE id=?", (rid,)).fetchone()[0]
    assert got != old_cycle and got == "2026/12/15"


def test_web_update_ignores_client_cycle_and_recomputes():
    path = Path(__file__).resolve().parents[1] / "web" / "aftersale_api" / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    writable_node = next(n for n in tree.body if isinstance(n, ast.Assign)
                         and any(isinstance(t, ast.Name) and t.id == "_WRITABLE" for t in n.targets))
    writable = ast.literal_eval(writable_node.value)
    assert "cycle_start" not in writable

    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "update_record")
    node.decorator_list = []
    executed = []

    class Cur:
        rowcount = 1
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params): executed.append((sql, list(params)))
    class Conn:
        def cursor(self): return Cur()
        def __enter__(self): return self
        def __exit__(self, *a): return False

    ns = {"Body": lambda *a, **k: {}, "Depends": lambda *a, **k: None, "require_auth": lambda: None,
          "HTTPException": RuntimeError, "_write_enabled": lambda: True, "_WRITABLE": writable,
          "_db": lambda: Conn(), "_audit": lambda *a, **k: None,
          "_cycle_start_of": lambda _s: "2026/12/15"}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    ns["update_record"](7, {"occurred_at": "2026-12-20", "cycle_start": "2099/01/01"}, user="u")
    sql, params = executed[0]
    assert "cycle_start=%s" in sql and "2099/01/01" not in params and "2026/12/15" in params
