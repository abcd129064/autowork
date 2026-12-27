# -*- coding: utf-8 -*-
"""售后/跑视频的稳定同步身份与存量回填。"""
import hashlib
import json
import uuid

LEGACY_KEY_COLS = {
    "aftersale_records": ("created_at", "creator", "table_no", "problem"),
    "ledger_records": ("created_at", "signer", "category", "kind", "video_name"),
    "submission_log": ("created_at", "device_code", "category",
                       "file_name", "file_path_date", "upload_zip"),
}


def new_record_uuid() -> str:
    """新记录使用随机 32 位 UUID，允许相同业务内容合法共存。"""
    return uuid.uuid4().hex


def legacy_record_uuid(table: str, values) -> str:
    """按旧业务键生成跨端一致的 64 位身份，供既有行一次性回填。values 可为旧键序列或包含旧键的 dict；JSON 数组避免分隔符注入，None 与空串统一为历史 SQL 匹配时的空值口径。"""
    cols = LEGACY_KEY_COLS[table]
    if isinstance(values, dict):
        items = [values.get(c) for c in cols]
    else:
        items = list(values)
    if len(items) != len(cols):
        raise ValueError(f"{table} 旧业务键需要 {len(cols)} 个值")
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    normalized = ["" if v is None else str(v) for v in items]
    payload = json.dumps(normalized, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ensure_new_uuid(table: str, record: dict) -> str:
    """写入新记录时保留调用方合法 UUID，缺省生成随机值。"""
    if table not in LEGACY_KEY_COLS:
        raise KeyError(f"不支持稳定身份的表: {table}")
    value = str(record.get("record_uuid") or "").strip()
    return value or new_record_uuid()


def backfill_record_uuids(conn, table: str, column: str = "record_uuid") -> int:
    """为空身份列的存量行做幂等回填；重复旧键在写任何行前 fail fast。同一旧键在 SQLite/MySQL 会得到同一哈希。`column` 仅允许本模块登记过身份表的固定列名，防止拼接受外部输入影响。"""
    if column not in ("record_uuid", "log_uuid"):
        raise ValueError(f"非法身份列: {column}")
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    key_cols = LEGACY_KEY_COLS[table]
    select_cols = ", ".join(("id",) + key_cols + (column,))
    rows = conn.execute(
        f"SELECT {select_cols} FROM {table} "
        f"WHERE {column} IS NULL OR TRIM({column}) = '' ORDER BY id").fetchall()
    seen = set()
    updates = []
    for row in rows:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        record_id, values = row[0], row[1:-1]
        rid = legacy_record_uuid(table, values)
        if rid in seen:
            raise RuntimeError(f"{table} 存在重复旧业务键，不能自动回填 {column}")
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        seen.add(rid)
        updates.append((rid, record_id))
    if updates:
        conn.executemany(
            f"UPDATE {table} SET {column} = ? WHERE id = ?", updates)
    return len(updates)
