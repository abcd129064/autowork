# -*- coding: utf-8 -*-
"""数据库后端切换层（测试模式：MySQL 完全替代本地 SQLite）

table_db.py 所有读写均通过此模块路由：
- MySQL 开关关闭 → sqlite3 本地连接（原有行为，零改动）
- MySQL 开关开启 → MysqlConnectionAdapter 包装的 pymysql 连接

适配层自动处理两套 SQL 方言差异，调用方无需感知：
- 占位符：SQLite ? → MySQL %s
- PRAGMA：MySQL 静默忽略
- executescript：MySQL 按分号拆条执行
- INSERT OR REPLACE：需调用方显式改写（见 table_db.py 内各 save 函数）
"""

import json
import os
import re
import threading

from database import schema


# ==================== MySQL 测试模式开关 ====================

_mysql_settings_cache: dict | None = None
_mysql_settings_lock = threading.RLock()
_mysql_settings_generation = 0


def is_mysql_test_mode() -> bool:
    """MySQL 主库模式是否开启（config/database.json → mysql_sync.enabled）。

    此函数位于每次数据库访问的热路径；配置由 ``_load_mysql_settings``
    进程内缓存，保存 MySQL 配置时必须调用
    :func:`invalidate_mysql_settings_cache` 使下一次访问重新读取。
    """
    return bool(_load_mysql_settings().get("enabled", False))


def invalidate_mysql_settings_cache():
    """使 MySQL 配置缓存与已有线程连接失效。

    配置页成功写入 ``mysql_sync`` 后调用。generation 会递增，
    ``table_db`` 据此在下一次访问时丢弃该线程的旧连接并按新配置重建。
    """
    global _mysql_settings_cache, _mysql_settings_generation
    with _mysql_settings_lock:
        _mysql_settings_cache = None
        _mysql_settings_generation += 1


def mysql_settings_generation() -> int:
    """返回当前 MySQL 配置代次，供连接层判断是否需要重建连接。"""
    with _mysql_settings_lock:
        return _mysql_settings_generation


def _load_mysql_settings() -> dict:
    """读取缓存的 mysql_sync 配置；首次访问时解密 settings.json 一次。"""
    global _mysql_settings_cache
    with _mysql_settings_lock:
        if _mysql_settings_cache is None:
            _mysql_settings_cache = _read_mysql_settings()
        # 调用方不能修改进程缓存，尤其不能意外覆盖密码/开关。
        return dict(_mysql_settings_cache)


def _read_mysql_settings() -> dict:
    """从 config/database.json 读取 mysql_sync 配置节点（敏感字段透明解密）。"""
    # 内联 app_dir 逻辑，避免导入 core 包时触发 PySide6 依赖链
    import sys as _sys
    if getattr(_sys, 'frozen', False):
        app_dir = os.path.dirname(_sys.executable)
    else:
        # backend.py 位于 database/，向上一级即项目根目录
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(app_dir, "config", "database.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(raw, dict):
        return {}
    try:
        from core.secrets import decrypt_settings
        return decrypt_settings(raw).get("mysql_sync", {})
    except Exception:
        # core.secrets 导入失败（无 PySide6 等）时直接返回原始数据
        return raw.get("mysql_sync", {})


# ==================== SQL 语法转换 ====================

def convert_placeholders(sql: str) -> str:
    """SQLite 占位符 ? → MySQL %s（跳过字符串字面量内的 ?）

    同时把 SQL 中字面 % 转义为 %%：pymysql 带参数执行时会对整条 SQL 做
    ``query % args`` 格式化，字面量中的裸 %（如 LIKE '____-__-__%'）会被
    误当格式符抛 ValueError: unsupported format character（售后周期筛选
    实际踩坑）。转义成 %% 后经 pymysql 格式化还原为单个 %；无参数路径由
    两个适配器的 "%%" 空元组分支完成同样还原。注意：本函数必须先于
    _convert_sqlite_date_functions 执行，后者注入的 %%Y 不受本次转义影响。
    """
    result = []
    in_str = False
    i = 0
    while i < len(sql):
        c = sql[i]
        if c == "'" and not in_str:
            in_str = True
        elif c == "'" and in_str:
            in_str = False
        elif c == "%":
            result.append("%%")
            i += 1
            continue
        elif c == "?" and not in_str:
            result.append("%s")
            i += 1
            continue
        result.append(c)
        i += 1
    return "".join(result)


def convert_on_conflict(sql: str) -> str:
    """SQLite ON CONFLICT(cols) DO UPDATE SET ... = excluded.xxx → MySQL ON DUPLICATE KEY UPDATE

    支持单列或多列冲突键；MySQL 由已有 PRIMARY/UNIQUE 索引定位冲突，目标列列表不写入结果。
    """
    pattern = re.compile(
        r"ON CONFLICT\(([^()]+)\)\s+DO UPDATE SET\s+(.+)",
        re.IGNORECASE | re.DOTALL)
    m = pattern.search(sql)
    if not m:
        return sql
    assignments = m.group(2)
    mysql_assign = re.sub(
        r"(\w+)\s*=\s*excluded\.(\w+)",
        r"\1 = VALUES(\2)",
        assignments)
    return sql[:m.start()] + "ON DUPLICATE KEY UPDATE " + mysql_assign


def escape_literal_percent(sql: str) -> str:
    """字符串字面量内的单个 % → %%（pymysql 参数化执行所需）

    pymysql 带参数执行时按 ``query % args`` 做 Python % 格式化，SQL 字面量
    内的百分号（如 LIKE '____-__-__%' 的模式尾缀）会被误认为格式说明符，
    触发 ``ValueError: unsupported format character '''``。规则：
    - 已成对的 %%（_convert_sqlite_date_functions 输出的日期格式符）原样保留，
      由 pymysql 格式化还原为单个 %；
    - 字面量之外的 %（占位符 %s 等）不动。

    仅在**带参数执行**路径调用；无参数路径 pymysql 不做 % 格式化，
    无需转义。
    """
    out = []
    in_str = False
    i = 0
    n = len(sql)
    while i < n:
        c = sql[i]
        if c == "'":
            in_str = not in_str
            out.append(c)
        elif in_str and c == "%":
            out.append("%%")
            if i + 1 < n and sql[i + 1] == "%":
                i += 1  # 已成对的 %%，跳过配对百分号，避免重复转义
        else:
            out.append(c)
        i += 1
    return "".join(out)


def convert_insert_or_replace(sql: str) -> str:
    """INSERT OR REPLACE → INSERT（MySQL 无此语法，调用前已确保无主键冲突）"""
    return re.sub(r"INSERT\s+OR\s+REPLACE", "INSERT", sql, flags=re.IGNORECASE)


# ==================== MySQL 游标 / 连接适配器 ====================

class MysqlCursorAdapter:
    """包装 pymysql 游标，提供 sqlite3.Cursor 兼容接口"""

    def __init__(self, cur):
        self._cur = cur

    def execute(self, sql, params=None):
        sql = _convert_sql(sql)
        if params is not None:
            # pymysql 参数化路径做 query % args 格式化，字面量 % 需转义
            self._cur.execute(escape_literal_percent(sql), params)
        elif "%%" in sql:
            # pymysql 仅带参数时做 % 格式化：传空元组触发格式化，把 %% 还原为 %，
            # 避免 DATE_FORMAT 收到 %% 输出字面 %Y（见 _convert_sqlite_date_functions）
            self._cur.execute(sql, ())
        else:
            self._cur.execute(sql)
        return self

    def executemany(self, sql, seq_params):
        sql = _convert_sql(sql)
        # 委托驱动原生 executemany：PyMySQL 会把 INSERT 批次改写为多值
        # INSERT，避免 Python 循环产生 N 次网络往返。
        # 注：executemany 逐行 `query % args` 同样做 % 格式化，字面量 % 需转义。
        self._cur.executemany(escape_literal_percent(sql), seq_params)
        self._rowcount = self._cur.rowcount
        return self

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def close(self):
        self._cur.close()

    @property
    def description(self):
        return self._cur.description

    @property
    def rowcount(self):
        rc = getattr(self, "_rowcount", None)
        if rc is not None:
            return rc
        return self._cur.rowcount if self._cur.rowcount is not None else 0

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    def __iter__(self):
        return iter(self._cur.fetchall())


def _convert_sql(sql: str) -> str:
    """统一应用所有 SQL 方言转换"""
    sql = convert_placeholders(sql)
    sql = convert_insert_or_replace(sql)
    sql = convert_on_conflict(sql)
    sql = _quote_reserved_words(sql)
    sql = _convert_sqlite_date_functions(sql)
    sql = _strip_collate_nocase(sql)
    return sql


def _convert_sqlite_date_functions(sql: str) -> str:
    """SQLite date() 函数 → MySQL DATE_SUB/DATE_FORMAT

    处理 query_kd_alerts 中的模式：
    replace(date(replace(col, '/', '-'), '-N days'), '-', '/')
    → DATE_FORMAT(DATE_SUB(STR_TO_DATE(REPLACE(col, '/', '-'), '%Y-%m-%d'), INTERVAL N DAY), '%Y/%m/%d')

    注意：输出 SQL 中的 MySQL 日期格式符写为 %%Y/%%m/%%d，经 pymysql
    参数化格式化（query % args）后还原为 %Y/%m/%d。**禁止**再对该 SQL
    做 Python % 格式化（会双转义成 %%Y）。
    """
    # 匹配：replace(date(replace(X, '/', '-'), '-N days'), '-', '/')
    pattern = re.compile(
        r"replace\(date\(replace\((\w+),\s*'/',\s*'-'\),\s*'-(\d+)\s+days?'\),\s*'-',\s*'/'\)",
        re.IGNORECASE)

    def replacer(m):
        col = m.group(1)
        days = m.group(2)
        return (f"DATE_FORMAT(DATE_SUB(STR_TO_DATE(REPLACE({col}, '/', '-'), '%%Y-%%m-%%d'), "
                f"INTERVAL {days} DAY), '%%Y/%%m/%%d')")

    return pattern.sub(replacer, sql)


def _strip_collate_nocase(sql: str) -> str:
    """移除 SQLite 专有的 COLLATE NOCASE（MySQL utf8mb4 默认不区分大小写）"""
    return re.sub(r"\s+COLLATE\s+NOCASE", "", sql, flags=re.IGNORECASE)


def _quote_reserved_words(sql: str) -> str:
    """处理 MySQL 保留字：sync_meta.key / sync_meta.value 在列名位置时加反引号

    只处理 sync_meta 表的 key/value 列，避免误改其他上下文。
    """
    # WHERE key= → WHERE `key`=
    sql = re.sub(r"\bWHERE key\s*=", "WHERE `key` =", sql, flags=re.IGNORECASE)
    # WHERE key LIKE → WHERE `key` LIKE
    sql = re.sub(r"\bWHERE key\s+LIKE", "WHERE `key` LIKE", sql, flags=re.IGNORECASE)
    # SELECT key FROM → SELECT `key` FROM
    sql = re.sub(r"\bSELECT key\s+FROM", "SELECT `key` FROM", sql, flags=re.IGNORECASE)
    # (key, value) VALUES → (`key`, `value`) VALUES
    sql = re.sub(r"\(key,\s*value\)", "(`key`, `value`)", sql, flags=re.IGNORECASE)
    # DELETE FROM sync_meta WHERE key=  已涵盖在上面
    return sql


class MysqlConnectionAdapter:
    """模拟 sqlite3.Connection 接口的 MySQL 连接适配器"""

    def __init__(self, conn):
        self._conn = conn
        self._healthy = True

    @property
    def healthy(self) -> bool:
        """连接是否仍可复用；一次连接级错误后由 table_db 重建。"""
        return self._healthy

    def _mark_unhealthy_if_connection_error(self, exc: Exception):
        """连接级异常标记失效；查询中途断线还要同步触发全局降级。

        _get_conn 只在「建连失败」时 mark_degraded，查询期间被 RST 的
        OperationalError 2013/2006 会绕过它，此后每个操作都要重新撞一次
        read_timeout。这里补上降级，让后续调用立刻走 SQLite 节流兜底。
        """
        try:
            import pymysql
            connection_errors = (pymysql.err.OperationalError,
                                 pymysql.err.InterfaceError)
        except ImportError:
            return
        if isinstance(exc, connection_errors):
            self._healthy = False
            code = exc.args[0] if exc.args else None
            if code in (2006, 2013):
                mark_degraded()

    def execute(self, sql, params=None) -> MysqlCursorAdapter:
        # SQLite 专有指令静默跳过
        stripped = sql.strip().upper()
        if stripped.startswith("PRAGMA"):
            return MysqlCursorAdapter(self._conn.cursor())
        sql = _convert_sql(sql)
        cur = self._conn.cursor()
        try:
            if params is not None:
                # pymysql 参数化路径做 query % args 格式化，字面量 % 需转义
                cur.execute(escape_literal_percent(sql), params)
            elif "%%" in sql:
                # 与 MysqlCursorAdapter.execute 同理：传空元组触发 pymysql
                # % 格式化，把字面 % / 日期格式符的 %% 还原为单个 %
                cur.execute(sql, ())
            else:
                cur.execute(sql)
            return MysqlCursorAdapter(cur)
        except Exception as exc:
            self._mark_unhealthy_if_connection_error(exc)
            cur.close()
            raise

    def executemany(self, sql, seq_params) -> MysqlCursorAdapter:
        sql = _convert_sql(sql)
        cur = self._conn.cursor()
        try:
            # 保持 PyMySQL 的批量优化路径，禁止退化成逐条 execute。
            cur.executemany(escape_literal_percent(sql), seq_params)
            adapter = MysqlCursorAdapter(cur)
            adapter._rowcount = cur.rowcount
            return adapter
        except Exception as exc:
            self._mark_unhealthy_if_connection_error(exc)
            cur.close()
            raise

    def begin(self):
        """显式开启原子批量写事务（连接默认仍使用 autocommit）。"""
        try:
            self._conn.begin()
        except Exception as exc:
            self._mark_unhealthy_if_connection_error(exc)
            raise

    def executescript(self, script: str):
        """按分号拆条逐条执行（对应 SQLite executescript）"""
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if stmt and not stmt.upper().startswith("PRAGMA"):
                self.execute(stmt)

    def commit(self):
        try:
            self._conn.commit()
        except Exception as exc:
            self._mark_unhealthy_if_connection_error(exc)
            raise

    def rollback(self):
        try:
            self._conn.rollback()
        except Exception as exc:
            self._mark_unhealthy_if_connection_error(exc)
            raise

    def close(self):
        self._conn.close()

    def column_exists(self, table: str, column: str) -> bool:
        """检查列是否存在（替代 SQLite PRAGMA table_info）"""
        cur = self._conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s "
            "AND COLUMN_NAME = %s", (table, column))
        row = cur.fetchone()
        return bool(row and row[0] > 0)

    def table_exists(self, table: str) -> bool:
        """检查表是否存在"""
        cur = self._conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (table,))
        row = cur.fetchone()
        return bool(row and row[0] > 0)


# ==================== MySQL 连接工厂 ====================

def create_mysql_connection():
    """创建 MySQL 连接适配器；pymysql 未安装时抛 RuntimeError"""
    try:
        import pymysql
    except ImportError:
        raise RuntimeError("pymysql 未安装，请执行 pip install pymysql")
    cfg = _load_mysql_settings()
    if not cfg:
        raise RuntimeError("MySQL 配置缺失，请先在管理设置中配置")
    conn = pymysql.connect(
        host=cfg.get("host", "127.0.0.1"),
        port=int(cfg.get("port", 3306)),
        user=cfg.get("user", "root"),
        password=cfg.get("password", ""),
        database=cfg.get("database", "autowork"),
        charset="utf8mb4",
        # 连接超时 3s：MySQL 不可达（服务器未开/网络断）时快速失败降级
        # SQLite，避免每个查询/翻页同步白等 10s 造成程序假死。
        connect_timeout=3,
        # autocommit=True 是关键：QThread 结束后 thread-local 连接被丢弃，
        # 若 autocommit=False 会留下未提交事务，持续持有表元数据锁，
        # 导致后续 DDL（CREATE/TRUNCATE）与查询全部排队卡死。
        # 自动提交后丢弃的连接不再持锁，彻底消除级联阻塞。
        autocommit=True,
        # 读写超时保护：网络抖动/黑洞时快速失败而非无限挂起
        # （worker 线程中 30s 足够；主线程直接查库的路径受此保护）
        read_timeout=30,
        write_timeout=30,
    )
    return MysqlConnectionAdapter(conn)


# ==================== MySQL 建表 DDL ====================

# 单一来源：由 database/schema.py 生成（与 SQLite DDL 一一对应，
# IF NOT EXISTS 幂等，无 ALTER 需求）。保持 dict 接口，
# table_db._ensure_mysql_tables 的 ``for ddl in backend.MYSQL_DDL.values()``
# 不受影响。类型映射（INTEGER→INT、TEXT→VARCHAR/TEXT/LONGTEXT、
# AUTO_INCREMENT、ENGINE/CHARSET、索引）见 schema.py 模块 docstring。
MYSQL_DDL = {t: schema.to_mysql_ddl(t) for t in schema.TABLE_NAMES}


# ==================== 后端状态机（MySQL 主 + SQLite 兜底）====================

STATE_ONLINE = "ONLINE"      # MySQL 可用，读写走 MySQL
STATE_DEGRADED = "DEGRADED"  # MySQL 不可用，回退本地 SQLite 兜底

_state = STATE_ONLINE
_state_lock = threading.Lock()

# DEGRADED→ONLINE 迟滞：连续 N 次试连成功才真正翻回 ONLINE。
# 无迟滞时多 worker 并发"一线程失败 mark_degraded、另一线程恰好试连成功
# mark_online"会造成同毫秒翻转（conn 日志 2026-09-23 实锤：degraded 与
# online 相隔 1ms 反复出现），导致 DEGRADED 的探活节流完全失效——
# 快速切换页面的每个 worker 都硬撞 connect_timeout=3s，界面卡死 5-10s。
_ONLINE_CONFIRM_N = 2
_confirm_streak = 0


def get_state() -> str:
    """当前后端状态：ONLINE=MySQL 主库，DEGRADED=SQLite 兜底"""
    with _state_lock:
        return _state


def mark_degraded() -> bool:
    """标记降级（MySQL 不可用）。返回是否发生状态切换。

    幂等：已处于 DEGRADED 时再次调用直接返回 False（不打日志），
    并同时清零迟滞计数——恢复路上的任何一次失败都打断"连续成功"。
    """
    global _state, _confirm_streak
    with _state_lock:
        _confirm_streak = 0
        if _state == STATE_DEGRADED:
            return False
        _state = STATE_DEGRADED
    _log_state_change(STATE_DEGRADED)
    return True


def note_probe_success() -> bool:
    """DEGRADED 期间试连成功上报（迟滞记账）。

    连续 _ONLINE_CONFIRM_N 次成功才真正翻回 ONLINE。未达阈值时返回
    False：调用方（table_db._get_conn）本次可继续使用刚建成功的 MySQL
    连接，但全局状态仍保持 DEGRADED——其余线程在探活节流窗口内直接
    走 SQLite 秒回，不再各自付一遍连接超时。
    返回是否发生状态切换（翻回 ONLINE）。
    """
    global _state, _confirm_streak
    with _state_lock:
        if _state == STATE_ONLINE:
            return False
        _confirm_streak += 1
        if _confirm_streak < _ONLINE_CONFIRM_N:
            return False
        _confirm_streak = 0
        _state = STATE_ONLINE
    _log_state_change(STATE_ONLINE)
    return True


def mark_online() -> bool:
    """立即标记在线（MySQL 恢复）。返回是否发生状态切换。

    注意：常规恢复路径应走 note_probe_success()（带迟滞）；本函数仅
    保留给"用户在设置页显式测试连接成功"等确定性场景。
    """
    global _state, _confirm_streak
    with _state_lock:
        _confirm_streak = 0
        if _state == STATE_ONLINE:
            return False
        _state = STATE_ONLINE
    _log_state_change(STATE_ONLINE)
    return True


def _log_state_change(new_state: str):
    """状态切换记连接日志（best-effort，绝不阻塞业务）"""
    try:
        from core.conn_logger import conn_logger
        if new_state == STATE_DEGRADED:
            conn_logger.error("backend_state",
                              "MySQL 不可用，已回退本地 SQLite 兜底")
        else:
            conn_logger.info("backend_state", "MySQL 已恢复在线")
    except Exception:
        pass
