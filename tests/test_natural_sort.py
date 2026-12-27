# -*- coding: utf-8 -*-
"""桌号自然排序回归（2026-12-26 用户实报排序错误）。

实报：99 排最上面、05-3 排在 2-v4 前、111-2 排在 12-29 前——都是字典序
症状（'0'<'2'、'11'<'12'、'9' 最大）。正确口径=自然序：数字段按数值比，
2-v4 < 05-3 < 12-29 < 99 < 111-2。

覆盖：键函数、球桌管理 name 列（ASC/DESC/跨页/并列 id DESC/unpaged）、
设备状态 table_id 列同口径、售后球房带出候选自然序与 limit 截断。
"""
import sqlite3

import database.backend as backend
import database.table_db as table_db
from database import schema

# 用户实报名单 + 两个边界：2-v10（后缀数字段也要按数值）、5-3（与 05-3 等键）
_NAMES = ["99", "05-3", "2-v4", "111-2", "12-29", "2-v10", "5-3"]
# 插入顺序即 id 升序；等键并列恒补 id DESC → 5-3(id7) 在 05-3(id2) 前
_ASC = ["2-v4", "2-v10", "5-3", "05-3", "12-29", "99", "111-2"]
_DESC = ["111-2", "99", "12-29", "5-3", "05-3", "2-v10", "2-v4"]


def _isolate(monkeypatch, tmp_path):
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", db)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(table_db, "_fts_available", False)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    sl = sqlite3.connect(db)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.executescript(schema.to_sqlite_ddl("xqzg_status"))
    sl.execute("CREATE TABLE sync_meta (key TEXT PRIMARY KEY, value TEXT)")
    sl.commit()
    sl.close()
    return db


def _seed_billiard(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName) VALUES (?, '自然球房')",
        [(n,) for n in _NAMES])
    conn.commit()
    return conn


def _names(rows):
    return [r["name"] for r in rows]


def test_natural_sort_key():
    """键函数：数字段按数值、文本段小写；混合形态不产生 int/str 相比"""
    assert sorted(_NAMES, key=table_db.natural_sort_key) == [
        "2-v4", "2-v10", "05-3", "5-3", "12-29", "99", "111-2"]
    assert table_db.natural_sort_key("2-V4") == table_db.natural_sort_key("2-v4")
    assert table_db.natural_sort_key("") == ("",)
    assert table_db.natural_sort_key(None) == ("",)
    # 纯文本与纯数字混排不抛 TypeError（奇偶位类型恒对齐）
    sorted(["abc", "12", "", "2-v4", "99"], key=table_db.natural_sort_key)


def test_query_page_name_natural_asc_desc(monkeypatch, tmp_path):
    """球桌管理 name 列：ASC/DESC 全量自然序，99 不再霸榜"""
    _seed_billiard(monkeypatch, tmp_path)
    assert _names(table_db.query_page(1, 50, order_by="name")[1]) == _ASC
    assert _names(table_db.query_page(
        1, 50, order_by="name", desc=True)[1]) == _DESC
    # 用户实报的三组相对顺序全部纠正
    asc = _names(table_db.query_page(1, 50, order_by="name")[1])
    assert asc.index("2-v4") < asc.index("05-3")
    assert asc.index("12-29") < asc.index("111-2")
    assert asc[0] != "99"


def test_query_page_name_natural_cross_page_and_unpaged(monkeypatch, tmp_path):
    """跨页全局连续 + 导出全量通道同序 + 默认排序不受影响"""
    _seed_billiard(monkeypatch, tmp_path)
    pages = [_names(table_db.query_page(p, 3, order_by="name")[1])
             for p in (1, 2, 3)]
    assert pages == [_ASC[:3], _ASC[3:6], _ASC[6:]]
    dpages = [_names(table_db.query_page(p, 3, order_by="name", desc=True)[1])
              for p in (1, 2, 3)]
    assert [n for pg in dpages for n in pg] == _DESC
    assert _names(table_db.query_page(
        1, 0, order_by="name", unpaged=True)[1]) == _ASC
    # 未排序仍是既有 id DESC，不因自然排序改动默认列表
    assert _names(table_db.query_page(1, 50)[1]) == list(reversed(_NAMES))


def test_status_page_table_id_natural(monkeypatch, tmp_path):
    """设备状态 table_id 列：与球桌管理同口径（ASC/DESC/跨页）"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.executemany(
        "INSERT INTO xqzg_status (file_path, table_id, club_name) "
        "VALUES ('2026/12/26', ?, '自然球房')", [(n,) for n in _NAMES])
    conn.commit()

    def _tids(rows):
        return [r["table_id"] for r in rows]

    assert _tids(table_db.query_xqzg_page(
        1, 50, order_by="table_id")[1]) == _ASC
    assert _tids(table_db.query_xqzg_page(
        1, 50, order_by="table_id", desc=True)[1]) == _DESC
    p1 = _tids(table_db.query_xqzg_page(1, 3, order_by="table_id")[1])
    p2 = _tids(table_db.query_xqzg_page(2, 3, order_by="table_id")[1])
    assert p1 + p2 == _ASC[:6]
    # 导出全量通道同序
    assert _tids(table_db.query_xqzg_page(
        1, 0, order_by="table_id", unpaged=True)[1]) == _ASC


def test_query_tables_by_room_natural_and_limit(monkeypatch, tmp_path):
    """售后球房带出：候选自然升序；limit 截断取真正最小而非字典序前缀"""
    _seed_billiard(monkeypatch, tmp_path)
    rows = table_db.query_tables_by_room("自然")
    assert _names(rows) == _ASC
    # 字典序 LIMIT 3 会截出 05-3/111-2/12-29；自然序必须是 2-v4/2-v10/5-3
    assert _names(table_db.query_tables_by_room("自然", limit=3)) == _ASC[:3]