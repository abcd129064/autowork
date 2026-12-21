# -*- coding: utf-8 -*-
"""球桌搜索归一化修复的性能基准（离线，不碰真实库与生产机）

在临时 SQLite 库里造 2000 台球桌 + 7 万行 xqzg_status 分区，比较：
- L1 快路径命中：修复前后是否同一条 SQL、同一耗时
- L2 归一化补充：只在 0 结果时付一次，单列/8 列表达式成本
- L3 跨表 ToDesk 号：内存匹配，不扫 7 万行状态表
- ToDesk 富集：旧逐页 SQL 与全量映射缓存的冷/热成本

用法：python tools/perf/perf_table_search_norm.py
产物：tools/_scratch/perf_table_search_norm.json
"""

import cProfile
import json
import os
import pstats
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import database.backend as backend
import database.table_db as table_db
from database import schema

N_TABLES = 2000
N_DAYS = 35
TARGET_REMARK = "todesk：122 338457\n向日葵：264 575 878"


class CountingConn:
    """包一层只为了数 SQL 条数，其余行为透传给 sqlite3 连接。"""

    def __init__(self, raw):
        self.raw = raw
        self.count = 0

    def execute(self, sql, params=()):
        self.count += 1
        return self.raw.execute(sql, params)

    def executemany(self, sql, params):
        self.count += 1
        return self.raw.executemany(sql, params)

    def commit(self):
        return self.raw.commit()

    def close(self):
        return self.raw.close()


def build_db(path):
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.executescript(schema.to_sqlite_ddl("xqzg_status"))
    sl.executescript(schema.to_sqlite_ddl("sync_meta"))
    rows = [
        ("179-06", "点线力台球俱乐部", TARGET_REMARK, "2026112716393199", "",
         "TARGET-CODE", "200076-20065-100836", "0"),
        ("ONLY-XQZG", "球房乙", "普通备注", "", "", "ONLY-XQZG", "", "0"),
    ]
    rows += [(f"T{i:04d}", f"球房{i % 40}", "普通备注", "", "", f"CODE-{i}",
              "200070-20061-100836", "0") for i in range(N_TABLES - 2)]
    sl.executemany(
        "INSERT INTO billiard_tables "
        "(name, roomName, remark, cameraPassExt, snk_code, code, deviceVersion, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    status = [("2026/11/28", "TARGET-CODE", "122338457"),
              ("2026/11/28", "ONLY-XQZG", "987654321")]
    # 生产库约 6 万行状态记录都带 ToDesk 号，这里让每台设备每天都有值，
    # 才能真实体现「全量映射构建一次、之后查表」的内存与耗时。
    status += [(f"2026/10/{d:02d}", f"CODE-{i}", f"900{i:06d}")
               for d in range(1, N_DAYS + 1) for i in range(N_TABLES - 2)]
    sl.executemany(
        "INSERT INTO xqzg_status (file_path, device_code, todesk_id) "
        "VALUES (?, ?, ?)", status)
    sl.commit()
    sl.close()
    return len(rows), len(status)


def bench(fn, n=7):
    ts = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t) * 1000)
    return {"median_ms": round(statistics.median(ts), 3),
            "min_ms": round(min(ts), 3), "max_ms": round(max(ts), 3)}


def profile_top(fn, n=100):
    """cProfile 累计耗时前 5 的函数，用于前后对照热点是否真的消失。"""
    pr = cProfile.Profile()
    t = time.perf_counter()
    pr.enable()
    for _ in range(n):
        fn()
    pr.disable()
    wall = (time.perf_counter() - t) * 1000
    stats = pstats.Stats(pr).stats
    top = sorted(stats.items(), key=lambda kv: kv[1][3], reverse=True)[:5]
    return {"wall_ms": round(wall, 2),
            "top": [{"func": f"{k[2]}", "cumulative_ms": round(v[3] * 1000, 2)}
                    for k, v in top]}


def main():
    with tempfile.TemporaryDirectory(prefix="aw_search_perf_") as tmp:
        db = os.path.join(tmp, "t.db")
        n_tables, n_status = build_db(db)
        raw = sqlite3.connect(db)
        conn = CountingConn(raw)
        table_db.DB_PATH = db
        table_db._conn = None
        table_db._ensure_initialized = lambda c: None
        table_db._fts_available = False   # 等价 MySQL 主库 / 无 FTS5 回退
        table_db._get_conn = lambda: conn
        backend.is_mysql_test_mode = lambda: False
        table_db.invalidate_todesk_cache()

        result = {"rows": {"billiard_tables": n_tables,
                           "xqzg_status": n_status}}

        # 冷启动：第一次命中会构建全量 ToDesk 映射
        conn.count = 0
        t = time.perf_counter()
        total, _ = table_db.query_page(1, 50, "点线力")
        result["cold_l1_hit"] = {
            "total": total, "total_ms": round((time.perf_counter() - t) * 1000, 3),
            "sql_count": conn.count}
        result["warm_l1_hit"] = bench(lambda: table_db.query_page(1, 50, "点线力"))
        conn.count = 0
        table_db.query_page(1, 50, "点线力")
        result["warm_l1_hit_sql_count"] = conn.count

        result["l2_full_number"] = bench(
            lambda: table_db.query_page(1, 50, "122338457"))
        conn.count = 0
        l2_total, _ = table_db.query_page(1, 50, "122338457")
        result["l2_sql_count"] = conn.count
        result["l2_total"] = l2_total

        result["l3_memory_lookup"] = bench(
            lambda: table_db.query_page(1, 50, "987654321"))
        conn.count = 0
        l3_total, _ = table_db.query_page(1, 50, "987654321")
        result["l3_sql_count"] = conn.count
        result["l3_total"] = l3_total

        result["plain_miss"] = bench(
            lambda: table_db.query_page(1, 50, "不存在的球房"))

        # 旧富集 SQL：50 个 device_code 逐页扫 7 万行状态表
        codes = [f"CODE-{i}" for i in range(50)]
        ph = ",".join("?" * len(codes))
        legacy_sql = (
            f"SELECT device_code, todesk_id, todesk_status, todesk_action "
            f"FROM xqzg_status WHERE device_code IN ({ph}) "
            f"AND (todesk_id != '' OR todesk_status != '' OR todesk_action != '') "
            f"ORDER BY file_path DESC")
        result["legacy_enrich_sql"] = bench(
            lambda: raw.execute(legacy_sql, codes).fetchall())
        result["cache_enrich"] = bench(
            lambda: table_db.get_todesk_ids(codes))
        result["cprofile_x100"] = {
            "legacy_enrich": profile_top(
                lambda: raw.execute(legacy_sql, codes).fetchall()),
            "cache_enrich": profile_top(
                lambda: table_db.get_todesk_ids(codes)),
        }

        table_db.invalidate_todesk_cache()
        t = time.perf_counter()
        table_db._get_todesk_cache(conn)
        result["cache_build_ms"] = round((time.perf_counter() - t) * 1000, 3)

        table_db.invalidate_todesk_cache()
        tracemalloc.start()
        table_db._get_todesk_cache(conn)
        current, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        result["cache_memory_kb"] = {"retained": round(current / 1024, 1),
                                     "peak": round(peak / 1024, 1)}
        raw.close()

    out_dir = os.path.join(ROOT, "tools", "_scratch")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, "perf_table_search_norm.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {out}")


if __name__ == "__main__":
    main()
