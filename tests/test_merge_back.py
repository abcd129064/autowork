# -*- coding: utf-8 -*-
"""merge_back LWW 合并逻辑测试

验证售后/设备映射的 LWW 判定（updated_at 较新者覆盖较旧者）、
运维表退化 SQLite 优先。用 fake MySQL cursor 隔离，不触达真实库。
"""

import sqlite3
from datetime import datetime

import database.merge_back as mb


class _FakeCursor:
    """模拟 MySQL cursor：按预设 SELECT 结果返回，记录执行过的 SQL/params"""
    def __init__(self, select_results=None):
        self._select_results = select_results or {}  # sql片段 → row
        self.executed = []  # [(sql, params)]
        self._rowcount = None

    def execute(self, sql, params=None):
        for frag, row in self._select_results.items():
            if frag in sql:
                self._last_row = row
                self.executed.append((sql, params))
                return self
        self._last_row = None
        self.executed.append((sql, params))
        return self

    def executemany(self, sql, seq):
        for p in seq:
            self.executed.append((sql, p))
        return self

    def fetchone(self):
        return getattr(self, "_last_row", None)

    def fetchall(self):
        return []

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeConn:
    """模拟 MySQL 连接：返回预设 cursor；commit/close 空操作"""
    def __init__(self, select_results=None):
        self._cur = _FakeCursor(select_results or {})

    def cursor(self):
        return self._cur

    def execute(self, sql):
        # merge_ops_tables 用 conn.execute 取列名
        return _FakeCursor()

    def commit(self):
        pass

    def close(self):
        pass


def _sqlite_with_aftersale(db, rows):
    """按合并列清单建售后表，列增减时测试仍验证真实参数映射。"""
    sl = sqlite3.connect(db)
    sl.execute("CREATE TABLE aftersale_records(" +
               ",".join(f"{c} TEXT" for c in mb._AFTERSALE_COLS) + ")")
    sl.executemany(
        "INSERT INTO aftersale_records VALUES(" +
        ",".join(["?"] * len(mb._AFTERSALE_COLS)) + ")", rows)
    sl.commit()
    sl.close()


def _row(**kw):
    """构造一行 19 列的售后记录（默认空，按 kw 填充）"""
    cols = mb._AFTERSALE_COLS
    return tuple(kw.get(c, "") for c in cols)


def test_aftersale_insert_when_mysql_missing(monkeypatch, tmp_path):
    """MySQL 无该业务键 → INSERT"""
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(mb, "DB_PATH", db)
    _sqlite_with_aftersale(db, [
        _row(created_at="2026-08-20 10:00:00", creator="A",
             table_no="T1", problem="P1", updated_at="2026-08-20 10:00:00")
    ])
    # MySQL SELECT 返回 None（不存在）
    conn = _FakeConn({"SELECT updated_at FROM": None})
    n = mb.merge_aftersale(conn)
    assert n == 1
    sqls = [s for s, _ in conn._cur.executed if "INSERT" in s]
    assert len(sqls) == 1


def test_aftersale_update_when_local_newer(monkeypatch, tmp_path):
    """MySQL 有该键且 updated_at 更旧 → UPDATE（本地较新覆盖）"""
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(mb, "DB_PATH", db)
    _sqlite_with_aftersale(db, [
        _row(created_at="2026-08-20 10:00:00", creator="A",
             table_no="T1", problem="P1",
             updated_at="2026-08-20 12:00:00")  # 本地较新
    ])
    # MySQL 返回更旧的时间
    conn = _FakeConn({"SELECT updated_at FROM": ("2026-08-20 10:00:00",)})
    n = mb.merge_aftersale(conn)
    assert n == 1
    sqls = [s for s, _ in conn._cur.executed if "UPDATE" in s]
    assert len(sqls) == 1


def test_aftersale_skip_when_mysql_newer(monkeypatch, tmp_path):
    """MySQL 有该键且 updated_at 更新 → 跳过（不覆盖他人）"""
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(mb, "DB_PATH", db)
    _sqlite_with_aftersale(db, [
        _row(created_at="2026-08-20 10:00:00", creator="A",
             table_no="T1", problem="P1",
             updated_at="2026-08-20 10:00:00")  # 本地较旧
    ])
    conn = _FakeConn({"SELECT updated_at FROM": ("2026-08-20 12:00:00",)})
    n = mb.merge_aftersale(conn)
    assert n == 0  # 跳过
    # 不应有 INSERT 或 UPDATE
    assert not any("INSERT" in s or "UPDATE" in s
                   for s, _ in conn._cur.executed)


def _sqlite_with_ledger(db, rows):
    """按 RECORD_FIELDS 顺序建跑视频表；该元组已包含 updated_at。"""
    from database import ledger_db
    sl = sqlite3.connect(db)
    cols = ("record_uuid",) + tuple(ledger_db.RECORD_FIELDS)
    sl.execute("CREATE TABLE ledger_records(" +
               ",".join(f"{c} TEXT" for c in cols) + ")")
    sl.executemany(
        "INSERT INTO ledger_records VALUES(" +
        ",".join(["?"] * len(cols)) + ")", rows)
    sl.commit()
    sl.close()


def _ledger_row(**kw):
    from database import ledger_db
    return tuple(kw.get(c, "") for c in ("record_uuid",) + tuple(ledger_db.RECORD_FIELDS))


def test_merge_ledger_insert_has_no_duplicate_updated_at(monkeypatch, tmp_path):
    """新增合并的 INSERT 列清单唯一，参数仍与 RECORD_FIELDS 一一对应。"""
    db = str(tmp_path / "ledger.db")
    monkeypatch.setattr(mb, "DB_PATH", db)
    _sqlite_with_ledger(db, [_ledger_row(
        created_at="2026-12-20 10:00:00", signer="A", category="问题",
        kind="K", video_name="V", updated_at="2026-12-20 10:00:00")])
    conn = _FakeConn({"SELECT updated_at FROM": None})
    assert mb.merge_ledger(conn) == 1
    writes = [(s, p) for s, p in conn._cur.executed if "INSERT INTO" in s]
    assert len(writes) == 1
    sql, params = writes[0]
    assert sql.count("`updated_at`") == 1
    assert len(params) == len(set(mb.ledger_db.RECORD_FIELDS)) + 1 == 14


def test_merge_ledger_update_has_no_duplicate_updated_at(monkeypatch, tmp_path):
    """本地较新时 UPDATE 的参数顺序不变，SET 中 updated_at 只出现一次。"""
    db = str(tmp_path / "ledger.db")
    monkeypatch.setattr(mb, "DB_PATH", db)
    _sqlite_with_ledger(db, [_ledger_row(
        created_at="2026-12-20 10:00:00", signer="A", category="问题",
        kind="K", video_name="V", updated_at="2026-12-20 12:00:00")])
    conn = _FakeConn({"SELECT updated_at FROM": ("2026-12-20 10:00:00",)})
    assert mb.merge_ledger(conn) == 1
    writes = [(s, p) for s, p in conn._cur.executed if s.startswith("UPDATE `ledger_records`")]
    assert len(writes) == 1
    sql, params = writes[0]
    assert sql.count("`updated_at`") == 1
    assert len(params) == len(set(mb.ledger_db.RECORD_FIELDS)) + 1 == 14


def test_parse_dt_invalid_returns_min():
    assert mb._parse_dt("") == datetime.min
    assert mb._parse_dt(None) == datetime.min
    assert mb._parse_dt("garbage") == datetime.min
    assert mb._parse_dt("2026-08-20 10:00:00") == datetime(2026, 8, 20, 10, 0, 0)


def test_merge_back_skips_when_not_online(monkeypatch):
    from database import backend
    monkeypatch.setattr(backend, "get_state",
                        lambda: backend.STATE_DEGRADED)
    ok, msg, n = mb.merge_back()
    assert ok is False and n == 0
