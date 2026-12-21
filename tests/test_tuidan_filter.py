# -*- coding: utf-8 -*-
"""球桌管理 版本号列 + 退单/手动版本/测试球房筛选

数据链路：wechat listext 行（deviceVersion / status：0=正常启动 2=退单 /
tableType：'2'=手动版本）→ save_all 落库 billiard_tables →
query_page(include_tuidan/include_manual/include_test=False) 默认排除 →
TablePage「筛选」菜单开关控制显隐。

覆盖：
- save_all：deviceVersion / status / tableType（int→str）正确落库
- query_page：include_tuidan=False 排除 status='2'；'0'/空串/NULL 保留
- query_page：include_manual=False 只排 tableType='2'（旧 @s 名称规则废弃）
- 内部测试球房四个（含独立的「公司球房测试」）默认排除
"""

import sqlite3

import database.backend as backend
import database.table_db as table_db
from database import schema


def _isolate(monkeypatch, tmp_path):
    db = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", db)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    sl = sqlite3.connect(db)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.execute("CREATE TABLE sync_meta (key TEXT PRIMARY KEY, value TEXT)")
    sl.commit()
    sl.close()
    return db


def test_save_all_persists_version_and_status(monkeypatch, tmp_path):
    """save_all：deviceVersion 与 status（接口 int，落库转 str）正确写入"""
    _isolate(monkeypatch, tmp_path)
    table_db.save_all([
        {"id": 1, "name": "350-01", "code": "D1",
         "deviceVersion": "200070-20061-100836", "status": 0},
        {"id": 2, "name": "350-02", "code": "D2",
         "deviceVersion": "", "status": 2},
        {"id": 3, "name": "350-03", "code": "D3"},  # 两字段均缺省
    ])
    conn = table_db._get_conn()
    rows = dict(conn.execute(
        "SELECT name, deviceVersion || '|' || status FROM billiard_tables"
    ).fetchall())
    assert rows == {
        "350-01": "200070-20061-100836|0",
        "350-02": "|2",
        "350-03": "|",
    }


def test_query_page_excludes_tuidan_by_default_flag(monkeypatch, tmp_path):
    """query_page(include_tuidan=False)：排除 status='2'，'0'/空/NULL 保留"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, status) VALUES "
        "(1, 'T1', '0'), (2, 'T2', '2'), (3, 'T3', ''), "
        "(4, 'T4', NULL)")
    conn.commit()

    total_all, rows_all = table_db.query_page(1, 50)
    assert total_all == 4  # 默认 True：全部返回（向后兼容）

    total, rows = table_db.query_page(1, 50, include_tuidan=False)
    names = {r["name"] for r in rows}
    assert total == 3
    assert names == {"T1", "T3", "T4"}  # T2（退单）被排除，NULL/空串不受影响


def test_query_page_returns_version_column(monkeypatch, tmp_path):
    """query_page：行携带 deviceVersion / status 字段供表格渲染"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, deviceVersion, status) "
        "VALUES (1, 'T1', '100005', '0')")
    conn.commit()
    _t, rows = table_db.query_page(1, 50)
    assert rows[0]["deviceVersion"] == "100005"
    assert rows[0]["status"] == "0"
    # todesk 富集照常（无 xqzg 表兜底空串）；向日葵从 remark 解析（无 remark 为空）
    assert rows[0]["todesk_id"] == ""
    assert rows[0]["sunflower_id"] == ""


def test_query_page_excludes_internal_test_rooms(monkeypatch, tmp_path):
    """include_test=False：排除四个内部球房（含独立的「公司球房测试」）"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, roomName) VALUES "
        "(1, 'T1', '公司测试'), (2, 'T2', '公司球房测试'), "
        "(3, 'T3', '办公室测试'), (4, 'T4', '外借测试'), "
        "(5, 'T5', ' 正常球房 '), (6, 'T6', '珊瑚海台球')")
    conn.commit()
    total, rows = table_db.query_page(1, 50, include_test=False)
    assert total == 2
    assert {r["name"] for r in rows} == {"T5", "T6"}  # TRIM 后的正常球房保留
    # include_test=True：全部返回（向后兼容）
    total_all, _ = table_db.query_page(1, 50, include_test=True)
    assert total_all == 6


def test_query_tables_by_room_excludes_test_rooms(monkeypatch, tmp_path):
    """售后球房带出：同样排除四个内部球房"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, roomName) VALUES "
        "(1, 'A-01', '珊瑚海台球'), (2, 'B-01', '公司测试'), "
        "(3, 'C-01', '公司球房测试'), (4, 'D-01', '办公室测试'), "
        "(5, 'E-01', '外借测试')")
    conn.commit()
    rows = table_db.query_tables_by_room("台球")
    assert {r["name"] for r in rows} == {"A-01"}
    # 直搜「公司球房」也必须空：名单漏登时这里会带出 C-01（恒显示 bug 回归）
    assert table_db.query_tables_by_room("公司球房") == []


# ==================== 手动版本筛选（tableType='2'，2026-12 取代 @s 规则） ====================

def test_schema_registers_table_type():
    """tableType 必须同时登记 TABLE_COLUMNS 与 MIGRATIONS（双方言自动补列）"""
    cols = {c.name for c in schema.TABLE_COLUMNS["billiard_tables"]}
    assert "tableType" in cols
    mig = {m.col for m in schema.MIGRATIONS["billiard_tables"]}
    assert "tableType" in mig
    assert "tableType" in schema.to_sqlite_ddl("billiard_tables")
    assert "tableType" in schema.to_mysql_ddl("billiard_tables")


def test_save_all_persists_table_type(monkeypatch, tmp_path):
    """save_all：tableType 落库（int→str、None/缺省→空串、去首尾空白）"""
    _isolate(monkeypatch, tmp_path)
    table_db.save_all([
        {"id": 1, "name": "M1", "tableType": "2"},
        {"id": 2, "name": "M2", "tableType": 2},
        {"id": 3, "name": "M3", "tableType": None},
        {"id": 4, "name": "M4"},
        {"id": 5, "name": "M5", "tableType": " 斯诺克 "},
    ])
    conn = table_db._get_conn()
    rows = dict(conn.execute(
        "SELECT name, tableType FROM billiard_tables").fetchall())
    assert rows == {"M1": "2", "M2": "2", "M3": "", "M4": "", "M5": "斯诺克"}


def test_query_page_manual_filter_by_table_type(monkeypatch, tmp_path):
    """include_manual=False：只排 tableType='2'；'1'/'50'/'斯诺克'/空/NULL 保留"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, tableType) VALUES "
        "(1, 'M1', '2'), (2, 'N1', '1'), (3, 'N2', '50'), "
        "(4, 'N3', '斯诺克'), (5, 'N4', ''), (6, 'N5', NULL)")
    conn.commit()
    total_all, _ = table_db.query_page(1, 50)
    assert total_all == 6  # 默认 True：全部返回（向后兼容）
    total, rows = table_db.query_page(1, 50, include_manual=False)
    assert total == 5
    assert {r["name"] for r in rows} == {"N1", "N2", "N3", "N4", "N5"}


def test_query_page_manual_filter_ignores_at_s_name(monkeypatch, tmp_path):
    """旧 @s 名称规则废弃：名字含 @s 但 tableType 非 '2' 不再按手动排除"""
    _isolate(monkeypatch, tmp_path)
    conn = table_db._get_conn()
    conn.execute(
        "INSERT INTO billiard_tables (id, name, roomName, tableType) VALUES "
        "(1, '200-01', 'KingTV@s', '1'), (2, '200-02', '正常球房', '2')")
    conn.commit()
    total, rows = table_db.query_page(1, 50, include_manual=False)
    assert total == 1
    assert rows[0]["name"] == "200-01"
