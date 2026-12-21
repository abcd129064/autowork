# -*- coding: utf-8 -*-
"""P2 查询加固回归（2026-12-21）：clamp / 排序并列键 / LIKE 字面量 /
Worker 开跑前中断 / binding 快路径。

隔离范式同 test_table_search_todesk：tmp SQLite + monkeypatch，
不触碰真实 tables.db；售后侧固定周期模式避免配置读盘。
"""
import os
import sqlite3
import sys
import tempfile
import uuid

import pytest

import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema

TUE = {"type": "tue", "start": "", "span": 7}


def _isolate(monkeypatch, tmp_path, fts=False, tables=("billiard_tables",)):
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", db)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    if fts:
        monkeypatch.setattr(table_db, "_initialized", False)
        monkeypatch.setattr(table_db, "_fts_available", False)
    else:
        monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
        monkeypatch.setattr(table_db, "_fts_available", False)
        sl = sqlite3.connect(db)
        for t in tables:
            sl.executescript(schema.to_sqlite_ddl(t))
        sl.execute("CREATE TABLE IF NOT EXISTS sync_meta (key TEXT PRIMARY KEY, value TEXT)")
        sl.commit()
        sl.close()
    return db


# ==================== clamp_page ====================

def test_clamp_page_helper():
    assert table_db.clamp_page(0, 50) == (1, 50)
    assert table_db.clamp_page(-3, 0) == (1, 1)
    assert table_db.clamp_page(2, 10000) == (2, 500)
    assert table_db.clamp_page("3", "60") == (3, 60)


def test_billiard_query_page_clamped(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName) VALUES (?, ?)",
        [(f"T{i}", f"球房{i}") for i in range(3)])
    conn.commit()
    base_total, base_rows = table_db.query_page(1, 50)
    assert base_total == 3
    # 页码 0/负 → 第 1 页（旧实现 SQLite 静默回首页、MySQL 直接语法错误）
    assert table_db.query_page(0, 50) == (base_total, base_rows)
    assert table_db.query_page(-2, 50) == (base_total, base_rows)
    # 页大小 0/负 → 1 行而不是空页；超大 → 夹到 500
    total, rows = table_db.query_page(1, 0)
    assert total == 3 and len(rows) == 1
    assert len(table_db.query_page(1, 99999)[1]) == 3


def test_status_pages_clamped(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, tables=("kd_status", "xqzg_status"))
    conn = table_db._get_conn()
    for t in ("kd_status", "xqzg_status"):
        conn.executemany(
            f"INSERT INTO {t} (file_path, device_code, table_id) VALUES (?, ?, ?)",
            [("2026/12/21", f"D{i}", f"{i}号桌") for i in range(3)])
    conn.commit()
    for fn in (table_db.query_kd_page, table_db.query_xqzg_page):
        total, rows = fn(0, 50)
        assert total == 3 and len(rows) == 3, fn
        total, rows = fn(1, 0)
        assert total == 3 and len(rows) == 1, fn


def test_install_page_clamped(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName, createTime) VALUES (?, ?, ?)",
        [(f"T{i}", f"球房{i}", "2026-09-10 10:00:00") for i in range(3)])
    conn.commit()
    total, rows = table_db.query_install_page(0, 50)
    assert total == 3 and len(rows) == 3
    total, rows = table_db.query_install_page(1, 0)
    assert total == 3 and len(rows) == 1


def test_aftersale_query_page_clamped(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, tables=("aftersale_records",))
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO aftersale_records (record_uuid, created_at, problem) "
        "VALUES (?, ?, ?)",
        [(f"u{i}", "2026-12-21 10:00:00", f"问题{i}") for i in range(3)])
    conn.commit()
    total, rows = adb.query_page(0, 50)
    assert total == 3 and len(rows) == 3
    total, rows = adb.query_page(1, 0)
    assert total == 3 and len(rows) == 1
    assert len(adb.query_page(1, 99999)[1]) == 3


# ==================== 导出全量通道（防 500 行截断） ====================

def test_unpaged_export_bypasses_clamp(monkeypatch, tmp_path):
    """unpaged 全量通道不受分页 clamp 截断（600 行必须全量返回）"""
    _isolate(monkeypatch, tmp_path,
             tables=("billiard_tables", "kd_status", "xqzg_status"))
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName) VALUES (?, ?)",
        [(f"T{i}", f"球房{i}") for i in range(600)])
    for t in ("kd_status", "xqzg_status"):
        conn.executemany(
            f"INSERT INTO {t} (file_path, device_code) VALUES (?, ?)",
            [("2026/12/21", f"D{i}") for i in range(600)])
    conn.commit()
    # 分页口径：超大页大小被夹到 500
    assert len(table_db.query_page(1, 99999)[1]) == 500
    # 导出全量通道：600 行一行不少
    total, rows = table_db.query_page(1, 0, unpaged=True)
    assert total == 600 and len(rows) == 600
    total, rows = table_db.query_kd_page(1, 0, unpaged=True)
    assert total == 600 and len(rows) == 600
    total, rows = table_db.query_xqzg_page(1, 0, unpaged=True)
    assert total == 600 and len(rows) == 600


def test_export_call_sites_use_unpaged():
    """源码级契约：球桌（xlsx）与设备（CSV）两处导出必须走 unpaged，不得回退借大页大小拉全量"""
    import inspect
    from windows.management.table_page import TablePage
    from windows.management.device_page import DevicePage
    assert "unpaged=True" in inspect.getsource(TablePage._export_xlsx)
    src = inspect.getsource(DevicePage._export_csv)
    # 按调用语法计数（注释里也提到 unpaged=True，不能裸数子串）
    assert src.count("unpaged=True)") == 2, "xqzg/kd 两个导出分支都要 unpaged"


# ==================== 排序 id 并列键 ====================

def test_order_clause_appends_id_tiebreak():
    assert table_db._build_order_clause("error_rate", True).endswith(", id DESC")
    assert table_db._build_order_clause("club_name", False).endswith(", id DESC")
    assert table_db._build_order_clause("", True) == " ORDER BY id DESC"
    assert table_db._build_order_clause("不存在列", True) == " ORDER BY id DESC"


def test_kd_equal_value_sort_stable_across_pages(monkeypatch, tmp_path):
    """等值排序键跨页不重不漏：并列时按 id DESC 确定性次序"""
    _isolate(monkeypatch, tmp_path, tables=("kd_status",))
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO kd_status (file_path, device_code, error_rate) VALUES (?, ?, ?)",
        [("2026/12/21", f"D{i}", "5.0") for i in range(1, 11)])
    conn.commit()
    _, p1 = table_db.query_kd_page(1, 4, order_by="error_rate", desc=True)
    _, p2 = table_db.query_kd_page(2, 4, order_by="error_rate", desc=True)
    assert [r["id"] for r in p1] == [10, 9, 8, 7]
    assert [r["id"] for r in p2] == [6, 5, 4, 3]
    # 新写入等值行后第 1 页确定性更新（旧实现顺序依赖物理存储，不保证）
    conn.execute("INSERT INTO kd_status (file_path, device_code, error_rate) "
                 "VALUES ('2026/12/21', 'D11', '5.0')")
    conn.commit()
    _, p1b = table_db.query_kd_page(1, 4, order_by="error_rate", desc=True)
    assert [r["id"] for r in p1b] == [11, 10, 9, 8]


# ==================== LIKE 通配字面量（与 FTS 同口径） ====================

def test_escape_like_keyword_helper():
    assert table_db.escape_like_keyword("a%b_c!") == "a!%b!_c!!"
    assert table_db.escape_like_keyword("普通词") == "普通词"


def _seed_wildcard_rows(conn):
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName) VALUES (?, ?)",
        [("100%达标", "球房甲"), ("100X达标", "球房乙"),
         ("snk_001", "球房丙"), ("snkX001", "球房丁")])
    conn.commit()


def test_like_path_wildcards_are_literal(monkeypatch, tmp_path):
    """LIKE 回退路径（等价 MySQL）：%/_ 按字面量，不再当通配符"""
    _isolate(monkeypatch, tmp_path)
    _seed_wildcard_rows(table_db._get_conn())
    total, rows = table_db.query_page(1, 50, "100%")
    assert total == 1 and rows[0]["name"] == "100%达标"
    total, rows = table_db.query_page(1, 50, "snk_001")
    assert total == 1 and rows[0]["name"] == "snk_001"


def test_fts_path_wildcards_same_as_like(monkeypatch, tmp_path):
    """FTS 路径与 LIKE 路径对 %/_ 命中完全一致（旧实现两路径语义分裂）"""
    _isolate(monkeypatch, tmp_path, fts=True)
    conn = table_db._get_conn()
    assert table_db._fts_available is True
    _seed_wildcard_rows(conn)
    for kw, expect in (("100%", "100%达标"), ("snk_001", "snk_001")):
        total, rows = table_db.query_page(1, 50, kw)
        assert total == 1 and rows[0]["name"] == expect, kw


# ==================== Worker 开跑前中断检查 ====================

_qapp = None


@pytest.fixture(scope="module")
def qapp():
    global _qapp
    from PySide6.QtWidgets import QApplication
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


def test_aftersale_worker_run_has_pre_start_checkpoint():
    """源码级契约（同 test_management_no_sync_query 范式）：run() 必须在
    执行 func 之前检查中断标志。requestInterruption 对未 start 的线程是
    no-op，开跑前检查点无法用「先中断再同步 run」的行为用例覆盖。
    """
    import inspect
    from workers.aftersale_worker import AftersaleDBWorker
    src = inspect.getsource(AftersaleDBWorker.run)
    pre, sep, rest = src.partition("self.func(")
    assert sep, "run() 结构变化：找不到 func 调用点"
    assert "isInterruptionRequested" in pre, "丢失开跑前中断检查点"
    assert "isInterruptionRequested" in rest, "丢失回抛前过期结果丢弃"


def test_aftersale_worker_discards_result_when_interrupted_midrun(qapp):
    """运行中被取代：结果不回抛（真实线程 + 事件门控，无竞态）"""
    import threading
    from PySide6.QtCore import QCoreApplication
    from workers.aftersale_worker import AftersaleDBWorker, _running
    started = threading.Event()
    gate = threading.Event()

    def fn():
        started.set()
        gate.wait(5)
        return "ok"

    results = []
    w = AftersaleDBWorker(fn)
    w.result_ready.connect(lambda r: results.append(r))
    w.start()
    assert started.wait(5), "worker 未在 5s 内开跑"
    w.requestInterruption()
    gate.set()
    assert w.wait(5000), "worker 未在 5s 内退出"
    QCoreApplication.processEvents()  # 消化队列信号（若有）
    assert results == [], "已中断的过期结果不得回抛"
    _running.discard(w)


def test_aftersale_worker_normal_path_emits(qapp):
    from workers.aftersale_worker import AftersaleDBWorker, _running
    results = []
    w = AftersaleDBWorker(lambda: "ok")
    w.result_ready.connect(lambda r: results.append(r))
    w.run()
    assert results == ["ok"]
    _running.discard(w)


# ==================== binding 最新分区快路径 ====================

def test_lookup_binding_fast_path_and_fallback(monkeypatch, tmp_path):
    """快路径命中最新分区；未命中回退旧分区，语义与旧全扫一致"""
    _isolate(monkeypatch, tmp_path, tables=("billiard_tables", "kd_status"))
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO kd_status (file_path, table_id, device_code) VALUES (?, ?, ?)",
        [("2026/12/20", "1号桌", "DEV-OLD"),
         ("2026/12/21", "2号桌", "DEV-NEW"),
         ("2026/12/21", " 3号桌 ", "DEV-TRIM")])
    conn.commit()
    assert adb._lookup_table_binding("2号桌")[1] == "DEV-NEW"   # 快路径
    assert adb._lookup_table_binding("1号桌")[1] == "DEV-OLD"   # 回退旧分区
    assert adb._lookup_table_binding("3号桌")[1] == "DEV-TRIM"  # TRIM 口径保留
    assert adb._lookup_table_binding("不存在")[1] == ""