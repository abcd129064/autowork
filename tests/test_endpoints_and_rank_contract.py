# -*- coding: utf-8 -*-
"""默认服务地址单一来源、备份元表 DDL 同源与排行默认窗口契约回归。"""
import ast
import os
import sqlite3
from datetime import date, timedelta

import pytest

import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = str(tmp_path / "rank.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: {"type": "tue", "start": "", "span": 7})
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("aftersale_records"))
    sl.commit()
    sl.close()
    return path


def _insert_row(db_path, day_str, room):
    from database.record_identity import new_record_uuid
    sl = sqlite3.connect(db_path)
    cols = ("record_uuid", "created_at", "occurred_at", "creator", "issue_type",
            "table_no", "room_name", "region", "problem", "cause", "resolved",
            "is_initiative", "is_our_problem", "solution", "resolver",
            "response_time", "snk_code", "device_code", "cycle_start", "deleted",
            "deleted_at")
    vals = (new_record_uuid(), day_str + " 10:00:00", day_str, "tester", "硬件问题",
            "1", room, "", "问题", "", "否", "否", "是", "", "", "", "", "", "", 0, None)
    sl.execute(f"INSERT INTO aftersale_records ({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})", vals)
    sl.commit()
    sl.close()


def test_runtime_default_endpoints_share_single_constant():
    import core.endpoints as ep
    import core.local_web_server as lws
    import core.updater as updater
    import core.utils as cu

    assert ep.DEFAULT_SERVER_BASE_URL == f"http://{ep.DEFAULT_SERVER_HOST}"
    assert lws.DEFAULT_API_BASE == ep.DEFAULT_SERVER_BASE_URL
    assert updater.DEFAULT_UPDATE_BASE_URL == ep.DEFAULT_UPDATE_BASE_URL
    assert cu.DEFAULT_SERVER_HOST == ep.DEFAULT_SERVER_HOST


def test_fallback_backup_creates_sync_meta_from_schema(monkeypatch, tmp_path):
    import database.fallback_backup as fb

    monkeypatch.setattr(fb, "DB_PATH", str(tmp_path / "bk.db"))
    fb.set_last_backup_time("2026-12-29 01:02:03")
    assert fb.get_last_backup_time() == "2026-12-29 01:02:03"

    sl = sqlite3.connect(fb.DB_PATH)
    cols = {r[1]: r[2].upper() for r in sl.execute("PRAGMA table_info(sync_meta)")}
    sl.close()
    expected_types = {c.name: c.sqlite_type.upper() for c in schema.TABLE_COLUMNS["sync_meta"]}
    for name, stype in expected_types.items():
        assert cols.get(name) == stype


def test_query_rank_default_days_opt_in_keeps_legacy_default(db):
    today = date.today()
    _insert_row(db, today.isoformat(), "今天球房")
    _insert_row(db, (today - timedelta(days=30)).isoformat(), "三十天前球房")
    _insert_row(db, (today - timedelta(days=120)).isoformat(), "百天前球房")

    legacy = adb.query_rank(level="room")
    assert legacy["summary"]["total"] == 3, "不传 default_days 时保持原有不加日期条件的行为"

    d90 = adb.query_rank(level="room", default_days=90)
    assert d90["summary"]["total"] == 2, "default_days=90 应只统计含今天在内的近 90 个自然日"
    names = {r["name"] for r in d90["rows"]}
    assert "百天前球房" not in names

    # 显式传 start 时优先用显式区间，不被 default_days 覆盖
    explicit = adb.query_rank(level="room", start="2000-01-01", end="2000-01-02", default_days=90)
    assert explicit["summary"]["total"] == 0


def test_web_rank_sort_keys_and_fallback_window_match_desktop():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app_path = os.path.join(root, "web", "aftersale_api", "app.py")
    tree = ast.parse(open(app_path, encoding="utf-8").read(), filename="app.py")

    web_keys = None
    rank_fn_src = ""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_RANK_SORT" for t in node.targets):
            web_keys = {k.value for k in node.value.keys}
        if isinstance(node, ast.FunctionDef) and node.name == "stats_rank":
            rank_fn_src = ast.get_source_segment(open(app_path, encoding="utf-8").read(), node)

    from database.aftersale_queries import _RANK_SORT
    assert web_keys == set(_RANK_SORT.keys())
    assert "INTERVAL 89 DAY" in rank_fn_src
    assert "INTERVAL 90 DAY" not in rank_fn_src
