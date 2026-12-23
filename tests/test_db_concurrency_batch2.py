# -*- coding: utf-8 -*-
"""第二批 P1-5：并发偏好、配置补偿、sales_transfer 事务与 LWW 单语句计数。"""
import ast
import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from database import backend, schema, table_db, worklog_db as wdb
from web.aftersale_api import sync_core as sc


def test_put_prefs_concurrent_keys_are_not_lost():
    path = Path(__file__).resolve().parents[1] / "web" / "aftersale_api" / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "put_prefs")
    node.decorator_list = []

    class Store:
        lock = threading.Lock()
        data = {}
        rollbacks = 0

    store = Store()

    class Cur:
        def __init__(self, owner):
            self.owner = owner
            self.row = None
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params):
            if sql.startswith("SELECT prefs"):
                if "FOR UPDATE" in sql:
                    store.lock.acquire()
                    self.owner.lock_held = True
                self.row = ({"prefs": json.dumps(store.data)} if store.data else None)
                time.sleep(0.04)  # 放大旧无锁实现的读改写竞争窗口
            elif sql.startswith("INSERT INTO aftersale_user_prefs"):
                store.data = json.loads(params[1])
        def fetchone(self):
            return self.row

    class Conn:
        def __init__(self):
            self.lock_held = False
        def cursor(self): return Cur(self)
        def begin(self): pass
        def _release(self):
            if self.lock_held:
                self.lock_held = False
                store.lock.release()
        def commit(self): self._release()
        def rollback(self):
            self._release()
            store.rollbacks += 1
        def __enter__(self): return self
        def __exit__(self, *a): return False

    class HttpErr(Exception): pass
    ns = {"Body": lambda *a, **k: {}, "Depends": lambda *a, **k: None, "require_auth": lambda: None,
          "HTTPException": HttpErr, "_db": lambda: Conn(), "_json": json}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    threads = [threading.Thread(target=ns["put_prefs"], args=({"prefs": {k: 1}},), kwargs={"user": "u"})
               for k in ("key_a", "key_b")]
    for t in threads: t.start()
    for t in threads: t.join(5)
    assert not any(t.is_alive() for t in threads)
    assert set(store.data) >= {"key_a", "key_b"}
    # 超限分支也必须 rollback 并释放行锁，不能遗留后续写阻塞。
    with pytest.raises(HttpErr):
        ns["put_prefs"]({"prefs": {"huge": "x" * (129 * 1024)}}, user="u")
    assert store.rollbacks >= 1


def test_rename_category_restores_config_when_db_fails(monkeypatch, tmp_path):
    import core.app_paths
    import core.app_settings as fas
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    fas.invalidate_cache()
    fas._migrated = False
    db_path = str(tmp_path / "w.db")
    conn = sqlite3.connect(db_path)
    conn.executescript(schema.to_sqlite_ddl("worklog_records"))
    conn.execute("INSERT INTO worklog_records(title,work_date,category) VALUES('t','2026-12-20','旧分类')")
    conn.commit()
    monkeypatch.setattr(table_db, "get_conn", lambda: conn)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    wdb._save_category_cfg({"旧分类": True})
    conn.execute("CREATE TRIGGER fail_rename BEFORE UPDATE ON worklog_records "
                 "WHEN NEW.category='新分类' BEGIN SELECT RAISE(ABORT, 'boom'); END")
    try:
        assert wdb.rename_category("旧分类", "新分类") is False
        fas.invalidate_cache()
        cfg = wdb._load_category_cfg()
        assert cfg.get("旧分类") is True and "新分类" not in cfg
        assert conn.execute("SELECT category FROM worklog_records").fetchone()[0] == "旧分类"
    finally:
        conn.close()
        fas.invalidate_cache()
        fas._migrated = False


class _CountingSqlite(sqlite3.Connection):
    update_batches = 0
    def executemany(self, sql, seq):
        if sql.strip().upper().startswith("UPDATE"):
            self.update_batches += 1
        return super().executemany(sql, seq)


def test_sales_transfer_skips_unchanged_and_outer_transaction_rolls_back(monkeypatch, tmp_path):
    path = str(tmp_path / "sales.db")
    c0 = sqlite3.connect(path)
    c0.execute("CREATE TABLE billiard_tables(id INT PRIMARY KEY, name TEXT, sales_transfer TEXT DEFAULT '')")
    c0.execute("INSERT INTO billiard_tables VALUES(1,'T1','旧值')")
    c0.execute("INSERT INTO billiard_tables VALUES(2,'T2','旧值2')")
    c0.commit(); c0.close()
    conn = sqlite3.connect(path, factory=_CountingSqlite)
    monkeypatch.setattr(table_db, "_get_conn", lambda: conn)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    rows = [{"table_id": "T1", "sales_transfer": "新值"}]
    assert table_db.update_sales_transfer_from_xqzg(rows) == 1
    assert conn.update_batches == 1
    # 同值第二次不再发 UPDATE，但返回的历史有效输入条数口径保持兼容。
    assert table_db.update_sales_transfer_from_xqzg(rows) == 1
    assert conn.update_batches == 1

    conn.executescript(schema.to_sqlite_ddl("xqzg_status"))
    conn.executescript(schema.to_sqlite_ddl("sync_meta"))
    conn.execute("CREATE TRIGGER reject_transfer BEFORE UPDATE ON billiard_tables "
                 "WHEN NEW.sales_transfer='FAIL_TRANSFER' BEGIN SELECT RAISE(ABORT, 'boom'); END")
    conn.commit()
    batch = [{"table_id": "T1", "sales_transfer": "TEMP_CHANGED", "device_code": "D1"},
             {"table_id": "T2", "sales_transfer": "FAIL_TRANSFER", "device_code": "D2"}]
    with pytest.raises(sqlite3.IntegrityError):
        table_db.save_xqzg(batch, file_path="2026/12/24")
    # 同批前面已执行的 UPDATE 和 xqzg 分区写入全部回滚。
    assert conn.execute("SELECT sales_transfer FROM billiard_tables WHERE name='T1'").fetchone()[0] == "新值"
    assert conn.execute("SELECT COUNT(*) FROM xqzg_status").fetchone()[0] == 0
    conn.close()


def test_upsert_sync_meta_is_single_statement():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE sync_meta(key TEXT PRIMARY KEY, value TEXT)")
    statements = []

    class SpyConn:
        def execute(self, sql, params=None):
            statements.append(sql)
            return conn.execute(sql, params or ())

    table_db._upsert_sync_meta(SpyConn(), "k1", "v1")
    table_db._upsert_sync_meta(SpyConn(), "k1", "v2")
    assert len(statements) == 2 and all("ON CONFLICT(key)" in s for s in statements)
    assert conn.execute("SELECT value FROM sync_meta WHERE key='k1'").fetchone()[0] == "v2"


def test_sync_api_batch_upsert_uses_atomic_statement_without_preselect(monkeypatch):
    monkeypatch.setenv("SYNC_WRITE_ENABLED", "true")
    path = Path(__file__).resolve().parents[1] / "web" / "aftersale_api" / "sync_api.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "batch_upsert")
    node.decorator_list = []

    class Cur:
        rowcount = 0
        def __init__(self):
            self.executed = []
            self.results = iter([1, 2, 0, 1])
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params=None):
            self.executed.append(sql)
            self.rowcount = next(self.results) if sql.startswith("INSERT INTO `aftersale_records`") else 1
        def fetchone(self): return None

    class Conn:
        def __init__(self):
            self.cur = Cur()
            self.commits = 0
        def cursor(self): return self.cur
        def begin(self): pass
        def commit(self): self.commits += 1
        def rollback(self): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False

    conn = Conn()
    ns = {"os": os, "core": sc, "HTTPException": RuntimeError, "Body": lambda *a, **k: {},
          "Depends": lambda *a, **k: None, "require_sync_table_write": lambda: None,
          "_db": lambda: conn, "datetime": datetime, "_provisioned": lambda _t: None}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), ns)
    rows = [{"record_uuid": f"u{i}", "created_at": f"2026-12-20 10:00:0{i}", "updated_at": "2026-12-20 11:00:00"}
            for i in range(4)]
    result = ns["batch_upsert"]("aftersale_records", {"rows": rows}, device="d")
    assert (result["inserted"], result["updated"], result["skipped"]) == (2, 1, 1)
    assert not any(s.startswith("SELECT ") for s in conn.cur.executed)
    assert sum(s.startswith("INSERT INTO `aftersale_records`") for s in conn.cur.executed) == 4
    assert conn.commits == 1
