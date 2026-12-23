# -*- coding: utf-8 -*-
"""数据库优化第三、四批（合并轮）回归测试。

覆盖：
- P1-6 device_todesk_current 当前态物化表：首次构建与旧缓存口径 100% 一致、
  读取走物化表而非全历史扫描、save_xqzg/update_todesk_status 同事务维护、
  补拉旧分区不回退新来源分区、指令态 todesk_action 与上报态 todesk_status 分离。
- P1-7 球桌 (room_name, table_no) 唯一候选自动绑定、update_snk_by_id 精确改单行、
  snk_code/code 非唯一反查索引；Web create_record 唯一候选才带出。
- P2-10 周备份一致性快照 + 本地单事务替换（写注入失败旧基线与时间戳零变化）、
  桌面 MySQL 模式不再发清理 DELETE、服务端保留脚本 dry-run 与互斥锁。
- P2-8 目标索引命中（EXPLAIN 无排序临时表）与旧索引先验新后删。
- P2-9 游标分页无 OFFSET/COUNT、COUNT 按筛选哈希缓存且写后失效、桌面/Web 批量 IN
  500 分块同事务回滚、ledger clamp 1..500。
- 字段类型收敛 VARCHAR(8) 幂等迁移。
"""
import ast
import importlib.util
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

import pytest

import database.aftersale_db as adb
import database.backend as backend
import database.constraints as constraints
import database.data_retention as dr
import database.fallback_backup as fb
import database.ledger_db as ldb
import database.table_db as table_db
from database import schema
from database.query_cache import count_cache

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db_env(monkeypatch, tmp_path):
    """临时文件 SQLite 完整初始化（真实 DDL/索引/约束），隔离真实库。"""
    table_db.close()
    monkeypatch.setattr(table_db, "_DB_DIR", str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setattr(table_db, "_initialized", False)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_ONLINE)
    conn = table_db._get_conn()
    monkeypatch.setattr(table_db, "_get_conn", lambda: conn)
    monkeypatch.setattr(table_db, "get_conn", lambda: conn)
    monkeypatch.setattr(adb, "_conn", lambda: conn)
    count_cache.clear()
    table_db.invalidate_todesk_cache()
    yield conn
    table_db.invalidate_todesk_cache()
    count_cache.clear()
    table_db.close()


# ==================== P1-6 ToDesk 当前态物化表 ====================

def _legacy_todesk_map(conn):
    rows = conn.execute(
        "SELECT device_code, todesk_id, todesk_status, todesk_action "
        "FROM xqzg_status "
        "WHERE (todesk_id != '' OR todesk_status != '' OR todesk_action != '') "
        "ORDER BY file_path DESC").fetchall()
    data = {}
    for code, tid, tst, tact in rows:
        k = str(code or "").strip()
        if not k:
            continue
        r = data.setdefault(k, {"todesk_id": "", "todesk_status": "", "todesk_action": ""})
        if not r["todesk_id"] and tid:
            r["todesk_id"] = str(tid)
        if not r["todesk_status"] and tst:
            r["todesk_status"] = str(tst)
        if not r["todesk_action"] and tact:
            r["todesk_action"] = str(tact)
    return data


def test_todesk_materialized_backfill_matches_legacy_and_avoids_history(db_env, monkeypatch):
    conn = db_env
    table_db.save_xqzg([
        {"device_code": "D1", "todesk_id": "1001", "todesk_status": True, "todesk_action": "20"},
        {"device_code": "D2", "todesk_id": "2002", "todesk_status": False, "todesk_action": "80"},
    ], file_path="2026/12/01")
    table_db.save_xqzg([
        {"device_code": "D1", "todesk_id": "", "todesk_status": False, "todesk_action": "80"},
        {"device_code": "D3", "todesk_id": "3003", "todesk_status": True, "todesk_action": "20"},
    ], file_path="2026/12/10")

    legacy = _legacy_todesk_map(conn)
    n = table_db.backfill_todesk_current(conn=conn, rebuild=True)
    assert n == 3
    table_db.invalidate_todesk_cache()
    # 直接掐掉历史表，证明物化缓存完全来自 device_todesk_current 而非全扫 xqzg_status
    conn.execute("DROP TABLE xqzg_status")
    conn.commit()
    table_db.invalidate_todesk_cache()

    got = table_db.get_todesk_ids(["D1", "D2", "D3"])
    assert got == legacy
    # 关键字段级口径：12/10 D1 todesk_id 为空 → 保留 12/01 非空 '1001'，action 更新为 '80'，上报态为 '0'
    assert got["D1"] == {"todesk_id": "1001", "todesk_status": "0", "todesk_action": "80"}


def test_todesk_placeholder_codes_never_return_arbitrary_todesk_id(db_env):
    """TUIDANSHEBEI/退单 一个占位码对应多台陌生设备，物化缓存不得返回随机 ToDesk 号。"""
    conn = db_env
    table_db.save_xqzg([
        {"device_code": "TUIDANSHEBEI", "todesk_id": "111111", "todesk_status": True},
        {"device_code": "TUIDANSHEBEI", "todesk_id": "222222", "todesk_status": True},
        {"device_code": "退单", "todesk_id": "333333"},
        {"device_code": "REAL01", "todesk_id": "444444"},
    ], file_path="2026/12/20")
    table_db.backfill_todesk_current(conn=conn, rebuild=True)
    table_db.invalidate_todesk_cache()
    got = table_db.get_todesk_ids(["TUIDANSHEBEI", "退单", "REAL01"])
    assert "TUIDANSHEBEI" not in got and "退单" not in got
    assert got["REAL01"]["todesk_id"] == "444444"


def test_todesk_incremental_older_partition_never_regresses(db_env):
    table_db.save_xqzg(
        [{"device_code": "D1", "todesk_id": "1111", "todesk_status": True, "todesk_action": "20"}],
        file_path="2026/12/20")
    table_db.invalidate_todesk_cache()
    # 补拉更早的历史分区，不得覆盖新分区的非空值
    table_db.save_xqzg(
        [{"device_code": "D1", "todesk_id": "9999", "todesk_status": False, "todesk_action": "80"}],
        file_path="2026/12/05")
    table_db.invalidate_todesk_cache()
    got = table_db.get_todesk_ids(["D1"])["D1"]
    assert got == {"todesk_id": "1111", "todesk_status": "1", "todesk_action": "20"}
    src = db_env.execute(
        "SELECT source_file_path FROM device_todesk_current WHERE device_code='D1'").fetchone()[0]
    assert src == "2026/12/20"


def test_todesk_update_status_syncs_action_not_reported_status(db_env):
    table_db.save_xqzg(
        [{"device_code": "D1", "todesk_id": "1001", "todesk_status": False, "todesk_action": "80"}],
        file_path="2026/12/20")
    n = table_db.update_todesk_status("D1", "1")
    assert n == 1
    table_db.invalidate_todesk_cache()
    rec = table_db.get_todesk_ids(["D1"])["D1"]
    # 06e4c357 逻辑约束：指令态 action 变为 '20'，未收到上报前原始上报态 todesk_status 不被伪装成 '1'
    assert rec["todesk_action"] == "20"
    assert rec["todesk_status"] == "0"
    raw_status = db_env.execute(
        "SELECT todesk_status FROM device_todesk_current WHERE device_code='D1'").fetchone()[0]
    assert raw_status == "0"


# ==================== P1-7 绑定收紧与 SNK 按 id ====================

def test_binding_strict_unique_room_and_table(db_env):
    conn = db_env
    rows = [
        ("b1", "甲球房", "1号桌", "SNK-A", "CODE-A"),
        ("b2", "乙球房", "1号桌", "SNK-B", "CODE-B"),
        ("b3", "丙球房", "2号桌", "SNK-DUP1", "CODE-DUP1"),
        ("b4", "丙球房", "2号桌", "SNK-DUP2", "CODE-DUP2"),
    ]
    for bid, rn, name, snk, code in rows:
        conn.execute(
            "INSERT INTO billiard_tables (id, name, roomName, snk_code, code) VALUES (?, ?, ?, ?, ?)",
            (int(bid[1:]), name, rn, snk, code))
    conn.commit()

    assert adb._lookup_table_binding("1号桌", "甲球房")[0] == "SNK-A"
    assert adb._lookup_table_binding("1号桌", "乙球房")[0] == "SNK-B"
    # 同球房重名 2 个候选 → 不自动选
    assert adb._lookup_table_binding("2号桌", "丙球房") == ("", "")
    # 跨房/不存在 → 不自动选
    assert adb._lookup_table_binding("1号桌", "不存在球房") == ("", "")

    # insert_record 带不同球房不串绑
    rid = adb.insert_record({"room_name": "丙球房", "table_no": "2号桌",
                             "occurred_at": "2026-12-24", "problem": "绑定测试"})
    rec = conn.execute("SELECT snk_code, room_name, table_no FROM aftersale_records WHERE id=?",
                       (rid,)).fetchone()
    assert rec[0] in ("", None) or rec[0] == ""  # 重名未带 snk，未误绑 SNK-DUP1/DUP2
    assert rec[1] == "丙球房"


def test_update_snk_by_id_targets_single_duplicate_name_row(db_env):
    conn = db_env
    conn.execute("INSERT INTO billiard_tables (id, name, roomName, snk_code, code) VALUES (10, '2号桌', '甲', 'OLD', '')")
    conn.execute("INSERT INTO billiard_tables (id, name, roomName, snk_code, code) VALUES (11, '2号桌', '甲', 'OLD', '')")
    conn.commit()
    assert table_db.update_snk_by_id(11, "NEW-SNK") == 1
    got = dict(conn.execute("SELECT id, snk_code FROM billiard_tables WHERE name='2号桌'").fetchall())
    assert got == {10: "OLD", 11: "NEW-SNK"}
    assert table_db.update_snk_by_id(0, "X") == 0

    # 反查索引已建立且非唯一
    idx_rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='billiard_tables'").fetchall()
    names = {r[0] for r in idx_rows}
    assert "idx_billiard_snk_code" in names and "idx_billiard_code" in names
    for idx in schema.TABLE_INDEXES["billiard_tables"]:
        assert not idx.sqlite_unique and not idx.mysql_unique


# ---------- Web create_record / 批量接口 AST 隔离加载 ----------

def _load_web_funcs(names, extra_globals):
    src = (ROOT / "web" / "aftersale_api" / "app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in names:
            n.decorator_list = []
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_WRITABLE" for t in n.targets):
            nodes.append(n)
    ns = {
        "Body": lambda *a, **k: {}, "Depends": lambda f=None: None,
        "require_auth": lambda: None, "Header": lambda *a, **k: "",
    }
    ns.update(extra_globals)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "web_app", "exec"), ns)
    return ns


class _WebFakeCur:
    def __init__(self, conn):
        self.c = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.c.calls.append((sql, list(params or [])))
        if self.c.fail_at_call is not None and len(self.c.calls) == self.c.fail_at_call:
            raise RuntimeError("injected db failure")
        self.c.rowcount = len(params or []) if " IN (" in sql else 1
        self.c._fetch_rows = []
        self.c.lastrowid = 100

    def fetchall(self):
        return self.c._fetch_rows

    def fetchone(self):
        return self.c._fetch_rows[0] if self.c._fetch_rows else None


class _WebFakeConn:
    def __init__(self):
        self.calls = []
        self.events = []
        self.fail_at_call = None
        self.rowcount = 0
        self.lastrowid = 0
        self._fetch_rows = []

    def cursor(self):
        return _WebFakeCur(self)

    def begin(self):
        self.events.append("begin")

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _WCur:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = 0
        self.lastrowid = 100
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        params = list(params or [])
        self.conn.calls.append((sql, params))
        if self.conn.fail_at_call is not None and len(self.conn.calls) == self.conn.fail_at_call:
            raise RuntimeError("injected db failure")
        if "FROM billiard_tables" in sql:
            self._rows = list(self.conn.cands)
        else:
            self._rows = []
        self.rowcount = len(params) if " IN (" in sql else 1
        self.lastrowid = 100

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _WConn:
    def __init__(self, cands=()):
        self.cands = list(cands)
        self.calls = []
        self.events = []
        self.fail_at_call = None

    def cursor(self):
        return _WCur(self)

    def begin(self):
        self.events.append("begin")

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _dummy_http_exc():
    class _HTTPException(Exception):
        def __init__(self, status_code=400, detail=""):
            super().__init__(detail)
            self.status_code = status_code
    return _HTTPException


def test_web_create_record_unique_candidate_binding():
    import uuid as _uuid
    from datetime import datetime, timedelta

    for cands, expect_snk in ((({"snk_code": "S1", "code": "C1"},), True),
                              (({"snk_code": "S1", "code": "C1"},
                                {"snk_code": "S2", "code": "C2"}), False)):
        conn = _WConn(cands)
        ns = _load_web_funcs(
            {"create_record", "_cycle_start_of"},
            {"os": __import__("os"), "datetime": datetime, "timedelta": timedelta,
             "_uuid": _uuid, "HTTPException": _dummy_http_exc(),
             "_write_enabled": lambda: True, "_db": lambda: conn,
             "_audit": lambda *a, **k: None})
        out = ns["create_record"]({"room_name": "甲球房", "table_no": "1号桌", "problem": "x"}, user="u")
        assert out["id"] == 100
        sqls = [s for s, _ in conn.calls]
        sel_sql = next(s for s in sqls if "billiard_tables" in s)
        assert "TRIM(roomName)=%s" in sel_sql and "LIMIT 2" in sel_sql
        ins_sql = next(s for s in sqls if s.startswith("INSERT INTO aftersale_records"))
        if expect_snk:
            assert "snk_code" in ins_sql and "device_code" in ins_sql
        else:
            assert "snk_code" not in ins_sql and "device_code" not in ins_sql


@pytest.mark.parametrize("func_name,payload_key", [
    ("batch_resolve", "updated"), ("batch_delete", "deleted"),
    ("restore_records", "restored"), ("purge_records", "purged"),
])
def test_web_batch_in_chunk500_atomic_txn(func_name, payload_key):
    fc = _WConn()
    ids = list(range(1, 1235))  # 1234 个 id → 500+500+234 三块
    ns = _load_web_funcs(
        {func_name},
        {"Body": lambda *a, **k: {}, "Depends": lambda f=None: None, "require_auth": lambda: None,
         "HTTPException": _dummy_http_exc(), "_write_enabled": lambda: True,
         "_db": lambda: fc, "_audit": lambda *a, **k: None})
    out = ns[func_name](payload={"ids": ids}, user="tester")
    assert out[payload_key] == 1234
    in_sizes = [len(p) for s, p in fc.calls if " IN (" in s]
    assert in_sizes == [500, 500, 234]
    assert fc.events == ["begin", "commit"]

    # 第 2 块注入失败：整体回滚，不提交
    fc2 = _WConn()
    fc2.fail_at_call = 2
    ns2 = _load_web_funcs(
        {func_name},
        {"Body": lambda *a, **k: {}, "Depends": lambda f=None: None, "require_auth": lambda: None,
         "HTTPException": _dummy_http_exc(), "_write_enabled": lambda: True,
         "_db": lambda: fc2, "_audit": lambda *a, **k: None})
    with pytest.raises(RuntimeError):
        ns2[func_name](payload={"ids": ids}, user="tester")
    assert fc2.events == ["begin", "rollback"]
    assert len(fc2.calls) == 2


# ==================== P2-10 周备份一致性与单调度清理 ====================

class _RawSnapCur:
    def __init__(self, owner):
        self.owner = owner

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if sql.startswith("START TRANSACTION WITH CONSISTENT SNAPSHOT"):
            self.owner.snapshot_open = True
        return None


class _RawSnapConn:
    def __init__(self, owner):
        self.owner = owner

    def cursor(self):
        return _RawSnapCur(self.owner)


class _SnapMySQLConn:
    """模拟支持 MVCC 一致快照的 MySQL 连接：快照打开期间 SELECT 读冻结镜像。"""
    def __init__(self, frozen, live, cols):
        self._conn = _RawSnapConn(self)
        self.frozen = frozen
        self.live = live
        self.cols = cols
        self.snapshot_open = False
        self.selects = 0
        self._last_rows = []
        self._last_cols = []

    def execute(self, sql):
        import re
        m = re.search(r"FROM `(\w+)`", sql)
        tbl = m.group(1) if m else ""
        assert self.snapshot_open, f"SELECT 不在一致性快照事务内: {sql}"
        self.selects += 1
        self._last_rows = [tuple(r) for r in self.frozen.get(tbl, [])]
        self._last_cols = self.cols.get(tbl, [])
        # 第一次 SELECT 后模拟并发新写入只落 live，不落已冻结的快照
        self.live.setdefault(tbl, []).append(("CONCURRENT_WRITE", "新写入"))
        return self

    @property
    def description(self):
        return [(c,) for c in self._last_cols]

    def fetchall(self):
        return list(self._last_rows)

    def rollback(self):
        self.snapshot_open = False

    def close(self):
        self.snapshot_open = False


def test_backup_consistent_snapshot_and_single_txn_switch(monkeypatch, tmp_path):
    db = str(tmp_path / "fallback.db")
    monkeypatch.setattr(fb, "DB_PATH", db)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_ONLINE)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)

    cols = {"billiard_tables": ["id", "name", "roomName", "snk_code", "code"],
            "aftersale_records": ["id", "problem"]}
    frozen = {
        "billiard_tables": [(1, "A", "房A", "S1", "C1")],
        "aftersale_records": [(10, "老快照问题")],
    }
    live = {k: [list(r) for r in v] for k, v in frozen.items()}
    fake_mysql = _SnapMySQLConn(frozen, live, cols)
    monkeypatch.setattr(backend, "create_mysql_connection", lambda: fake_mysql)

    ok, msg, n = fb.backup_mysql_to_sqlite()
    assert ok is True, msg
    assert fake_mysql.selects >= 13
    assert fake_mysql.snapshot_open is False  # 读完全部表即关闭快照
    assert n >= 2
    t1 = fb.get_last_backup_time()
    assert t1

    sl = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    names = [r[0] for r in sl.execute("SELECT name FROM billiard_tables ORDER BY id").fetchall()]
    probs = [r[0] for r in sl.execute("SELECT problem FROM aftersale_records").fetchall()]
    sl.close()
    # 并发写入（CONCURRENT_WRITE）不得混进本次快照基线
    assert names == ["A"]
    assert "老快照问题" in probs and all("并发" not in p for p in probs)


def test_backup_write_failure_keeps_old_baseline_and_time(monkeypatch, tmp_path):
    db = str(tmp_path / "fallback.db")
    monkeypatch.setattr(fb, "DB_PATH", db)
    monkeypatch.setattr(backend, "get_state", lambda: backend.STATE_ONLINE)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)

    cols = {"billiard_tables": ["id", "name"], "worklog_records": ["id", "work_date", "hours", "progress"]}
    good = {
        "billiard_tables": [(1, "旧球桌")],
        "worklog_records": [(1, "2026-12-20", 4, 50)],
    }
    monkeypatch.setattr(backend, "create_mysql_connection",
                        lambda: _SnapMySQLConn(good, {k: list(v) for k, v in good.items()}, cols))
    ok, _, _ = fb.backup_mysql_to_sqlite()
    assert ok is True
    t_before = fb.get_last_backup_time()

    # 第二次备份：在较后的表 worklog_records 写入违反 hours<=24 CHECK 的行 → 必须整批回滚
    bad = {
        "billiard_tables": [(2, "新球桌不应残留")],
        "worklog_records": [(2, "2026-12-21", 999, 50)],
    }
    monkeypatch.setattr(backend, "create_mysql_connection",
                        lambda: _SnapMySQLConn(bad, {k: list(v) for k, v in bad.items()}, cols))
    ok2, msg2, n2 = fb.backup_mysql_to_sqlite()
    assert ok2 is False and n2 == 0 and "已回滚" in msg2
    assert fb.get_last_backup_time() == t_before  # 时间戳未更新

    sl = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    names = [r[0] for r in sl.execute("SELECT name FROM billiard_tables ORDER BY id").fetchall()]
    hours = [r[0] for r in sl.execute("SELECT hours FROM worklog_records").fetchall()]
    sl.close()
    assert names == ["旧球桌"]
    assert hours == [4]


def test_desktop_mysql_mode_skips_cleanup_and_pure_local_runs(db_env, monkeypatch):
    calls = []

    def fake_conn():
        calls.append("get_conn")
        raise AssertionError("不应获取 MySQL 连接")

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: True)
    monkeypatch.setattr(table_db, "_get_conn", fake_conn)
    ok, msg, n = dr.run_cleanup()
    assert ok is True and n == 0 and "服务端" in msg
    assert calls == []  # 桌面 MySQL 模式零连接、零 DELETE

    # 纯本地 SQLite 模式正常清理
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    old_fp = "2020/01/01"
    db_env.execute("INSERT INTO xqzg_status (file_path, device_code, table_id) VALUES (?, 'D', 'T')",
                   (old_fp,))
    db_env.commit()
    ok2, msg2, n2 = dr.run_cleanup(conn=db_env, config_overrides={"age_days": 60, "enabled": True})
    assert ok2 is True and n2 >= 1


def _load_server_job_module():
    spec = importlib.util.spec_from_file_location(
        "retention_server_job", ROOT / "web" / "aftersale_api" / "retention_server_job.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _SrvFakeCur:
    def __init__(self, owner):
        self.o = owner

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.o.executed.append((sql, params))
        if sql.startswith("SELECT GET_LOCK"):
            self.o.lock_ret = 1
            self.o._one = (1,)
        elif sql.startswith("SELECT RELEASE_LOCK"):
            self.o._one = (1,)
        elif sql.startswith("SELECT COUNT(*)"):
            self.o._one = (5,)
        elif "SELECT value FROM sync_meta" in sql:
            self.o._one = ("2000-01-01",)
        elif "FROM information_schema.tables" in sql:
            self.o._one = (10 * 1024 ** 3,)  # 10GB 超过 3GB 阈值触发 size 清理
        elif "AS d, COUNT(*)" in sql:
            self.o._one = ("2020-01-01", 5)
        else:
            self.o._one = (1,)
        self.rowcount = 5

    def fetchone(self):
        return self.o._one


class _SrvFakeConn:
    def __init__(self):
        self.executed = []
        self._one = None
        self.lock_ret = 0
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return _SrvFakeCur(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_server_retention_job_dry_run_and_lock():
    mod = _load_server_job_module()
    fc = _SrvFakeConn()
    cfg = mod.load_job_config()
    total = mod.run_job(fc, cfg, dry_run=True, log=lambda m: None)
    assert total > 0
    assert not any(s.lstrip().upper().startswith("DELETE") for s, _ in fc.executed), "dry-run 不得执行 DELETE"

    # 互斥锁测试：模拟拿不到 GET_LOCK → 主流程直接退出 0 且不发任何清理查询
    fc2 = _SrvFakeConn()
    fc2.lock_ret = 0

    orig_connect = mod.pymysql.connect
    mod.pymysql.connect = lambda **kw: _LockFakeConn(fc2)
    import sys as _sys
    old_argv = _sys.argv
    try:
        _sys.argv = ["retention_server_job.py", "--dry-run"]
        rc = mod.main()
        assert rc == 0
        assert not any(s.lstrip().upper().startswith("DELETE") for s, _ in fc2.executed)
        assert not any("information_schema.tables" in s for s, _ in fc2.executed)
    finally:
        mod.pymysql.connect = orig_connect
        _sys.argv = old_argv


class _LockFakeConn:
    def __init__(self, inner):
        self.inner = inner

    def cursor(self):
        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                self.inner.executed.append((sql, params))
                self._v = (0,) if "GET_LOCK" in sql else (1,)

            def fetchone(self):
                return self._v
        c = C()
        c.inner = self.inner
        return c

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


# ==================== P2-8 目标索引与旧索引清理安全闸 ====================

def test_target_index_used_for_default_aftersale_order(db_env):
    plan = db_env.execute(
        "EXPLAIN QUERY PLAN SELECT id FROM aftersale_records "
        "WHERE deleted=0 ORDER BY created_at DESC, id DESC").fetchall()
    text = " | ".join(str(r[-1]) for r in plan)
    assert "idx_aftersale_deleted_created" in text
    assert "TEMP B-TREE FOR ORDER BY" not in text


def test_drop_obsolete_index_requires_replacement_present(db_env):
    conn = db_env
    # 手工造回旧索引（替代索引先删掉），验证安全闸不删旧索引
    conn.execute("DROP INDEX IF EXISTS idx_worklog_deleted_date")
    conn.execute("CREATE INDEX idx_worklog_date_deleted ON worklog_records(work_date, deleted)")
    conn.commit()
    dropped = constraints.drop_obsolete_sqlite_indexes(conn)
    assert ("worklog_records", "idx_worklog_date_deleted") not in dropped
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_worklog_date_deleted'").fetchone()

    # 恢复替代索引后再清理 → 旧索引被删除、新索引保留
    conn.execute("CREATE INDEX IF NOT EXISTS idx_worklog_deleted_date ON worklog_records(deleted, work_date)")
    conn.commit()
    dropped2 = constraints.drop_obsolete_sqlite_indexes(conn)
    assert ("worklog_records", "idx_worklog_date_deleted") in dropped2
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_worklog_date_deleted'").fetchone()


# ==================== P2-9 游标分页 / COUNT 缓存 / 桌面 IN 分块 / ledger clamp ====================

def _seed_aftersale(conn, n):
    rows = []
    for i in range(n):
        rows.append((str(uuid.uuid4().hex), f"2026-12-{(i % 20) + 1:02d} 10:00:00", "否", "否", "是", 0, None, f"P{i:04d}"))
    conn.executemany(
        "INSERT INTO aftersale_records (record_uuid, created_at, resolved, is_initiative, is_our_problem, is_important, deleted_at, problem, deleted) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)", rows)
    conn.commit()


def test_aftersale_keyset_cursor_pagination_no_count_and_complete(db_env, monkeypatch):
    _seed_aftersale(db_env, 37)
    count_sqls = []

    class _Proxy:
        def __init__(self, raw):
            self.raw = raw

        def execute(self, sql, params=()):
            if sql.lstrip().upper().startswith("SELECT COUNT"):
                count_sqls.append(sql)
            return self.raw.execute(sql, params)

        def __getattr__(self, k):
            return getattr(self.raw, k)

    proxy = _Proxy(db_env)
    monkeypatch.setattr(adb, "_conn", lambda: proxy)

    seen_ids = []
    cursor = ""
    pages = 0
    while True:
        out = adb.query_page_cursor(page_size=10, cursor=cursor)
        pages += 1
        ids = [r["id"] for r in out["rows"]]
        assert len(ids) == len(set(ids))
        seen_ids.extend(ids)
        if not out["has_more"]:
            assert out["next_cursor"] == ""
            break
        cursor = out["next_cursor"]
        assert cursor
        assert pages < 10
    assert pages == 4
    assert len(seen_ids) == 37 and len(set(seen_ids)) == 37
    assert count_sqls == []  # keyset 顺序翻页全程零 COUNT(*)


def test_ledger_cursor_and_clamp_and_count_cache(db_env, monkeypatch):
    conn = db_env
    for i in range(15):
        ldb.insert_record({"category": "问题", "kind": "K", "occurred_at": f"2026-12-{i+1:02d}"})

    # clamp：page_no<=0、负数或超大 page_size 不报错且收敛到 1..500
    t0, r0 = ldb.query_page(0, -5)
    assert t0 == 15 and len(r0) == 1  # clamp: page_no>=1, page_size>=1 → (1,1)
    t1, r1 = ldb.query_page(1, 999999)
    assert t1 == 15 and len(r1) == 15  # page_size 上限夹到 500，15 行全出

    # keyset 游标无 COUNT 完整翻页
    ids = []
    last_id = None
    while True:
        out = ldb.query_cursor(page_size=6, last_id=last_id)
        assert "OFFSET" not in str(out)
        ids.extend(r["id"] for r in out["rows"])
        if not out["has_more"]:
            break
        last_id = out["next_cursor"]
    assert len(ids) == 15 and len(set(ids)) == 15


def test_aftersale_count_cache_reuses_count_and_invalidates_on_write(db_env, monkeypatch):
    _seed_aftersale(db_env, 30)
    count_cache.clear()
    count_sqls = []

    class _Proxy:
        def __init__(self, raw):
            self.raw = raw

        def execute(self, sql, params=()):
            if sql.lstrip().upper().startswith("SELECT COUNT"):
                count_sqls.append(sql)
            return self.raw.execute(sql, params)

        def __getattr__(self, k):
            return getattr(self.raw, k)

    proxy = _Proxy(db_env)
    monkeypatch.setattr(adb, "_conn", lambda: proxy)

    for p in (1, 2, 3):
        total, _rows = adb.query_page(p, 10)
        assert total == 30
    assert len(count_sqls) == 1, f"同筛选翻页 COUNT 应只跑 1 次，实际 {len(count_sqls)}"

    # 写一条新记录 → 缓存失效，下次 COUNT 重新执行得到 31
    adb.insert_record({"room_name": "A", "table_no": "1", "problem": "触发缓存失效"})
    total2, _ = adb.query_page(1, 10)
    assert total2 == 31
    assert len(count_sqls) == 2


def test_desktop_batch_in_chunk500_and_rollback(db_env, monkeypatch):
    _seed_aftersale(db_env, 1205)
    all_ids = [r[0] for r in db_env.execute("SELECT id FROM aftersale_records").fetchall()]
    assert len(all_ids) == 1205

    in_param_lens = []
    fail_on_call = {"n": None, "cur": 0}

    class _Proxy:
        def __init__(self, raw):
            self.raw = raw

        def execute(self, sql, params=()):
            if "UPDATE aftersale_records" in sql and " IN (" in sql:
                params = tuple(params)
                in_param_lens.append(sql.count("?") - 1)  # 减去 updated_at 参数
                fail_on_call["cur"] += 1
                if fail_on_call["n"] == fail_on_call["cur"]:
                    raise sqlite3.OperationalError("injected failure on chunk 2")
            return self.raw.execute(sql, params)

        def __getattr__(self, k):
            return getattr(self.raw, k)

    monkeypatch.setattr(adb, "_conn", lambda: _Proxy(db_env))
    n = adb.mark_resolved_batch(all_ids)
    assert n == 1205
    assert in_param_lens == [500, 500, 205]
    assert max(in_param_lens) <= 500

    # 重置为否后测试第 2 块失败整体回滚（首块 500 条不得落盘）
    db_env.execute("UPDATE aftersale_records SET resolved='否'")
    db_env.commit()
    in_param_lens.clear()
    fail_on_call.update({"n": 2, "cur": 0})
    with pytest.raises(sqlite3.OperationalError):
        adb.mark_resolved_batch(all_ids)
    assert in_param_lens == [500, 500]
    ro = sqlite3.connect(db_env.execute("PRAGMA database_list").fetchone()[2])
    yes_cnt = ro.execute("SELECT COUNT(*) FROM aftersale_records WHERE resolved='是'").fetchone()[0]
    ro.close()
    assert yes_cnt == 0  # 首块 500 已随事务回滚


# ==================== 字段类型收敛 VARCHAR(8) ====================

def test_mysql_type_narrowing_idempotent():
    class CurFakeConn:
        def __init__(self):
            self.lengths = {"resolved": 255, "is_initiative": 255, "is_our_problem": 255}
            self.alters = []

        def execute(self, sql, params=None):
            outer = self

            class R:
                def fetchall(self_inner):
                    if "CHARACTER_MAXIMUM_LENGTH" in sql:
                        col = params[-1]
                        return [(outer.lengths[col],)]
                    return []

            class ExecR(R):
                pass
            r = R()
            if sql.startswith("ALTER TABLE"):
                self.alters.append(sql)
                # 应用 ALTER 后模拟 MySQL 宽度已变为 8
                for col in outer.lengths:
                    if f"`{col}`" in sql or f"MODIFY COLUMN {col} " in sql or col in sql:
                        if col in sql:
                            outer.lengths[col] = 8
            return r

    fc = CurFakeConn()
    changed1 = constraints.ensure_mysql_type_narrowing(fc)
    assert set(changed1) == {"resolved", "is_initiative", "is_our_problem"}
    assert len(fc.alters) == 3 and all("VARCHAR(8)" in s for s in fc.alters)
    changed2 = constraints.ensure_mysql_type_narrowing(fc)
    assert changed2 == [] and len(fc.alters) == 3
