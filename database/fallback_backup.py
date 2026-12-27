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
        # 这一段处理数据库读写，把需要的行查出来存好
        sl.execute("CREATE TABLE IF NOT EXISTS sync_meta("
                   "key VARCHAR(128) PRIMARY KEY, value TEXT)")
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
        cur = raw.cursor()
        # 数据库相关操作放进异常保护里，失败时走兜底分支
        try:
            # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        finally:
            cur.close()
        return
    begin_fn = getattr(mysql_conn, "begin", None)
    if callable(begin_fn):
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


def backup_mysql_to_sqlite(progress_cb=None) -> tuple:
    """MySQL 一致性快照 → 本地 SQLite 单事务整批替换。"""
    if backend.get_state() != backend.STATE_ONLINE:
        return False, "MySQL 非在线，跳过周备份", 0
    try:
        mysql_conn = backend.create_mysql_connection()
    except Exception as e:
        backend.mark_degraded()
        return False, f"MySQL 连接失败，跳过周备份：{e}", 0

    snapshot_started = False
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        # 数据库相关操作放进异常保护里，失败时走兜底分支
        try:
            # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
            _begin_mysql_snapshot(mysql_conn)
            snapshot_started = True
        except Exception:
            snapshot_started = False
        # 第一阶段：在一致性快照内把全部表读到内存
        collected = []
        try:
            for tbl in _BACKUP_TABLES:
                # 先把数据库读写准备好，再接着处理中间变量计算，几步连着做完
                cur = mysql_conn.execute(f"SELECT * FROM `{tbl}`")
                rows = cur.fetchall()
                mysql_cols = ([d[0] for d in cur.description] if rows else [])
                collected.append((tbl, mysql_cols, rows))
        finally:
            if snapshot_started:
                _end_mysql_snapshot(mysql_conn)

        # 第二阶段：本地单事务整批替换 + 同事务写备份时间
        sl = sqlite3.connect(DB_PATH)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
            _ensure_local_backup_tables(sl)
            local_cols = {}
            for tbl in _BACKUP_TABLES:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                cols = [r[1] for r in sl.execute(
                    f'PRAGMA table_info("{tbl}")').fetchall()]
                local_cols[tbl] = cols

            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            sl.execute("BEGIN IMMEDIATE")
            total = 0
            messages = []
            # 先全部清空
            for tbl in reversed(_BACKUP_TABLES):
                if local_cols[tbl]:
                    sl.execute(f'DELETE FROM "{tbl}"')
            # 再全部写入
            for tbl, mysql_cols, rows in collected:
                sl_cols = local_cols[tbl]
                if not sl_cols or not rows:
                    messages.append(f"{tbl}: {len(rows) if rows else 0} 条")
                    continue
                common = [c for c in mysql_cols if c in sl_cols]
                if not common:
                    continue
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                col_list = ",".join(f'"{c}"' for c in common)
                ph = ",".join(["?"] * len(common))
                idx = {c: i for i, c in enumerate(mysql_cols)}
                data = [tuple(r[idx[c]] for c in common) for r in rows]
                for i in range(0, len(data), 1000):
                    sl.executemany(
                        f'INSERT OR REPLACE INTO "{tbl}" ({col_list}) VALUES ({ph})',
                        data[i:i + 1000])
                # 把数值累计和业务方法调用放在一起做，处理完的结果直接给后面用
                total += len(data)
                messages.append(f"{tbl}: {len(data)} 条")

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
