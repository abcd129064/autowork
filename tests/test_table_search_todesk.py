# -*- coding: utf-8 -*-
"""球桌管理搜索：带空格设备号「可见即可搜」—— 2026-11-28

现场：备注写「todesk：122 338457」、表格 ToDesk号 列显示 122338457，
输入 122 能搜到，输入 122338457 为 0 行。原因是关键词只扫 billiard_tables
的 8 列，且 LIKE / FTS trigram 都是连续子串，空格与换行会打断匹配。

修复口径：L1 原文（FTS/8 列 LIKE）与 L2 归一化列值合并进同一条 SQL——
归一化作用在列值侧，原文部分命中会掩盖只有归一化后才命中的设备，
故关键词非空即 OR 齐两段条件；L2 不再等 L1 零命中才补扫。L3 仍是零命中
且关键词为纯数字长号才触发，到 xqzg_status 反查只存在于状态表的 ToDesk 号。
合并后仍只付 COUNT+SELECT 两条 SQL，补充条件不得破坏筛选或制造跨列误命中。

覆盖：LIKE 回退路径（等价 MySQL）、真实 FTS5 路径、归一化规则、
L2/L3 触发条件、筛选叠加、导出与分页同口径。
"""

import sqlite3

import database.backend as backend
import database.table_db as table_db
from database import schema

_REMARK = "todesk：122 338457\n向日葵：264 575 878"
_CODE = "79K9BW2CNFCW0093D04XJ"

_ROWS = (
    ("179-06", "点线力台球俱乐部", _REMARK, "2026112716393199", "", _CODE,
     "200076-20065-100836", "0"),
    ("A01", "球房甲", "普通备注", "", "", "CODE-A01", "200070-20061-100836", "0"),
    ("T01", "公司测试", "todesk：555 666777", "", "", "CODE-T01", "", "0"),
)

_XQZG = (
    ("2026/11/28", _CODE, "122338457"),
    # 号码只存在于状态表、备注没写的设备（生产实测约 190 台）
    ("2026/11/28", "ONLY-XQZG", "987654321"),
)


def _insert_rows(conn):
    conn.executemany(
        "INSERT INTO billiard_tables "
        "(name, roomName, remark, cameraPassExt, snk_code, code, deviceVersion, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", _ROWS)
    conn.executemany(
        "INSERT INTO xqzg_status (file_path, device_code, todesk_id) "
        "VALUES (?, ?, ?)", _XQZG)
    conn.execute(
        "INSERT INTO billiard_tables (name, roomName, remark, code) "
        "VALUES (?, ?, ?, ?)",
        ("ONLY-XQZG", "球房乙", "普通备注", "ONLY-XQZG"))
    conn.commit()


def _isolate_like_path(monkeypatch, tmp_path):
    """隔离到临时库并禁用 FTS（等价 MySQL 主库 / 无 FTS5 的兜底路径）。"""
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", db)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(table_db, "_fts_available", False)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    sl = sqlite3.connect(db)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.executescript(schema.to_sqlite_ddl("xqzg_status"))
    sl.executescript(schema.to_sqlite_ddl("sync_meta"))
    _insert_rows(sl)
    sl.close()
    return db


def _isolate_real_init(monkeypatch, tmp_path):
    """隔离到临时库并走真实初始化（建 FTS5 trigram 索引与触发器）。"""
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", db)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_initialized", False)
    monkeypatch.setattr(table_db, "_fts_available", False)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    conn = table_db._get_conn()
    _insert_rows(conn)
    return conn


# ==================== 归一化规则 ====================

def test_normalize_search_text():
    assert table_db.normalize_search_text(" 122 338457\n") == "122338457"
    assert table_db.normalize_search_text("１２２３３８４５７") == "122338457"
    assert table_db.normalize_search_text("向日葵：264\t575\u3000878") == "向日葵:264575878"
    assert table_db.normalize_search_text("") == ""
    assert table_db.normalize_search_text(None) == ""


def test_norm_col_sql_removes_whitespace_on_sqlite():
    expr = table_db._norm_col_sql("remark")
    assert "IFNULL" in expr and "CHAR(10)" in expr and "CHAR(13)" in expr
    sl = sqlite3.connect(":memory:")
    sl.execute("CREATE TABLE t (remark TEXT)")
    sl.execute("INSERT INTO t VALUES (?)", (_REMARK,))
    got = sl.execute(f"SELECT {expr} FROM t").fetchone()[0]
    assert got == "todesk:122338457向日葵:264575878"
    sl.close()


# ==================== L1 / L2：LIKE 回退路径 ====================

def test_like_path_matches_full_todesk_and_sunflower(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    for kw in ("122338457", "122 338457", "264575878", "264 575 878",
               "１２２３３８４５７", "todesk:122338457"):
        total, rows = table_db.query_page(1, 50, kw)
        assert total == 1, kw
        assert rows[0]["name"] == "179-06", kw


def test_like_path_keeps_short_keyword_semantics(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    assert table_db.query_page(1, 50, "122")[0] == 1
    assert table_db.query_page(1, 50, "点线力")[0] == 1
    assert table_db.query_page(1, 50, "999999999")[0] == 0


def test_l2_merged_into_l1_even_on_hit(monkeypatch, tmp_path):
    """L2 归一化条件随关键词非空即并入 L1 同一条 SQL（命中也合并）。

    旧契约是「L1 命中就不扫 L2」，会掩盖只有归一化后才命中的设备；
    新契约用 _norm_col_sql 调用次数验证合并发生，且命中结果不受影响。
    """
    _isolate_like_path(monkeypatch, tmp_path)
    calls = []
    real = table_db._norm_col_sql

    def spy(col):
        calls.append(col)
        return real(col)

    monkeypatch.setattr(table_db, "_norm_col_sql", spy)
    assert table_db.query_page(1, 50, "点线力")[0] == 1
    assert len(calls) == len(table_db.SEARCH_FIELDS), "命中词也要并入归一化条件"
    calls.clear()
    assert table_db.query_page(1, 50, "122338457")[0] == 1
    assert len(calls) == len(table_db.SEARCH_FIELDS)


def test_l1_partial_hit_does_not_mask_normalized_hit(monkeypatch, tmp_path):
    """同号两台设备：备注带空格的只能归一化命中，不带空格的原文命中。

    旧实现 L1 命中 1 台即跳过 L2，带空格那台永久搜不到（P1 掩盖缺陷）。
    合并后两台必须同时出现，LIKE 与 FTS 两条路径同口径。
    """
    _isolate_like_path(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (name, roomName, remark, code) "
        "VALUES (?, ?, ?, ?)",
        ("B02", "球房乙", "todesk：122338457", "CODE-B02"))
    conn.commit()
    total, rows = table_db.query_page(1, 50, "122338457")
    assert total == 2, total
    assert {r["name"] for r in rows} == {"179-06", "B02"}


def test_l1_partial_hit_does_not_mask_normalized_hit_fts(monkeypatch, tmp_path):
    """FTS trigram 路径同样不掩盖：原文 FTS 命中 + 归一化补充命中并存。"""
    conn = _isolate_real_init(monkeypatch, tmp_path)
    assert table_db._fts_available is True, "本机 SQLite 应支持 fts5 trigram"
    conn.execute(
        "INSERT INTO billiard_tables (name, roomName, remark, code) "
        "VALUES (?, ?, ?, ?)",
        ("B02", "球房乙", "todesk：122338457", "CODE-B02"))
    conn.commit()
    total, rows = table_db.query_page(1, 50, "122338457")
    assert total == 2, total
    assert {r["name"] for r in rows} == {"179-06", "B02"}


def test_l2_never_glues_adjacent_columns(monkeypatch, tmp_path):
    """各列独立归一化，不能把 name=122 与 roomName=338457 拼成假命中。"""
    _isolate_like_path(monkeypatch, tmp_path)
    monkeypatch.setattr(table_db, "_search_todesk_codes", lambda conn, kw: [])
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (name, roomName, code) VALUES (?, ?, ?)",
        ("122", "338457", "CODE-FAKE"))
    conn.commit()
    total, rows = table_db.query_page(1, 50, "122338457")
    assert total == 1
    assert rows[0]["name"] == "179-06"


def test_l2_respects_base_filters(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    assert table_db.query_page(1, 50, "555666777", include_test=True)[0] == 1
    assert table_db.query_page(1, 50, "555666777", include_test=False)[0] == 0


# ==================== L3：ToDesk 号只在 xqzg_status ====================

def test_l3_matches_todesk_id_only_in_status_table(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    total, rows = table_db.query_page(1, 50, "987654321")
    assert total == 1
    assert rows[0]["name"] == "ONLY-XQZG"
    assert rows[0]["todesk_id"] == "987654321"


def test_l3_skipped_for_non_numeric_miss(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(table_db, "_search_todesk_codes",
                        lambda conn, kw: calls.append(kw) or [])
    assert table_db.query_page(1, 50, "不存在的球房")[0] == 0
    assert table_db.query_page(1, 50, "abc")[0] == 0
    assert calls == [], "普通 miss 不应扫 7 万行状态表"


def test_l3_respects_base_filters(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute("INSERT INTO xqzg_status (file_path, device_code, todesk_id) "
                 "VALUES (?, ?, ?)", ("2026/11/28", "CODE-T01", "888777666"))
    conn.commit()
    assert table_db.query_page(1, 50, "888777666", include_test=True)[0] == 1
    assert table_db.query_page(1, 50, "888777666", include_test=False)[0] == 0


def test_search_todesk_codes_tolerates_missing_status_table(monkeypatch, tmp_path):
    db = str(tmp_path / "bare.db")
    sl = sqlite3.connect(db)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.close()
    assert table_db._search_todesk_codes(sl, "122338457") == []
    table_db.invalidate_todesk_cache()


# ==================== ToDesk 富集缓存（性能） ====================

def test_todesk_enrichment_reuses_cache(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    table_db.query_page(1, 50, "122")
    first_ts = table_db._todesk_cache_ts
    assert table_db._todesk_cache is not None
    table_db.query_page(1, 50, "点线力")
    assert table_db._todesk_cache_ts == first_ts, "第二次搜索不得重建全量映射"


def test_empty_enrichment_does_not_build_cache(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    table_db.invalidate_todesk_cache()
    assert table_db.get_todesk_ids([]) == {}
    assert table_db._todesk_cache is None


def test_save_xqzg_invalidates_todesk_cache(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    assert table_db.query_page(1, 50, "987654321")[0] == 1
    table_db.save_xqzg(
        [{"device_code": "ONLY-XQZG", "todesk_id": "555000111",
          "table_id": "ONLY-XQZG"}], file_path="2026/11/29")
    assert table_db.query_page(1, 50, "555000111")[0] == 1
    assert table_db.query_page(1, 50, "987654321")[0] == 0


# ==================== FTS5 路径 ====================

def test_fts_path_matches_full_todesk_id(monkeypatch, tmp_path):
    conn = _isolate_real_init(monkeypatch, tmp_path)
    assert table_db._fts_available is True, "本机 SQLite 应支持 fts5 trigram"
    assert table_db._fts_cond("tables_fts", "122338457") is not None
    for kw in ("122338457", "122 338457", "264575878"):
        total, rows = table_db.query_page(1, 50, kw)
        assert total == 1, kw
        assert rows[0]["name"] == "179-06", kw
    # 普通中文词一条 SQL 命中（L2 归一化已并入同条 SQL，不额外补扫）
    assert table_db.query_page(1, 50, "点线力")[0] == 1
    assert table_db.query_page(1, 50, "200070")[0] == 1


def test_fts_path_short_keyword_falls_back_to_like(monkeypatch, tmp_path):
    _isolate_real_init(monkeypatch, tmp_path)
    assert table_db._fts_cond("tables_fts", "20") is None
    assert table_db.query_page(1, 50, "20")[0] >= 2


# ==================== 分页与导出同口径 ====================

def test_export_page_size_shares_same_condition(monkeypatch, tmp_path):
    _isolate_like_path(monkeypatch, tmp_path)
    paged = table_db.query_page(1, 1, "122338457")
    exported = table_db.query_page(1, 500, "122338457")
    assert paged[0] == exported[0] == 1
