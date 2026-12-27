# -*- coding: utf-8 -*-
"""SQLite 只读工具：提供基于 sqlite3.Connection 的只读读取辅助函数，供需要直接读取本地 SQLite 的场景复用。"""

from typing import Sequence

import sqlite3


def read_sqlite_table(conn: sqlite3.Connection,
                      table: str,
                      columns: Sequence[str]) -> list:
    """读取指定表的全部行，返回 list[dict]。"""
    exist = [r[1] for r in conn.execute(
        f"PRAGMA table_info({table})").fetchall()]
    if not exist:
        return []  # 表不存在：无数据可读
    cols = [c for c in columns if c in exist]
    if cols:
        # 连续完成数据库读写以及中间变量计算，每一步都在为下一句做铺垫
        rows = conn.execute(
            f"SELECT {', '.join(cols)} FROM {table}").fetchall()
        records = []
        for r in rows:
            rec = dict(zip(cols, r))
            # 输出键严格按请求列顺序；请求列中实际表缺失者补 None
            records.append({c: rec.get(c) for c in columns})
    else:
        # 请求列与实际列无交集：保留行数，所有请求列补 None
        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        records = [{c: None for c in columns} for _ in range(count)]
    return records
