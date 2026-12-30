# -*- coding: utf-8 -*-
"""MySQL → SQLite 周备份：LWW 合并：保降级期间本地写入的增量在恢复后回写 MySQL，不丢数据。"""

import sqlite3
from datetime import datetime

from database import backend, schema, table_db
from database.table_db import DB_PATH

BACKUP_INTERVAL_DAYS = 7

# 需备份的表：球房/球桌状态、提交与售后记录、健康告警，缺一项降级后的面板就不完整；sync_meta 只是备份自身的记账，不跟业务数据一起走
_BACKUP_TABLES = (
    "billiard_tables", "xqzg_status", "kd_status", "submission_log",
    "device_mapping", "aftersale_records", "ledger_records", "health_alerts",
    # 父表先于子表：当前无外键，顺序也为后续关系约束保留兼容路径
    "worklog_members", "worklog_records",
    "chat_archive_messages", "chat_archive_tags", "chat_archive_cursor",
)
_LAST_BACKUP_KEY = "mysql_last_backup"


def get_last_backup_time() -> str:
    """上次周备份时间，从未备份返回空串。读不到时按「从未备份」处理：本函数在启动路径上被调用，本地库可能尚未建表或被别的进程占着，抛异常会直接拖垮启动。"""
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        sl = sqlite3.connect(DB_PATH)
        # 数据库相关操作放进异常保护里，失败时走兜底分支
        try:
            r = sl.execute(
                "SELECT value FROM sync_meta WHERE key=?", (_LAST_BACKUP_KEY,)
            ).fetchone()
            return r[0] if r else ""
        finally:
            sl.close()
    except sqlite3.Error:
        # 记账读不出来最多多跑一次全量备份，不值得让调用方处理异常
        return ""


def set_last_backup_time(t: str):
    """记录周备份时间到 sync_meta。自行建表而不是等 table_db 初始化：备份可能先于任何业务读写发生，没有这张表就无处记账，每次启动都会判定「到期」而重复全量拉取。"""
    sl = sqlite3.connect(DB_PATH)
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        # sync_meta 表结构从 schema.py 单一来源生成，不再在备份模块维护第二份列类型
        sl.execute(schema.to_sqlite_ddl("sync_meta").strip().rstrip(";"))
        sl.execute("INSERT OR REPLACE INTO sync_meta(key,value) VALUES(?,?)",
                   (_LAST_BACKUP_KEY, t))
        sl.commit()
    finally:
        sl.close()


def is_backup_due() -> bool:
    """距上次周备份是否已达 7 天。解析失败一律当作到期：宁可多备份一次，也不要因为一条脏时间戳让兜底基线无限期停在旧快照上。"""
    last = get_last_backup_time()
    if not last:
        return True
    try:
        # 只取前 19 位：历史值可能带微秒或时区后缀，按整串严格解析会误判成非法
        dt = datetime.strptime(last[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    return (datetime.now() - dt).days >= BACKUP_INTERVAL_DAYS


def _begin_mysql_snapshot(mysql_conn):
    """在专用 MySQL 连接上开启只读一致性快照事务。"""
    raw = getattr(mysql_conn, "_conn", None)
    if raw is not None:
        with raw.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        return
    begin_fn = getattr(mysql_conn, "begin", None)
    if not callable(begin_fn):
        raise RuntimeError("当前连接不支持一致性快照")
    begin_fn()


def _end_mysql_snapshot(mysql_conn):
    """结束只读快照事务。"""
    rb = getattr(mysql_conn, "rollback", None)
    if callable(rb):
        try:
            rb()
        except Exception:
            pass


def _ensure_local_backup_tables(sl):
    """确保本地兜底表结构就绪，不污染 table_db 的全局 _initialized 标志。"""
    saved_init = getattr(table_db, "_initialized", False)
    try:
        table_db._ensure_initialized(sl)
    finally:
        table_db._initialized = saved_init
    sl.execute("CREATE TABLE IF NOT EXISTS sync_meta("
               "key VARCHAR(128) PRIMARY KEY, value TEXT)")
    for tbl in _BACKUP_TABLES:
        exists = sl.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (tbl,)).fetchone()
        if not exists:
            # 把中间变量计算和数据库读写放在一起做，处理完的结果直接给后面用
            ddl = schema.to_sqlite_ddl(tbl, include_indexes=False).strip().rstrip(";")
            sl.execute(ddl)
    sl.commit()


def _row_batches(cur, size=1000):
    fetch = getattr(cur, "fetchmany", None)
    if fetch is None:
        yield cur.fetchall()
        return
    while batch := fetch(size):
        yield batch


def _stage_table(sl, remote, table):
    """分批落到连接私有的临时表，拉取期间不持有主库写锁。"""
    local = {row[1] for row in sl.execute(f'PRAGMA table_info("{table}")')}
    query = getattr(remote, "stream_query", None) or remote.execute
    cur = query(f"SELECT * FROM `{table}`")
    try:
        cols = [d[0] for d in cur.description or ()]
        shared = [i for i, col in enumerate(cols) if col in local]
        names = ",".join(f'"{cols[i]}"' for i in shared)
        count = 0
        for rows in _row_batches(cur):
            if not rows:
                continue
            if not shared:
                raise ValueError(f"{table} 无可同步列")
            if not count:
                sl.execute(f'CREATE TEMP TABLE "stage_{table}" ({names})')
            marks = ",".join("?" for _ in shared)
            sl.executemany(f'INSERT INTO "stage_{table}" VALUES ({marks})',
                           (tuple(row[i] for i in shared) for row in rows))
            count += len(rows)
        return table, names, count
    finally:
        if cur is not remote and hasattr(cur, "close"):
            cur.close()


def backup_mysql_to_sqlite(progress_cb=None) -> tuple:
    """MySQL 一致性快照 → 本地 SQLite 单事务整批替换。"""
    if backend.get_state() != backend.STATE_ONLINE:
        return False, "MySQL 非在线，跳过周备份", 0
    try:
        mysql_conn = backend.create_mysql_connection()
    except Exception as e:
        backend.mark_degraded()
        return False, f"MySQL 连接失败，跳过周备份：{e}", 0

    try:
        try:
            _begin_mysql_snapshot(mysql_conn)
        except Exception as exc:
            return False, f"未能建立一致性快照，保留原兜底基线：{exc}", 0

        sl = sqlite3.connect(DB_PATH)
        try:
            try:
                _ensure_local_backup_tables(sl)
                sl.execute("PRAGMA temp_store=FILE")
                staged = [_stage_table(sl, mysql_conn, table) for table in _BACKUP_TABLES]
                sl.commit()
            finally:
                _end_mysql_snapshot(mysql_conn)

            # 只在本地切换基线时占用写锁，任一表失败时连同时间戳一起回滚。
            sl.execute("BEGIN IMMEDIATE")
            if sl.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_outbox'").fetchone():
                if sl.execute("SELECT 1 FROM sync_outbox WHERE status='pending' LIMIT 1").fetchone():
                    raise RuntimeError("仍有离线变更待回写")
            for table in reversed(_BACKUP_TABLES):
                sl.execute(f'DELETE FROM "{table}"')
            total = 0
            messages = []
            for table, names, count in staged:
                if count:
                    sl.execute(f'INSERT INTO "{table}" ({names}) SELECT {names} FROM "stage_{table}"')
                total += count
                messages.append(f"{table}: {count} 条")

            # 集中执行这几条数据库操作，查询结果在下面接着整理
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            sl.execute(
                "INSERT OR REPLACE INTO sync_meta(key,value) VALUES(?,?)",
                (_LAST_BACKUP_KEY, now))
            sl.commit()
        except Exception as e:
            try:
                sl.rollback()
            except Exception:
                pass
            return False, f"周备份失败（已回滚，保留原兜底基线）：{type(e).__name__}: {e}", 0
        finally:
            sl.close()

        if progress_cb:
            for m in messages:
                progress_cb(m)
        return True, f"周备份完成，共 {total} 条", total
    finally:
        try:
            mysql_conn.close()
        except Exception:
            pass


def maybe_backup(progress_cb=None) -> tuple:
    """若距上次备份满 7 天且 MySQL 在线，则执行一次周备份；否则跳过。供启动 / 定时调用。跳过时返回 (True, "未到期", 0)。"""
    if not is_backup_due():
        return True, "周备份未到期，跳过", 0
    return backup_mysql_to_sqlite(progress_cb)
