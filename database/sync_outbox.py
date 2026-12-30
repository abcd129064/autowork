# -*- coding: utf-8 -*-
"""本地 SQLite 离线写队列与远端 MySQL 幂等重放。"""
import json
import os
import sqlite3
from datetime import datetime

from database import backend, schema

_OUTBOX_SPECS = {
    "aftersale_records": {
        "key": "record_uuid", "lww": True, "soft_delete": True,
        "columns": (
            "record_uuid", "created_at", "occurred_at", "creator", "issue_type",
            "table_no", "room_name", "region", "problem", "cause", "resolved",
            "is_initiative", "is_our_problem", "solution", "resolver",
            "response_time", "snk_code", "device_code", "cycle_start",
            "updated_at", "is_important", "deleted", "deleted_at"),
    },
    "ledger_records": {
        "key": "record_uuid", "lww": True, "soft_delete": True,
        "columns": (
            "record_uuid", "category", "kind", "room_name", "video_name",
            "frame", "description", "repro", "new_program", "remark",
            "signer", "occurred_at", "created_at", "updated_at",
            "deleted", "deleted_at"),
    },
    "device_mapping": {
        "key": "device_code", "lww": True, "soft_delete": False,
        "columns": ("device_code", "local_dir", "source", "created_at", "updated_at"),
    },
    "submission_log": {
        "key": "log_uuid", "lww": False, "soft_delete": False, "append_only": True,
        "columns": (
            "log_uuid", "created_at", "device_code", "table_id", "club_name",
            "category", "file_name", "file_path_date", "collect_ok",
            "upload_zip", "upload_ok"),
    },
}


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_dt(value) -> datetime:
    try:
        return datetime.strptime(str(value or "").strip()[:19], "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return datetime.min


def is_offline_connection(conn) -> bool:
    """当前拿到的是规范兜底文件 DB_PATH 上的 SQLite 连接。"""
    if not isinstance(conn, sqlite3.Connection) or not backend.is_mysql_test_mode():
        return False
    from database import table_db
    main_file = next((r[2] for r in conn.execute("PRAGMA database_list")
                      if r[1] == "main"), "")
    if not main_file:
        return False  # :memory: 注入库不是真实离线兜底
    return (os.path.normcase(os.path.abspath(main_file))
            == os.path.normcase(os.path.abspath(table_db.DB_PATH)))


def ensure_outbox_schema(conn: sqlite3.Connection) -> None:
    """幂等建本地队列；用单条 execute 而非 executescript，避免隐式提交调用方事务。"""
    for stmt in schema.to_sqlite_ddl("sync_outbox").split(";"):
        if stmt.strip():
            conn.execute(stmt)


def record_change(conn, table: str, payload: dict, op_type: str = "upsert") -> str | None:
    """在调用方当前本地事务内登记一次变更；非离线连接不登记。op_type 取 insert / update / upsert 或 delete。delete 对业务表只记录墓碑字段，避免把离线旧的其他字段覆盖到线上。"""
    if not is_offline_connection(conn):
        return None
    spec = _OUTBOX_SPECS.get(table)
    if spec is None:
        raise ValueError(f"outbox 不支持的表: {table}")
    op_type = "update" if op_type == "upsert" else op_type
    if op_type not in ("insert", "update", "delete"):
        raise ValueError(f"非法 outbox 操作类型: {op_type}")
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    key_col = spec["key"]
    row_key = str(payload.get(key_col) or "")
    if not row_key:
        raise ValueError(f"outbox {table} 缺少行身份 {key_col}")
    if op_type == "delete":
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        names = (key_col, "deleted", "deleted_at", "updated_at") \
            if spec["soft_delete"] else (key_col, "updated_at", "local_dir", "source")
        body = {c: payload.get(c) for c in names}
    else:
        body = {c: payload.get(c) for c in spec["columns"]}
    op_uuid = __import__("uuid").uuid4().hex
    if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_outbox'").fetchone():
        ensure_outbox_schema(conn)
    conn.execute(
        "INSERT INTO sync_outbox "
        "(op_uuid, table_name, row_key, op_type, payload_json, status, "
        "retry_count, last_error, created_at) VALUES (?, ?, ?, ?, ?, 'pending', 0, '', ?)",
        (op_uuid, table, row_key, op_type,
         json.dumps(body, ensure_ascii=False, default=str), _now_str()))
    return op_uuid


def record_row_by_key(conn, table: str, key_value, op_type: str = "update") -> str | None:
    """从刚写过的本地行生成队列快照；行不存在时不登记。"""
    if not is_offline_connection(conn):
        return None
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    spec = _OUTBOX_SPECS[table]
    key_col = spec["key"]
    cols = ", ".join(spec["columns"])
    row = conn.execute(
        f"SELECT {cols} FROM {table} WHERE {key_col} = ? LIMIT 1",
        (key_value,)).fetchone()
    if row is None:
        return None
    return record_change(conn, table, dict(zip(spec["columns"], row)), op_type)


def record_row_by_id(conn, table: str, row_id, op_type: str = "update") -> str | None:
    """从刚写过的本地自增 id 行读回数据，队列键自动取其业务身份列。"""
    if not is_offline_connection(conn):
        return None
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    spec = _OUTBOX_SPECS[table]
    cols = ", ".join(spec["columns"])
    row = conn.execute(
        f"SELECT {cols} FROM {table} WHERE id = ? LIMIT 1", (row_id,)).fetchone()
    if row is None:
        return None
    return record_change(conn, table, dict(zip(spec["columns"], row)), op_type)


def _mark_applied(local_conn, seq: int) -> None:
    # 集中执行这几条数据库操作，查询结果在下面接着整理
    local_conn.execute(
        "UPDATE sync_outbox SET status='applied', applied_at=?, last_error='' "
        "WHERE seq = ? AND status='pending'", (_now_str(), seq))
    local_conn.commit()


def _mark_failed(local_conn, seq: int, exc: Exception) -> None:
    # 这一段处理数据库读写，把需要的行查出来存好
    local_conn.execute(
        "UPDATE sync_outbox SET retry_count=retry_count+1, last_error=? "
        "WHERE seq = ?", (f"{type(exc).__name__}: {exc}"[:500], seq))
    local_conn.commit()


def _select_locked(mysql_conn, table: str, key_col: str, key_value, cols: str):
    return mysql_conn.execute(
        f"SELECT {cols} FROM `{table}` WHERE `{key_col}` = ? LIMIT 1 FOR UPDATE",
        (key_value,)).fetchone()


def _clean_value(col: str, value):
    # 显式 NULL 不塞进 DATETIME；布尔/删除标志空值归 0，避免 MySQL 严格模式报错
    if col == "deleted_at":
        return None if value is None or str(value) == "" else value
    if col in ("deleted", "is_important", "collect_ok") and value in (None, ""):
        return 0
    if col == "upload_ok" and value in (None, ""):
        return None
    return value


def _apply_one(mysql_conn, table: str, op_type: str, body: dict) -> str:
    """远端事务内执行单条操作；返回 applied / skipped。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    spec = _OUTBOX_SPECS[table]
    key_col = spec["key"]
    key_value = body[key_col]
    mysql_conn.begin()
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        if op_type == "delete":
            if spec["soft_delete"]:
                row = _select_locked(mysql_conn, table, key_col, key_value, "updated_at")
                if row is None or _parse_dt(row[0]) > _parse_dt(body.get("updated_at")):
                    decision = "skipped"
                else:
                    # 先把数据库读写准备好，再接着处理中间变量计算，几步连着做完
                    mysql_conn.execute(
                        f"UPDATE `{table}` SET deleted=1, deleted_at=?, updated_at=? "
                        f"WHERE `{key_col}` = ?",
                        (_clean_value("deleted_at", body.get("deleted_at")),
                         _clean_value("updated_at", body.get("updated_at")), key_value))
                    decision = "applied"
            elif table == "device_mapping":
                # 旧队列只存设备号，无法证明远端仍是被删除的版本，保留当前映射。
                row = _select_locked(mysql_conn, table, key_col, key_value,
                                     "updated_at, local_dir, source")
                expected = _parse_dt(body.get("updated_at"))
                if (not row or expected == datetime.min or _parse_dt(row[0]) != expected
                        or tuple(row[1:]) != (body.get("local_dir"), body.get("source"))):
                    decision = "skipped"
                else:
                    mysql_conn.execute("DELETE FROM device_mapping WHERE device_code=?", (key_value,))
                    decision = "applied"
            else:
                mysql_conn.execute(
                    f"DELETE FROM `{table}` WHERE `{key_col}` = ?", (key_value,))
                decision = "applied"
            mysql_conn.commit()
            return decision

        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        append_only = bool(spec.get("append_only"))
        probe_col = "1" if append_only else "updated_at"
        row = _select_locked(mysql_conn, table, key_col, key_value, probe_col)
        if append_only and op_type == "insert":
            if row is None:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                names = list(spec["columns"])
                values = [_clean_value(c, body.get(c)) for c in names]
                ph = ", ".join("?" * len(names))
                mysql_conn.execute(
                    f"INSERT INTO `{table}` ({', '.join('`' + c + '`' for c in names)}) "
                    f"VALUES ({ph})", values)
            decision = "applied"
        elif row is not None and spec["lww"] and (
                # 秒级时间戳下同队列连续操作常相等：仅严格更新的远端版本可跳过。相等时重做的是幂等 UPDATE，崩溃续传不会重复 INSERT
                _parse_dt(row[0]) > _parse_dt(body.get("updated_at"))):
            decision = "skipped"
        else:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            names = list(spec["columns"])
            values = [_clean_value(c, body.get(c)) for c in names]
            if row is None:
                # 这一段连着处理中间变量计算和数据库读写，前后顺序接起来看更清楚
                ph = ", ".join("?" * len(names))
                mysql_conn.execute(
                    f"INSERT INTO `{table}` ({', '.join('`' + c + '`' for c in names)}) "
                    f"VALUES ({ph})", values)
            else:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                update_names = [c for c in names if c != key_col]
                set_sql = ", ".join(f"`{c}` = ?" for c in update_names)
                update_vals = [_clean_value(c, body.get(c)) for c in update_names]
                mysql_conn.execute(
                    f"UPDATE `{table}` SET {set_sql} WHERE `{key_col}` = ?",
                    update_vals + [key_value])
            decision = "applied"
        mysql_conn.commit()
        return decision
    except Exception:
        try:
            mysql_conn.rollback()
        except Exception:
            pass
        raise


def replay_pending(local_conn: sqlite3.Connection, mysql_conn,
                   batch_size: int = 100, max_batches: int = 100) -> dict:
    """按 seq 顺序重放 pending；遇运行错误停在当前操作，下次从未完成处续传。"""
    # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
    ensure_outbox_schema(local_conn)
    result = {"ok": True, "applied": 0, "skipped": 0, "remaining": 0, "error": ""}
    for _ in range(max_batches):
        rows = local_conn.execute(
            "SELECT seq, table_name, op_type, payload_json FROM sync_outbox "
            "WHERE status='pending' ORDER BY seq LIMIT ?", (int(batch_size),)).fetchall()
        if not rows:
            return result
        for seq, table, op_type, raw_json in rows:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                body = json.loads(raw_json)
                decision = _apply_one(mysql_conn, table, op_type, body)
                # 远端事务已提交；即使此处进程崩溃，下轮重放也会因相同版本/UUID 而跳过
                _mark_applied(local_conn, seq)
                result["applied" if decision == "applied" else "skipped"] += 1
            except Exception as exc:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                _mark_failed(local_conn, seq, exc)
                result["ok"] = False
                result["error"] = f"{type(exc).__name__}: {exc}"
                result["remaining"] = local_conn.execute(
                    "SELECT COUNT(*) FROM sync_outbox WHERE status='pending'").fetchone()[0]
                return result
    result["remaining"] = local_conn.execute(
        "SELECT COUNT(*) FROM sync_outbox WHERE status='pending'").fetchone()[0]
    if result["remaining"]:
        result["ok"] = False
        result["error"] = "达到回写批次上限，仍有离线操作待重试"
    return result
