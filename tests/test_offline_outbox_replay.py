# -*- coding: utf-8 -*-
"""P0-1：真实适配器 outbox 回写、崩溃续传、墓碑与禁基线回放。"""
import sqlite3

import pytest

from database import aftersale_db, backend, ledger_db, merge_back as mb
from database import record_identity, schema, sync_outbox, table_db


class _RawCursor:
    """把适配器发给 PyMySQL 的 SQL 转成 SQLite SQL 真实执行。"""
    def __init__(self, raw):
        self.raw = raw
        self.cur = None

    def execute(self, sql, params=None):
        sql = sql.replace("%%", "\x00").replace("%s", "?").replace("\x00", "%")
        if sql.endswith(" FOR UPDATE"):
            sql = sql[:-10]
        self.cur = self.raw.conn.execute(sql, tuple(params or ()))
        return self

    def fetchone(self):
        return self.cur.fetchone() if self.cur is not None else None

    def fetchall(self):
        return self.cur.fetchall() if self.cur is not None else []

    @property
    def rowcount(self):
        return self.cur.rowcount if self.cur is not None else 0

    @property
    def lastrowid(self):
        return self.cur.lastrowid if self.cur is not None else None

    @property
    def description(self):
        return self.cur.description if self.cur is not None else None

    def close(self):
        self.cur = None


class _RawMysqlSession:
    """具备 PyMySQL 连接接口（begin/commit/rollback/cursor），不含 Python dict 游标。"""
    sessions_opened = 0

    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.closed = False
        self.commit_count = 0

    def cursor(self):
        return _RawCursor(self)

    def begin(self):
        self.conn.execute("BEGIN")

    def commit(self):
        self.commit_count += 1
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.closed = True
        self.conn.close()


def _create_tables(path):
    c = sqlite3.connect(path)
    for t in ("aftersale_records", "ledger_records", "device_mapping",
              "submission_log", "sync_outbox", "billiard_tables", "kd_status"):
        c.executescript(schema.to_sqlite_ddl(t))
    c.commit()
    c.close()


@pytest.fixture
def outbox_env(monkeypatch, tmp_path):
    local_path = str(tmp_path / "local.db")
    remote_path = str(tmp_path / "remote.db")
    _create_tables(local_path)
    _create_tables(remote_path)
    local = sqlite3.connect(local_path)
    monkeypatch.setattr(table_db, "DB_PATH", local_path)
    monkeypatch.setattr(table_db, "_get_conn", lambda: local)
    monkeypatch.setattr(table_db, "get_conn", lambda: local)
    monkeypatch.setattr(aftersale_db, "_conn", lambda: local)
    monkeypatch.setattr(aftersale_db, "_load_recalc_pending", lambda: False)
    monkeypatch.setattr(aftersale_db, "load_cycle_mode", lambda: {"type": "tue", "start": "", "span": 7})
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_ONLINE)
    monkeypatch.setattr(mb, "DB_PATH", local_path)
    return {"local": local, "local_path": local_path, "remote_path": remote_path}


def _remote_conn(path):
    return backend.MysqlConnectionAdapter(_RawMysqlSession(path))


def _remote_rows(path, table):
    c = sqlite3.connect(path)
    try:
        return c.execute(f"SELECT * FROM {table}").fetchall()
    finally:
        c.close()


def test_outbox_replays_only_offline_delta_with_tombstones(outbox_env, monkeypatch):
    local, remote_path = outbox_env["local"], outbox_env["remote_path"]
    # 本地基线行：远端不存在且没有 outbox，绝不能被回放。
    local.execute("INSERT INTO aftersale_records(record_uuid,problem,updated_at,deleted) "
                  "VALUES('baseline-only','离线旧基线','2026-12-20 10:00:00',0)")
    local.commit()

    rid_new = aftersale_db.insert_record({"table_no": "A", "problem": "P0"})
    aftersale_db.update_record({"id": rid_new, "occurred_at": "2026-12-23",
                                "created_at": "2026-12-24 10:00:00",
                                "problem": "P1", "is_important": True, "snk_code": "s"})
    lid = ledger_db.insert_record({"room_name": "A", "kind": "K", "video_name": "v.mp4"})
    ledger_db.delete_record(lid)

    # 远端已有行在本地副本被离线删除：墓碑必须传播。
    remote_seed_uuid = "remote-delete-target"
    local.execute("INSERT INTO aftersale_records(record_uuid,problem,updated_at,deleted) "
                  "VALUES(?, '远端待删', '2026-12-20 10:00:00', 0)", (remote_seed_uuid,))
    local.commit()
    rc = sqlite3.connect(remote_path)
    rc.execute("INSERT INTO aftersale_records(record_uuid,problem,updated_at,deleted) "
               "VALUES(?, '远端待删', '2026-12-20 10:00:00', 0)", (remote_seed_uuid,))
    rc.commit(); rc.close()
    target_id = local.execute("SELECT id FROM aftersale_records WHERE record_uuid=?",
                              (remote_seed_uuid,)).fetchone()[0]
    assert aftersale_db.delete_record(target_id) == 1

    table_db.set_device_mapping("DMAP", "/offline/path", "manual")
    log_id = table_db.log_submission(device_code="D1", file_name="a.zip", collect_ok=True)
    assert log_id > 0

    local.close()
    # 旧函数即使存在也不允许被新入口调用（禁旧 ID/全量回放）。
    for fn in ("merge_aftersale", "merge_ledger", "merge_device_mapping", "merge_ops_tables"):
        monkeypatch.setattr(mb, fn, lambda *a, **k: (_ for _ in ()).throw(AssertionError(fn)))
    adapters = []

    def factory():
        adapter = _remote_conn(remote_path)
        adapters.append(adapter)
        # 生产适配器本来就没有 cursor()，重放必须只用 execute/begin/commit。
        assert not hasattr(adapter, "cursor")
        return adapter

    monkeypatch.setattr(backend, "create_mysql_connection", factory)
    ok, msg, count = mb.merge_back()
    assert ok is True, msg
    assert adapters and adapters[0]._conn.closed

    rc = sqlite3.connect(remote_path)
    rows = {r[0]: (r[1], r[2], r[3]) for r in rc.execute(
        "SELECT record_uuid, problem, is_important, deleted FROM aftersale_records")}
    assert "baseline-only" not in rows
    assert "远端待删" not in [v[0] for v in rows.values() if v[2] == 0 and "远端待删" in str(v)]
    deleted_row = rc.execute("SELECT deleted, deleted_at FROM aftersale_records WHERE record_uuid=?",
                             (remote_seed_uuid,)).fetchone()
    assert deleted_row[0] == 1 and deleted_row[1]
    inserted = [r for r in rc.execute("SELECT problem, is_important FROM aftersale_records")]
    assert ("P1", 1) in inserted
    led = rc.execute("SELECT deleted, deleted_at FROM ledger_records").fetchall()
    assert len(led) == 1 and led[0][0] == 1 and led[0][1]
    assert rc.execute("SELECT local_dir FROM device_mapping WHERE device_code='DMAP'").fetchone()[0] == "/offline/path"
    assert rc.execute("SELECT COUNT(*) FROM submission_log WHERE log_uuid<>''").fetchone()[0] == 1
    assert rc.execute("SELECT COUNT(*) FROM aftersale_records").fetchone()[0] == 2  # 新行+已删目标，基线未复活
    rc.close()

    c = sqlite3.connect(outbox_env["local_path"])
    assert c.execute("SELECT COUNT(*) FROM sync_outbox WHERE status='pending'").fetchone()[0] == 0
    c.close()
    # 队列清空后再次调用不连接远端也不回写。
    monkeypatch.setattr(backend, "create_mysql_connection",
                        lambda: (_ for _ in ()).throw(AssertionError("不应建连")))
    assert mb.merge_back()[0] is True


def test_crash_after_remote_commit_before_local_mark_is_idempotent(outbox_env, monkeypatch):
    local = outbox_env["local"]
    aftersale_db.insert_record({"problem": "只应存在一次", "table_no": "9"})
    local.close()

    real_mark = sync_outbox._mark_applied
    failed_once = {"done": False}

    def crash_once(conn, seq):
        if not failed_once["done"]:
            failed_once["done"] = True
            raise RuntimeError("simulated crash before local ack")
        return real_mark(conn, seq)

    monkeypatch.setattr(sync_outbox, "_mark_applied", crash_once)
    monkeypatch.setattr(backend, "create_mysql_connection",
                        lambda: _remote_conn(outbox_env["remote_path"]))
    ok1, _msg1, _count1 = mb.merge_back()
    assert ok1 is False
    # 第一次远端已经提交成功，但本地 outbox 仍为 pending。
    assert len(_remote_rows(outbox_env["remote_path"], "aftersale_records")) == 1

    monkeypatch.setattr(sync_outbox, "_mark_applied", real_mark)
    ok2, _msg2, _count2 = mb.merge_back()
    assert ok2 is True
    assert len(_remote_rows(outbox_env["remote_path"], "aftersale_records")) == 1


def test_online_baseline_empty_outbox_does_not_resurrect_or_open_connection(outbox_env, monkeypatch):
    local, remote_path = outbox_env["local"], outbox_env["remote_path"]
    local.execute("INSERT INTO aftersale_records(record_uuid,problem,updated_at) "
                  "VALUES('offline-copy','已在远端被删','2026-12-20 10:00:00')")
    local.commit(); local.close()
    monkeypatch.setattr(backend, "create_mysql_connection",
                        lambda: (_ for _ in ()).throw(AssertionError("空队列不应建连")))
    ok, _msg, count = mb.merge_back()
    assert ok is True and count == 0
    assert _remote_rows(remote_path, "aftersale_records") == []


def test_noncanonical_memory_sqlite_is_not_treated_as_offline_fallback(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE ledger_records(record_uuid TEXT)")
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    assert sync_outbox.is_offline_connection(conn) is False
    conn.close()


def test_missing_outbox_table_does_not_commit_business_transaction(monkeypatch, tmp_path):
    local_path = str(tmp_path / "canonical.db")
    local = sqlite3.connect(local_path)
    local.executescript(schema.to_sqlite_ddl("aftersale_records"))
    local.commit()
    monkeypatch.setattr(table_db, "DB_PATH", local_path)
    monkeypatch.setattr(table_db, "get_conn", lambda: local)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    real_record = sync_outbox.record_change

    def write_then_fail(*args, **kwargs):
        real_record(*args, **kwargs)
        raise RuntimeError("force rollback after queue insert")

    monkeypatch.setattr(sync_outbox, "record_change", write_then_fail)
    with pytest.raises(RuntimeError, match="force rollback"):
        aftersale_db.insert_record({"problem": "rollback-me", "snk_code": "s"})
    assert local.execute("SELECT COUNT(*) FROM aftersale_records").fetchone()[0] == 0
    local.close()


def test_sync_column_contract_contains_soft_delete_and_multi_column_upsert():
    from web.aftersale_api import sync_core as sc
    assert "is_important" in sc.AFTERSALE_COLS
    for col in ("deleted", "deleted_at"):
        assert col in sc.AFTERSALE_COLS and col in sc.LEDGER_COLS
    assert "log_uuid" in sc.effective_cols("submission_log")
    assert "id" not in sc.effective_cols("submission_log")
    converted = backend._convert_sql(
        "INSERT INTO kd_status (file_path, device_uid, normal_count) VALUES (?, ?, ?) "
        "ON CONFLICT(file_path, device_uid) DO UPDATE SET normal_count=excluded.normal_count")
    assert "ON CONFLICT" not in converted
    assert "ON DUPLICATE KEY UPDATE normal_count = VALUES(normal_count)" in converted


@pytest.mark.parametrize("remote_time, path, removed", [
    ("2026-12-01 10:00:00", "old", True),
    ("2026-12-01 10:00:01", "old", False),
    ("2026-12-01 10:00:00", "changed", False),
])
def test_mapping_delete_checks_original_version(outbox_env, remote_time, path, removed):
    local = outbox_env["local"]
    remote = _remote_conn(outbox_env["remote_path"])
    sql = ("INSERT INTO device_mapping(device_code,local_dir,source,created_at,updated_at) "
           "VALUES ('A',?,'manual','2026-12-01 09:00:00',?)")
    try:
        local.execute(sql, ("old", "2026-12-01 10:00:00"))
        local.commit()
        remote.execute(sql, (path, remote_time))
        remote.commit()
        assert table_db.delete_device_mapping("A") == 1
        result = sync_outbox.replay_pending(local, remote)
        assert result["ok"] and result["skipped"] == int(not removed)
        assert bool(_remote_rows(outbox_env["remote_path"], "device_mapping")) != removed
    finally:
        remote.close()
        local.close()
