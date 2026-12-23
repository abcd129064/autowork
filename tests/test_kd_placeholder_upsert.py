# -*- coding: utf-8 -*-
"""P0-2：KD 局部 upsert 不碰占位码，真实设备可重复原子 upsert。"""
import sqlite3
from datetime import date

import pytest

from database import backend, device_keys, schema, table_db
from web.aftersale_api import sync_core as sc


def test_placeholder_codes_and_real_devices_isolated(monkeypatch, tmp_path):
    path = str(tmp_path / "kd.db")
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("kd_status"))
    sl.executescript(schema.to_sqlite_ddl("sync_meta"))
    sl.commit()
    monkeypatch.setattr(table_db, "_get_conn", lambda: sl)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    fp = date.today().strftime("%Y/%m/%d")

    full = [
        {"device_code": " D1 ", "table_id": "T1", "normal_count": "1"},
        {"device_code": "D2", "table_id": "T2", "normal_count": "2"},
        {"device_code": "TUIDANSHEBEI", "table_id": "P1", "normal_count": "11"},
        {"device_code": "退单", "table_id": "P2", "normal_count": "12"},
        {"device_code": "", "table_id": "P3", "normal_count": "13"},
    ]
    assert table_db.save_kd(full, fp) == 5
    # 整表保存保留三个不同占位行（device_uid 全为 NULL 也互不冲突）。
    assert sl.execute("SELECT COUNT(*) FROM kd_status WHERE device_uid IS NULL").fetchone()[0] == 3

    partial = [
        {"device_code": "D1", "table_id": "T1", "normal_count": "99"},
        {"device_code": "D3", "table_id": "T3", "normal_count": "7"},
    ] + [{"device_code": "TUIDANSHEBEI", "table_id": f"BAD{i}", "normal_count": "777"}
         for i in range(20)] + [
        {"device_code": "退单", "table_id": "BAD", "normal_count": "777"},
        {"device_code": "", "table_id": "BAD2", "normal_count": "777"},
    ]
    assert table_db.upsert_kd(partial, fp) == 2
    assert table_db.upsert_kd(partial, fp) == 2  # 重跑幂等

    assert sl.execute("SELECT normal_count FROM kd_status WHERE device_code='D1'").fetchone()[0] == "99"
    assert sl.execute("SELECT COUNT(*) FROM kd_status WHERE device_code='D3'").fetchone()[0] == 1
    assert sl.execute("SELECT normal_count FROM kd_status WHERE device_code='D2'").fetchone()[0] == "2"
    assert sl.execute("SELECT COUNT(*) FROM kd_status").fetchone()[0] == 6
    assert sl.execute("SELECT COUNT(*) FROM kd_status WHERE normal_count='777'").fetchone()[0] == 0
    assert sl.execute("SELECT COUNT(*) FROM kd_status WHERE device_uid IS NULL").fetchone()[0] == 3
    sl.close()


def test_sync_api_rejects_all_placeholders_but_accepts_real_device():
    rows = [
        {"file_path": "2026/12/24", "device_code": "D1"},
        {"file_path": "2026/12/24", "device_code": "TUIDANSHEBEI"},
        {"file_path": "2026/12/24", "device_code": "退单"},
        {"file_path": "2026/12/24", "device_code": ""},
    ]
    good, errors = sc.normalize_upsert_rows(rows, "kd_status")
    assert len(good) == 1 and len(errors) == 3
    assert all("missing kd key" in e for e in errors)
    assert device_keys.device_uid_for(" D1 ") == "D1"
    assert device_keys.device_uid_for("退单") is None
    sql = sc.build_upsert_sql("kd_status")
    assert "`device_uid` = %s" in sql["select"] and "`id`" not in sql["insert"]
