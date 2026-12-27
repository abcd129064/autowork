# -*- coding: utf-8 -*-
"""球桌数据本地 SQLite 存储层（独立模块）

职责：
- save_all(rows): 全量替换球桌数据并记录刷新时间
- query_page(page_no, page_size, keyword): 本地分页 + 全字段模糊搜索
- get_meta(): 返回 (总条数, 最后刷新时间字符串)
- save_xqzg / query_xqzg_page: 接口1 (xqzg.newbv.cn) 数据存取
- save_kd / query_kd_page: 接口2 (kd.newbv.cn) 数据存取
- upsert_kd: 接口2 keyword 搜索拉取结果的增量更新（不覆盖全量）
"""

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

from database import backend
from database import constraints
from database import device_keys
from database import record_identity
from database import schema
from database import sync_outbox

# 数据库文件路径：database/tables.db（随项目目录）
_DB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database")
DB_PATH = os.path.join(_DB_DIR, "tables.db")

# ==================== 原有球桌表（billiard listext 接口） ====================

# 存储的字段（与面板展示列一致）
FIELDS = ("name", "roomName", "onlineStatusName", "remark", "cameraPassExt", "snk_code", "code")

# 参与关键词搜索的列（= FIELDS + 面板「版本号」列）
# deviceVersion 是 wechat listext 的设备版本（如 200070-20061-100836），
# 用户常直接按其中的数字段搜索（如 200070 / 20058），故纳入 FTS 与 LIKE 两条路径。
SEARCH_FIELDS = FIELDS + ("deviceVersion",)

# 设备号在备注里常按三位分组书写（"todesk：122 338457\n向日葵：264 575 878"），
# 界面列显示的是去空格的纯数字串。LIKE / FTS trigram 都只认连续子串，
# 只 strip 关键词修不好「输入完整号却 0 行」，必须关键词与列值两侧同口径。
_SEARCH_WS_RE = re.compile(r"[\s\u3000]+")
_SEARCH_FULLWIDTH = str.maketrans({
    "：": ":", "－": "-",
    **{chr(0xFF10 + i): str(i) for i in range(10)},
})


def normalize_search_text(value) -> str:
    """关键词归一：去全部空白，全角数字/冒号/连字符转半角。"""
    return _SEARCH_WS_RE.sub("", str(value or "")).translate(_SEARCH_FULLWIDTH)


def _norm_col_sql(col: str) -> str:
    """列值归一表达式（SQLite / MySQL 通用），只在快路径未命中时执行。

    CHAR(9/10/13) 覆盖制表符与换行；不加 LOWER，两套后端的 LIKE 默认
    不区分大小写，多一层函数调用只会拖慢这次补充扫描。
    """
    expr = f"IFNULL({col}, '')"
    for junk in (" ", "　"):
        expr = f"REPLACE({expr}, '{junk}', '')"
    for code in (9, 10, 13):
        expr = f"REPLACE({expr}, CHAR({code}), '')"
    return f"REPLACE({expr}, '：', ':')"


# remark 中 snk 标识的提取规则（如 "... snk_001 ..." → "snk_001"），
# 用于 frp xtcp 远程连接时定位设备（visitor serverName）
_SNK_PATTERN = re.compile(r"snk[\w\-]*", re.IGNORECASE)


def parse_snk_code(remark: str) -> str:
    """从球桌 remark 中提取 snk 标识（如 snk_001），无则返回空串"""
    m = _SNK_PATTERN.search(str(remark or ""))
    return m.group(0) if m else ""


def parse_city(item: dict) -> str:
    """从接口记录解析城市（接口字段名 roomCity，容错小写/别名）"""
    for k in ("roomCity", "roomcity", "city"):
        v = item.get(k)
        if v:
            return str(v)
    return ""


# DDL 单一来源：全部由 database/schema.py 生成（与 backend.MYSQL_DDL
# 一一对应，消除手工重复维护导致的漂移）。常量名保留为引用别名，
# _ensure_initialized 内 executescript 使用处不变。
# - _CREATE_SQL：billiard_tables + sync_meta（两张表共用一段脚本）
# - _CREATE_STATUS_SQL：xqzg_status + kd_status
_CREATE_SQL = "\n".join((
    schema.to_sqlite_ddl("billiard_tables"),
    schema.to_sqlite_ddl("sync_meta"),
))

# ==================== 新增：接口1 / 接口2 运维数据表 ====================

# 两张表共用 13 个字段
STATUS_FIELDS = (
    "table_id", "club_name", "pic_total", "normal_count",
    "normal_total", "except_count", "operation_rate",
    "untreated_count", "operation_count", "accuracy_count",
    "already_count", "rubbish_count", "error_rate",
)

# kd_status 额外字段（文件列表 + 路径信息 + 设备状态）
KD_EXTRA_FIELDS = (
    "device_code", "target_directory", "status",
    "normal_files", "except_files", "untreated_files",
    "operation_files", "accuracy_files", "already_files",
    "rubbish_files", "version_files",
)
# 文件列表类字段（存储时需 JSON 序列化）
KD_FILE_FIELDS = (
    "normal_files", "except_files", "untreated_files",
    "operation_files", "accuracy_files", "already_files",
    "rubbish_files", "version_files",
)

# 文件清单字段 → 计数列（迁移后本地即时对账用：清单进一个出一个，
# 对应计数列 ±1）。version_files 无对应计数列（版本不计入统计），故不在表内。
FILE_COUNT_FIELDS = {
    "normal_files": "normal_count",
    "except_files": "except_count",
    "untreated_files": "untreated_count",
    "operation_files": "operation_count",
    "accuracy_files": "accuracy_count",
    "already_files": "already_count",
    "rubbish_files": "rubbish_count",
}

# kd_status 历史数据保留天数（按日期分区快照，过期自动清理，防止体积无限膨胀）
_KD_KEEP_DAYS = 60

# 数值型字段（以 TEXT 存储，排序时需 CAST 成数值，否则按字典序 "100" < "20"）
_NUMERIC_SORT_FIELDS = frozenset({
    "status", "pic_total", "normal_count", "normal_total", "except_count",
    "untreated_count", "operation_count", "accuracy_count", "already_count",
    "rubbish_count", "operation_rate", "error_rate",
})

# 两张运维数据表允许排序的列白名单（防 SQL 注入，列名只能来自此集合）
_SORTABLE_COLUMNS = frozenset(STATUS_FIELDS) | {"id", "table_id", "club_name", "status"}

# 球桌管理可排序字段：直接对应 billiard_tables 列的白名单（ORDER BY 下推 SQL）
_TABLE_DIRECT_SORT_FIELDS = frozenset({
    "id", "name", "roomName", "onlineStatusName", "remark",
    "cameraPassExt", "snk_code", "code", "city", "deviceVersion",
    "status", "createTime",
})
# 导出展示的派生列：todesk_id 来自 xqzg_status 缓存、sunflower_id 解析 remark，
# 不在主表列里，需要全量富集后 Python 排序再分页（跨页顺序仍全局一致）
_TABLE_DERIVED_SORT_FIELDS = frozenset({"todesk_id", "sunflower_id"})
# 对外可排序列集合（frps_online 是实时感知值不落库，不在此列）
TABLE_SORTABLE_COLUMNS = _TABLE_DIRECT_SORT_FIELDS | _TABLE_DERIVED_SORT_FIELDS


def _build_table_order_clause(order_by: str, desc: bool) -> str:
    """球桌列表 ORDER BY 子句（白名单校验 + 恒补 id DESC 并列键）

    规则与设备状态 _build_order_clause 一致：同方向升/降序、非法字段不拼接
    SQL、并列时补 id DESC 保证跨页稳定。区别是空白/非法排序保持球桌页既有
    默认顺序 id DESC，不因新增排序改变未排序时的列表。
    """
    if not order_by or order_by not in _TABLE_DIRECT_SORT_FIELDS:
        return " ORDER BY id DESC"
    direction = "DESC" if desc else "ASC"
    return f" ORDER BY {order_by} {direction}, id DESC"


# 桌号自然排序：数字段按数值比。
_NAT_NUM_RE = re.compile(r"(\d+)")


def natural_sort_key(text):
    """桌号自然排序键：数字段转 int 比较，非数字段按小写字符串比较。

    re.split 捕获组保证奇数位恒为数字段、偶数位恒为文本段，int 与 str
    不会同位相比；等键（05-3 与 5-3）由初序 id DESC 决定先后，与直列
    排序「恒补 id DESC」的并列约定一致。
    """
    parts = _NAT_NUM_RE.split(str(text or "").strip())
    return tuple(int(p) if i % 2 else p.lower() for i, p in enumerate(parts))

# ==================== FTS5 全文搜索 ====================
# trigram 分词器支持任意位置子串匹配（等价 LIKE '%kw%'），但要求关键词
# ≥ 3 个字符；更短的关键词回退多列 LIKE。external content 表 + 触发器
# 增量同步，覆盖全部写入路径（全量替换/日期分区/清理/单行更新）。
_FTS_MIN_LEN = 3

# 主表 → (FTS 表名, 参与搜索的列) 映射
_FTS_MAP = {
    "billiard_tables": ("tables_fts", SEARCH_FIELDS),
    "xqzg_status": ("xqzg_fts", STATUS_FIELDS + ("device_code",)),
    "kd_status": ("kd_fts", STATUS_FIELDS + ("device_code",)),
}

# 运行时可用标志：SQLite 缺 FTS5/trigram 支持时置 False，查询回退 LIKE
_fts_available = False


def _setup_fts(conn):
    """创建 FTS5 索引表与同步触发器；存量库首次初始化执行一次 rebuild

    触发器自动维护增量（AFTER INSERT/DELETE/UPDATE），旧库通过
    sync_meta.fts_built 标记只 rebuild 一次，避免每次启动重建。
    任何异常（SQLite 编译选项缺 FTS5 等）置 _fts_available=False 静默回退 LIKE。
    MySQL 模式直接跳过（不支持 FTS5，回退 LIKE 搜索）。
    """
    global _fts_available
    if not backend.is_mysql_test_mode():
        pass  # SQLite 路径，继续
    else:
        _fts_available = False
        return  # MySQL 无 FTS5，回退 LIKE
    if sqlite3.sqlite_version_info < (3, 34):  # trigram 分词器最低版本
        return
    try:
        for table, (fts, fields) in _FTS_MAP.items():
            cols = ", ".join(fields)
            new_vals = ", ".join(f"new.{f}" for f in fields)
            old_vals = ", ".join(f"old.{f}" for f in fields)
            conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {fts} USING fts5({cols}, "
                f"content='{table}', content_rowid='id', tokenize='trigram')")
            # INSERT OR REPLACE 冲突时先触发 DELETE 再触发 INSERT，两触发器配合保证一致
            conn.executescript(f"""
            CREATE TRIGGER IF NOT EXISTS {fts}_ai AFTER INSERT ON {table} BEGIN
                INSERT INTO {fts}(rowid, {cols}) VALUES (new.id, {new_vals});
            END;
            CREATE TRIGGER IF NOT EXISTS {fts}_ad AFTER DELETE ON {table} BEGIN
                INSERT INTO {fts}({fts}, rowid, {cols}) VALUES ('delete', old.id, {old_vals});
            END;
            CREATE TRIGGER IF NOT EXISTS {fts}_au AFTER UPDATE ON {table} BEGIN
                INSERT INTO {fts}({fts}, rowid, {cols}) VALUES ('delete', old.id, {old_vals});
                INSERT INTO {fts}(rowid, {cols}) VALUES (new.id, {new_vals});
            END;
            """)
        built = conn.execute(
            "SELECT value FROM sync_meta WHERE key='fts_built'").fetchone()
        if not built:
            for _, (fts, _) in _FTS_MAP.items():
                conn.execute(f"INSERT INTO {fts}({fts}) VALUES ('rebuild')")
            # 双后端兼容 upsert（MySQL 下重复刷新同一 key 会 1062）
            _upsert_sync_meta(conn, "fts_built", "1")
            conn.commit()
        _fts_available = True
    except sqlite3.Error as e:
        _fts_available = False
        # 降级为 LIKE 搜索不影响功能，但将原因打到 stderr 便于排查
        # （打包版 console=False 时不可见，开发调试用）
        import sys as _sys
        print(f"[table_db] FTS5 初始化失败，降级 LIKE 搜索: "
              f"{type(e).__name__}: {e}", file=_sys.stderr)


def _fts_cond(fts_table: str, kw: str):
    """构造 FTS MATCH 子查询条件；不可用或短关键词返回 None（调用方回退 LIKE）

    关键词用双引号包裹为 FTS 字面量（防特殊字符被当语法解析），
    内部双引号转义为两个双引号。
    """
    if not _fts_available or len(kw) < _FTS_MIN_LEN:
        return None
    escaped = '"' + kw.replace('"', '""') + '"'
    return (f"id IN (SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?)",
            [escaped])


def _build_order_clause(order_by: str, desc: bool) -> str:
    """构造 ORDER BY 子句（含白名单校验与数值列 CAST）

    数值字段以 TEXT 存储，直接排序会按字典序（"9" > "100"），
    需 CAST(col AS REAL)；非数字内容 CAST 后为 0.0，自然排在数值最小端。
    非法/未知列名回退为默认 id 排序，杜绝 SQL 注入。
    白名单排序末尾恒补 id DESC：等值键跨页顺序在 MySQL filesort 下
    不保证，无并列键会重行/漏行（与 aftersale _build_order 同范式）。
    """
    direction = "DESC" if desc else "ASC"
    if not order_by or order_by not in _SORTABLE_COLUMNS:
        return f" ORDER BY id {direction}"
    if order_by in _NUMERIC_SORT_FIELDS:
        return f" ORDER BY CAST({order_by} AS REAL) {direction}, id DESC"
    return f" ORDER BY {order_by} {direction}, id DESC"


def clamp_page(page_no, page_size) -> tuple:
    """分页参数夹逼：页码≥1，页大小 1..500（与 Web sync_core 同口径）。

    负 OFFSET 在 SQLite 静默返回第 1 页、在 MySQL 是非法语法；
    page_size 为 0 会让 COUNT>0 却页页为空。必须在查询入口夹住，
    不能只依赖 UI 自觉。非法类型抛错与旧行为一致（调用方均传 int）。
    """
    return max(1, int(page_no)), max(1, min(500, int(page_size)))


def escape_like_keyword(kw) -> str:
    """用户关键词转 LIKE 字面量：%/_ 不再当通配符（与 FTS 路径同口径）。

    转义符用 ! 避开反斜杠：MySQL 字符串字面量会吃掉反斜杠而 SQLite
    不会，ESCAPE '\\' 两端语义不同；! 无方言歧义。SQL 侧需配 ESCAPE '!'。
    """
    return str(kw).replace("!", "!!").replace("%", "!%").replace("_", "!_")

_CREATE_STATUS_SQL = "\n".join((
    schema.to_sqlite_ddl("xqzg_status"),
    schema.to_sqlite_ddl("kd_status"),
))

# ==================== 精度/问题提交本地台账（C1） ====================

_CREATE_SUBMISSION_SQL = schema.to_sqlite_ddl("submission_log")

# ==================== 设备映射表（C4：设备码 → 本地 videos 目录） ====================

_CREATE_MAPPING_SQL = schema.to_sqlite_ddl("device_mapping")

# ==================== 售后记录表（售后面板，双后端） ====================

_CREATE_AFTERSALE_SQL = schema.to_sqlite_ddl(
    "aftersale_records", include_indexes=False)

# ==================== 跑视频记录表（跑视频面板，双后端） ====================

_CREATE_LEDGER_SQL = schema.to_sqlite_ddl(
    "ledger_records", include_indexes=False)

# ==================== 工作留痕表（工作留痕面板，双后端） ====================

# 表名取自 schema.WORKLOG_TABLES（单一来源，避免建表脚本与 DDL 漂移）
_CREATE_WORKLOG_SQL = "\n".join(
    schema.to_sqlite_ddl(t) for t in schema.WORKLOG_TABLES)

# ==================== 企微售后群消息归档表（来源可插拔入站契约，双后端） ====================

# 表名取自 schema.CHAT_ARCHIVE_TABLES（单一来源，避免建表脚本与 DDL 漂移）
_CREATE_CHAT_ARCHIVE_SQL = "\n".join(
    schema.to_sqlite_ddl(t) for t in schema.CHAT_ARCHIVE_TABLES)
_CREATE_OUTBOX_SQL = "\n".join(
    schema.to_sqlite_ddl(t) for t in schema.LOCAL_ONLY_TABLES)

# 列表页轻量字段（不含 8 类文件 JSON）：分页列表只展示状态/计数等，
# 文件清单仅在点开某一行时按 id 懒加载（get_kd_row_full），避免每页
# 反序列化大量 JSON 带来的 CPU/内存开销
_KD_LIGHT_FIELDS = ("file_path",) + STATUS_FIELDS + ("device_code", "target_directory", "status")

# xqzg 表与 kd 表同套字段，同样按 file_path 日期分区
# （xqzg API 也支持 ?file_path=yyyy/MM/dd 参数，迁移按钮依赖日期路径拼接）
_XQZG_LIGHT_FIELDS = ("file_path",) + STATUS_FIELDS + ("device_code", "target_directory", "status")
_XQZG_FULL_FIELDS = ("file_path",) + STATUS_FIELDS + KD_EXTRA_FIELDS


# 模块级初始化标志：建表脚本与迁移检查只在首次连接时执行一次，
# 避免高频 query_page（搜索防抖逐字触发）重复执行 DDL/PRAGMA 带来的开销
_initialized = False


def _migrate_sqlite_add_columns(conn, table: str) -> bool:
    """按 schema.MIGRATIONS 注册表补列（SQLite 侧），返回是否发生变更

    列级元数据（类型/默认值）单一来源为 database/schema.py 的 MIGRATIONS
    注册表；表不存在时跳过（与历史迁移一致：PRAGMA 列集为空不迁移）；
    列已存在则跳过，缺失列按注册表顺序逐个 ALTER TABLE ADD COLUMN。
    """
    cols = {r[1] for r in conn.execute(
        f"PRAGMA table_info({table})").fetchall()}
    if not cols:
        return False
    changed = False
    for m in schema.MIGRATIONS.get(table, []):
        if m.col not in cols:
            conn.execute(schema.sqlite_alter_sql(m))
            cols.add(m.col)
            changed = True
    if changed:
        conn.commit()
    return changed


def _backfill_kd_device_uids(conn):
    """为存量真实设备行补 device_uid；占位行保持 NULL 并存。"""
    placeholders = ",".join("?" * len(device_keys.NON_UNIQUE_DEVICE_CODES))
    non_unique = sorted(device_keys.NON_UNIQUE_DEVICE_CODES)
    rows = conn.execute(
        f"SELECT id, device_code FROM kd_status "
        f"WHERE device_uid IS NULL AND TRIM(device_code) <> '' "
        f"AND TRIM(device_code) NOT IN ({placeholders})",
        non_unique).fetchall()
    updates = []
    for row_id, code in rows:
        uid = device_keys.device_uid_for(code)
        if uid is not None:
            updates.append((uid, row_id))
    if updates:
        conn.executemany(
            "UPDATE kd_status SET device_uid = ? WHERE id = ?", updates)
    return len(updates)


def _ensure_record_identities(conn):
    """补身份并最后建索引，防止老库空 UUID 先撞唯一约束。"""
    for table in ("aftersale_records", "ledger_records"):
        record_identity.backfill_record_uuids(conn, table)
        for idx in schema.TABLE_INDEXES.get(table, []):
            if idx.sqlite_name and idx.sqlite_cols:
                conn.execute(schema.sqlite_create_index_sql(table, idx))
    conn.commit()


def _ensure_initialized(conn):
    """首次连接时执行建表与迁移检查（整个进程生命周期只跑一次）"""
    global _initialized
    if _initialized:
        return
    if backend.is_mysql_test_mode():
        # MySQL：DDL 已在建库时就绪（IF NOT EXISTS），无需执行建表脚本
        # 迁移检查直接跳过（MySQL DDL 中已包含全部列）
        _initialized = True
        return
    # 老库建表阶段不能带引用新列的索引（如 kd.device_uid、submission.log_uuid）：
    # 先只建表，完成补列/回填/约束后统一创建全部 TABLE_INDEXES。
    for table in schema.TABLE_NAMES:
        conn.executescript(schema.to_sqlite_ddl(table, include_indexes=False))
    for table in list(schema.LOCAL_ONLY_TABLES) + list(schema.AUX_TABLES):
        conn.executescript(schema.to_sqlite_ddl(table, include_indexes=False))
    # 迁移：旧库按 schema.MIGRATIONS 注册表补列（列级元数据单一来源）。
    # 简单补列表（aftersale_records / kd_status / xqzg_status）统一走
    # _migrate_sqlite_add_columns；billiard_tables 因带回填/FTS 副作用
    # 在下方单独处理（先硬编码块补 snk_code/code/city，再按注册表补其余列）。
    _migrate_sqlite_add_columns(conn, "aftersale_records")
    _migrate_sqlite_add_columns(conn, "ledger_records")
    _migrate_sqlite_add_columns(conn, "health_alerts")
    _migrate_sqlite_add_columns(conn, "kd_status")
    _migrate_sqlite_add_columns(conn, "xqzg_status")
    _migrate_sqlite_add_columns(conn, "submission_log")
    constraints.ensure_sqlite_constraints(conn)
    _ensure_record_identities(conn)
    _backfill_kd_device_uids(conn)
    record_identity.backfill_record_uuids(conn, "submission_log", "log_uuid")
    for idx in schema.TABLE_INDEXES["submission_log"]:
        if idx.sqlite_name:
            conn.execute(schema.sqlite_create_index_sql("submission_log", idx))
    conn.commit()
    # 迁移修复：若 billiard_tables 被误改为新字段（缺少 name 列），DROP 重建
    cols = {r[1] for r in conn.execute(
        "PRAGMA table_info(billiard_tables)").fetchall()}
    if cols and "name" not in cols:
        conn.execute("DROP TABLE billiard_tables")
        conn.executescript(_CREATE_SQL)
        cols = set()
    # 迁移：旧表无 snk_code 列时自动补列，并从已有 remark 回填 snk 标识
    if cols and "snk_code" not in cols:
        conn.execute(schema.sqlite_alter_for("billiard_tables", "snk_code"))
        for rid, remark in conn.execute("SELECT id, remark FROM billiard_tables"):
            snk = parse_snk_code(remark)
            if snk:
                conn.execute(
                    "UPDATE billiard_tables SET snk_code = ? WHERE id = ?", (snk, rid))
        conn.commit()
    # 迁移：旧表无 code 列时自动补列；FTS 表结构落后（缺 code 列）时
    # 删除后由 _setup_fts 统一重建（含 rebuild），避免触发器列数不匹配降级
    if cols and "code" not in cols:
        conn.execute(schema.sqlite_alter_for("billiard_tables", "code"))
        conn.execute("DROP TRIGGER IF EXISTS tables_fts_ai")
        conn.execute("DROP TRIGGER IF EXISTS tables_fts_ad")
        conn.execute("DROP TRIGGER IF EXISTS tables_fts_au")
        conn.execute("DROP TABLE IF EXISTS tables_fts")
        conn.execute("DELETE FROM sync_meta WHERE key='fts_built'")
        conn.commit()
    # 迁移：旧表无 city 列（接口 roomCity 字段）时自动补列；
    # city 不参与 FTS 搜索，无需重建索引
    if cols and "city" not in cols:
        conn.execute(schema.sqlite_alter_for("billiard_tables", "city"))
        conn.commit()
    # 迁移：billiard_tables 其余注册表列（deviceVersion「版本号」/ status「退单」）
    # 此前该表只走上面四个硬编码块，注册表条目形同虚设，导致 2026-09-20 之前
    # 建成的本地库一直缺这两列（MySQL 侧 _ensure_mysql_tables 走注册表故正常），
    # SQLite 兜底查询会因缺列直接报错，版本号/退单筛选也全部失效。
    _migrate_sqlite_add_columns(conn, "billiard_tables")
    # 迁移：xqzg_fts 结构落后（缺 device_code 列）时删除，由 _setup_fts 重建
    # （含 rebuild），避免触发器列数不匹配导致 FTS 降级 LIKE
    try:
        fts_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(xqzg_fts)").fetchall()]
        if fts_cols and "device_code" not in fts_cols:
            conn.execute("DROP TRIGGER IF EXISTS xqzg_fts_ai")
            conn.execute("DROP TRIGGER IF EXISTS xqzg_fts_ad")
            conn.execute("DROP TRIGGER IF EXISTS xqzg_fts_au")
            conn.execute("DROP TABLE IF EXISTS xqzg_fts")
            conn.execute("DELETE FROM sync_meta WHERE key='fts_built'")
            conn.commit()
    except sqlite3.Error:
        pass  # FTS 表尚不存在，由 _setup_fts 正常创建
    # 迁移：tables_fts 结构落后（缺 deviceVersion 列）时删除，由 _setup_fts 重建
    # （含 rebuild）。FTS 用 IF NOT EXISTS 创建，老库不会自动补列，触发器仍按旧列
    # 集同步，会导致「版本号」搜索静默查不到，故必须显式重建。
    try:
        fts_cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(tables_fts)").fetchall()]
        if fts_cols and "deviceVersion" not in fts_cols:
            conn.execute("DROP TRIGGER IF EXISTS tables_fts_ai")
            conn.execute("DROP TRIGGER IF EXISTS tables_fts_ad")
            conn.execute("DROP TRIGGER IF EXISTS tables_fts_au")
            conn.execute("DROP TABLE IF EXISTS tables_fts")
            conn.execute("DELETE FROM sync_meta WHERE key='fts_built'")
            conn.commit()
    except sqlite3.Error:
        pass  # FTS 表尚不存在，由 _setup_fts 正常创建
    # 全部补列、身份回填与约束迁移完成后再建普通/唯一索引，避免老库缺列先建索引失败。
    for table in list(schema.TABLE_NAMES) + list(schema.LOCAL_ONLY_TABLES) + list(schema.AUX_TABLES):
        for idx in schema.TABLE_INDEXES.get(table, []):
            if idx.sqlite_name and idx.sqlite_cols:
                conn.execute(schema.sqlite_create_index_sql(table, idx))
    conn.commit()
    # 替代新索引就位后清理被替代的旧索引
    constraints.drop_obsolete_sqlite_indexes(conn)
    conn.commit()
    # FTS5 全文索引（放在迁移补列之后，确保 xqzg/kd 全部列就绪）
    _setup_fts(conn)
    _initialized = True


_conn = None
_lock = threading.Lock()
_mysql_local = threading.local()  # MySQL 模式：每线程独立连接，避免并发协议序列号错乱
_sqlite_local = threading.local()  # SQLite 兜底：每线程独立连接（WAL 多连接安全）
_mysql_tables_ready = False       # 建表只执行一次（全局标志，跨线程共享）

# DEGRADED 状态 MySQL 恢复试探节流：MySQL 持续不可用时，间隔内直接走
# SQLite 兜底，不重复 connect（避免每个查询都白等 connect_timeout 秒导致
# 程序假死/数据加载停滞十几秒）。恢复后首个间隔内最多试连一次。
_MYSQL_PROBE_INTERVAL = 15.0   # 秒：两次恢复试探的最小间隔
_last_mysql_probe_ts = 0.0     # 上次试探时间戳（time.monotonic）


def _discard_thread_mysql_connection():
    """关闭当前线程的旧 MySQL 连接（配置变更或连接级异常后调用）。"""
    conn = getattr(_mysql_local, 'conn', None)
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
    _mysql_local.conn = None
    _mysql_local.generation = None


def _get_conn():
    """获取数据库连接（MySQL 主 + SQLite 兜底）

    MySQL 模式：
    - ONLINE：走 MySQL；连接失败自动 mark_degraded 并回退本地 SQLite；
    - DEGRADED：每次操作前试探 MySQL 是否恢复，成功则 mark_online 并触发
      合并回写（_trigger_merge_back，阶段二实现），失败则继续 SQLite 兜底。
    SQLite 模式：模块级单连接（WAL，支持多线程读）。
    """
    global _mysql_tables_ready, _last_mysql_probe_ts
    if backend.is_mysql_test_mode():
        generation = backend.mysql_settings_generation()
        if backend.get_state() == backend.STATE_ONLINE:
            # ONLINE：优先复用 thread-local MySQL 连接
            conn = getattr(_mysql_local, 'conn', None)
            if (conn is not None
                    and getattr(_mysql_local, 'generation', None) == generation
                    and getattr(conn, 'healthy', True)):
                # 热路径不再 ping：连接错误由适配器在实际 SQL 操作时标记，
                # 下一次 _get_conn 才重连，避免每个翻页/查询多一次 RTT。
                return conn
            _discard_thread_mysql_connection()
            try:
                conn = backend.create_mysql_connection()
            except Exception as e:
                # MySQL 不可用 → 降级兜底，业务不中断
                backend.mark_degraded()
                # 记录试探时间：DEGRADED 节流据此避免立即重复试连
                _last_mysql_probe_ts = time.monotonic()
                _log_degraded(e)
                return _get_sqlite_conn()
            if not _mysql_tables_ready:
                _ensure_mysql_tables(conn)
                _mysql_tables_ready = True
            _mysql_local.conn = conn
            _mysql_local.generation = generation
            return conn
        else:
            # DEGRADED：试探 MySQL 是否恢复（节流：间隔内不重复试连，
            # MySQL 持续不可用时每个操作直接走 SQLite，秒回不卡顿）
            now = time.monotonic()
            if now - _last_mysql_probe_ts < _MYSQL_PROBE_INTERVAL:
                return _get_sqlite_conn()
            try:
                conn = backend.create_mysql_connection()
            except Exception:
                _last_mysql_probe_ts = time.monotonic()
                # 幂等记账：已 DEGRADED 时不打日志，但会清零迟滞计数——
                # 恢复路上任何一次失败都打断"连续成功"
                backend.mark_degraded()
                return _get_sqlite_conn()  # 仍不可用，继续兜底
            # 恢复成功
            _last_mysql_probe_ts = time.monotonic()
            if not _mysql_tables_ready:
                _ensure_mysql_tables(conn)
                _mysql_tables_ready = True
            _mysql_local.conn = conn
            _mysql_local.generation = generation
            # 迟滞恢复：连续 N 次试连成功才翻回 ONLINE（backend.note_probe_success）。
            # 未达阈值时状态保持 DEGRADED：本次沿用刚建好的 MySQL 连接，
            # 其余线程在节流窗口内走 SQLite，避免连接风暴（同毫秒翻转修复）。
            backend.note_probe_success()
            _trigger_merge_back()  # 阶段二：合并兜底增量回 MySQL
            return conn
    # 配置关闭后及时释放当前线程此前建立的 MySQL 连接。
    _discard_thread_mysql_connection()
    return _get_sqlite_conn()


def _get_sqlite_conn():
    """本地 SQLite 连接（WAL；thread-local + DB_PATH 校验，多 worker 并发不抢同一连接）

    兜底模式/非 MySQL 模式下查询与保存分散在多个 QThread worker，若共用
    一个连接，写事务持有期间其他线程在同一连接上排队（busy_timeout 3s
    后抛 database is locked），表现为 MySQL 降级后各面板偶发卡顿/假死。
    WAL 天然支持多连接并发读 + 写串行（busy_timeout 兜底），故每线程一个
    连接最稳妥；建表迁移幂等，每个新连接只执行一次。

    缓存带 DB_PATH 标记：测试/配置变更切换库路径（monkeypatch DB_PATH）
    时自动丢弃旧连接重建，兼容既有 `table_db._conn = None` 强开语义。
    """
    conn = getattr(_sqlite_local, 'conn', None)
    if conn is not None and getattr(_sqlite_local, 'db_path', None) != DB_PATH:
        # DB_PATH 已切换（测试临时库隔离 / 配置变更）→ 丢弃旧连接重建
        try:
            conn.close()
        except Exception:
            pass
        _sqlite_local.conn = None
        conn = None
    if conn is None:
        os.makedirs(_DB_DIR, exist_ok=True)
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        # WAL 读写分离：worker 批量写入时 UI 线程的分页查询不被阻塞
        conn.execute("PRAGMA journal_mode=WAL")
        # 抢锁失败时最多等 3 秒而不是立刻报 database is locked
        conn.execute("PRAGMA busy_timeout=3000")
        # 外键必须在事务外开启；归档标签的 CASCADE 与级联约束依赖它。
        conn.execute("PRAGMA foreign_keys=ON")
        _ensure_initialized(conn)
        _sqlite_local.conn = conn
        _sqlite_local.db_path = DB_PATH
    return conn


def _log_degraded(exc):
    """降级记日志（best-effort，不阻塞业务）"""
    try:
        from core.conn_logger import conn_logger
        conn_logger.error("backend_degraded",
                          f"MySQL 不可用，回退本地 SQLite：{exc}")
    except Exception:
        pass


def _trigger_merge_back():
    """MySQL 恢复后触发兜底增量合并回写（后台异步，避免阻塞 _get_conn 调用方）"""
    try:
        from core.conn_logger import conn_logger
        conn_logger.info("merge_back", "MySQL 已恢复，启动兜底增量合并")
    except Exception:
        pass
    try:
        from workers.merge_back_worker import MergeBackWorker
        worker = MergeBackWorker()
        _merge_back_workers.add(worker)  # 防 GC
        worker.finished.connect(lambda *_: _merge_back_workers.discard(worker))
        worker.start()
    except Exception as e:
        try:
            from core.conn_logger import conn_logger
            conn_logger.error("merge_back", f"启动合并 worker 失败：{e}")
        except Exception:
            pass


_merge_back_workers = set()  # 保活合并 worker，防被 GC 导致崩溃


def _ensure_mysql_indexes(conn, table: str):
    """按元数据补齐已有 MySQL 表的索引；重复竞态须复核后才可忽略。"""
    for idx in schema.TABLE_INDEXES.get(table, []):
        if not idx.mysql_name or not (idx.mysql_cols or idx.mysql_expression):
            continue
        row = conn.execute(
            "SELECT 1 FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
            "AND INDEX_NAME = ? LIMIT 1", (table, idx.mysql_name)).fetchone()
        if row:
            continue
        try:
            conn.execute(schema.mysql_create_index_sql(table, idx))
        except Exception:
            # 多客户端同时启动可能都通过缺失检查；仅在另一客户端已建好
            # 同名索引时允许继续，其他错误（列缺失、权限不足）必须上抛。
            row = conn.execute(
                "SELECT 1 FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
                "AND INDEX_NAME = ? LIMIT 1", (table, idx.mysql_name)).fetchone()
            if not row:
                raise


def _ensure_mysql_uuid_default(conn, table: str, column: str = "record_uuid"):
    """回填完成后才启用 UUID 默认值，规避 MySQL 1674 复制安全限制。"""
    if column not in ("record_uuid", "log_uuid"):
        raise ValueError(f"非法 UUID 列: {column}")
    row = conn.execute(
        "SELECT COLUMN_DEFAULT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
        "AND COLUMN_NAME = ?", (table, column)).fetchone()
    current = str(row[0] if row else "").lower()
    if "uuid" in current:
        return
    conn.execute(
        f"ALTER TABLE {table} MODIFY COLUMN `{column}` "
        "CHAR(64) DEFAULT (UUID())")


def _ensure_kd_auto_increment_id(conn):
    """KD 行 id 只是存储行号：交数据库自增，杜绝离线/在线 MAX+1 撞号。"""
    row = conn.execute(
        "SELECT EXTRA FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'kd_status' "
        "AND COLUMN_NAME = 'id'").fetchone()
    extra = str(row[0] if row else "").lower()
    if "auto_increment" not in extra:
        conn.execute(
            "ALTER TABLE kd_status MODIFY COLUMN id INT NOT NULL AUTO_INCREMENT")


def _ensure_mysql_tables(conn):
    """MySQL 模式首次连接时确保全部表存在（幂等）"""
    for ddl in backend.MYSQL_DDL.values():
        conn.execute(ddl)
    for table in schema.AUX_TABLES:
        conn.execute(schema.to_mysql_ddl(table))
    conn.commit()
    # 迁移：按 schema.MIGRATIONS 注册表逐表补列（MySQL 侧）。
    # 列级元数据（类型/默认值）与 SQLite 侧共用单一来源；文件列 LONGTEXT
    # 不允许 DEFAULT 子句，由注册表 mysql_default=None 表达（读取端
    # json.loads(None) 兼容）。表可能尚未创建时 SHOW COLUMNS 抛错，
    # 跳过该表由 DDL 兜底（与历史行为一致）。
    for table in ("billiard_tables", "aftersale_records",
                  "xqzg_status", "kd_status", "health_alerts",
                  "ledger_records", "submission_log"):
        try:
            exist = {r[0] for r in conn.execute(f"SHOW COLUMNS FROM {table}")}
        except Exception:
            continue  # 表可能尚未创建，DDL 兜底
        changed = False
        for m in schema.MIGRATIONS.get(table, []):
            if m.col in exist:
                continue
            conn.execute(schema.mysql_alter_sql(m))
            exist.add(m.col)
            changed = True
        if changed:
            conn.commit()
    _ensure_kd_auto_increment_id(conn)
    _backfill_kd_device_uids(conn)
    # 唯一身份必须先回填再建索引；其余缺失索引也按同一元数据幂等补齐。
    for table in ("aftersale_records", "ledger_records"):
        record_identity.backfill_record_uuids(conn, table)
        _ensure_mysql_uuid_default(conn, table)
    record_identity.backfill_record_uuids(
        conn, "submission_log", "log_uuid")
    _ensure_mysql_uuid_default(conn, "submission_log", "log_uuid")
    constraints.ensure_mysql_constraints(conn)
    for table in schema.TABLE_INDEXES:
        _ensure_mysql_indexes(conn, table)
    constraints.drop_obsolete_mysql_indexes(conn)
    constraints.ensure_mysql_type_narrowing(conn)
    conn.commit()


# 公开别名：aftersale_db 等同包模块复用双后端连接路由（私有名保留不破坏存量调用）
get_conn = _get_conn


def require_online_for_unsynced_writes():
    """对尚无回写策略的表拒绝降级写入，避免产生无法合并的本地分叉。"""
    if (backend.is_mysql_test_mode()
            and backend.get_state() != backend.STATE_ONLINE):
        raise RuntimeError(
            "MySQL 当前不可用，这类数据暂不支持离线回写；请恢复连接后再保存")


def close():
    """关闭数据库连接（应用退出时调用）"""
    global _conn
    if _conn is not None:
        _conn.close()
        _conn = None
    # 当前线程的 SQLite 兜底连接一并关闭（worker 线程连接随线程结束/进程退出由 OS 回收）
    sc = getattr(_sqlite_local, 'conn', None)
    if sc is not None:
        try:
            sc.close()
        except Exception:
            pass
        _sqlite_local.conn = None
    # MySQL thread-local 连接也尝试关闭当前线程的
    _discard_thread_mysql_connection()


# ==================== sync_meta 时间戳写入（双后端兼容 upsert） ====================

def _upsert_sync_meta(conn, key: str, value: str):
    """写入 sync_meta 时间戳（双后端兼容的 upsert）

    MySQL 下 INSERT OR REPLACE 被转换为普通 INSERT，对已存在的 key 直接
    INSERT 会抛 1062（Duplicate entry ... for key 'sync_meta.PRIMARY'），
    导致刷新/重同步整条链路失败。故先尝试 INSERT，失败回退 UPDATE，
    语义等价于 SQLite 的 INSERT OR REPLACE / MySQL 的 ON DUPLICATE KEY UPDATE。
    供 save_all / save_xqzg / save_kd / upsert_kd 等刷新接口统一复用。
    """
    # 单语句原子 upsert：避免“先 INSERT 撞 1062 再 UPDATE”的双往返与 broad except。
    conn.execute(
        "INSERT INTO sync_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


@contextmanager
def _batch_transaction(conn):
    """将一组替换写入提交为单个原子事务。

    MySQL 连接维持 autocommit，避免长生命周期线程遗留读事务；批量写入时
    显式 ``BEGIN``，使 DELETE、原生 executemany 与 sync_meta 更新只提交一次。
    SQLite 没有适配器的 begin()，其默认隐式事务语义保持不变。
    """
    begin = getattr(conn, 'begin', None)
    if callable(begin):
        begin()
    try:
        yield
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    else:
        conn.commit()


# ==================== 原有球桌表操作 ====================

def save_all(rows: list) -> int:
    """全量替换数据，返回写入条数（自动从 remark 解析 snk_code 单独存列）

    手动写入的 snk 保护：remark 解析不出 snk 但旧库同球桌号已有非空
    snk（如手动写入）时保留旧值，避免同步把手动值冲掉。
    """
    conn = _get_conn()
    with _batch_transaction(conn):
        # 先记录存量 snk（TRIM(name) → snk_code），DELETE 后仍可回查
        old_snk = {}
        for name, snk in conn.execute(
                "SELECT name, snk_code FROM billiard_tables"):
            key = str(name or "").strip()
            val = str(snk or "").strip()
            if key and val:
                old_snk[key] = val
        # 销售转移（xqzg 回填值）同样保护：listext 行不含该字段，
        # 全量替换不得把回填值清空（模式同 old_snk）
        old_transfer = {}
        for name, tr in conn.execute(
                "SELECT name, sales_transfer FROM billiard_tables"):
            key = str(name or "").strip()
            val = str(tr or "").strip()
            if key and val:
                old_transfer[key] = val
        conn.execute("DELETE FROM billiard_tables")
        data = []
        for item in rows:
            remark = str(item.get("remark") or "")
            name = str(item.get("name") or "")
            snk = parse_snk_code(remark) or old_snk.get(name.strip(), "")
            transfer = (str(item.get("sales_transfer") or "").strip()
                        or old_transfer.get(name.strip(), ""))
            data.append((
                item.get("id") or 0,
                name,
                str(item.get("roomName") or ""),
                str(item.get("onlineStatusName") or ""),
                remark,
                str(item.get("cameraPassExt") or ""),
                snk,
                str(item.get("code") or ""),
                parse_city(item),
                # 设备版本（如 "200070-20061-100836"）与状态（0=正常 2=退单）
                str(item.get("deviceVersion") or ""),
                str(item.get("status") if item.get("status") is not None else ""),
                # 安装清单三列（2026-10-11）：安装时间/球房地址/销售
                str(item.get("createTime") or ""),
                str(item.get("roomAddress") or ""),
                str(item.get("sales") or ""),
                transfer,
                # 球桌类型（'2'=手动版本）：接口可能回 int，同 status 转 str
                str(item.get("tableType")
                    if item.get("tableType") is not None else "").strip(),
            ))
        conn.executemany(
            "INSERT OR REPLACE INTO billiard_tables "
            "(id, name, roomName, onlineStatusName, remark, cameraPassExt, snk_code, code, city, "
            "deviceVersion, status, createTime, roomAddress, sales, sales_transfer, tableType) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", data)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 同步时间戳：双后端兼容 upsert（MySQL 下 INSERT 已存在 key 会 1062）
        _upsert_sync_meta(conn, "last_sync", now)
    return len(data)


# 内部测试球房（面板筛选默认不展示，数据仍入库保留）。
# 「公司球房测试」是与「公司测试」并存的独立测试球房（2026-12 实测），
# 名单漏登会导致它无论开关开或关都恒显示
TEST_ROOM_NAMES = ("公司测试", "公司球房测试", "办公室测试", "外借测试")

# 手动版本设备判定：wechat listext tableType='2'（取代旧 @s 名称规则——
# 实测接口数据已无 @s 设备，旧规则空转）。面板筛选默认不展示，数据仍入库
MANUAL_TABLE_TYPE = "2"

# 退单设备状态值（wechat listext status：0=正常启动 2=退单；面板默认不展示）
TUIDAN_STATUS = "2"


def _test_room_exclude_cond():
    """内部测试球房排除条件：占位符按 TEST_ROOM_NAMES 动态生成，补球房不用改 SQL。"""
    ph = ", ".join("?" * len(TEST_ROOM_NAMES))
    return f"TRIM(roomName) NOT IN ({ph})", list(TEST_ROOM_NAMES)


def _manual_exclude_cond():
    """手动版本设备排除条件：IFNULL 兜底 NULL/空串（未同步新字段的旧行按非手动）。"""
    return "IFNULL(tableType, '') != ?", [MANUAL_TABLE_TYPE]


# ToDesk 富集缓存：原实现每次分页都带 50 个 device_code 扫一遍 xqzg_status，
# 生产 7.3 万行且无 device_code 索引，实测 82ms/次且随搜索次数线性累加。
# 改为进程内一次性构建全量映射（约 1200 台设备），之后查表 O(1)；
# 写入路径显式失效，TTL 兜底跨进程同步，后端切换由 identity 区分数据源。
_todesk_cache_lock = threading.Lock()
_todesk_cache = None
_todesk_cache_identity = None
_todesk_cache_ts = 0.0
_TODESK_CACHE_TTL = 60.0


def _todesk_cache_key():
    return (DB_PATH, backend.mysql_settings_generation(),
            backend.get_state(), backend.is_mysql_test_mode())


def invalidate_todesk_cache():
    """xqzg_status 写入后调用，下一次查询重建映射。"""
    global _todesk_cache, _todesk_cache_identity, _todesk_cache_ts
    with _todesk_cache_lock:
        _todesk_cache = None
        _todesk_cache_identity = None
        _todesk_cache_ts = 0.0


_todesk_table_ready_keys = set()
_todesk_ddl_lock = threading.Lock()


def _todesk_conn_is_mysql(conn) -> bool:
    return type(conn).__name__ == "MysqlConnectionAdapter"


def ensure_todesk_current_table(conn) -> None:
    """确保 ToDesk 物化表存在（按数据源身份缓存；DDL 在写事务外执行）。

    单元测试常绕过 _ensure_initialized 直接调用 save_xqzg，此处在事务外幂等建表，
    避免依赖全局 _initialized 标志，也避免 MySQL 事务内 DDL 隐式提交。
    """
    key = _todesk_cache_key()
    with _todesk_ddl_lock:
        if key in _todesk_table_ready_keys:
            return
        ddl = (schema.to_mysql_ddl("device_todesk_current")
               if _todesk_conn_is_mysql(conn)
               else schema.to_sqlite_ddl("device_todesk_current", include_indexes=False))
        conn.execute(ddl)
        _todesk_table_ready_keys.add(key)


def _upsert_todesk_current_rows(conn, rows, now_str: str) -> None:
    """按「不早于当前来源分区的非空字段」规则批量 upsert 物化表（单批 <=500）。"""
    if not rows:
        return
    if _todesk_conn_is_mysql(conn):
        sql = (
            "INSERT INTO device_todesk_current "
            "(device_code, todesk_id, todesk_status, todesk_action, source_file_path, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE "
            "todesk_id=IF(VALUES(source_file_path) >= device_todesk_current.source_file_path "
            "AND VALUES(todesk_id) <> '', VALUES(todesk_id), device_todesk_current.todesk_id), "
            "todesk_status=IF(VALUES(source_file_path) >= device_todesk_current.source_file_path "
            "AND VALUES(todesk_status) <> '', VALUES(todesk_status), device_todesk_current.todesk_status), "
            "todesk_action=IF(VALUES(source_file_path) >= device_todesk_current.source_file_path "
            "AND VALUES(todesk_action) <> '', VALUES(todesk_action), device_todesk_current.todesk_action), "
            "source_file_path=IF(VALUES(source_file_path) > device_todesk_current.source_file_path, "
            "VALUES(source_file_path), device_todesk_current.source_file_path), "
            "updated_at=VALUES(updated_at)"
        )
    else:
        sql = (
            "INSERT INTO device_todesk_current "
            "(device_code, todesk_id, todesk_status, todesk_action, source_file_path, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(device_code) DO UPDATE SET "
            "todesk_id=CASE WHEN excluded.source_file_path >= device_todesk_current.source_file_path "
            "AND excluded.todesk_id <> '' THEN excluded.todesk_id ELSE device_todesk_current.todesk_id END, "
            "todesk_status=CASE WHEN excluded.source_file_path >= device_todesk_current.source_file_path "
            "AND excluded.todesk_status <> '' THEN excluded.todesk_status ELSE device_todesk_current.todesk_status END, "
            "todesk_action=CASE WHEN excluded.source_file_path >= device_todesk_current.source_file_path "
            "AND excluded.todesk_action <> '' THEN excluded.todesk_action ELSE device_todesk_current.todesk_action END, "
            "source_file_path=CASE WHEN excluded.source_file_path > device_todesk_current.source_file_path "
            "THEN excluded.source_file_path ELSE device_todesk_current.source_file_path END, "
            "updated_at=excluded.updated_at"
        )
    rows = list(rows)
    for i in range(0, len(rows), 500):
        chunk = [(r[0], r[1], r[2], r[3], r[4], now_str) for r in rows[i:i + 500]]
        conn.executemany(sql, chunk)


def _sync_todesk_current_from_entries(conn, entries, file_path: str, now_str: str) -> None:
    """同事务增量维护：合并同分区本批同设备多条记录后写物化表（不 commit）。"""
    agg = {}
    for code, tid, tst, tact in entries or ():
        key = str(code or "").strip()
        # 占位码 TUIDANSHEBEI/退单 一天挂几十台不同设备，不能当唯一键聚合 ToDesk 号
        if not device_keys.is_unique_device_code(key):
            continue
        rec = agg.setdefault(key, {"todesk_id": "", "todesk_status": "", "todesk_action": ""})
        for field, val in (("todesk_id", tid), ("todesk_status", tst), ("todesk_action", tact)):
            s = str(val or "")
            if s:
                rec[field] = s
    if not agg:
        return
    fp = str(file_path or "")
    rows = [(k, v["todesk_id"], v["todesk_status"], v["todesk_action"], fp)
            for k, v in agg.items()]
    _upsert_todesk_current_rows(conn, rows, now_str)


def backfill_todesk_current(conn=None, rebuild: bool = True) -> int:
    """从 xqzg_status 历史快照全量重算物化表并事务内替换（返回设备数）。

    升序遍历分区并对非空字段覆盖，等价于旧缓存「file_path DESC 各字段首个非空」，
    补拉旧日期分区不会覆盖新分区的非空值。仅用于首次构建/离线核对重建。
    """
    conn = conn if conn is not None else _get_conn()
    ensure_todesk_current_table(conn)
    cur = conn.execute(
        "SELECT device_code, todesk_id, todesk_status, todesk_action, file_path "
        "FROM xqzg_status "
        "WHERE (todesk_id != '' OR todesk_status != '' OR todesk_action != '') "
        "ORDER BY file_path ASC, id ASC")
    acc = {}
    for code, tid, tst, tact, fp_val in cur.fetchall():
        key = str(code or "").strip()
        if not device_keys.is_unique_device_code(key):
            continue
        rec = acc.setdefault(key, {"todesk_id": "", "todesk_status": "",
                                   "todesk_action": "", "source_file_path": ""})
        for field, val in (("todesk_id", tid), ("todesk_status", tst), ("todesk_action", tact)):
            s = str(val or "")
            if s:
                rec[field] = s
        fp_s = str(fp_val or "")
        if fp_s > rec["source_file_path"]:
            rec["source_file_path"] = fp_s
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [(k, v["todesk_id"], v["todesk_status"], v["todesk_action"], v["source_file_path"])
            for k, v in acc.items()]
    with _batch_transaction(conn):
        if rebuild:
            conn.execute("DELETE FROM device_todesk_current")
        _upsert_todesk_current_rows(conn, rows, now_str)
    invalidate_todesk_cache()
    return len(rows)


def _get_todesk_cache(conn):
    """全量 ToDesk 映射：优先读物化小表（约千行），表未建/空时回退历史分区扫描。"""
    global _todesk_cache, _todesk_cache_identity, _todesk_cache_ts
    ident = _todesk_cache_key()
    now = time.monotonic()
    with _todesk_cache_lock:
        if (_todesk_cache is not None and _todesk_cache_identity == ident
                and now - _todesk_cache_ts < _TODESK_CACHE_TTL):
            return _todesk_cache
        data = {}
        mrows = []
        try:
            mrows = conn.execute(
                "SELECT device_code, todesk_id, todesk_status, todesk_action "
                "FROM device_todesk_current").fetchall()
        except Exception:
            mrows = []
        if mrows:
            for code, tid, tst, tact in mrows:
                key = str(code or "").strip()
                if device_keys.is_unique_device_code(key):
                    data[key] = {"todesk_id": str(tid or ""),
                                 "todesk_status": str(tst or ""),
                                 "todesk_action": str(tact or "")}
        else:
            # 兼容未建物化表或尚未回填的环境：沿用历史分区倒序归并
            try:
                cur = conn.execute(
                    "SELECT device_code, todesk_id, todesk_status, todesk_action "
                    "FROM xqzg_status "
                    "WHERE (todesk_id != '' OR todesk_status != '' OR todesk_action != '') "
                    "ORDER BY file_path DESC")
                for code, tid, tst, tact in cur.fetchall():
                    key = str(code or "").strip()
                    if not device_keys.is_unique_device_code(key):
                        continue
                    rec = data.setdefault(key, {"todesk_id": "", "todesk_status": "",
                                               "todesk_action": ""})
                    if not rec["todesk_id"] and tid:
                        rec["todesk_id"] = str(tid)
                    if not rec["todesk_status"] and tst:
                        rec["todesk_status"] = str(tst)
                    if not rec["todesk_action"] and tact:
                        rec["todesk_action"] = str(tact)
            except Exception:
                data = {}
        _todesk_cache = data
        _todesk_cache_identity = ident
        _todesk_cache_ts = now
        return data


def get_todesk_ids(codes) -> dict:
    """按设备编码取最新非空 ToDesk 号与开关状态（走全量缓存，无逐页 SQL）。"""
    keys = [str(c or "").strip() for c in codes]
    keys = [k for k in keys if k]
    if not keys:
        # 空结果页不要为了富集去建一次全量映射；L3 需要时会自行触发
        return {}
    cache = _get_todesk_cache(_get_conn())
    result = {}
    seen = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        rec = cache.get(key)
        if rec:
            result[key] = dict(rec)
    return result


# ==================== 版本号筛选 ====================
# deviceVersion 形如 200072-20063-100836，首段是主版本号。运维要按「低于
# 某个版本」批量找未升级设备，子串匹配做不到大小比较，故单列一套条件。

# 合法比较口径：contains 走子串，其余按主版本号数值比较
_VERSION_OPS = frozenset({"contains", "lt", "le", "gt", "ge", "eq", "ne", "between"})
_VERSION_CMP = {"lt": "<", "le": "<=", "gt": ">", "ge": ">=", "eq": "="}

# 文本自带运算符时覆盖下拉选择；长运算符必须排在短的前面，否则 <= 被 < 截断
_VERSION_PREFIX = (("<=", "le"), (">=", "ge"), ("!=", "ne"), ("<>", "ne"),
                   ("<", "lt"), (">", "gt"), ("=", "eq"))

# 全角归一：中文输入法下 ＜ ＞ ≤ ≥ 与全角数字很常见，不归一会判成非法输入
_VERSION_FULLWIDTH = str.maketrans({
    "＜": "<", "＞": ">", "＝": "=", "！": "!", "≤": "<=", "≥": ">=",
    "～": "~", "，": ",",
    **{chr(0xFF10 + i): str(i) for i in range(10)},
})

# 区间分隔符不含 '-'：版本号自身就用 '-' 分段，用它会和版本前缀写法混淆
_VERSION_RANGE_SEP = re.compile(r"\s*(?:~|\.\.|,)\s*")


def _version_int(text: str) -> int:
    """版本号数值段解析：只认 ASCII 数字，非法输入抛 ValueError

    不做「取前导数字」的宽容处理：用户把整段 200072-20063 填进数值条件时
    应当报错，而不是被静默截成 200072 让人以为按完整版本比过了。
    """
    s = str(text or "").strip()
    if not (s.isascii() and s.isdigit()):
        raise ValueError(f"版本号条件「{s}」不是数字，请写成 200072 这样的主版本号")
    n = int(s)
    # SQLite INTEGER 只有 8 字节：超界整数在参数绑定时抛 OverflowError，
    # 不是 ValueError，会绕过查询层「非法输入按不筛选处理」的兜底
    if n > 2**63 - 1:
        raise ValueError(f"版本号条件「{s}」超出范围，请写成 200072 这样的主版本号")
    return n


def parse_version_filter(text: str, mode: str = "contains"):
    """版本号筛选文本 → (op, values)；空输入返回 None，非法输入抛 ValueError

    values 在 contains 下是原始字符串，其余是整数列表（between 已升序）。
    文本里显式写运算符（<200072 / >=200078 / !=200072）时覆盖 mode，熟练
    用户不必先切下拉；区间写作 200070~200078 或 200070..200078。
    """
    raw = str(text or "").strip().translate(_VERSION_FULLWIDTH)
    if not raw:
        return None
    op = mode if mode in _VERSION_OPS else "contains"
    for prefix, prefix_op in _VERSION_PREFIX:
        if raw.startswith(prefix):
            op, raw = prefix_op, raw[len(prefix):].strip()
            break
    if op == "contains":
        if not raw:
            raise ValueError("请输入版本号，如 200072")
        return "contains", [raw]
    if op == "between":
        parts = [p for p in _VERSION_RANGE_SEP.split(raw) if p]
        if len(parts) != 2:
            raise ValueError("区间请写成 200070~200078（两个主版本号）")
        return "between", sorted(_version_int(p) for p in parts)
    return op, [_version_int(raw)]


def build_version_cond(text: str, mode: str = "contains", invert: bool = False):
    """版本号筛选 → (SQL 片段, 参数)；空输入返回 None，非法输入抛 ValueError

    数值统一 CAST 成 DECIMAL：MySQL 与 SQLite 都认这个类型名，也都取字符串
    的前导数字（200072-20063-100836 → 200072）。不按后端分叉是刻意的——
    MySQL 闪断时 _get_conn 会回退 SQLite，只看配置选方言必然踩空。
    invert 取反整个条件（含「有固件版本」前提），即「其余全部球桌」。
    """
    parsed = parse_version_filter(text, mode)
    if parsed is None:
        return None
    op, values = parsed
    if op == "ne":
        # 「!=」等价于「等于 + 反选」，与工具栏反选开关叠加时按异或抵消
        op, invert = "eq", not invert
    if op == "contains":
        cond, params = "IFNULL(deviceVersion, '') LIKE ?", [f"%{values[0]}%"]
    else:
        # IFNULL 不能省：NULL 参与比较得 NULL，NOT NULL 仍是 NULL，反选时
        # 未上报版本（NULL）的行会两边都不出现，凭空消失
        num = "CAST(IFNULL(deviceVersion, '') AS DECIMAL)"
        if op == "between":
            cmp_sql, cmp_params = f"{num} BETWEEN ? AND ?", list(values)
        else:
            cmp_sql, cmp_params = f"{num} {_VERSION_CMP[op]} ?", [values[0]]
        # 「有固件版本」前提 = >0 且 '-' 分段：>0 兜掉空串与非数字（CAST 后
        # 为 0）；固件版本恒为分段形态（200072-20063-100836），123456 这类
        # 人工 placeholder 无分段，不挡住会被「低于 200072」当成低版本带出。
        # 前提放在正向条件内部，invert 取反整体，正反向仍不重不漏
        cond = f"({num} > 0 AND IFNULL(deviceVersion, '') LIKE ? AND {cmp_sql})"
        params = ["%-%", *cmp_params]
    return (f"NOT ({cond})" if invert else cond), params


def _search_todesk_codes(conn, norm_kw: str, limit: int = 300) -> list:
    """按去空格 ToDesk 号反查设备编码（第三级兜底，内存匹配零 SQL）。

    ToDesk 号权威来源是 xqzg_status，生产库有约 190 台设备的号只写在那里、
    备注没有；漏掉这一步这些设备仍会「看得见却搜不到」。映射由富集缓存提供，
    旧库缺表时缓存为空，返回空列表而不是把正常查询打断。
    """
    cache = _get_todesk_cache(conn)
    hits = []
    for code, rec in cache.items():
        tid = normalize_search_text(rec.get("todesk_id", ""))
        if tid and norm_kw in tid:
            hits.append(code)
            if len(hits) >= limit:
                break
    return hits


def query_page(page_no: int, page_size: int, keyword: str = "",
               include_test: bool = True, include_manual: bool = True,
               include_tuidan: bool = True,
               online_status: str = "", version_kw: str = "",
               version_mode: str = "contains",
               version_invert: bool = False,
               order_by: str = "", desc: bool = False, *,
               unpaged: bool = False) -> tuple:
    """本地分页查询，支持全字段模糊搜索与跨页排序

    Args:
        include_test: 是否包含内部测试球房（TEST_ROOM_NAMES）；False 时排除（面板默认）
        include_manual: 是否包含手动版本设备（tableType='2'）；False 时排除（面板默认）
        include_tuidan: 是否包含退单设备（status=2）；False 时排除（面板默认）
        online_status: 在线状态精确筛选（运行中/空闲/下线）；空串不筛选
        version_kw: 版本号条件文本（见 parse_version_filter）；空串不筛选
        version_mode: 版本比较口径（contains/lt/le/gt/ge/eq/between）
        version_invert: 反选，取反版本条件（显示不满足条件的球桌）
        order_by: 排序字段（TABLE_SORTABLE_COLUMNS 白名单）；空/非法按 id DESC；
            name 按桌号自然序（数字段按数值比较，非字典序）
        desc: 是否降序；并列值恒补 id DESC 保证跨页顺序稳定

    Returns:
        (total, rows)  rows 为 list[dict]

    关键词搜索把 L1 原文（FTS/8 列 LIKE）与 L2 归一化列值合并进同一条
    SQL，原文命中不再掩盖只有归一化后才命中的设备；L3 跨表 ToDesk 号
    反查仍是零命中兜底（纯数字长号才触发）。

    口径说明：COUNT 与分页 SELECT 是两条独立语句，MySQL autocommit 下
    与 save_all 整表替换并发时 total/rows 可能跨新旧快照；同步完成回调
    会重置页码重查，界面最终一致，不为此刻意包读事务。

    unpaged=True 为导出专用全量通道：不带 LIMIT/OFFSET、绕过页大小
    clamp（分页口径夹 1..500，导出借分页参数拉全量会被截成 500 行）。
    """
    if not unpaged:
        page_no, page_size = clamp_page(page_no, page_size)
    conn = _get_conn()
    conds = []
    params = []
    if online_status:
        # 在线状态是接口中文文案（onlineStatusName），等值精确匹配
        conds.append("onlineStatusName = ?")
        params.append(online_status)
    if version_kw:
        try:
            ver = build_version_cond(version_kw, version_mode, version_invert)
        except ValueError:
            # 非法输入按不筛选处理：UI 侧负责提示，查询层不能因此抛错清空列表
            ver = None
        if ver:
            conds.append(ver[0])
            params.extend(ver[1])
    if not include_test:
        cond, cond_params = _test_room_exclude_cond()
        conds.append(cond)
        params.extend(cond_params)
    if not include_manual:
        cond, cond_params = _manual_exclude_cond()
        conds.append(cond)
        params.extend(cond_params)
    if not include_tuidan:
        # 退单设备（status=2）默认排除；IFNULL 兜底 NULL/空串（非退单正常展示）
        conds.append("IFNULL(status, '') != ?")
        params.append(TUIDAN_STATUS)
    kw = keyword.strip()
    norm_kw = normalize_search_text(kw)

    derived_sort = order_by if order_by in _TABLE_DERIVED_SORT_FIELDS else ""
    # 桌号列走 Python 自然排序：SQL 字典序会把 05/111 排到 2/12 前面
    natural_sort = order_by == "name"
    order_sql = _build_table_order_clause(order_by, desc)

    def _derived_key():
        """派生排序列的取值函数：取数口径与返回富集完全一致"""
        if derived_sort == "todesk_id":
            try:
                cache = _get_todesk_cache(conn)
            except Exception:
                cache = {}

            def _key(row):
                rec = cache.get(str(row.get("code") or "").strip()) or {}
                return str(rec.get("todesk_id") or "")
            return _key
        return lambda row: str(parse_sunflower_id(row.get("remark") or ""))

    def _run(kw_cond, kw_params):
        """同一套筛选条件下替换关键词条件，重跑 COUNT 与分页 SELECT。"""
        all_conds = conds + ([kw_cond] if kw_cond else [])
        all_params = params + list(kw_params)
        where = (" WHERE " + " AND ".join(all_conds)) if all_conds else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM billiard_tables{where}", all_params).fetchone()[0]
        if total == 0:
            # COUNT 已判空就别再跑分页 SELECT；合并搜索未命中只付一条
            # COUNT，L3 兜底命中才再付一轮 COUNT+SELECT。
            return 0, []
        if derived_sort or natural_sort:
            # 派生列不在主表、桌号需自然序：取全部命中轻量行，Python 稳定
            # 排序（初序 id DESC 即并列键）再切片分页，跨页顺序仍全局一致。
            # 仅点击 ToDesk/向日葵/桌号 列时走此路，不影响默认与其他直列。
            cursor = conn.execute(
                f"SELECT id, name, roomName, onlineStatusName, remark, cameraPassExt, snk_code, code, "
                f"deviceVersion, status FROM billiard_tables{where} ORDER BY id DESC",
                all_params)
            cols = [d[0] for d in cursor.description]
            all_rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
            key = (_derived_key() if derived_sort
                   else lambda row: natural_sort_key(row.get("name")))
            all_rows.sort(key=key, reverse=bool(desc))
            if unpaged:
                return total, all_rows
            offset = (page_no - 1) * page_size
            return total, all_rows[offset:offset + page_size]
        select = (
            f"SELECT id, name, roomName, onlineStatusName, remark, cameraPassExt, snk_code, code, "
            f"deviceVersion, status "
            f"FROM billiard_tables{where}{order_sql}")
        if unpaged:
            cursor = conn.execute(select, all_params)
        else:
            offset = (page_no - 1) * page_size
            cursor = conn.execute(
                select + " LIMIT ? OFFSET ?", all_params + [page_size, offset])
        cols = [d[0] for d in cursor.description]
        return total, [dict(zip(cols, r)) for r in cursor.fetchall()]

    # L1+L2 合并进同一条 SQL：L1 原文 FTS/8 列 LIKE，L2 归一化列值
    # （修带空格设备号）。归一化作用在列值侧——即使关键词本身无空白，
    # 原文命中也会掩盖只有归一化后才命中的设备（同号一台备注带空格、
    # 一台不带），故关键词非空就把两段条件 OR 齐。仍只付 COUNT+SELECT
    # 两条 SQL，代价是 WHERE 里多一段归一化扫描（生产 1409 行约 20ms）。
    if kw:
        fts = _fts_cond("tables_fts", kw)
        if fts:
            fast_cond, fast_params = fts[0], fts[1]
        else:
            like = f"%{escape_like_keyword(kw)}%"
            fast_cond = "(" + " OR ".join(
                f"{f} LIKE ? ESCAPE '!'" for f in SEARCH_FIELDS) + ")"
            fast_params = [like] * len(SEARCH_FIELDS)
        if norm_kw:
            norm_like = f"%{escape_like_keyword(norm_kw)}%"
            norm_cond = "(" + " OR ".join(
                f"{_norm_col_sql(f)} LIKE ? ESCAPE '!'" for f in SEARCH_FIELDS) + ")"
            fast_cond = f"({fast_cond} OR {norm_cond})"
            fast_params = fast_params + [norm_like] * len(SEARCH_FIELDS)
    else:
        fast_cond, fast_params = "", []
    total, rows = _run(fast_cond, fast_params)

    # L3：ToDesk 号只存在于 xqzg_status 的设备兜底。纯数字长号才触发，
    # 普通 miss 不会去扫 7 万行状态表；命中编码回主表按同一套筛选重跑。
    if kw and total == 0 and len(norm_kw) >= 6 and norm_kw.isdigit():
        codes = _search_todesk_codes(conn, norm_kw)
        if codes:
            ph = ",".join("?" * len(codes))
            total, rows = _run(f"code IN ({ph})", codes)
    # ToDesk 号/开启状态富集：billiard_tables.code ↔ xqzg_status.device_code
    # 关联，取最新分区非空值（异常兜底空值，xqzg 数据缺失不影响球桌管理）
    try:
        todesk_map = get_todesk_ids([r.get("code") for r in rows])
    except Exception:
        todesk_map = {}
    for r in rows:
        rec = todesk_map.get(str(r.get("code") or "").strip(), {})
        r["todesk_id"] = rec.get("todesk_id", "")
        # 显示口径与 xqzg 网页端一致（2026-09-21 网页 JS 逆向确认）：
        # todesk_action=服务端记录的最后一次指令值（20=开 80=关，下发即
        # 记录不依赖设备上报）；todesk_status 依赖设备上报且关闭不上报
        # （恒停 true）仅作无 action 时的兜底
        action = str(rec.get("todesk_action") or "")
        if action == "20":
            r["todesk_status"] = "1"
        elif action == "80":
            r["todesk_status"] = "0"
        else:
            r["todesk_status"] = rec.get("todesk_status", "")
        # 向日葵号：仅存于 remark 文本，查询时直接解析（无 API 字段/落库）
        r["sunflower_id"] = parse_sunflower_id(r.get("remark") or "")
    return total, rows


def query_tables_by_room(room_kw: str, limit: int = 30) -> list:
    """按球房名模糊查询球桌列表（售后面板：球房带出桌号）

    与 query_page 的全字段搜索不同：只匹配 roomName，排除内部测试球房
    （TEST_ROOM_NAMES）与手动版本设备（tableType='2'），结果按桌号自然
    升序（2-v4 < 05-3 < 12-29），返回 list[dict]（name/roomName/snk_code/city）。
    """
    kw = str(room_kw or "").strip()
    if not kw:
        return []
    conn = _get_conn()
    like = f"%{escape_like_keyword(kw)}%"
    test_cond, test_params = _test_room_exclude_cond()
    manual_cond, manual_params = _manual_exclude_cond()
    conds = [test_cond, manual_cond, "roomName LIKE ? ESCAPE '!'"]
    params = [*test_params, *manual_params, like]
    cursor = conn.execute(
        f"SELECT id, name, roomName, snk_code, city FROM billiard_tables"
        f" WHERE {' AND '.join(conds)} ORDER BY id DESC",
        params)
    cols = [d[0] for d in cursor.description]
    rows = [dict(zip(cols, r)) for r in cursor.fetchall()]
    # 自然序须全量命中再排：SQL LIMIT 会先按字典序截断，真正的最小桌号
    # 可能被截掉；候选集是球房关键词命中，量级小，全取成本可忽略。
    # 初序 id DESC 与球桌管理一致，等键（05-3/5-3）并列口径统一
    rows.sort(key=lambda r: natural_sort_key(r.get("name")))
    return rows[:limit]


def insert_one(record: dict) -> int:
    """手动插入单条记录（API 失效时的兜底入口），返回新记录 id

    record 中显式传入的 snk_code（手动写入）优先；未提供时回退
    从 remark 自动解析。
    """
    conn = _get_conn()
    remark = str(record.get("remark") or "")
    snk = str(record.get("snk_code") or "").strip() or parse_snk_code(remark)
    cur = conn.execute(
        "INSERT INTO billiard_tables "
        "(name, roomName, onlineStatusName, remark, cameraPassExt, snk_code, code, city) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(record.get("name") or ""),
            str(record.get("roomName") or ""),
            str(record.get("onlineStatusName") or ""),
            remark,
            str(record.get("cameraPassExt") or ""),
            snk,
            str(record.get("code") or ""),
            parse_city(record),
        ))
    conn.commit()
    return cur.lastrowid


def update_snk_by_name(name: str, snk_code: str) -> int:
    """按球桌号手动写入/修改 snk 标识（TRIM 匹配），返回受影响行数

    snk_code 传空串表示清空。与 save_all 的保护逻辑配合：remark 无 snk
    时手动值在后续同步中会被保留。
    """
    name = str(name or "").strip()
    if not name:
        return 0
    conn = _get_conn()
    cur = conn.execute(
        "UPDATE billiard_tables SET snk_code = ? WHERE TRIM(name) = ?",
        (str(snk_code or "").strip(), name))
    conn.commit()
    return cur.rowcount


def update_snk_by_id(table_id: int, snk_code: str) -> int:
    """按球桌主表行 id 精确更新 snk_code（避免同球房重名桌号被批量误改）。

    table_id <= 0 返回 0；snk_code 传空串表示清空。返回受影响行数（0 或 1）。
    """
    tid = int(table_id or 0)
    if tid <= 0:
        return 0
    conn = _get_conn()
    cur = conn.execute(
        "UPDATE billiard_tables SET snk_code = ? WHERE id = ?",
        (str(snk_code or "").strip(), tid))
    conn.commit()
    return cur.rowcount


def get_snk_by_name(name: str) -> str:
    """按球桌号查 snk 标识（设备状态页 table_id ↔ 球桌管理 name 关联）

    未匹配或该球桌 remark 无 snk 时返回空串。
    """
    name = str(name or "").strip()
    if not name:
        return ""
    conn = _get_conn()
    row = conn.execute(
        "SELECT snk_code FROM billiard_tables WHERE TRIM(name) = ? LIMIT 1",
        (name,)).fetchone()
    return str(row[0] or "") if row else ""


def get_table_name_by_snk(snk: str) -> str:
    """按 snk 标识反查球桌号（隧道面板「关联球桌」展示用）

    未匹配时返回空串。
    """
    snk = str(snk or "").strip()
    if not snk:
        return ""
    conn = _get_conn()
    row = conn.execute(
        "SELECT name FROM billiard_tables "
        "WHERE TRIM(snk_code) = ? COLLATE NOCASE LIMIT 1",
        (snk,)).fetchone()
    return str(row[0] or "").strip() if row else ""


def get_table_info_by_snk_or_host(snk: str = "", host_hint: str = "") -> dict:
    """按 snk 或 host 反查球桌信息（取证报告「关联球桌」用）

    匹配优先级：snk_code 精确（COLLATE NOCASE）→ remark LIKE %snk% →
    remark LIKE %host_hint%（会话别名不一定带 snk，连接 IP 是最后线索）。

    Returns:
        {"name","roomName","onlineStatusName","snk_code","remark"}；
        未找到返回空 dict。
    """
    conn = _get_conn()
    sql = ("SELECT name, roomName, onlineStatusName, snk_code, remark "
           "FROM billiard_tables WHERE ")
    row = None
    snk = str(snk or "").strip()
    host = str(host_hint or "").strip()
    if snk:
        row = conn.execute(
            sql + "snk_code = ? COLLATE NOCASE LIMIT 1", (snk,)).fetchone()
        if row is None:
            row = conn.execute(
                sql + "remark LIKE ? LIMIT 1", (f"%{snk}%",)).fetchone()
    if row is None and host:
        row = conn.execute(
            sql + "remark LIKE ? LIMIT 1", (f"%{host}%",)).fetchone()
    if row is None:
        return {}
    return dict(zip(("name", "roomName", "onlineStatusName",
                     "snk_code", "remark"), row))


# ==================== 健康度异常告警（设备健康度管理页） ====================

# 阈值（基准 4000）：4000 是接口默认值视为空值不算异常；
# 4000~5000 健康度异常；>5000 严重异常；>40 万为脏数据直接排除
HEALTH_WARN = 4000.0
HEALTH_SEVERE = 5000.0
HEALTH_INVALID_MAX = 400000.0
# 已处理后数据源未刷新的宽限期（小时）：网站接口每小时才刷新一次，
# 处理后 48 小时内 health 与处理时一致仍视为「等待刷新」不展示；
# 超过 48 小时仍一致则重新展示（stale，带 * 标记由 UI 黄色高亮）
HEALTH_STALE_HOURS = 48

_CREATE_HEALTH_ALERT_SQL = schema.to_sqlite_ddl("health_alerts")


def _filter_alert_items(rows) -> list:
    """过滤出有效告警条目，返回
    [(name, roomName, onlineStatusName, health, device_code), ...]

    device_code 取球桌数据的 code 字段（xqzg update_health 接口入参），
    「已处理」时按此码调接口将服务端健康度重置为 4000。

    排除规则（与同步语义一致）：
    - name 为空或 health 无法解析为数字；
    - health <= 4000：正常或接口默认值（4000 视为空值）；
    - health > 40万：脏数据（异常数字）；
    - roomName 属内部测试球房（TEST_ROOM_NAMES）：同球桌管理页筛选口径；
    - status='2'（退单）：设备已回收，必然下线停报、health 冻结旧值，
      告警是纯噪音（2026-12-21 用户实报 56-31/55-S1 等 9 台）。

    同名设备多次出现时以最后一条为准（与旧逐行实现「先 INSERT 再
    UPDATE」的最终落库结果一致）。
    """
    items = {}
    for item in rows or []:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            h = float(item.get("health") or 0)
        except (TypeError, ValueError):
            continue
        # 排除：默认值/正常（<=4000）与脏数据（>40万）
        if h <= HEALTH_WARN or h > HEALTH_INVALID_MAX:
            continue
        if str(item.get("roomName") or "").strip() in TEST_ROOM_NAMES:
            continue
        # 接口 status 回 int（0/2），转 str 与 TUIDAN_STATUS 同口径比较
        if str(item.get("status")
               if item.get("status") is not None else "") == TUIDAN_STATUS:
            continue
        items[name] = (
            name,
            str(item.get("roomName") or ""),
            str(item.get("onlineStatusName") or ""),
            h,
            str(item.get("code") or "").strip(),
        )
    return list(items.values())


def sync_health_alerts(rows: list) -> int:
    """按最新拉取的球桌数据同步健康度告警表，返回当前应展示条数

    规则（基准 4000）：
    - health <= 4000：正常或接口默认值（4000 视为空值），不展示；
    - health > 40万：脏数据（异常数字），直接排除不展示；
    - roomName 属内部测试球房（TEST_ROOM_NAMES）：排除（与球桌管理页口径一致）；
    - status='2'（退单设备）：排除（与球桌管理页退单筛选同口径），
      已入库的退单告警随本轮 NOT IN 清理删除；
    - 4000 < health：写入/更新记录；已标记处理（resolved_health 非空）时：
        health 与处理时一致 → 保持已处理不展示；
        health 变化但仍异常 → 清除已处理标记重新展示；
    - 接口中消失的设备一并清理。

    MySQL 多用户模式：ON DUPLICATE KEY UPDATE 原子 upsert，他人已提交的
    处理标记（resolved_health）在同步时会被读到并保留；SQLite 单机模式
    一次取回全部已处理标记后在 Python 侧分支，再 executemany 批量写入
    （无逐行 SELECT 的 N+1 往返）。
    """
    conn = _get_conn()
    now_dt = datetime.now()
    now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    stale_cutoff = (now_dt - timedelta(hours=HEALTH_STALE_HOURS)).strftime(
        "%Y-%m-%d %H:%M:%S")
    if backend.is_mysql_test_mode():
        return _sync_health_alerts_mysql(conn, rows, now, stale_cutoff)
    items = _filter_alert_items(rows)
    seen = {t[0] for t in items}
    # 一次取回全部现有记录的已处理标记（roomName 等基础字段本轮必被覆盖，
    # 无需读旧值），Python 侧判断分支，替代旧实现的逐行 SELECT（N+1）
    existing = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT name, resolved_health FROM health_alerts").fetchall()
    }
    inserts, updates_keep, updates_clear = [], [], []
    for name, room, status, h, code in items:
        if name not in existing:
            inserts.append((name, room, status, h, code, now))
            continue
        resolved = existing[name]
        if resolved is not None and abs(h - float(resolved)) > 1e-9:
            # 已处理但 health 变化：仍异常 → 清除标记重新展示
            # （默认值/脏数据已在过滤阶段排除）
            updates_clear.append((room, status, h, code, now, name))
        else:
            # 未处理 / 已处理且 health 未变：只刷新基础字段，
            # resolved_health 保持原值（NULL 或处理时快照）
            updates_keep.append((room, status, h, code, now, name))
    if inserts:
        conn.executemany(
            "INSERT INTO health_alerts "
            "(name, roomName, onlineStatusName, health, device_code, "
            "resolved_health, updated_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, ?)", inserts)
    if updates_keep:
        conn.executemany(
            "UPDATE health_alerts SET roomName=?, onlineStatusName=?, "
            "health=?, device_code=?, updated_at=? WHERE name=?", updates_keep)
    if updates_clear:
        conn.executemany(
            "UPDATE health_alerts SET roomName=?, onlineStatusName=?, "
            "health=?, device_code=?, resolved_health=NULL, resolved_at=NULL, "
            "updated_at=? WHERE name=?",
            updates_clear)
    if seen:
        # seen 为空说明本轮没有有效告警，跳过 DELETE——否则 NOT IN () 拼出
        # 非法 SQL，而且也不该把历史告警一次清空
        conn.execute(
            f"DELETE FROM health_alerts WHERE name NOT IN "
            f"({','.join('?' * len(seen))})", tuple(seen))
    conn.commit()
    return conn.execute(
        "SELECT COUNT(*) FROM health_alerts WHERE resolved_health IS NULL "
        "OR (resolved_health = health AND resolved_at IS NOT NULL "
        "AND resolved_at != '' AND resolved_at <= ?)", (stale_cutoff,)).fetchone()[0]


def _sync_health_alerts_mysql(conn, rows: list, now: str,
                              stale_cutoff: str) -> int:
    """MySQL 多用户同步：原子 upsert，保留他人已处理标记

    与 SQLite 逐行 SELECT+INSERT/UPDATE 不同，多用户并发写同一张表时
    先查后写会竞态（两端都查到无记录同时 INSERT → 主键冲突报错），
    改用单条 ON DUPLICATE KEY UPDATE 原子完成：
    - 新设备：插入，resolved_health 为 NULL（未处理）；
    - 已存在未处理：刷新基础字段；
    - 已处理且 health 未变：保留 resolved_health/resolved_at
      （他人/自己的处理标记不丢）；
    - 已处理但 health 变化：两者置 NULL 重新展示。
    其他端已提交的标记在本端同步时自然可见，实现多端状态对齐。

    参数列表先收集、再一次 executemany 批量提交（旧实现逐行 execute，
    N 台设备 = N 次调用；批量后 Python 侧只有一轮循环）。
    """
    upsert_sql = (
        "INSERT INTO health_alerts "
        "(name, roomName, onlineStatusName, health, device_code, "
        "resolved_health, resolved_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, NULL, NULL, ?) "
        "ON DUPLICATE KEY UPDATE "
        "roomName = VALUES(roomName), "
        "onlineStatusName = VALUES(onlineStatusName), "
        "health = VALUES(health), "
        "device_code = VALUES(device_code), "
        # resolved_at 与 resolved_health 同条件同生命周期：health 未变则
        # 保留（stale 判定基准点不动），变化则一并清空；条件里引用的
        # resolved_health 在赋值前仍是旧值，先算 resolved_at 保证口径一致
        "resolved_at = IF(resolved_health IS NOT NULL AND "
        "ABS(VALUES(health) - resolved_health) < 0.000000001, "
        "resolved_at, NULL), "
        "resolved_health = IF(resolved_health IS NOT NULL AND "
        "ABS(VALUES(health) - resolved_health) < 0.000000001, "
        "resolved_health, NULL), "
        "updated_at = VALUES(updated_at)"
    )
    params = [(name, room, status, h, code, now)
              for name, room, status, h, code in _filter_alert_items(rows)]
    if params:
        conn.executemany(upsert_sql, params)
    seen = {p[0] for p in params}
    if seen:
        conn.execute(
            f"DELETE FROM health_alerts WHERE name NOT IN "
            f"({','.join('?' * len(seen))})", tuple(seen))
    conn.commit()
    return conn.execute(
        "SELECT COUNT(*) FROM health_alerts WHERE resolved_health IS NULL "
        "OR (resolved_health = health AND resolved_at IS NOT NULL "
        "AND resolved_at != '' AND resolved_at <= ?)", (stale_cutoff,)).fetchone()[0]


def query_health_alerts() -> list:
    """查询当前应展示的告警条目，按需求排序：

    ① 空闲且严重异常（health>5000）；② 健康度异常（4000<health<=5000）；
    ③ 其余严重异常；同级按 health 降序；stale 行排同级末尾。
    返回行含 device_code（xqzg update_health 入参，供「已处理」重置用）。

    展示范围（48 小时宽限期，基准点为标记时的 resolved_at）：
    - 未处理（resolved_health IS NULL）：正常展示；
    - 已处理且 health 与处理时一致且 resolved_at 超过宽限期：
      stale 重新展示（stale=1，UI 加 * 号并黄色高亮该行，
      提示数据源长时间未刷新）；
    - 已处理且宽限期内 health 未变：不展示（等待数据源刷新）。
    """
    conn = _get_conn()
    stale_cutoff = (datetime.now() - timedelta(
        hours=HEALTH_STALE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "SELECT name, roomName, onlineStatusName, health, device_code, "
        "resolved_at, "
        "CASE WHEN resolved_health IS NOT NULL THEN 1 ELSE 0 END AS stale "
        "FROM health_alerts "
        "WHERE resolved_health IS NULL "
        "   OR (resolved_health = health AND resolved_at IS NOT NULL "
        "       AND resolved_at != '' AND resolved_at <= ?) "
        "ORDER BY stale, "
        "CASE WHEN onlineStatusName='空闲' AND health > ? THEN 0 "
        "     WHEN health <= ? THEN 1 ELSE 2 END, "
        "health DESC",
        (stale_cutoff, HEALTH_SEVERE, HEALTH_SEVERE))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def mark_health_alerts_resolved(names: list) -> int:
    """标记告警为已处理：记录当时的 health 值与标记时间，返回受影响行数"""
    names = [str(n or "").strip() for n in (names or []) if str(n or "").strip()]
    if not names:
        return 0
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        f"UPDATE health_alerts SET resolved_health = health, "
        f"resolved_at = ? WHERE name IN "
        f"({','.join('?' * len(names))})",
        (now, *names))
    conn.commit()
    return cur.rowcount


def get_meta() -> tuple:
    """返回 (总条数, 最后同步时间字符串)，无数据时返回 (0, '')"""
    conn = _get_conn()
    total = conn.execute(
        "SELECT COUNT(*) FROM billiard_tables").fetchone()[0]
    row = conn.execute(
        "SELECT value FROM sync_meta WHERE key='last_sync'").fetchone()
    return total, (row[0] if row else "")


# ==================== 接口1 xqzg_status 表操作 ====================

# 写入前列探测：旧库（尤其 MySQL 远程表）可能缺文件列，缺列时先报错而不是
# DELETE 成功后 INSERT 失败把整表数据清空（MySQL autocommit 下无法回滚）
def _probe_status_ext_cols(conn, table: str):
    try:
        conn.execute(f"SELECT normal_files FROM {table} LIMIT 1")
    except Exception as e:
        raise RuntimeError(
            f"{table} 表缺少扩展列 normal_files，自动迁移未生效，请升级数据库结构: {e}") from e


def parse_todesk_id(item: dict) -> str:
    """从 xqzg status 行提取 ToDesk 号（球桌管理 todesk 列数据源）

    优先级（2026-09-20 口径修正，admin-billiard 后台对齐）：
    1. todesk_id 字段（xqzg 接口上报，如 "897832375"，权威来源）；
    2. remark 中 ToDesk 自己的号：「ToDesk:549 211 574」直接跟号，或
       「ToDesk:\\n设备代码:942 598 500（...）」的设备代码；
    ⚠️ 「我的识别码:xxx」「向日葵:xxx」是向日葵的号，绝不匹配。
    返回去空格的纯数字串（与 todesk_id 字段格式一致）。
    """
    v = str(item.get("todesk_id") or "").strip()
    if v:
        return v
    remark = str(item.get("remark") or "")
    # ① ToDesk: 后直接跟号（可含空格，如 "ToDesk:295 534 145（...）"）
    m = re.search(r"todesk\s*[:：]\s*(\d[\d ]*)", remark, re.IGNORECASE)
    if m:
        return m.group(1).replace(" ", "")
    # ② ToDesk 块内的设备代码（"ToDesk:\n设备代码:734 741 984（...）"）
    m = re.search(r"设备代码\s*[:：]\s*(\d[\d ]*)", remark)
    if m:
        return m.group(1).replace(" ", "")
    return ""


def parse_sunflower_id(item) -> str:
    """从 remark 文本提取向日葵识别码（球桌管理「向日葵」列数据源）

    向日葵号只存在于 remark 文本（无 API 字段），三种写法
    （2026-09-20 口径，与 ToDesk 严格区分）：
    - 「向日葵识别码:448 240 371」（明确向日葵标记，优先）
    - 「向日葵：224 222 122」
    - 「我的识别码:263034244」（默认指向向日葵）
    返回去空格的纯数字串；无则空串。item 可传 dict（取 remark）或纯文本。
    """
    if isinstance(item, dict):
        remark = str(item.get("remark") or "")
    else:
        remark = str(item or "")
    for pat in (r"向日葵识别码\s*[:：]\s*(\d[\d ]*)",
                r"向日葵\s*[:：]\s*(\d[\d ]*)",
                r"我的识别码\s*[:：]\s*(\d[\d ]*)"):
        m = re.search(pat, remark)
        if m:
            return m.group(1).replace(" ", "")
    return ""


def _norm_todesk_status(v) -> str:
    """todesk_status 归一化：True→'1'，False→'0'，None/空→''（落库存储格式）"""
    if v is None or v == "":
        return ""
    return "1" if v in (True, 1, "1", "true", "True") else "0"


def update_todesk_status(device_code: str, todesk_status) -> int:
    """开关指令确认后回写到该设备最新分区行（返回受影响行数）

    显示口径以 todesk_action 为准（与网页端一致），故把确认状态映射回
    指令值（'1'→'20' / '0'→'80'）写入 todesk_action 列；query_page 富集
    按 file_path DESC 取值，只需更新最新分区一行即可让列表刷新着色；
    当日未同步过 xqzg 分区时找不到行返回 0（下次同步无损）。
    """
    status = _norm_todesk_status(todesk_status)
    code = str(device_code or "").strip()
    if not code or not status:
        return 0
    action = "20" if status == "1" else "80"
    conn = _get_conn()
    ensure_todesk_current_table(conn)

    row = conn.execute(
        "SELECT id, file_path FROM xqzg_status WHERE TRIM(device_code) = ? "
        "ORDER BY file_path DESC, id DESC LIMIT 1", (code,)).fetchone()
    if row is None:
        return 0
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _batch_transaction(conn):
        cur = conn.execute(
            "UPDATE xqzg_status SET todesk_action = ? WHERE id = ?", (action, row[0]))
        # 同事务同步物化表指令态 todesk_action（只写非空 action，不动上报态 todesk_status）
        _sync_todesk_current_from_entries(
            conn, [(code, "", "", action)], str(row[1] or ""), now_str)
    invalidate_todesk_cache()
    return cur.rowcount


def save_xqzg(rows: list, file_path: str = "") -> int:
    """按日期替换接口1数据（含扩展字段：状态/设备码/文件清单），返回写入条数

    接口1 与接口2 返回同套字段，除统计计数外还含 device_code / status /
    target_directory / 8 类文件清单，全部落库，保证两种数据源展示能力一致。
    接口1 API 支持 ?file_path=yyyy/MM/dd，按日期分区存储（与 kd_status 同策略）。

    Args:
        rows: API 返回的记录列表
        file_path: 日期路径，如 "2026/08/02"；仅替换该日期的数据
    """
    # fail fast：file_path 是 DELETE/INSERT 分区与 sync_meta 键的组成部分，
    # 非 yyyy/MM/dd 格式会写脏键/错分区造成数据错乱，入口直接拒绝
    if file_path and not re.fullmatch(r"\d{4}/\d{2}/\d{2}", file_path):
        raise ValueError(
            f"file_path 必须为 yyyy/MM/dd 格式（如 2026/08/02），收到: {file_path!r}")
    conn = _get_conn()
    ensure_todesk_current_table(conn)
    with _batch_transaction(conn):
        _probe_status_ext_cols(conn, "xqzg_status")
        # 只删除该日期的数据，保留其他日期
        conn.execute("DELETE FROM xqzg_status WHERE file_path = ?", (file_path,))
        all_fields = STATUS_FIELDS + KD_EXTRA_FIELDS
        # id + file_path + todesk_id + todesk_status + todesk_action + fields
        # （todesk 三列为 xqzg 专属：号=parse_todesk_id 解析，
        # 状态=_norm_todesk_status 归一化，action=服务端最后指令值原样存）
        placeholders = ", ".join(["?"] * (len(all_fields) + 5))
        col_names = ("id, file_path, todesk_id, todesk_status, todesk_action, "
                     + ", ".join(all_fields))
        # 获取当前最大 id，续接编号
        max_id = conn.execute("SELECT MAX(id) FROM xqzg_status").fetchone()[0] or 0
        data = []
        todesk_entries = []
        for idx, item in enumerate(rows, max_id + 1):
            tid_v = parse_todesk_id(item)
            tst_v = _norm_todesk_status(item.get("todesk_status"))
            tact_v = str(item.get("todesk_action") or "")
            row_vals = [idx, file_path, tid_v, tst_v, tact_v]
            todesk_entries.append((str(item.get("device_code") or "").strip(),
                                   tid_v, tst_v, tact_v))
            for f in STATUS_FIELDS:
                row_vals.append(str(item.get(f) if item.get(f) is not None else ""))
            for f in KD_EXTRA_FIELDS:
                val = item.get(f)
                if f in KD_FILE_FIELDS:
                    row_vals.append(json.dumps(val if isinstance(val, list) else [], ensure_ascii=False))
                else:
                    row_vals.append(str(val if val is not None else ""))
            data.append(tuple(row_vals))
        conn.executemany(
            f"INSERT OR REPLACE INTO xqzg_status ({col_names}) VALUES ({placeholders})", data)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 同步时间戳：双后端兼容 upsert，按日期分区避免固定键 1062
        meta_key = f"last_sync_xqzg_{file_path.replace('/', '')}" if file_path else "last_sync_xqzg"
        _upsert_sync_meta(conn, meta_key, now)
        # 销售转移回填（2026-10-11）：xqzg status/ 行的 sales_transfer 按
        # table_id ↔ 球桌号 合并进 billiard_tables（安装清单页数据源），
        # 随本事务一并提交
        _apply_sales_transfer(conn, rows)
        # ToDesk 物化表同事务维护：补拉旧分区非空值不会覆盖新来源分区
        _sync_todesk_current_from_entries(conn, todesk_entries, file_path, now)
    invalidate_todesk_cache()
    return len(data)


def _apply_sales_transfer(conn, rows: list) -> int:
    """按 xqzg status/ 行回填 billiard_tables.sales_transfer（无 commit，
    由调用方的事务管理；返回处理行数）

    匹配键：xqzg ``table_id`` ↔ billiard_tables ``name``（TRIM 后相等）。
    仅回填**非空**值——宁缺勿回退：浏览历史分区快照同步时，旧数据不会
    把新转移记录冲掉；撤销转移由下一次实时行（file_path=''）同步生效。
    """
    raw_data, desired = [], {}
    for item in rows or []:
        tid = str(item.get("table_id") or "").strip()
        val = str(item.get("sales_transfer") or "").strip()
        if tid and val:
            raw_data.append((val, tid))
            desired[tid] = val  # 同批多次提及同一桌号时按最后一次值收敛
    if not desired:
        return 0
    try:
        conn.execute("SELECT sales_transfer FROM billiard_tables LIMIT 0")
    except Exception as exc:
        # 只有“确实未建列”才保留旧兼容跳过；锁超时/断线/权限错误必须上抛回滚。
        msg = str(exc).lower()
        if "no such column" in msg or ("unknown column" in msg and "sales_transfer" in msg):
            return 0
        raise
    current = {str(n or "").strip(): str(v or "").strip() for n, v in conn.execute(
        "SELECT name, sales_transfer FROM billiard_tables")}
    # PyMySQL executemany 只合并 INSERT，不合并 UPDATE；先剔除未变化值减少网络往返。
    changes = [(val, tid) for tid, val in desired.items()
               if tid in current and current[tid] != val]
    if changes:
        conn.executemany(
            "UPDATE billiard_tables SET sales_transfer = ? "
            "WHERE TRIM(name) = ?", changes)
    # 返回值保持历史“本次有效非空输入条数”口径，供既有调用方兼容。
    return len(raw_data)


def update_sales_transfer_from_xqzg(rows: list) -> int:
    """独立回填入口：把 xqzg status/ 行的 sales_transfer 合并进
    billiard_tables（save_xqzg 已内置同款逻辑，本函数供测试与外部调用）"""
    conn = _get_conn()
    n = _apply_sales_transfer(conn, rows)
    conn.commit()
    return n


def query_xqzg_page(page_no: int, page_size: int, keyword: str = "",
                    file_path: str = "",
                    order_by: str = "", desc: bool = False,
                    include_files: bool = False, *, unpaged: bool = False) -> tuple:
    """接口1数据分页查询

    Args:
        file_path: 日期路径筛选，如 "2026/08/02"；为空则查全部日期
        order_by: 排序字段名（白名单校验）；为空按 id 排序
        desc: 是否降序
        include_files: 是否携带 8 类文件清单 JSON（列表页用默认轻量模式，
            详情按需走 get_xqzg_row_full 按 id 懒加载）
        unpaged: 导出专用全量通道（绕过页大小 clamp，见 _query_status_page）
    """
    return _query_status_page("xqzg_status", page_no, page_size, keyword,
                              order_by, desc, file_path=file_path,
                              include_files=include_files, unpaged=unpaged)


# ==================== 接口2 kd_status 表操作 ====================

def _kd_insert_values(item: dict, file_path: str) -> tuple:
    """生成不含本地行 id 的 KD 写入值（id 交由数据库自增）。"""
    code = device_keys.normalize_device_code(item.get("device_code"))
    vals = [file_path, device_keys.device_uid_for(code)]
    for f in STATUS_FIELDS:
        vals.append(str(item.get(f) if item.get(f) is not None else ""))
    for f in KD_EXTRA_FIELDS:
        val = item.get(f)
        if f == "device_code":
            vals.append(code)
        elif f in KD_FILE_FIELDS:
            vals.append(json.dumps(val if isinstance(val, list) else [], ensure_ascii=False))
        else:
            vals.append(str(val if val is not None else ""))
    return tuple(vals)


def save_kd(rows: list, file_path: str = "") -> int:
    """按日期替换接口2数据（整日正式快照可含 device_uid=NULL 的占位行）。"""
    conn = _get_conn()
    all_fields = STATUS_FIELDS + KD_EXTRA_FIELDS
    placeholders = ", ".join(["?"] * (len(all_fields) + 2))
    col_names = "file_path, device_uid, " + ", ".join(all_fields)
    data = [_kd_insert_values(item, file_path) for item in rows]
    with _batch_transaction(conn):
        _probe_status_ext_cols(conn, "kd_status")
        conn.execute("DELETE FROM kd_status WHERE file_path = ?", (file_path,))
        if data:
            conn.executemany(
                f"INSERT OR REPLACE INTO kd_status ({col_names}) VALUES ({placeholders})",
                data)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta_key = f"last_sync_kd_{file_path.replace('/', '')}"
        _upsert_sync_meta(conn, meta_key, now)
    prune_kd_history(_KD_KEEP_DAYS)
    return len(data)


def upsert_kd(rows: list, file_path: str = "") -> int:
    """按 (file_path, device_uid) 原子增量 upsert；占位/空设备码不参与局部更新。

    局部接口拉取可能含 TUIDANSHEBEI / 退单，这类值在同一天对应多台设备，
    绝不能拿来 UPDATE。返回实际处理的唯一设备记录条数；跳过数写日志可见。
    """
    conn = _get_conn()
    all_fields = STATUS_FIELDS + KD_EXTRA_FIELDS
    data, skipped = [], 0
    for item in rows or []:
        uid = device_keys.device_uid_for(item.get("device_code"))
        if uid is None:
            skipped += 1
            continue
        data.append(_kd_insert_values(item, file_path))
    if skipped:
        import logging
        logging.getLogger(__name__).warning(
            "upsert_kd 跳过 %d 条占位/空设备码局部记录，避免串改同分区其他设备", skipped)
    placeholders = ", ".join(["?"] * (len(all_fields) + 2))
    col_names = "file_path, device_uid, " + ", ".join(all_fields)
    update_sql = ", ".join(f"{f}=excluded.{f}" for f in all_fields)
    sql = (f"INSERT INTO kd_status ({col_names}) VALUES ({placeholders}) "
           f"ON CONFLICT(file_path, device_uid) DO UPDATE SET {update_sql}")
    with _batch_transaction(conn):
        if data:
            conn.executemany(sql, data)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        meta_key = f"last_sync_kd_{file_path.replace('/', '')}"
        _upsert_sync_meta(conn, meta_key, now)
    return len(data)


def prune_kd_history(keep_days: int = 60) -> int:
    """清理 kd_status 中超过保留天数的旧日期分区数据，返回删除条数

    kd 数据按日期分区（file_path 如 "2026/08/02"）每日快照，体积随天数线性增长。
    设备状态属“快照”性质，过期数据业务价值低，定期清理可将数据库体积封顶在
    keep_days 天内，避免无限膨胀。

    Args:
        keep_days: 保留最近多少天的数据（含今天），默认 60 天
    """
    conn = _get_conn()
    cutoff = (datetime.now() - timedelta(days=keep_days - 1)).strftime("%Y/%m/%d")
    cur = conn.execute(
        "DELETE FROM kd_status WHERE file_path != '' AND file_path < ?", (cutoff,))
    deleted = cur.rowcount
    if deleted:
        conn.commit()
    return deleted


def query_kd_page(page_no: int, page_size: int, keyword: str = "", file_path: str = "",
                  order_by: str = "", desc: bool = False, include_files: bool = False,
                  *, unpaged: bool = False) -> tuple:
    """接口2数据分页查询

    Args:
        file_path: 日期路径筛选，如 "2026/08/02"；为空则查全部日期
        order_by: 排序字段名（白名单校验）；为空按 id 排序
        desc: 是否降序
        include_files: 是否携带 8 类文件清单 JSON（列表页用默认轻量模式，
            详情按需走 get_kd_row_full 按 id 懒加载）
        unpaged: 导出专用全量通道（绕过页大小 clamp，不带 LIMIT/OFFSET）
    """
    if not unpaged:
        page_no, page_size = clamp_page(page_no, page_size)
    conn = _get_conn()
    all_fields = (("file_path",) + STATUS_FIELDS + KD_EXTRA_FIELDS if include_files
                  else _KD_LIGHT_FIELDS)
    conds = []
    params = []
    # 日期筛选
    if file_path:
        conds.append("file_path = ?")
        params.append(file_path)
    # 关键词搜索（优先 FTS5，短关键词/不可用回退多列 LIKE）
    kw = keyword.strip()
    if kw:
        fts = _fts_cond("kd_fts", kw)
        if fts:
            conds.append(fts[0])
            params.extend(fts[1])
        else:
            like = f"%{escape_like_keyword(kw)}%"
            search_fields = STATUS_FIELDS + ("device_code",)
            kw_cond = " OR ".join([f"{f} LIKE ? ESCAPE '!'" for f in search_fields])
            conds.append(f"({kw_cond})")
            params.extend([like] * len(search_fields))

    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    total = conn.execute(
        f"SELECT COUNT(*) FROM kd_status{where}", params).fetchone()[0]

    select_cols = "id, " + ", ".join(all_fields)
    order_sql = _build_order_clause(order_by, desc)
    select = f"SELECT {select_cols} FROM kd_status{where}{order_sql}"
    if unpaged:
        cursor = conn.execute(select, params)
    else:
        offset = (page_no - 1) * page_size
        cursor = conn.execute(
            select + " LIMIT ? OFFSET ?", params + [page_size, offset])
    cols = [d[0] for d in cursor.description]
    rows = []
    for r in cursor.fetchall():
        row_dict = dict(zip(cols, r))
        if include_files:
            # 反序列化文件列表字段（仅详情查询需要）
            for f in KD_FILE_FIELDS:
                try:
                    row_dict[f] = json.loads(row_dict.get(f) or "[]")
                except (json.JSONDecodeError, TypeError):
                    row_dict[f] = []
        rows.append(row_dict)
    return total, rows


def _query_status_by_device(table: str, device_code: str,
                            file_path: str = "") -> dict:
    """按 device_code 精确查询单台设备完整信息（含文件清单反序列化）

    xqzg_status 与 kd_status 字段同构，实现共用一份；供 FileListPanel 刷新
    使用（按当前数据源取对应表），避免全量分页查询后 Python 侧过滤。
    返回空 dict 表示未找到匹配记录。
    """
    conn = _get_conn()
    conds = ["device_code = ?"]
    params = [str(device_code)]
    if file_path:
        conds.append("file_path = ?")
        params.append(str(file_path))
    where = " WHERE " + " AND ".join(conds)
    all_fields = ("file_path",) + STATUS_FIELDS + KD_EXTRA_FIELDS
    select_cols = "id, " + ", ".join(all_fields)
    cur = conn.execute(
        f"SELECT {select_cols} FROM {table}{where} LIMIT 1", params)
    r = cur.fetchone()
    if r is None:
        return {}
    row_dict = dict(zip(["id"] + list(all_fields), r))
    for f in KD_FILE_FIELDS:
        try:
            row_dict[f] = json.loads(row_dict.get(f) or "[]")
        except (json.JSONDecodeError, TypeError):
            row_dict[f] = []
    return row_dict


def query_kd_by_device(device_code: str, file_path: str = "") -> dict:
    """按 device_code 精确查询单台 kd 设备完整信息（含文件清单）"""
    return _query_status_by_device("kd_status", device_code, file_path)


def query_xqzg_by_device(device_code: str, file_path: str = "") -> dict:
    """按 device_code 精确查询单台 xqzg 设备完整信息（含文件清单）

    与 query_kd_by_device 对称。文件面板迁移后刷新必须按当前数据源取表：
    此前固定查 kd_status，xqzg 数据源下要么取不到该设备（清单一直停在
    迁移前的条数），要么取回同名设备的 kd 行（清单串源）。
    """
    return _query_status_by_device("xqzg_status", device_code, file_path)


# 文件字段 → 中文分类名（C6 日志↔kd 双向跳转反查展示用，
# 与 management_panel.FILE_FIELD_CATEGORIES 保持一致）
_KD_FILE_CATEGORY_CN = {
    "normal_files": "正常",
    "except_files": "操作",
    "untreated_files": "待处理",
    "operation_files": "使用",
    "accuracy_files": "精度",
    "already_files": "问题",
    "rubbish_files": "废弃",
    "version_files": "版本",
}


def _count_or_none(value):
    """TEXT 存储的计数列转 int；空串/None/非数字返回 None（不臆造数值）"""
    s = str(value if value is not None else "").strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return None


def move_file_in_row(row: dict, src_field: str, dest_field: str,
                     file_name: str) -> dict:
    """在设备行快照上执行一次「文件迁移」，就地更新并返回变更字段 → 新值

    文件迁移接口确认成功后本地即时对账用：静默刷新要翻页拉全接口再整分区
    落库（xqzg 千台设备 + DELETE/INSERT，实测 5-10s），期间文件面板清单与
    表格计数都停在迁移前的值（用户报障：提示迁移成功，原来 3 条还是 3 条）。
    先在内存行快照上做同一动作让界面立刻反映结果，静默刷新回来后以服务端
    口径覆盖（幂等）。

    规则：
    - 文件清单：``src_field`` 移除该文件名、``dest_field`` 末尾追加（已在
      目标清单中则不重复追加）；轻量行（列表页缓存，不含清单）只调计数。
    - 计数列：src -1 / dest +1。计数列以 TEXT 存数字，只做增量、不用清单
      长度覆盖，避免与接口聚合口径不一致（两者可能不等）；计数为空或非
      数字时保持原样，不臆造，留给随后的静默刷新补正。
    - ``src_field == dest_field``（同分类迁移，服务器侧无实际动作）视为无变更。

    Args:
        row: 设备行快照（**就地修改**；完整行或列表页轻量行均可）
        src_field / dest_field: 文件清单字段（``KD_FILE_FIELDS`` 之一）
        file_name: 被迁移的文件名

    Returns:
        变更字段 → 新值；无变更返回空 dict。
    """
    name = str(file_name or "").strip()
    if not name or not row:
        return {}
    if (src_field not in KD_FILE_FIELDS or dest_field not in KD_FILE_FIELDS
            or src_field == dest_field):
        return {}
    changes = {}
    # ① 文件清单（轻量行两个字段都不是 list → 跳过，只做 ② 的计数增量）
    if isinstance(row.get(src_field), list) or isinstance(row.get(dest_field), list):
        src_list = [str(f) for f in (row.get(src_field) or []) if str(f) != name]
        dest_list = [str(f) for f in (row.get(dest_field) or [])]
        if name not in dest_list:
            dest_list.append(name)
        changes[src_field] = src_list
        changes[dest_field] = dest_list
    # ② 计数列增量
    for field, delta in ((src_field, -1), (dest_field, 1)):
        count_field = FILE_COUNT_FIELDS.get(field)
        if not count_field:
            continue
        cur = _count_or_none(row.get(count_field))
        if cur is None:
            continue
        changes[count_field] = str(max(0, cur + delta))
    row.update(changes)
    return changes


def apply_file_move(table: str, device_code: str, file_path: str,
                    src_field: str, dest_field: str, file_name: str) -> int:
    """把一条文件迁移写回本地快照（返回受影响行数，0=未命中/无变更）

    :func:`move_file_in_row` 的落库版本，迁移接口成功后由 GUI 经
    ``_DBQueryWorker`` 异步调用：按 device_code（+ 日期分区）定位该行，做同一
    动作，只 UPDATE 变更列（不清空未涉及字段、不触碰其他设备）。写回后文件
    面板按库刷新即可取到新清单，不必等接口全量往返；随后静默刷新整分区重拉
    覆盖，保证与接口最终一致。

    Args:
        table: ``"xqzg_status"`` / ``"kd_status"``
        device_code: 设备编码
        file_path: 日期分区（如 ``"2026/10/03"``）；为空时取最新分区
            （与 :func:`query_kd_by_device` 口径一致）
        src_field / dest_field: 文件清单字段
        file_name: 被迁移的文件名

    Raises:
        ValueError: 表名或清单字段非法（编程错误，fail fast）。
    """
    if table not in ("xqzg_status", "kd_status"):
        raise ValueError(f"未知设备状态表: {table!r}")
    if src_field not in KD_FILE_FIELDS or dest_field not in KD_FILE_FIELDS:
        raise ValueError(f"非法文件迁移字段: {src_field!r} -> {dest_field!r}")
    if src_field == dest_field:
        # 同分类迁移（面板在「使用」视图点「使用」按钮）：服务端无实际动作，
        # 与 move_file_in_row 口径一致按无变更处理，不抛错
        return 0
    code = str(device_code or "").strip()
    if not code:
        return 0
    conn = _get_conn()
    cols = ("id", "file_path") + STATUS_FIELDS + KD_FILE_FIELDS
    conds, params = ["device_code = ?"], [code]
    if file_path:
        conds.append("file_path = ?")
        params.append(str(file_path))
    cur = conn.execute(
        f"SELECT {', '.join(cols)} FROM {table} WHERE {' AND '.join(conds)} "
        "ORDER BY file_path DESC, id DESC LIMIT 1", params)
    r = cur.fetchone()
    if r is None:
        return 0
    row = dict(zip(cols, r))
    for f in KD_FILE_FIELDS:
        try:
            row[f] = json.loads(row.get(f) or "[]")
        except (json.JSONDecodeError, TypeError):
            row[f] = []
    changes = move_file_in_row(row, src_field, dest_field, file_name)
    if not changes:
        return 0
    sets, values = [], []
    for field, value in changes.items():
        sets.append(f"{field} = ?")
        values.append(json.dumps(value, ensure_ascii=False)
                      if isinstance(value, list) else str(value))
    values.append(row["id"])
    affected = conn.execute(
        f"UPDATE {table} SET {', '.join(sets)} WHERE id = ?", values).rowcount
    conn.commit()
    return affected


def _clip_base(fname: str) -> str:
    """截取文件名 'kd' 之前的部分作为基础名

    与 collect_worker.clip_base_name 同规则，独立实现避免数据层反向
    依赖 workers 包。
    """
    fname = str(fname or "").strip()
    idx = fname.find("kd")
    if idx > 0:
        return fname[:idx]
    return os.path.splitext(fname)[0]


def find_kd_file_status(device_code: str, date: str, clip_base: str) -> dict:
    """按 设备码 + 日期分区 反查文件基础名在 kd_status 中的所属分类（C6）

    kd 照片与本地日志共享时间戳前缀（如 20260724_225031），利用该同源
    关系由日志文件名反查 kd 记录状态。单分区单设备 + 8 类文件清单
    JSON 字段 LIKE 预筛（命中分区索引，毫秒级），再在 Python 侧按
    基础名精确比对，避免子串误匹配。

    Args:
        device_code: 设备码（kd_status.device_code 精确匹配）
        date: 日期，兼容 "2026-07-24" / "2026/07/24" / "20260724"
        clip_base: 文件基础名（时间戳前缀，如 "20260724_225031"）

    Returns:
        {"category": 字段key, "category_cn": 中文分类, "file_name": 命中的
        清单文件名, "kd_id": 记录 id}；未找到返回空 dict。
    """
    code = str(device_code or "").strip()
    base = str(clip_base or "").strip()
    if not code or not base:
        return {}
    # 日期归一化为 file_path 格式 yyyy/MM/dd
    d = str(date or "").strip().replace("/", "-").replace(".", "-")
    if len(d) == 8 and d.isdigit():
        d = f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    parts = d.split("-")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return {}
    file_path = "/".join(parts)

    conn = _get_conn()
    like = f"%{base}%"
    like_conds = " OR ".join(f"{f} LIKE ?" for f in KD_FILE_FIELDS)
    cur = conn.execute(
        "SELECT id, " + ", ".join(KD_FILE_FIELDS) +
        " FROM kd_status WHERE device_code = ? AND file_path = ?"
        f" AND ({like_conds}) LIMIT 1",
        [code, file_path] + [like] * len(KD_FILE_FIELDS))
    row = cur.fetchone()
    if row is None:
        return {}
    kd_id = row[0]
    for idx, field in enumerate(KD_FILE_FIELDS):
        try:
            names = json.loads(row[1 + idx] or "[]")
        except (json.JSONDecodeError, TypeError):
            continue
        for fname in names:
            fname = str(fname or "")
            # 基础名精确相等，或清单文件名以基础名开头（容忍后缀差异）
            if _clip_base(fname) == base or fname.startswith(base):
                return {"category": field,
                        "category_cn": _KD_FILE_CATEGORY_CN.get(field, field),
                        "file_name": fname, "kd_id": kd_id}
    return {}


def get_kd_row_full(row_id: int) -> dict:
    """按 id 查询 kd_status 完整行（含 8 类文件清单反序列化）

    配合 query_kd_page 的轻量模式：列表页不读文件 JSON，点开某行详情时
    才按 id 单点查询；记录不存在时返回空 dict。
    """
    conn = _get_conn()
    cols = ("id", "file_path") + STATUS_FIELDS + KD_EXTRA_FIELDS
    cur = conn.execute(
        f"SELECT {', '.join(cols)} FROM kd_status WHERE id = ?", (row_id,))
    r = cur.fetchone()
    if r is None:
        return {}
    row_dict = dict(zip(cols, r))
    for f in KD_FILE_FIELDS:
        try:
            row_dict[f] = json.loads(row_dict.get(f) or "[]")
        except (json.JSONDecodeError, TypeError):
            row_dict[f] = []
    return row_dict


def get_xqzg_row_full(row_id: int) -> dict:
    """按 id 查询 xqzg_status 完整行（含 8 类文件清单反序列化）

    配合 query_xqzg_page 的轻量模式：列表页不读文件 JSON，点开某行详情时
    才按 id 单点查询；记录不存在时返回空 dict。
    """
    conn = _get_conn()
    cols = ("id", "file_path") + STATUS_FIELDS + KD_EXTRA_FIELDS
    cur = conn.execute(
        f"SELECT {', '.join(cols)} FROM xqzg_status WHERE id = ?", (row_id,))
    r = cur.fetchone()
    if r is None:
        return {}
    row_dict = dict(zip(cols, r))
    for f in KD_FILE_FIELDS:
        try:
            row_dict[f] = json.loads(row_dict.get(f) or "[]")
        except (json.JSONDecodeError, TypeError):
            row_dict[f] = []
    return row_dict


def get_xqzg_dates() -> list:
    """获取 xqzg_status 中已存储的所有日期列表（降序）"""
    conn = _get_conn()
    cursor = conn.execute(
        "SELECT DISTINCT file_path FROM xqzg_status WHERE file_path != '' ORDER BY file_path DESC")
    return [r[0] for r in cursor.fetchall()]


def get_xqzg_synced_dates() -> list:
    """从 sync_meta 提取曾同步过的 xqzg 日期（含接口返回空数据的日期）

    save_xqzg 落库时会写 last_sync_xqzg_YYYYMMDD 元数据（file_path 为空时回退
    固定键 last_sync_xqzg），即使该日无设备数据；历史补漏用它区分「从未拉取」
    与「拉过但为空」，避免对接口确实无数据的日期反复重试。
    """
    conn = _get_conn()
    rows = conn.execute(
        "SELECT key FROM sync_meta WHERE key LIKE 'last_sync_xqzg_%'").fetchall()
    dates = []
    for (key,) in rows:
        s = key.replace("last_sync_xqzg_", "")
        if len(s) == 8 and s.isdigit():
            dates.append(f"{s[:4]}/{s[4:6]}/{s[6:]}")
    return dates


def get_kd_dates() -> list:
    """获取 kd_status 中已存储的所有日期列表（降序）"""
    conn = _get_conn()
    cursor = conn.execute(
        "SELECT DISTINCT file_path FROM kd_status WHERE file_path != '' ORDER BY file_path DESC")
    return [r[0] for r in cursor.fetchall()]


def get_kd_synced_dates() -> list:
    """从 sync_meta 提取曾同步过的 kd 日期（含接口返回空数据的日期）

    save_kd/upsert_kd 落库时都会写 last_sync_kd_YYYYMMDD 元数据，即使该日
    无设备数据；历史补漏（C2）用它区分「从未拉取」与「拉过但为空」，
    避免对接口确实无数据的日期反复重试。
    """
    conn = _get_conn()
    rows = conn.execute(
        "SELECT key FROM sync_meta WHERE key LIKE 'last_sync_kd_%'").fetchall()
    dates = []
    for (key,) in rows:
        s = key.replace("last_sync_kd_", "")
        if len(s) == 8 and s.isdigit():
            dates.append(f"{s[:4]}/{s[4:6]}/{s[6:]}")
    return dates


def get_latest_kd_status(table_id: str) -> dict:
    """查指定球桌最近一次上报的设备状态（轻量单条 SQL，远程前置检查用）

    按 file_path 倒序取该球桌最新分区记录（而非全局最新分区——该设备可能
    不在当天分区中）。status: 0=下线 1=空闲 2=使用。

    Returns:
        {"status": "0/1/2", "file_path": "yyyy/MM/dd"}；未找到返回空 dict
    """
    tid = str(table_id or "").strip()
    if not tid:
        return {}
    conn = _get_conn()
    row = conn.execute(
        "SELECT status, file_path FROM kd_status WHERE TRIM(table_id) = ? "
        "ORDER BY file_path DESC, id DESC LIMIT 1", (tid,)).fetchone()
    return {"status": str(row[0] or "").strip(), "file_path": row[1]} if row else {}


def get_latest_kd_status_by_code(device_code: str) -> dict:
    """按设备码模糊匹配最新分区设备状态（球桌面板离线前置检查降级用）

    精确按球桌号匹配不到时降级按 device_code LIKE %code% 匹配；
    取 file_path DESC, id DESC 第一条（与历史直连查询一致）。

    Returns:
        {"status": "0/1/2", "file_path": "yyyy/MM/dd"}；未找到返回空 dict
    """
    code = str(device_code or "").strip()
    if not code:
        return {}
    conn = _get_conn()
    row = conn.execute(
        "SELECT status, file_path FROM kd_status WHERE device_code LIKE ? "
        "ORDER BY file_path DESC, id DESC LIMIT 1", (f"%{code}%",)).fetchone()
    return {"status": str(row[0] or "").strip(), "file_path": row[1]} if row else {}


def query_latest_kd_full(table_id: str = "", device_code: str = "") -> dict:
    """查指定球桌/设备码最新分区的完整 kd_status 行（取证报告用）

    匹配优先级：TRIM(table_id) 精确 → device_code 精确；均取
    file_path DESC, id DESC 第一条。返回含 file_path + 全部统计/扩展
    字段（8 类文件清单反序列化）的 dict；未找到返回空 dict。
    """
    conn = _get_conn()
    all_fields = ("file_path",) + STATUS_FIELDS + KD_EXTRA_FIELDS
    cols = "id, " + ", ".join(all_fields)
    row = None
    tid = str(table_id or "").strip()
    if tid:
        row = conn.execute(
            f"SELECT {cols} FROM kd_status WHERE TRIM(table_id) = ? "
            "ORDER BY file_path DESC, id DESC LIMIT 1", (tid,)).fetchone()
    if row is None and str(device_code or "").strip():
        row = conn.execute(
            f"SELECT {cols} FROM kd_status WHERE device_code = ? COLLATE NOCASE "
            "ORDER BY file_path DESC, id DESC LIMIT 1",
            (str(device_code).strip(),)).fetchone()
    if row is None:
        return {}
    row_dict = dict(zip(["id"] + list(all_fields), row))
    for f in KD_FILE_FIELDS:
        try:
            row_dict[f] = json.loads(row_dict.get(f) or "[]")
        except (json.JSONDecodeError, TypeError):
            row_dict[f] = []
    return row_dict


# ==================== kd 健康度聚合查询（C3 趋势看板） ====================

# 排行榜排序字段白名单（防 SQL 注入；均为数值列，排序统一 CAST AS REAL）
_KD_RANK_FIELDS = frozenset({
    "error_rate", "operation_rate", "accuracy_count",
    "already_count", "except_count", "rubbish_count",
})


def query_kd_trend(device_code: str, days: int = 30) -> list:
    """单设备近 N 天按日期的指标序列（单条 SQL，趋势折线图数据源）

    Returns:
        list[dict]: {"file_path", "error_rate", "operation_rate", "accuracy_count"}
        数值字段已 CAST 为 REAL（"12.5%" → 12.5），按日期升序。
        数据空洞（未拉取日期）自然缺行，前端按断点绘制即可。
    """
    code = str(device_code or "").strip()
    if not code:
        return []
    conn = _get_conn()
    cutoff = (datetime.now() - timedelta(days=max(1, days) - 1)).strftime("%Y/%m/%d")
    cur = conn.execute(
        "SELECT file_path, CAST(error_rate AS REAL) AS error_rate, "
        "CAST(operation_rate AS REAL) AS operation_rate, "
        "CAST(accuracy_count AS REAL) AS accuracy_count "
        "FROM kd_status WHERE device_code = ? AND file_path != '' AND file_path >= ? "
        "ORDER BY file_path ASC", (code, cutoff))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def query_kd_ranking(date: str = "", top: int = 10, by: str = "error_rate") -> dict:
    """指定日期设备指标 TOP N 排行（单条 SQL，白名单校验排序字段）

    Args:
        date: file_path 日期如 "2026/08/06"；空串取最近一个已存分区
            （当天未拉取时自动回退，避免空榜）
        top: 排行条数
        by: 排序字段，限 _KD_RANK_FIELDS，非法值回退 error_rate，降序

    Returns:
        {"date": 实际分区日期, "rows": [{club_name, device_code, table_id,
        status, error_rate, operation_rate, accuracy_count, already_count}]}
        无数据时 rows 为空列表。
    """
    conn = _get_conn()
    fp = str(date or "").strip()
    if not fp:
        row = conn.execute(
            "SELECT MAX(file_path) FROM kd_status WHERE file_path != ''").fetchone()
        fp = row[0] if row and row[0] else ""
    if not fp:
        return {"date": "", "rows": []}
    field = by if by in _KD_RANK_FIELDS else "error_rate"
    cur = conn.execute(
        "SELECT club_name, device_code, table_id, status, "
        "CAST(error_rate AS REAL) AS error_rate, "
        "CAST(operation_rate AS REAL) AS operation_rate, "
        "CAST(accuracy_count AS REAL) AS accuracy_count, "
        "CAST(already_count AS REAL) AS already_count "
        "FROM kd_status WHERE file_path = ? AND device_code != '' "
        f"ORDER BY CAST({field} AS REAL) DESC LIMIT ?",
        (fp, max(1, int(top))))
    cols = [d[0] for d in cur.description]
    return {"date": fp, "rows": [dict(zip(cols, r)) for r in cur.fetchall()]}


def query_kd_alerts(days: int = 7) -> list:
    """突增预警：最新分区 error_rate > 前 N 日均值×2 的设备（单条 CTE SQL）

    「今日」取最新已存分区（当天未拉取时回退最近一天，不会漏报前一天突增）；
    历史均值为该分区之前 N 天窗口（不含当日）。历史均值为 0 或无历史
    记录的设备不报（避免除零噪声与首次出现即误报）。

    Returns:
        list[dict]: {device_code, club_name, table_id, today_rate, avg_rate,
        hist_days, file_path}，按突增幅度降序。
    """
    conn = _get_conn()
    days = max(1, int(days))
    # date() 不认 yyyy/MM/dd，先换连字符运算再换回；days 已 int 化可安全拼接
    cur = conn.execute(f"""
    WITH latest(fp) AS (
        SELECT MAX(file_path) FROM kd_status WHERE file_path != ''
    ),
    cutoff(c) AS (
        SELECT replace(date(replace(fp, '/', '-'), '-{days} days'), '-', '/')
        FROM latest
    ),
    today AS (
        SELECT device_code, MAX(club_name) AS club_name,
               MAX(table_id) AS table_id,
               MAX(CAST(error_rate AS REAL)) AS today_rate
        FROM kd_status
        WHERE file_path = (SELECT fp FROM latest) AND device_code != ''
        GROUP BY device_code
    ),
    hist AS (
        SELECT device_code, AVG(CAST(error_rate AS REAL)) AS avg_rate,
               COUNT(*) AS hist_days
        FROM kd_status
        WHERE file_path >= (SELECT c FROM cutoff)
          AND file_path < (SELECT fp FROM latest)
          AND device_code != ''
        GROUP BY device_code
    )
    SELECT t.device_code, t.club_name, t.table_id, t.today_rate,
           ROUND(h.avg_rate, 2) AS avg_rate, h.hist_days,
           (SELECT fp FROM latest) AS file_path
    FROM today t JOIN hist h ON t.device_code = h.device_code
    WHERE h.avg_rate > 0 AND t.today_rate > h.avg_rate * 2.0
    ORDER BY t.today_rate - h.avg_rate DESC
    """)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ==================== 精度/问题提交台账操作（C1） ====================

def log_submission(device_code: str = "", table_id: str = "", club_name: str = "",
                   category: str = "", file_name: str = "", file_path_date: str = "",
                   collect_ok: bool = False) -> int:
    """写入一条精度/问题提交台账，返回新记录 id

    Args:
        category: '精度' / '问题'
        collect_ok: 收集结果；迁移成功写入时通常未知，先 False 待收集完成后回填
    """
    conn = _get_conn()
    log_uuid = record_identity.new_record_uuid()
    with _batch_transaction(conn):
        cur = conn.execute(
            "INSERT INTO submission_log "
            "(log_uuid, created_at, device_code, table_id, club_name, category, file_name, "
            "file_path_date, collect_ok) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (log_uuid, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             str(device_code or ""), str(table_id or ""), str(club_name or ""),
             str(category or ""), str(file_name or ""), str(file_path_date or ""),
             1 if collect_ok else 0))
        sync_outbox.record_row_by_id(conn, "submission_log", cur.lastrowid, "insert")
    return cur.lastrowid


def update_submission_collect(log_id: int, ok: bool) -> int:
    """回填收集结果（collect_ok），返回受影响行数；log_id 无效时返回 0"""
    if not log_id:
        return 0
    conn = _get_conn()
    with _batch_transaction(conn):
        cur = conn.execute(
            "UPDATE submission_log SET collect_ok = ? WHERE id = ?",
            (1 if ok else 0, log_id))
        if cur.rowcount:
            sync_outbox.record_row_by_id(conn, "submission_log", log_id, "update")
    return cur.rowcount


def update_submission_upload(upload_zip: str, ok: bool, within_hours: int = 24) -> int:
    """回填上传结果：打包上传是整目录 zip（多设备合并），无法定位单条记录，
    故批量更新 within_hours 内「已收集但未上传」的全部记录（upload_ok 为空者）

    无匹配记录时补写一条仅含上传结果的台账（直接打包上传、未经迁移台账的
    场景），保证上传动作留痕。返回更新条数。
    """
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cutoff = (datetime.now() - timedelta(hours=within_hours)).strftime("%Y-%m-%d %H:%M:%S")
    with _batch_transaction(conn):
        touched = []
        if sync_outbox.is_offline_connection(conn):
            touched = [r[0] for r in conn.execute(
                "SELECT id FROM submission_log "
                "WHERE collect_ok = 1 AND upload_ok IS NULL AND created_at >= ?",
                (cutoff,)).fetchall()]
        cur = conn.execute(
            "UPDATE submission_log SET upload_zip = ?, upload_ok = ? "
            "WHERE collect_ok = 1 AND upload_ok IS NULL AND created_at >= ?",
            (str(upload_zip or ""), 1 if ok else 0, cutoff))
        if cur.rowcount == 0:
            upload_uuid = record_identity.new_record_uuid()
            insert_cur = conn.execute(
                "INSERT INTO submission_log (log_uuid, created_at, upload_zip, upload_ok) "
                "VALUES (?, ?, ?, ?)",
                (upload_uuid, now, str(upload_zip or ""), 1 if ok else 0))
            sync_outbox.record_row_by_id(
                conn, "submission_log", insert_cur.lastrowid, "insert")
        for row_id in touched:
            sync_outbox.record_row_by_id(conn, "submission_log", row_id, "update")
    return cur.rowcount


def get_submission_stats(device_code: str = None, days: int = 30) -> dict:
    """近 N 天提交次数聚合（单条 GROUP BY SQL，列表页批量匹配无 N+1）

    Args:
        device_code: 仅统计该设备；None 统计全部设备
        days: 统计窗口天数（常用 7/30）

    Returns:
        {"by_device": {device_code: 次数}, "by_table": {table_id: 次数}}
        两个映射由同一条聚合结果合并而来：设备页按 device_code 匹配，
        球桌页按 table_id（球桌号）匹配。
    """
    conn = _get_conn()
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    sql = ("SELECT device_code, table_id, COUNT(*) FROM submission_log "
           "WHERE created_at >= ?")
    params = [cutoff]
    if device_code:
        sql += " AND device_code = ?"
        params.append(str(device_code).strip())
    sql += " GROUP BY device_code, table_id"
    by_device, by_table = {}, {}
    for dev, tid, n in conn.execute(sql, params):
        dev = str(dev or "").strip()
        tid = str(tid or "").strip()
        if dev:
            by_device[dev] = by_device.get(dev, 0) + n
        if tid:
            by_table[tid] = by_table.get(tid, 0) + n
    return {"by_device": by_device, "by_table": by_table}


# ==================== 设备映射表操作（C4） ====================

def get_device_mapping(device_code: str) -> dict:
    """按设备码查映射记录，返回 dict（无记录返回空 dict）

    Returns:
        {"device_code", "local_dir", "source", "created_at", "updated_at"}
        source: 'auto'=模糊匹配自动落库 / 'manual'=人工指定（自愈向导预留）
    """
    code = str(device_code or "").strip()
    if not code:
        return {}
    conn = _get_conn()
    row = conn.execute(
        "SELECT device_code, local_dir, source, created_at, updated_at "
        "FROM device_mapping WHERE device_code = ?", (code,)).fetchone()
    if not row:
        return {}
    return dict(zip(("device_code", "local_dir", "source",
                     "created_at", "updated_at"), row))


def set_device_mapping(device_code: str, local_dir: str, source: str = "auto") -> bool:
    """写入/更新设备码 → 本地目录映射，返回是否写入成功

    首次插入记录 created_at；后续更新只刷新 local_dir/source/updated_at，
    created_at 保留首次建立时间。source 取值 'auto' / 'manual'（manual
    由自愈向导人工选择落库时使用，manual 优先级语义上高于 auto）。
    """
    code = str(device_code or "").strip()
    local_dir = str(local_dir or "").strip()
    if not code or not local_dir:
        return False
    if source not in ("auto", "manual"):
        source = "auto"
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _batch_transaction(conn):
        conn.execute(
            "INSERT INTO device_mapping (device_code, local_dir, source, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(device_code) DO UPDATE SET "
            "local_dir = excluded.local_dir, source = excluded.source, "
            "updated_at = excluded.updated_at",
            (code, local_dir, source, now, now))
        sync_outbox.record_row_by_key(conn, "device_mapping", code, "update")
    return True


def get_all_device_mappings() -> dict:
    """全部设备映射 {device_code: local_dir}（收集入口批量预取可用）"""
    conn = _get_conn()
    return {code: d for code, d in conn.execute(
        "SELECT device_code, local_dir FROM device_mapping")}


def delete_device_mapping(device_code: str) -> int:
    """删除指定设备映射（清除错误映射入口），返回受影响行数"""
    code = str(device_code or "").strip()
    if not code:
        return 0
    conn = _get_conn()
    with _batch_transaction(conn):
        cur = conn.execute(
            "DELETE FROM device_mapping WHERE device_code = ?", (code,))
        if cur.rowcount:
            sync_outbox.record_change(
                conn, "device_mapping", {"device_code": code}, "delete")
    return cur.rowcount


# ==================== 通用内部函数 ====================

def _save_status_table(table_name: str, rows: list, meta_key: str) -> int:
    """全量替换指定运维数据表"""
    conn = _get_conn()
    conn.execute(f"DELETE FROM {table_name}")
    placeholders = ", ".join(["?"] * (len(STATUS_FIELDS) + 1))
    col_names = "id, " + ", ".join(STATUS_FIELDS)
    data = []
    for idx, item in enumerate(rows, 1):
        data.append(tuple(
            [idx] + [str(item.get(f) if item.get(f) is not None else "") for f in STATUS_FIELDS]
        ))
    conn.executemany(
        f"INSERT OR REPLACE INTO {table_name} ({col_names}) VALUES ({placeholders})", data)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 同步时间戳：双后端兼容 upsert（MySQL 下重复刷新会 1062）
    _upsert_sync_meta(conn, meta_key, now)
    conn.commit()
    return len(data)


def _query_status_page(table_name: str, page_no: int, page_size: int, keyword: str = "",
                       order_by: str = "", desc: bool = False,
                       file_path: str = "",
                       include_files: bool = False, *, unpaged: bool = False) -> tuple:
    """运维数据表通用分页查询（order_by/desc 见 _build_order_clause；
    table_id 按桌号自然序，取全量 Python 排序后分页）

    include_files=False：只查轻量字段（状态/计数等，不含 8 类文件 JSON），
    文件清单按需走 get_xqzg_row_full 按 id 懒加载；True 时返回全部字段
    并反序列化文件清单（详情弹窗用）。
    file_path：日期分区筛选（如 "2026/08/02"），仅对含 file_path 列的表生效。
    unpaged：导出专用全量通道，绕过页大小 clamp、不带 LIMIT/OFFSET。
    """
    if not unpaged:
        page_no, page_size = clamp_page(page_no, page_size)
    conn = _get_conn()
    all_fields = _XQZG_FULL_FIELDS if include_files else _XQZG_LIGHT_FIELDS
    conds = []
    params = []
    # 日期分区筛选
    if file_path:
        conds.append("file_path = ?")
        params.append(file_path)
    kw = keyword.strip()
    if kw:
        # 优先 FTS5 trigram 索引，短关键词/不可用回退多列 LIKE
        fts_table = _FTS_MAP.get(table_name, (None,))[0]
        fts = _fts_cond(fts_table, kw) if fts_table else None
        if fts:
            conds.append(fts[0])
            params.extend(fts[1])
        else:
            like = f"%{escape_like_keyword(kw)}%"
            search_fields = STATUS_FIELDS + ("device_code",)
            kw_cond = " OR ".join([f"{f} LIKE ? ESCAPE '!'" for f in search_fields])
            conds.append(f"({kw_cond})")
            params.extend([like] * len(search_fields))

    where = (" WHERE " + " AND ".join(conds)) if conds else ""

    total = conn.execute(
        f"SELECT COUNT(*) FROM {table_name}{where}", params).fetchone()[0]

    select_cols = "id, " + ", ".join(all_fields)
    # 桌号自然排序：SQL 无跨方言自然序函数，取全部命中后 Python 排序再分页；
    # 初序 id DESC 即并列键（与球桌管理 name 列同范式）
    natural_sort = order_by == "table_id"
    order_sql = (" ORDER BY id DESC" if natural_sort
                 else _build_order_clause(order_by, desc))
    select = f"SELECT {select_cols} FROM {table_name}{where}{order_sql}"
    if unpaged or natural_sort:
        cursor = conn.execute(select, params)
    else:
        offset = (page_no - 1) * page_size
        cursor = conn.execute(
            select + " LIMIT ? OFFSET ?", params + [page_size, offset])
    cols = [d[0] for d in cursor.description]
    rows = []
    for r in cursor.fetchall():
        row_dict = dict(zip(cols, r))
        if include_files:
            # 反序列化文件列表字段（仅详情查询需要）
            for f in KD_FILE_FIELDS:
                try:
                    row_dict[f] = json.loads(row_dict.get(f) or "[]")
                except (json.JSONDecodeError, TypeError):
                    row_dict[f] = []
        rows.append(row_dict)
    if natural_sort:
        rows.sort(key=lambda r: natural_sort_key(r.get("table_id")),
                  reverse=bool(desc))
        if not unpaged:
            offset = (page_no - 1) * page_size
            rows = rows[offset:offset + page_size]
    return total, rows


# ==================== 安装清单视图（球桌 createTime 视角，2026-10-11） ====================
#
# 数据源：wechat listext 接口的 createTime（安装时间）/ roomAddress（球房
# 地址）/ sales（销售）三字段，随球桌同步链路落 billiard_tables。2026-10-11
# 实测：接口 2026-09 当月 createTime 台子数 143，与人工样例
# 《球房安装清单202609.xlsx》143 行逐台日期吻合，无需独立台账表。
#
# 「本月安装数量」不落库：恒等于该球房当月台子行数，GROUP BY 动态算，
# 避免导入/删除时的冗余漂移（与样例「本月安装数量」合并列同口径）。

# 安装清单关键词模糊匹配列
_INSTALL_SEARCH_FIELDS = ("name", "roomName", "roomAddress", "sales",
                          "sales_transfer", "code")

# 同球房同月预聚合派生表（room_count / 组内最晚安装时间一次算齐）。
# 旧实现是两个关联子查询（SELECT 里 COUNT、ORDER BY 里 MAX），每行各扫
# 一遍全表，1500 行实测分页 98ms/导出 186ms 且随行数平方增长；改一次
# GROUP BY + LEFT JOIN 后同数据 0.7ms。必须 LEFT JOIN：roomName 为 NULL
# 的行在旧标量子查询里得 0/NULL 但仍返回，INNER JOIN 会整行丢掉。
# 排序口径复刻人工样例：球房分组聚合、组按最晚安装日期倒序、组内相邻
#（样例实测 74 组中 6 组日期不一致但全部组内相邻，非纯日期排序）。
_INSTALL_GROUP_JOIN_SQL = (
    "LEFT JOIN (SELECT TRIM(roomName) AS rn, "
    "substr(COALESCE(createTime, ''), 1, 7) AS ym, "
    "COUNT(*) AS cnt, MAX(COALESCE(createTime, '')) AS mx "
    "FROM billiard_tables "
    "GROUP BY TRIM(roomName), substr(COALESCE(createTime, ''), 1, 7)) g "
    "ON g.rn = TRIM(b.roomName) "
    "AND g.ym = substr(COALESCE(b.createTime, ''), 1, 7)")

# 安装清单导出表头/列宽：前 7 列与人工样例《球房安装清单202609.xlsx》
# 实测一致；第 8 列「销售转移」为接口增量信息（xqzg sales_transfer）
_INSTALL_EXPORT_HEADERS = ("球房名字", "球房地址", "本月安装数量", "球桌编号",
                           "安装时间", "销售-归属", "销售-催款", "销售转移")
_INSTALL_COL_WIDTHS = (30, 67, 14.4, 18.2, 32, 14, 14, 20)


def _build_install_where(keyword: str = "", ym: str = "", sales: str = "",
                         include_test: bool = False,
                         include_manual: bool = True,
                         include_tuidan: bool = True) -> tuple:
    """构造安装清单 WHERE 子句与参数（SQLite 占位符，MySQL 自动转换）

    与 query_page 的过滤口径对齐，默认值差异：手动版本/退单设备默认
    包含——安装台账记录安装事实（人工样例含手动版本设备）；内部测试
    球房默认排除（非真实安装）。
    """
    conds, params = [], []
    if not include_test:
        cond, cond_params = _test_room_exclude_cond()
        conds.append(cond)
        params.extend(cond_params)
    if not include_manual:
        cond, cond_params = _manual_exclude_cond()
        conds.append(cond)
        params.extend(cond_params)
    if not include_tuidan:
        conds.append("IFNULL(status, '') != ?")
        params.append(TUIDAN_STATUS)
    ym = str(ym or "").strip()
    if ym:
        conds.append("substr(COALESCE(createTime, ''), 1, 7) = ?")
        params.append(ym)
    sales_kw = str(sales or "").strip()
    if sales_kw:
        conds.append("sales = ?")
        params.append(sales_kw)
    kw = str(keyword or "").strip()
    if kw:
        like = f"%{escape_like_keyword(kw)}%"
        kw_cond = " OR ".join(f"{f} LIKE ? ESCAPE '!'" for f in _INSTALL_SEARCH_FIELDS)
        conds.append(f"({kw_cond})")
        params.extend([like] * len(_INSTALL_SEARCH_FIELDS))
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    return where, params


def query_install_page(page_no: int, page_size: int, keyword: str = "",
                       ym: str = "", sales: str = "",
                       include_test: bool = False,
                       include_manual: bool = True,
                       include_tuidan: bool = True) -> tuple:
    """安装清单分页查询（球桌 createTime 视角），返回 (total, rows)

    rows 每行：id/name/roomName/roomAddress/createTime/sales/code +
    room_count（该球房当月安装数量，预聚合派生表动态算）。排序：球房分组
    聚合、组按最晚安装时间倒序、组内安装时间倒序 + 桌号（同球房多桌天然
    相邻，导出时按此合并 A/B/C 列，与人工样例排序一致）。
    """
    page_no, page_size = clamp_page(page_no, page_size)
    conn = _get_conn()
    where, params = _build_install_where(keyword, ym, sales,
                                         include_test, include_manual,
                                         include_tuidan)
    total = conn.execute(
        f"SELECT COUNT(*) FROM billiard_tables b{where}",
        params).fetchone()[0]
    offset = (page_no - 1) * page_size
    # room_count 取全表分组口径（不受 keyword/ym/sales 筛选影响），与旧
    # 关联子查询一致；NULL roomName 行无分组匹配，COALESCE 回 0 对齐旧语义
    cursor = conn.execute(
        f"SELECT b.id, b.name, b.roomName, b.roomAddress, b.createTime, "
        f"b.sales, b.sales_transfer, b.code, "
        f"COALESCE(g.cnt, 0) AS room_count "
        f"FROM billiard_tables b {_INSTALL_GROUP_JOIN_SQL}{where} "
        f"ORDER BY g.mx DESC, b.roomName, "
        f"b.createTime DESC, b.name "
        f"LIMIT ? OFFSET ?",
        params + [int(page_size), offset])
    cols = [d[0] for d in cursor.description]
    return int(total or 0), [dict(zip(cols, r)) for r in cursor.fetchall()]


def install_month_options() -> list:
    """安装月份候选（'YYYY-MM' 倒序；createTime 非空行去重）"""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT substr(COALESCE(createTime, ''), 1, 7) AS ym "
            "FROM billiard_tables WHERE TRIM(COALESCE(createTime, '')) != '' "
            "ORDER BY ym DESC").fetchall()
    except Exception as e:
        # 候选是增强项：失败返回空保住页面可用，但必须留痕，
        # 否则「查询失败」与「真没数据」在界面上无法区分
        _log_install_options_failure("月份", e)
        return []
    return [str(r[0]) for r in rows if r[0]]


def install_sales_options() -> list:
    """销售候选（sales 非空去重，升序）"""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT DISTINCT sales FROM billiard_tables "
            "WHERE TRIM(COALESCE(sales, '')) != '' ORDER BY sales").fetchall()
    except Exception as e:
        _log_install_options_failure("销售", e)
        return []
    return [str(r[0]) for r in rows if r[0]]


def _log_install_options_failure(kind: str, exc: Exception):
    """下拉候选查询失败记日志（best-effort，日志失败不阻断页面）"""
    try:
        from core.conn_logger import conn_logger
        conn_logger.error("install_options", f"{kind}候选查询失败: {exc}")
    except Exception:
        pass


def _install_export_sheet_name(ym: str) -> str:
    """导出 sheet 名：'2026-09' → 球房安装清单9月（与样例命名一致）"""
    ym = str(ym or "").strip()
    if len(ym) >= 7 and ym[4] == "-":
        try:
            return f"球房安装清单{int(ym[5:7])}月"
        except ValueError:
            pass
    return "球房安装清单"


def _install_parse_date(value) -> object:
    """createTime 'YYYY-MM-DD[ HH:MM:SS]' → datetime.date；解析失败返回 None"""
    s = str(value or "").strip()
    if len(s) >= 10:
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    return None


def export_install_xlsx(path: str, keyword: str = "", ym: str = "",
                        sales: str = "", include_test: bool = False,
                        include_manual: bool = True,
                        include_tuidan: bool = True) -> int:
    """按当前筛选导出安装清单 xlsx（格式与人工样例一致），返回导出行数

    复刻要点（样例《球房安装清单202609.xlsx》实测）：
    - 前 7 列与样例一致：球房名字/球房地址/本月安装数量/球桌编号/
      安装时间/销售-归属/销售-催款（归属/催款同源 sales，样例两列恒等）；
      第 8 列「销售转移」为接口增量信息（xqzg sales_transfer，可空）
    - 同球房（同月）连续行 A/B/C 三列纵向合并
    - 列宽 A=30/B=67/C=14.4/D=18.2/E=32/F=14/G=14/H=20；D 列文本格式
      '@'（防 290-00 这类编号被 Excel 改格式）；E 列写 date 值 + mm-dd-yy
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from openpyxl.utils import get_column_letter

    conn = _get_conn()
    where, params = _build_install_where(keyword, ym, sales,
                                         include_test, include_manual,
                                         include_tuidan)
    rows = conn.execute(
        f"SELECT b.name, b.roomName, b.roomAddress, b.createTime, b.sales, "
        f"b.sales_transfer, COALESCE(g.cnt, 0) AS room_count "
        f"FROM billiard_tables b {_INSTALL_GROUP_JOIN_SQL}{where} "
        f"ORDER BY g.mx DESC, b.roomName, "
        f"b.createTime DESC, b.name",
        params).fetchall()

    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet(_install_export_sheet_name(ym))
    ws.append(list(_INSTALL_EXPORT_HEADERS))
    for i, w in enumerate(_INSTALL_COL_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    center = Alignment(horizontal="center", vertical="center")

    for name, room, addr, create_time, sales_v, transfer, room_count in rows:
        room = str(room or "").strip()
        install_date = _install_parse_date(create_time)
        ws.append([room, str(addr or ""), int(room_count or 0),
                   str(name or ""), install_date or str(create_time or ""),
                   str(sales_v or ""), str(sales_v or ""),
                   str(transfer or "")])
        row_idx = ws.max_row
        # D 列文本格式（球桌编号保持原样）；E 列日期显示格式（样例 mm-dd-yy）
        ws.cell(row=row_idx, column=4).number_format = "@"
        if install_date is not None:
            ws.cell(row=row_idx, column=5).number_format = "mm-dd-yy"
        for col in (1, 2, 3):
            ws.cell(row=row_idx, column=col).alignment = center

    # A/B/C 纵向合并：排序保证同球房（同月）连续，逐组 merge_cells
    #（数据行号 = 序号 + 1，表头占第 1 行）
    start = 2
    group_key = None
    for i, r in enumerate(rows):
        room = str(r[1] or "").strip()
        month = str(r[3] or "")[:7]
        key = (room, month)
        if key != group_key:
            if group_key is not None and (i + 1) - start >= 1:
                end = i + 1
                for col_letter in ("A", "B", "C"):
                    ws.merge_cells(f"{col_letter}{start}:{col_letter}{end}")
            group_key = key
            start = i + 2
    # 收尾：最后一组
    if group_key is not None and (len(rows) + 1) - start >= 1:
        end = len(rows) + 1
        for col_letter in ("A", "B", "C"):
            ws.merge_cells(f"{col_letter}{start}:{col_letter}{end}")

    wb.save(path)
    return len(rows)


def query_status_cursor(table_name: str = "kd_status", last_id=None, page_size: int = 50,
                        file_path: str = "", device_code: str = "") -> dict:
    """状态表 keyset 游标分页（P2-9）：WHERE id < last_id ORDER BY id DESC。

    深翻页不走 OFFSET，也不为每次翻页重跑全表 COUNT(*)。
    返回 {rows, next_cursor, has_more, page_size}；next_cursor 为末行 id（无更多为 None）。
    """
    if table_name not in ("kd_status", "xqzg_status"):
        raise ValueError(f"不支持的状态表: {table_name!r}")
    ps = max(1, min(int(page_size or 50), 500))
    conds, params = [], []
    if last_id is not None and str(last_id) != "":
        lid = int(last_id)
        if lid > 0:
            conds.append("id < ?")
            params.append(lid)
    if file_path:
        conds.append("file_path = ?")
        params.append(str(file_path))
    if device_code:
        conds.append("device_code = ?")
        params.append(str(device_code).strip())
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    conn = _get_conn()
    cur = conn.execute(
        f"SELECT * FROM {table_name}{where} ORDER BY id DESC LIMIT ?",
        params + [ps + 1])
    cols = [d[0] for d in cur.description]
    all_rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    has_more = len(all_rows) > ps
    rows = all_rows[:ps]
    next_cursor = rows[-1]["id"] if rows and has_more else None
    return {"rows": rows, "next_cursor": next_cursor,
            "has_more": has_more, "page_size": ps}
