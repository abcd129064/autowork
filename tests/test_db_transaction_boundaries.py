# -*- coding: utf-8 -*-
"""数据库批量事务与降级写入边界：真实 SQL 故障注入，不触达生产。"""
import ast
import sqlite3
from pathlib import Path

import pytest

from database import backend, chat_archive_db as cadb, fallback_backup as fb
from database import schema, table_db, worklog_db as wdb


class _TxnConn:
    """给真实 SQLite 增加 MySQL 适配器同款 begin，并记录事务终态。"""
    def __init__(self, conn):
        self._conn = conn
        self.begins = self.commits = self.rollbacks = 0

    def begin(self):
        self.begins += 1
        self._conn.execute("BEGIN")

    def execute(self, *args):
        return self._conn.execute(*args)

    def executemany(self, *args):
        return self._conn.executemany(*args)

    def commit(self):
        self.commits += 1
        self._conn.commit()

    def rollback(self):
        self.rollbacks += 1
        self._conn.rollback()


def _conn(tmp_path, name, tables):
    raw = sqlite3.connect(str(tmp_path / name))
    for table in tables:
        raw.executescript(schema.to_sqlite_ddl(table))
    raw.commit()
    return _TxnConn(raw)


def _msg(msg_id):
    return {"msg_id": msg_id, "room_id": "room", "msg_ts": "2026-12-20 10:00:00"}


def test_archive_chunk_failure_rolls_back_previous_chunks(monkeypatch, tmp_path):
    conn = _conn(tmp_path, "chat.db", schema.CHAT_ARCHIVE_TABLES)
    conn.execute("CREATE TRIGGER fail_bad BEFORE INSERT ON chat_archive_messages "
                 "WHEN NEW.msg_id='bad' BEGIN SELECT RAISE(ABORT, 'boom'); END")
    monkeypatch.setattr(table_db, "get_conn", lambda: conn)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(cadb, "_INSERT_CHUNK", 1)
    with pytest.raises(sqlite3.IntegrityError):
        cadb.insert_messages([_msg("good"), _msg("bad")])
    assert conn.rollbacks == 1 and conn.commits == 0
    assert conn.execute("SELECT COUNT(*) FROM chat_archive_messages").fetchone()[0] == 0


def test_delete_room_failure_restores_tags_and_messages(monkeypatch, tmp_path):
    conn = _conn(tmp_path, "chat.db", schema.CHAT_ARCHIVE_TABLES)
    monkeypatch.setattr(table_db, "get_conn", lambda: conn)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    cadb.insert_messages([_msg("m1")])
    cadb.add_tag("m1", "硬件")
    conn.execute("CREATE TRIGGER fail_delete BEFORE DELETE ON chat_archive_messages "
                 "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(sqlite3.IntegrityError):
        cadb.delete_room("room")
    assert conn.rollbacks == 1
    assert conn.execute("SELECT COUNT(*) FROM chat_archive_messages").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM chat_archive_tags").fetchone()[0] == 1


def test_upsert_kd_failure_rolls_back_rows_and_watermark(monkeypatch, tmp_path):
    conn = _conn(tmp_path, "kd.db", ("kd_status", "sync_meta"))
    monkeypatch.setattr(table_db, "_get_conn", lambda: conn)
    now = "2026/12/20"
    conn.execute("INSERT INTO kd_status(id,file_path,device_uid,device_code,except_count) VALUES(1,?,'good','good','1')", (now,))
    conn.execute("INSERT INTO kd_status(id,file_path,device_uid,device_code,except_count) VALUES(2,?,'bad','bad','1')", (now,))
    conn.commit()
    conn.execute("CREATE TRIGGER fail_kd BEFORE UPDATE ON kd_status "
                 "WHEN OLD.device_code='bad' BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(sqlite3.IntegrityError):
        table_db.upsert_kd([
            {"device_code": "good", "except_count": "9"},
            {"device_code": "bad", "except_count": "9"},
        ], file_path=now)
    assert conn.rollbacks == 1
    assert conn.execute("SELECT except_count FROM kd_status WHERE device_code='good'").fetchone()[0] == "1"
    assert conn.execute("SELECT COUNT(*) FROM sync_meta").fetchone()[0] == 0


def test_unsynced_writes_fail_explicitly_when_degraded(monkeypatch):
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_DEGRADED)
    with pytest.raises(RuntimeError, match="暂不支持离线回写"):
        wdb.insert_record({"title": "不应写入"})
    with pytest.raises(RuntimeError, match="暂不支持离线回写"):
        cadb.add_tag("m1", "硬件")


def test_fallback_backup_covers_all_offline_read_tables():
    expected = {"ledger_records", "worklog_members", "worklog_records",
                "chat_archive_messages", "chat_archive_tags", "chat_archive_cursor"}
    assert expected <= set(fb._BACKUP_TABLES)


class _WebCursor:
    def __init__(self, fail_at=2):
        self.calls = 0
        self.fail_at = fail_at
        self.executed = []
        self.lastrowid = 123

    def execute(self, *args):
        self.calls += 1
        self.executed.append(args)
        if self.calls == self.fail_at:
            raise RuntimeError("injected import failure")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _WebConn:
    def __init__(self, fail_at=2):
        self.cur = _WebCursor(fail_at=fail_at)
        self.begins = self.commits = self.rollbacks = 0

    def cursor(self):
        return self.cur

    def begin(self):
        self.begins += 1

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _load_web_function(conn, name):
    """不安装 Web 依赖，AST 提取并执行生产函数本体。"""
    path = Path(__file__).resolve().parents[1] / "web" / "aftersale_api" / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                and n.name == name)
    node.decorator_list = []
    ns = {
        "Body": lambda *a, **k: {}, "Depends": lambda *a, **k: None,
        "require_auth": lambda: None, "HTTPException": RuntimeError,
        "_write_enabled": lambda: True, "_db": lambda: conn,
        "_WRITABLE": {"room_name", "problem", "occurred_at", "cycle_start", "creator"},
        "datetime": __import__("datetime").datetime,
        "_cycle_start_of": lambda _v: "2026/12/15", "_audit": lambda *a, **k: None,
        "_uuid": __import__("uuid"),
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    return ns[name]


def test_web_batch_import_rolls_back_on_second_row():
    conn = _WebConn()
    batch_import = _load_web_function(conn, "batch_import")
    with pytest.raises(RuntimeError, match="injected import failure"):
        batch_import({"rows": [{"room_name": "A"}, {"room_name": "B"}]}, user="tester")
    assert conn.begins == 1 and conn.commits == 0 and conn.rollbacks == 1


def test_web_create_record_generates_uuid_and_desktop_defaults():
    conn = _WebConn(fail_at=99)
    create_record = _load_web_function(conn, "create_record")
    result = create_record({"room_name": "A"}, user="tester")
    assert result["id"] == 123
    sql, params = conn.cur.executed[0]
    assert "record_uuid" in sql and "is_our_problem" in sql
    assert "是" in params and "否" in params
    assert len(params[0]) == 32


def test_web_batch_import_generates_distinct_uuid_and_commits_once():
    conn = _WebConn(fail_at=99)
    batch_import = _load_web_function(conn, "batch_import")
    result = batch_import({"rows": [{"room_name": "A"}, {"room_name": "B"}]},
                          user="tester")
    assert result["imported"] == 2 and conn.commits == 1 and conn.rollbacks == 0
    first, second = conn.cur.executed[0][1][0], conn.cur.executed[1][1][0]
    assert first != second and len(first) == len(second) == 32
