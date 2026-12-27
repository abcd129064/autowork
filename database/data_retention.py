# -*- coding: utf-8 -*-
"""数据保留自动清理：背景。"""

import json
import os
from datetime import date, datetime, timedelta

# 配置

DEFAULT_CONFIG = {
    "enabled": True,
    "age_days": 60,
    "check_interval_days": 60,
    "max_size_gb": 3,
    "min_size_gb": 2,
    "min_keep_days": 30,
}

# 按大小清理的表白名单：表名 → 日期桶提取 SQL 表达式
# - aftersale_records / ledger_records：与面板筛选同口径，occurred_at 优先，空则回退 created_at
# - submission_log：created_at 必有值，前缀取日期
# - health_alerts：仅 updated_at；空值兜底
_SIZE_TABLES = {
    "aftersale_records":
        "substr(COALESCE(NULLIF(occurred_at,''), created_at),1,10)",
    "ledger_records":
        "substr(COALESCE(NULLIF(occurred_at,''), created_at),1,10)",
    "submission_log":
        "substr(COALESCE(NULLIF(created_at,''),'1970-01-01'),1,10)",
    "health_alerts":
        "substr(COALESCE(NULLIF(updated_at,''),'1970-01-01'),1,10)",
}

# 按时间过期清理的表
_STATUS_TABLES = ("xqzg_status", "kd_status")

_SYNC_META_KEY = "last_size_check"


# config/database.json 读取

def _app_dir() -> str:
    import sys as _sys
    if getattr(_sys, "frozen", False):
        return os.path.dirname(_sys.executable)
    # data_retention.py 位于 database/，向上两级即项目根目录
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_settings() -> dict:
    """读取 config/database.json；缺失/损坏返回 {}。"""
    path = os.path.join(_app_dir(), "config", "database.json")
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _load_config() -> dict:
    """读取 data_retention 配置节点。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    raw = _read_settings().get("data_retention") or {}
    cfg = dict(DEFAULT_CONFIG)
    for k in ("enabled",):
        if k in raw:
            cfg[k] = bool(raw[k])
    for k in ("age_days", "check_interval_days", "max_size_gb",
              "min_size_gb", "min_keep_days"):
        if k in raw:
            try:
                cfg[k] = int(raw[k])
            except (TypeError, ValueError):
                pass
    # tables 白名单过滤
    if isinstance(raw.get("tables"), list):
        cfg["tables"] = [t for t in raw["tables"] if t in _SIZE_TABLES]
    else:
        cfg["tables"] = list(_SIZE_TABLES.keys())
    return cfg


def is_enabled() -> bool:
    """总开关 worker 挂载时判断，避免频繁读文件。"""
    try:
        return bool(_load_config().get("enabled", True))
    except Exception:
        return True


# 后端识别与表大小

def _is_mysql_conn(conn) -> bool:
    """当前连接是否为 MySQL 适配器。"""
    return type(conn).__name__ == "MysqlConnectionAdapter"


def _table_size_bytes(conn, table):
    """表占用字节。返回 int；统计失败返回 None。"""
    if _is_mysql_conn(conn):
        # 数据库相关操作放进异常保护里，失败时走兜底分支
        try:
            # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
            cur = conn.execute(
                "SELECT data_length + index_length "
                "FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_name = ?",
                (table,))
            row = cur.fetchone()
            return int(row[0]) if row and row[0] else 0
        except Exception:
            return None
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        # 集中执行这几条数据库操作，查询结果在下面接着整理
        cur = conn.execute(
            "SELECT SUM(pgsize) FROM dbstat WHERE name = ?", (table,))
        row = cur.fetchone()
        return int(row[0]) if row and row[0] else 0
    except Exception:
        # dbstat 虚表不可用：无法按表统计，跳过
        return None


# A：按时间过期清理

def _cleanup_status_by_age(conn, age_days: int) -> int:
    """删除 xqzg_status / kd_status 中 file_path 早于 age_days 天的分区。返回删除总行数。file_path 空串恒被排除。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    threshold = (date.today() - timedelta(days=age_days)).strftime("%Y/%m/%d")
    total = 0
    for table in _STATUS_TABLES:
        # 集中执行这几条数据库操作，查询结果在下面接着整理
        cur = conn.execute(
            f"DELETE FROM {table} WHERE file_path != '' AND file_path < ?",
            (threshold,))
        conn.commit()
        total += int(getattr(cur, "rowcount", 0) or 0)
    return total


# B：按大小清理

def _size_check_due(conn, interval_days: int) -> bool:
    """距上次大小检查是否已满 interval_days。无记录或记录损坏视为到期。记录日期格式 YYYY-MM-DD。"""
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        # 这一段处理数据库读写，把需要的行查出来存好
        cur = conn.execute(
            "SELECT value FROM sync_meta WHERE key = ?", (_SYNC_META_KEY,))
        row = cur.fetchone()
    except Exception:
        return True
    if not row or not row[0]:
        return True
    try:
        last = datetime.strptime(str(row[0]), "%Y-%m-%d").date()
    except ValueError:
        return True
    return (date.today() - last).days >= interval_days


def _cleanup_table_by_size(conn, table: str, expr: str, cfg: dict,
                           progress_cb) -> int:
    """单表按大小清理：从最早日期桶逐日删除，直到低于 min_size_gb。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    max_size = int(cfg["max_size_gb"]) * 1024 ** 3
    min_size = int(cfg["min_size_gb"]) * 1024 ** 3
    keep_threshold = (date.today() - timedelta(
        days=int(cfg["min_keep_days"]))).strftime("%Y-%m-%d")
    total = 0
    while True:
        size = _table_size_bytes(conn, table)
        if size is None or size <= max_size:
            break
        # 取最早非空日期桶
        cur = conn.execute(
            f"SELECT {expr} AS d, COUNT(*) FROM {table} "
            f"WHERE {expr} != '' GROUP BY d ORDER BY d ASC LIMIT 1")
        row = cur.fetchone()
        if not row or not row[0]:
            break  # 无可删数据
        bucket = str(row[0])
        if bucket >= keep_threshold:
            # 最早日期已进入保护期，停止
            if progress_cb:
                progress_cb(f"{table}: 最早日期 {bucket} 已进入 {cfg['min_keep_days']} 天保护期，停止")
            break
        # 这一段连着处理数据库读写和中间变量计算，前后顺序接起来看更清楚
        cur = conn.execute(
            f"DELETE FROM {table} WHERE {expr} = ?", (bucket,))
        conn.commit()
        n = int(getattr(cur, "rowcount", 0) or 0)
        total += n
        if progress_cb:
            progress_cb(f"{table}: 删除 {bucket} 共 {n} 行")
    return total


def _cleanup_by_size(conn, cfg: dict, progress_cb) -> int:
    """按大小清理：检查间隔到期才执行；返回删除总行数。"""
    interval = int(cfg.get("check_interval_days", 60))
    if not _size_check_due(conn, interval):
        return 0
    total = 0
    for table in cfg.get("tables", []):
        expr = _SIZE_TABLES.get(table)
        if not expr:
            continue
        try:
            total += _cleanup_table_by_size(conn, table, expr, cfg,
                                            progress_cb)
        except Exception as e:
            if progress_cb:
                progress_cb(f"{table}: 清理失败 {type(e).__name__}: {e}")
            # 单表失败不阻断其他表，继续
    # 无论是否实际删除，本次检查视为完成
    _mark_size_checked(conn)
    return total


def _mark_size_checked(conn):
    """记录本次大小检查时间。"""
    from database import table_db
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 连续完成业务方法调用以及数据库读写，每一步都在为下一句做铺垫
        table_db._upsert_sync_meta(conn, _SYNC_META_KEY,
                                   date.today().strftime("%Y-%m-%d"))
        conn.commit()
    except Exception:
        pass  # 记录失败不影响清理结果


# 主入口

def _merged_config(overrides) -> dict:
    """合并默认配置与调用方覆盖。"""
    if not overrides:
        return _load_config()
    cfg = _load_config()
    for k, v in overrides.items():
        if k == "tables" and isinstance(v, list):
            cfg[k] = [t for t in v if t in _SIZE_TABLES]
        elif k in cfg:
            cfg[k] = v
    return cfg


def run_cleanup(progress_cb=None, *, allow_mysql: bool = False,
                conn=None, config_overrides=None) -> tuple:
    """执行一轮数据保留清理：服务端定时任务传 allow_mysql=True + 显式 MySQL conn + config_overrides，由服务端单一调度器统一执行共享库清理。"""
    from database import backend
    cfg = _merged_config(config_overrides)
    if not cfg.get("enabled", True):
        return True, "数据保留清理已禁用，跳过", 0
    if not allow_mysql and backend.is_mysql_test_mode():
        return True, "MySQL 模式数据保留由服务端单调度执行，客户端跳过", 0
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from database import table_db
        if conn is None:
            conn = table_db._get_conn()
        elif _is_mysql_conn(conn) and not allow_mysql:
            return True, "MySQL 连接非服务端清理授权，跳过", 0
    except Exception as e:
        return False, f"获取数据库连接失败: {type(e).__name__}: {e}", 0

    try:
        n_age = _cleanup_status_by_age(conn, int(cfg.get("age_days", 60)))
    except Exception as e:
        return False, f"状态表过期清理失败: {type(e).__name__}: {e}", 0

    try:
        n_size = _cleanup_by_size(conn, cfg, progress_cb)
    except Exception as e:
        return False, f"按大小清理失败: {type(e).__name__}: {e}", 0

    total = n_age + n_size
    if total > 0:
        msg = (f"状态表过期清理 {n_age} 行，按大小清理 {n_size} 行，"
               f"共 {total} 行")
    else:
        msg = "无过期数据，无需清理"
    return True, msg, total
