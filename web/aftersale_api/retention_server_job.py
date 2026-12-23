# -*- coding: utf-8 -*-
"""服务端数据保留单调度脚本（P2-10，纯 PyMySQL 自包含，供 systemd timer 调用）。

设计要点：
- 全局单实例：用 MySQL 命名锁 GET_LOCK('autowork_retention_cleanup', 0) 互斥，
  定时器/人工同时触发或残留并发进程都不会重复发 DELETE；拿不到锁直接正常退出。
- 桌面端 MySQL 模式下不再执行共享库清理（database/data_retention.run_cleanup 默认跳过）。
- 规则与桌面 data_retention 完全一致：
  A. xqzg_status / kd_status 按 file_path 分区日期删除超过 age_days 的旧分区；
  B. aftersale_records / ledger_records / submission_log / health_alerts 超过
     max_size_gb 时按日期桶从最老开始删除，保护最近 min_keep_days 天数据，目标低于
     min_size_gb；每 check_interval_days 天检查一次（sync_meta.last_size_check 记账）。
- 事务安全：连接 autocommit=False，每条/每桶 DELETE 显式 commit，失败 rollback；
  支持 --dry-run 只打印计划删除量不执行 DELETE。
"""
import argparse
import os
import sys
from datetime import date, datetime, timedelta

import pymysql

LOCK_NAME = "autowork_retention_cleanup"

_SIZE_TABLES = {
    "aftersale_records":
        "SUBSTR(COALESCE(NULLIF(occurred_at,''), created_at),1,10)",
    "ledger_records":
        "SUBSTR(COALESCE(NULLIF(occurred_at,''), created_at),1,10)",
    "submission_log":
        "SUBSTR(COALESCE(NULLIF(created_at,''),'1970-01-01'),1,10)",
    "health_alerts":
        "SUBSTR(COALESCE(NULLIF(updated_at,''),'1970-01-01'),1,10)",
}
_STATUS_TABLES = ("xqzg_status", "kd_status")


def _env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return int(default)


def load_job_config(overrides: dict | None = None) -> dict:
    enabled = os.environ.get("RETENTION_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
    cfg = {
        "enabled": enabled,
        "age_days": max(7, _env_int("RETENTION_AGE_DAYS", 60)),
        "check_interval_days": max(1, _env_int("RETENTION_CHECK_INTERVAL_DAYS", 60)),
        "max_size_gb": max(0.1, float(os.environ.get("RETENTION_MAX_SIZE_GB", "3") or 3)),
        "min_size_gb": max(0.0, float(os.environ.get("RETENTION_MIN_SIZE_GB", "2") or 2)),
        "min_keep_days": max(1, _env_int("RETENTION_MIN_KEEP_DAYS", 30)),
        "tables": list(_SIZE_TABLES.keys()),
    }
    if overrides:
        if "enabled" in overrides:
            cfg["enabled"] = bool(overrides["enabled"])
        for k in ("age_days", "check_interval_days", "min_keep_days"):
            if k in overrides:
                try:
                    cfg[k] = int(overrides[k])
                except (TypeError, ValueError):
                    pass
        for k in ("max_size_gb", "min_size_gb"):
            if k in overrides:
                try:
                    cfg[k] = float(overrides[k])
                except (TypeError, ValueError):
                    pass
        if isinstance(overrides.get("tables"), list):
            cfg["tables"] = [t for t in overrides["tables"] if t in _SIZE_TABLES]
    # 下限保护：防止误配置把保护期/阈值设为 0 导致过度清理
    cfg["age_days"] = max(7, cfg["age_days"])
    cfg["check_interval_days"] = max(1, cfg["check_interval_days"])
    cfg["min_keep_days"] = max(1, cfg["min_keep_days"])
    cfg["max_size_gb"] = max(0.1, cfg["max_size_gb"])
    cfg["min_size_gb"] = max(0.0, cfg["min_size_gb"])
    return cfg


def _size_check_due(cur, interval_days: int) -> bool:
    try:
        cur.execute("SELECT value FROM sync_meta WHERE `key` = %s", ("last_size_check",))
        row = cur.fetchone()
    except pymysql.MySQLError:
        return True
    if not row or not row[0]:
        return True
    try:
        last = datetime.strptime(str(row[0])[:10], "%Y-%m-%d").date()
    except ValueError:
        return True
    return (date.today() - last).days >= interval_days


def _table_size_bytes(cur, table: str):
    cur.execute(
        "SELECT data_length + index_length FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = %s", (table,))
    row = cur.fetchone()
    return int(row[0]) if row and row[0] else 0


def _count_deleted(conn, sql, params, dry_run: bool) -> int:
    if dry_run:
        # 统计满足条件的行数用于预览，绝不执行 DELETE
        cnt_sql = "SELECT COUNT(*) " + sql[sql.upper().index(" FROM "):]
        with conn.cursor() as cur:
            cur.execute(cnt_sql, params)
            row = cur.fetchone()
            return int(row[0] if row else 0)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            n = int(cur.rowcount or 0)
        conn.commit()
        return n
    except Exception:
        conn.rollback()
        raise


def run_job(conn, cfg: dict, dry_run: bool = False, log=print) -> int:
    if not cfg.get("enabled", True):
        log("RETENTION_DISABLED_SKIP")
        return 0

    total = 0
    # A：过期分区清理（file_path='' 恒排除）
    threshold = (date.today() - timedelta(days=int(cfg["age_days"]))).strftime("%Y/%m/%d")
    for table in _STATUS_TABLES:
        sql = f"DELETE FROM {table} WHERE file_path != '' AND file_path < %s"
        n = _count_deleted(conn, sql, (threshold,), dry_run)
        total += n
        if n:
            log(f"AGE {table} threshold<{threshold} delete={n} dry_run={dry_run}")

    # B：按大小清理（检查间隔控制）
    with conn.cursor() as cur:
        due = _size_check_due(cur, int(cfg["check_interval_days"]))
    if due:
        max_size = float(cfg["max_size_gb"]) * 1024 ** 3
        min_size = float(cfg["min_size_gb"]) * 1024 ** 3
        keep_threshold = (date.today() - timedelta(days=int(cfg["min_keep_days"]))).strftime("%Y-%m-%d")
        for table in cfg["tables"]:
            expr = _SIZE_TABLES.get(table)
            if not expr:
                continue
            guard = 0
            while True:
                guard += 1
                if guard > 10000:
                    log(f"SIZE {table} ABORT guard_exceeded")
                    break
                with conn.cursor() as cur:
                    size = _table_size_bytes(cur, table)
                if size is None or size <= max_size:
                    break
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {expr} AS d, COUNT(*) FROM {table} "
                        f"WHERE {expr} != '' GROUP BY d ORDER BY d ASC LIMIT 1")
                    row = cur.fetchone()
                if not row or not row[0]:
                    break
                bucket = str(row[0])
                if bucket >= keep_threshold:
                    log(f"SIZE {table} oldest={bucket} in_keep_window({cfg['min_keep_days']}d) STOP")
                    break
                n = _count_deleted(
                    conn, f"DELETE FROM {table} WHERE {expr} = %s", (bucket,), dry_run)
                total += n
                log(f"SIZE {table} bucket={bucket} delete={n} dry_run={dry_run}")
                # dry-run 下表大小不会真的下降，打印一桶即可避免死循环预览
                if dry_run:
                    break
        if not dry_run:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sync_meta (`key`, `value`) VALUES ('last_size_check', %s) "
                        "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
                        (date.today().strftime("%Y-%m-%d"),))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    else:
        log("SIZE_CHECK_NOT_DUE")

    log(f"RETENTION_JOB_OK deleted_total={total} dry_run={dry_run}")
    return total


def main() -> int:
    import json

    ap = argparse.ArgumentParser(description="autowork 服务端数据保留清理")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划删除量，不执行 DELETE")
    ap.add_argument("--config", default="/etc/autowork-retention.json",
                    help="JSON 配置文件路径（含 db 凭据与 retention 阈值）")
    args = ap.parse_args()

    file_cfg = {}
    if args.config and os.path.exists(args.config):
        with open(args.config, encoding="utf-8") as f:
            file_cfg = json.load(f) or {}
    db_cfg = file_cfg.get("db") or {}
    cfg = load_job_config(file_cfg.get("retention"))
    conn = pymysql.connect(
        host=db_cfg.get("host") or os.environ.get("RETENTION_DB_HOST", "127.0.0.1"),
        port=int(db_cfg.get("port") or os.environ.get("RETENTION_DB_PORT", "3306")),
        user=db_cfg.get("user") or os.environ.get("RETENTION_DB_USER", "root"),
        password=str(db_cfg.get("password", os.environ.get("RETENTION_DB_PASS", ""))),
        database=db_cfg.get("database") or os.environ.get("RETENTION_DB_NAME", "autowork"),
        charset="utf8mb4",
        autocommit=False,
        connect_timeout=5,
        read_timeout=120,
        write_timeout=120,
    )
    locked = False
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT GET_LOCK(%s, 0)", (LOCK_NAME,))
            row = cur.fetchone()
            locked = bool(row and int(row[0] or 0) == 1)
        conn.commit()  # 结束 GET_LOCK 产生的隐式只读事务状态，保持干净
        if not locked:
            print(f"{datetime.now():%F %T} LOCK_BUSY_SKIP 另一实例正在执行，正常退出", flush=True)
            return 0
        run_job(conn, cfg, dry_run=args.dry_run,
                log=lambda m: print(f"{datetime.now():%F %T} {m}", flush=True))
        return 0
    finally:
        try:
            if locked:
                with conn.cursor() as cur:
                    cur.execute("SELECT RELEASE_LOCK(%s)", (LOCK_NAME,))
                conn.rollback()
        except Exception:
            pass
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
