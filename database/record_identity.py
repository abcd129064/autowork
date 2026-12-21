# -*- coding: utf-8 -*-
"""售后/跑视频的稳定同步身份与存量回填（双后端共用）。"""
import hashlib
import json
import uuid

LEGACY_KEY_COLS = {
    "aftersale_records": ("created_at", "creator", "table_no", "problem"),
    "ledger_records": ("created_at", "signer", "category", "kind", "video_name"),
}


def new_record_uuid() -> str:
    """新记录使用随机 32 位 UUID，允许相同业务内容合法共存。"""
    return uuid.uuid4().hex


def legacy_record_uuid(table: str, values) -> str:
    """按旧业务键生成跨端一致的 64 位身份，供既有行一次性回填。

    values 可为旧键序列或包含旧键的 dict；JSON 数组避免分隔符注入，
    None 与空串统一为历史 SQL 匹配时的空值口径。
    """
    cols = LEGACY_KEY_COLS[table]
    if isinstance(values, dict):
        items = [values.get(c) for c in cols]
    else:
        items = list(values)
    if len(items) != len(cols):
        raise ValueError(f"{table} 旧业务键需要 {len(cols)} 个值")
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


def backfill_record_uuids(conn, table: str) -> int:
    """为空 record_uuid 的存量行做幂等回填；重复旧键 fail fast。

    同一旧键在 SQLite/MySQL 会得到同一哈希。若历史库本身有重复旧键，
    直接建唯一索引会失败且可能误合并记录，因此在写任何行前明确报错。
    """
    key_cols = LEGACY_KEY_COLS[table]
    select_cols = ", ".join(("id",) + key_cols + ("record_uuid",))
    rows = conn.execute(
        f"SELECT {select_cols} FROM {table} "
        "WHERE record_uuid IS NULL OR TRIM(record_uuid) = '' ORDER BY id").fetchall()
    seen = set()
    updates = []
    for row in rows:
        record_id, values = row[0], row[1:-1]
        rid = legacy_record_uuid(table, values)
        if rid in seen:
            raise RuntimeError(f"{table} 存在重复旧业务键，不能自动回填唯一身份")
        seen.add(rid)
        updates.append((rid, record_id))
    if updates:
        conn.executemany(
            f"UPDATE {table} SET record_uuid = ? WHERE id = ?", updates)
    return len(updates)
