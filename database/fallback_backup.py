# -*- coding: utf-8 -*-
"""MySQL → SQLite 周备份（兜底基线刷新）

每周把 MySQL 全量数据拉到本地 SQLite，使降级时本地有较新基线（≤7 天）。
仅在 ONLINE（MySQL 可用）时执行；降级期间不备份（避免覆盖兜底增量）。

与「恢复后 LWW 合并」（阶段二）互补：
- 周备份：保 ONLINE 期间本地基线新鲜，降级瞬间不至于停在切换前死快照；
- LWW 合并：保降级期间本地写入的增量在恢复后回写 MySQL，不丢数据。

全量替换而非增量同步：兜底只要求「降级时有一份能用的数据」，增量要维护位点与
幂等，链路失败难自愈；全量每次重来一遍，中途失败下次重跑即可覆盖。

对外 API：
- backup_mysql_to_sqlite(progress_cb) -> (ok, msg, count)：全量拉取替换
- is_backup_due() -> bool：距上次备份是否满 7 天
- maybe_backup(progress_cb) -> (ok, msg, count)：到期才执行，供启动/定时调用
- get_last_backup_time() / set_last_backup_time(t)：上次备份时间读写（sync_meta）
"""

import sqlite3
from datetime import datetime

from database import backend, schema, table_db
from database.table_db import DB_PATH

BACKUP_INTERVAL_DAYS = 7

# 需备份的表：球房/球桌状态、提交与售后记录、健康告警，缺一项降级后的面板
# 就不完整；sync_meta 只是备份自身的记账，不跟业务数据一起走
_BACKUP_TABLES = (
    "billiard_tables", "xqzg_status", "kd_status", "submission_log",
    "device_mapping", "aftersale_records", "ledger_records", "health_alerts",
    # 父表先于子表：当前无外键，顺序也为后续关系约束保留兼容路径。
    "worklog_members", "worklog_records",
    "chat_archive_messages", "chat_archive_tags", "chat_archive_cursor",
)
_LAST_BACKUP_KEY = "mysql_last_backup"


def get_last_backup_time() -> str:
    """上次周备份时间（yyyy-MM-dd HH:mm:ss），从未备份返回空串

    读不到时按「从未备份」处理：本函数在启动路径上被调用，本地库可能尚未
    建表或被别的进程占着，抛异常会直接拖垮启动。
    """
    try:
        sl = sqlite3.connect(DB_PATH)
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
    """记录周备份时间到 sync_meta（表不存在则兜底创建）

    自行建表而不是等 table_db 初始化：备份可能先于任何业务读写发生，没有
    这张表就无处记账，每次启动都会判定「到期」而重复全量拉取。
    """
    sl = sqlite3.connect(DB_PATH)
    try:
        sl.execute("CREATE TABLE IF NOT EXISTS sync_meta("
                   "key VARCHAR(128) PRIMARY KEY, value TEXT)")
        sl.execute("INSERT OR REPLACE INTO sync_meta(key,value) VALUES(?,?)",
                   (_LAST_BACKUP_KEY, t))
        sl.commit()
    finally:
        sl.close()


def is_backup_due() -> bool:
    """距上次周备份是否已达 7 天（或从未备份/时间非法）

    解析失败一律当作到期：宁可多备份一次，也不要因为一条脏时间戳让兜底
    基线无限期停在旧快照上。
    """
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
    """在专用 MySQL 连接上开启只读一致性快照事务（InnoDB MVCC）。"""
    raw = getattr(mysql_conn, "_conn", None)
    if raw is not None:
        cur = raw.cursor()
        try:
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        finally:
            cur.close()
        return
    begin_fn = getattr(mysql_conn, "begin", None)
    if callable(begin_fn):
        begin_fn()


def _end_mysql_snapshot(mysql_conn):
    """结束只读快照事务（rollback 释放 MVCC read view，不提交任何写）。"""
    rb = getattr(mysql_conn, "rollback", None)
    if callable(rb):
        try:
            rb()
        except Exception:
            pass


def _ensure_local_backup_tables(sl):
    """确保本地兜底表结构就绪，不污染 table_db 的全局 _initialized 标志。

    真实 MySQL 模式下 table_db._ensure_initialized 会直接早退，单靠它新建机器
    一张本地表都建不出来；这里对缺失表按 schema 单一来源补建。
    """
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
            ddl = schema.to_sqlite_ddl(tbl, include_indexes=False).strip().rstrip(";")
            sl.execute(ddl)
    sl.commit()


def backup_mysql_to_sqlite(progress_cb=None) -> tuple:
    """MySQL 一致性快照 → 本地 SQLite 单事务整批替换（兜底基线刷新）

    一致性保证（P2-10）：
    1. 专用 MySQL 连接开启 REPEATABLE READ READ ONLY + WITH CONSISTENT SNAPSHOT，
       全部表在同一 MVCC 快照点读取；读取完毕后立即结束快照，不占远端读事务；
    2. 本地在一个 BEGIN IMMEDIATE 事务内先按子表→父表清空、再按父表→子表写入，
       并在同一事务内写入 mysql_last_backup 时间后一次 COMMIT；
    3. 任意表读取或写入失败整体回滚，旧兜底基线行数与 mysql_last_backup 原样保留，
       绝不留下跨表新旧混合的半批基线。
    """
    if backend.get_state() != backend.STATE_ONLINE:
        return False, "MySQL 非在线，跳过周备份", 0
    try:
        mysql_conn = backend.create_mysql_connection()
    except Exception as e:
        backend.mark_degraded()
        return False, f"MySQL 连接失败，跳过周备份：{e}", 0

    snapshot_started = False
    try:
        try:
            _begin_mysql_snapshot(mysql_conn)
            snapshot_started = True
        except Exception:
            snapshot_started = False
        # 第一阶段：在一致性快照内把全部表读到内存（关闭快照后再写本地，缩短两端重叠窗口）
        collected = []
        try:
            for tbl in _BACKUP_TABLES:
                cur = mysql_conn.execute(f"SELECT * FROM `{tbl}`")
                rows = cur.fetchall()
                mysql_cols = ([d[0] for d in cur.description] if rows else [])
                collected.append((tbl, mysql_cols, rows))
        finally:
            if snapshot_started:
                _end_mysql_snapshot(mysql_conn)

        # 第二阶段：本地单事务整批替换 + 同事务写备份时间
        sl = sqlite3.connect(DB_PATH)
        try:
            _ensure_local_backup_tables(sl)
            local_cols = {}
            for tbl in _BACKUP_TABLES:
                cols = [r[1] for r in sl.execute(
                    f'PRAGMA table_info("{tbl}")').fetchall()]
                local_cols[tbl] = cols

            sl.execute("BEGIN IMMEDIATE")
            total = 0
            messages = []
            # 先全部清空（反序：子表先删）
            for tbl in reversed(_BACKUP_TABLES):
                if local_cols[tbl]:
                    sl.execute(f'DELETE FROM "{tbl}"')
            # 再全部写入（正序：父表先写）
            for tbl, mysql_cols, rows in collected:
                sl_cols = local_cols[tbl]
                if not sl_cols or not rows:
                    messages.append(f"{tbl}: {len(rows) if rows else 0} 条")
                    continue
                common = [c for c in mysql_cols if c in sl_cols]
                if not common:
                    continue
                col_list = ",".join(f'"{c}"' for c in common)
                ph = ",".join(["?"] * len(common))
                idx = {c: i for i, c in enumerate(mysql_cols)}
                data = [tuple(r[idx[c]] for c in common) for r in rows]
                for i in range(0, len(data), 1000):
                    sl.executemany(
                        f'INSERT OR REPLACE INTO "{tbl}" ({col_list}) VALUES ({ph})',
                        data[i:i + 1000])
                total += len(data)
                messages.append(f"{tbl}: {len(data)} 条")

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
    """若距上次备份满 7 天且 MySQL 在线，则执行一次周备份；否则跳过

    供启动 / 定时调用。跳过时返回 (True, "未到期", 0)。
    """
    if not is_backup_due():
        return True, "周备份未到期，跳过", 0
    return backup_mysql_to_sqlite(progress_cb)
