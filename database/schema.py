# -*- coding: utf-8 -*-
"""数据库表结构单一来源（SQLite / MySQL 双方言 DDL 生成）

背景
----
此前 SQLite DDL（database/table_db.py 的 ``_CREATE_*`` 常量）与 MySQL DDL
（database/backend.py 的 ``MYSQL_DDL``、以及已下线的 database/mysql_sync.py
镜像推送 DDL）三处手工重复维护，曾出现 xqzg_status 缺 file_path 列等漂移。
本模块将全部表的列元数据收敛为单一来源，并提供两方言 DDL 生成器：

- ``TABLE_COLUMNS``：列定义（列名、SQLite 类型、MySQL 类型、两方言默认值、
  两方言附加子句如 PRIMARY KEY / AUTO_INCREMENT）
- ``TABLE_INDEXES``：索引定义（两方言独立描述——名称、列集合可不同）
- ``MIGRATIONS``：迁移注册表（旧库补列的列级元数据，两方言共用同一列集合，
  ``sqlite_alter_sql`` / ``mysql_alter_sql`` 生成 ALTER TABLE ADD COLUMN）
- ``to_sqlite_ddl(table)``：生成 SQLite 方言 DDL（CREATE TABLE ... + 独立
  CREATE INDEX）
- ``to_mysql_ddl(table)``：生成 MySQL 方言 DDL（CREATE TABLE ... 内联
  INDEX ... + ENGINE/CHARSET 表选项）

方言转换已支持清单（与 database/backend.py ``_convert_sql`` 的转换点一致）
--------------------------------------------------------------------------
运行期 SQL（非 DDL）从 SQLite 语法到 MySQL 的转换由 backend 适配层完成，
已支持：
- 占位符 ``?`` → ``%s``（convert_placeholders）
- ``INSERT OR REPLACE`` → ``INSERT``（convert_insert_or_replace；MySQL 无此
  语法，调用方需先确保无主键冲突或改用 ON DUPLICATE KEY UPDATE）
- ``ON CONFLICT(col) DO UPDATE SET ... = excluded.x`` → ``ON DUPLICATE KEY
  UPDATE ... = VALUES(x)``（convert_on_conflict）
- ``date()`` 运算 → ``DATE_FORMAT/DATE_SUB/STR_TO_DATE``
  （_convert_sqlite_date_functions）
- ``COLLATE NOCASE`` 剥离（_strip_collate_nocase；MySQL utf8mb4 默认
  不区分大小写）
- 保留字 ``sync_meta.key/value`` 加反引号（_quote_reserved_words）

⚠️ 新增任何 SQLite 专有 SQL（如新的内置函数、新的冲突子句）前，必须同步
扩展 backend 转换器（database/backend.py ``_convert_sql`` 管线），否则
MySQL 主库模式（enabled=true）下该语句会原样下发导致执行失败。

DDL 生成约定
------------
- 类型映射显式：INTEGER→INT、TEXT→VARCHAR/TEXT/LONGTEXT、
  REAL→DOUBLE、TINYINT；AUTO_INCREMENT 仅 MySQL（submission_log /
  aftersale_records 的 id），SQLite 侧保持 INTEGER PRIMARY KEY rowid 语义。
- 不做类型优化（用户决策 4）：保持与历史 DDL 逐字节语义等价。
- 表选项固定 ``ENGINE=InnoDB DEFAULT CHARSET=utf8mb4``。
"""

from dataclasses import dataclass
from typing import List, Tuple

# 表名清单：与 backend.MYSQL_DDL 历史键序一致（billiard_tables 在前，
# 保证 ``for ddl in backend.MYSQL_DDL.values()`` 的执行顺序不变）
TABLE_NAMES: List[str] = [
    "billiard_tables",
    "sync_meta",
    "xqzg_status",
    "kd_status",
    "submission_log",
    "device_mapping",
    "health_alerts",
    "aftersale_records",
    "ledger_records",
    # 工作留痕（design/worklog_hub_v1.html，2026-11-06）：记录 + 成员两张表。
    # 必须插在 chat_archive_* 之前——tests/test_schema_meta.py 与
    # table_db._CREATE_CHAT_ARCHIVE_SQL 都依赖「归档三表恒为 TABLE_NAMES 尾部」
    "worklog_records",
    "worklog_members",
    # 企微售后群消息归档（来源可插拔入站契约，2026-10-06 剪贴板采集器落地）
    "chat_archive_messages",
    "chat_archive_tags",
    "chat_archive_cursor",
]

# 归档表分组：table_db 建表脚本与测试按此常量取表名，避免三处硬编码漂移
CHAT_ARCHIVE_TABLES: Tuple[str, ...] = (
    "chat_archive_messages",
    "chat_archive_tags",
    "chat_archive_cursor",
)

# 工作留痕表分组：与归档表同理，table_db 建表脚本按此常量取表名
WORKLOG_TABLES: Tuple[str, ...] = (
    "worklog_records",
    "worklog_members",
)

# MySQL 保留字列：生成 MySQL DDL 时列名需加反引号（与 backend 转换器
# _quote_reserved_words 只处理 sync_meta key/value 的口径一致）
_MYSQL_RESERVED_COLUMNS = frozenset({"key"})

# MySQL 表选项（所有表统一）
_MYSQL_TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"


@dataclass(frozen=True)
class ColumnDef:
    """单列定义（两方言独立描述）

    Attributes:
        name: 列名
        sqlite_type: SQLite 类型（INTEGER / TEXT / REAL）
        mysql_type: MySQL 类型（INT / VARCHAR(n) / TEXT / LONGTEXT /
            TINYINT / DOUBLE）
        sqlite_default: SQLite DEFAULT 子句的 SQL 字面量（'' / '[]' /
            '否' / 0 等）；None 表示不写 DEFAULT
        mysql_default: MySQL DEFAULT 子句的 SQL 字面量；None 表示不写
            DEFAULT（MySQL 下 TEXT/LONGTEXT 列不允许字面量默认值）
        sqlite_extra: SQLite 附加子句（如 PRIMARY KEY）
        mysql_extra: MySQL 附加子句（如 PRIMARY KEY / AUTO_INCREMENT
            PRIMARY KEY）
    """

    name: str
    sqlite_type: str
    mysql_type: str
    sqlite_default: str | None = None
    mysql_default: str | None = None
    sqlite_extra: str = ""
    mysql_extra: str = ""
    # 第一批新墓碑列自身需要 NOT NULL；历史列不在本批统一加约束。
    not_null: bool = False


@dataclass(frozen=True)
class IndexDef:
    """索引定义（两方言独立描述；某方言无此索引时对应字段留空）

    Attributes:
        sqlite_name: SQLite 索引名；空串表示 SQLite 侧无此索引
        sqlite_cols: SQLite 索引列（顺序敏感）
        mysql_name: MySQL 索引名；空串表示 MySQL 侧无此索引
        mysql_cols: MySQL 索引列（顺序敏感）
    """

    sqlite_name: str
    sqlite_cols: Tuple[str, ...] = ()
    mysql_name: str = ""
    mysql_cols: Tuple[str, ...] = ()
    sqlite_unique: bool = False
    mysql_unique: bool = False
    # MySQL 表达式索引（如售后记录日期）；普通列索引保持 mysql_cols。
    mysql_expression: str = ""


# ==================== 列元数据（单一来源） ====================

TABLE_COLUMNS = {
    "billiard_tables": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="PRIMARY KEY"),
        ColumnDef("name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("roomName", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("onlineStatusName", "TEXT", "VARCHAR(255)", "''", "''"),
        # MySQL remark 为 TEXT 不允许 DEFAULT 子句，与历史 DDL 一致
        ColumnDef("remark", "TEXT", "TEXT", "''", None),
        ColumnDef("cameraPassExt", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("snk_code", "TEXT", "VARCHAR(128)", "''", "''"),
        ColumnDef("code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("city", "TEXT", "VARCHAR(255)", "''", "''"),
        # 设备版本（wechat listext deviceVersion，如 "200070-20061-100836"）
        ColumnDef("deviceVersion", "TEXT", "VARCHAR(255)", "''", "''"),
        # 设备状态（wechat listext status：0=正常启动 2=退单，TEXT 存储）
        ColumnDef("status", "TEXT", "VARCHAR(16)", "''", "''"),
        # 安装时间（wechat listext createTime 'YYYY-MM-DD HH:MM:SS'，安装
        # 清单页数据源。2026-10-11 实测：9 月接口 createTime 台子数 143 与
        # 人工清单《球房安装清单202609.xlsx》143 行逐台日期吻合）
        ColumnDef("createTime", "TEXT", "VARCHAR(32)", "''", "''"),
        # 球房地址（wechat listext roomAddress；安装清单导出「球房地址」列）
        ColumnDef("roomAddress", "TEXT", "TEXT", "''", None),
        # 销售（wechat listext sales；安装清单「销售-归属/销售-催款」同源）
        ColumnDef("sales", "TEXT", "VARCHAR(255)", "''", "''"),
        # 销售转移（xqzg status/ 接口 sales_transfer，如 "谢正钱 → 贾高阳"；
        # listext 无此字段——由 save_xqzg 回填，save_all 全量替换时保护旧值）
        ColumnDef("sales_transfer", "TEXT", "VARCHAR(255)", "''", "''"),
        # 球桌类型（wechat listext tableType）：'2'=手动版本设备，面板筛选
        # 判定依据。另有 '斯诺克' 等非数字取值，须 TEXT 存储按字符串比较
        ColumnDef("tableType", "TEXT", "VARCHAR(16)", "''", "''"),
    ],
    "sync_meta": [
        ColumnDef("key", "TEXT", "VARCHAR(128)", sqlite_extra="PRIMARY KEY",
                  mysql_extra="PRIMARY KEY"),
        ColumnDef("value", "TEXT", "TEXT"),
    ],
    "xqzg_status": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="PRIMARY KEY"),
        ColumnDef("file_path", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("table_id", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("club_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("pic_total", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("normal_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("normal_total", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("except_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("operation_rate", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("untreated_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("operation_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("accuracy_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("already_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("rubbish_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("error_rate", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("target_directory", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("status", "TEXT", "VARCHAR(32)", "''", "''"),
        # ToDesk 号（球桌管理 todesk 列数据源）：xqzg API todesk_id 字段
        # 优先，remark「我的识别码」兜底，save_xqzg 解析后落库
        ColumnDef("todesk_id", "TEXT", "VARCHAR(64)", "''", "''"),
        # ToDesk 开启状态（xqzg API todesk_status：True=开启；'1'/'0'/'' 存储）
        # ⚠️ 该字段依赖设备上报且关闭不产生上报（恒停 true），仅作兜底；
        # 界面显示口径以 todesk_action（服务端记录的最后一次指令值）为准
        ColumnDef("todesk_status", "TEXT", "VARCHAR(8)", "''", "''"),
        # ToDesk 最后一次指令值（value/ 下发即记录：20=开 80=关，与网页端
        # todesk_action 显示口径一致；'20'/'80'/'' 存储）
        ColumnDef("todesk_action", "TEXT", "VARCHAR(8)", "''", "''"),
        # 8 类文件清单存 JSON：SQLite TEXT 带默认 '[]'；MySQL LONGTEXT
        # 不允许 DEFAULT 子句（读取端 json.loads(None) 兼容）
        ColumnDef("normal_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("except_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("untreated_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("operation_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("accuracy_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("already_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("rubbish_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("version_files", "TEXT", "LONGTEXT", "'[]'", None),
    ],
    "kd_status": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        # 只有非占位、归一后的真实设备码才填；NULL 允许同分区多行占位并存。
        ColumnDef("device_uid", "TEXT", "VARCHAR(255)", None, None),
        ColumnDef("file_path", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("table_id", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("club_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("pic_total", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("normal_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("normal_total", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("except_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("operation_rate", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("untreated_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("operation_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("accuracy_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("already_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("rubbish_count", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("error_rate", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("target_directory", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("status", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("normal_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("except_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("untreated_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("operation_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("accuracy_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("already_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("rubbish_files", "TEXT", "LONGTEXT", "'[]'", None),
        ColumnDef("version_files", "TEXT", "LONGTEXT", "'[]'", None),
    ],
    "submission_log": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        # 跨端日志身份：回写按 log_uuid 幂等追加，不再拿两端不同的 id 做 INSERT IGNORE。
        ColumnDef("log_uuid", "TEXT", "CHAR(64)", "''", "(UUID())"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("table_id", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("club_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("category", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("file_name", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("file_path_date", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("collect_ok", "INTEGER", "TINYINT", "0", "0"),
        ColumnDef("upload_zip", "TEXT", "VARCHAR(512)"),
        ColumnDef("upload_ok", "INTEGER", "TINYINT"),
    ],
    "device_mapping": [
        ColumnDef("device_code", "TEXT", "VARCHAR(255)",
                  sqlite_extra="PRIMARY KEY", mysql_extra="PRIMARY KEY"),
        ColumnDef("local_dir", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("source", "TEXT", "VARCHAR(32)", "'auto'", "'auto'"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
    "health_alerts": [
        ColumnDef("name", "TEXT", "VARCHAR(255)",
                  sqlite_extra="PRIMARY KEY", mysql_extra="PRIMARY KEY"),
        ColumnDef("roomName", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("onlineStatusName", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("health", "REAL", "DOUBLE", "0", "0"),
        ColumnDef("resolved_health", "REAL", "DOUBLE"),
        # resolved_at：「已处理」标记时间快照（'' 表示未标记）；48 小时后
        # health 仍与 resolved_health 一致则判定数据源未刷新，
        # 带 * 重新展示（stale）
        ColumnDef("resolved_at", "TEXT", "VARCHAR(32)", "''", "''"),
        # device_code：xqzg update_health 接口入参（billiard_tables.code），
        # 点击「已处理」时按此码调接口将服务端健康度重置为 4000
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
    "aftersale_records": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        # 同步身份：存量按旧业务键确定性回填，新记录随机 UUID；两端不再靠 id 撞车。
        # 建表默认生成 32 位非空 hex，避免裸 INSERT 省略身份列时撞上 length>0 CHECK；
        # 老库 ADD COLUMN 迁移仍走 MIGRATIONS 的常量 '' 再统一回填。
        ColumnDef("record_uuid", "TEXT", "CHAR(64)", "(lower(hex(randomblob(16))))", "(UUID())", not_null=True),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("occurred_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("creator", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("issue_type", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("table_no", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("room_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("region", "TEXT", "VARCHAR(255)", "''", "''"),
        # problem/cause/solution：SQLite TEXT 带 DEFAULT ''；MySQL TEXT
        # 不允许 DEFAULT 子句，与历史 DDL 一致
        ColumnDef("problem", "TEXT", "TEXT", "''", None),
        ColumnDef("cause", "TEXT", "TEXT", "''", None),
        # 值域已由 chk_aftersale_flags 限定为 是/否，MySQL 宽度由 255 收敛到 8（保留默认值）
        ColumnDef("resolved", "TEXT", "VARCHAR(8)", "'否'", "'否'"),
        ColumnDef("is_initiative", "TEXT", "VARCHAR(8)", "'否'", "'否'"),
        ColumnDef("is_our_problem", "TEXT", "VARCHAR(8)", "'是'", "'是'"),
        ColumnDef("solution", "TEXT", "TEXT", "''", None),
        ColumnDef("resolver", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("response_time", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("snk_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("cycle_start", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
        # 重要标记（需求：勾选「重要」后在记录与统计列表该条显示淡黄色底色）
        ColumnDef("is_important", "INTEGER", "TINYINT", "0", "0", not_null=True),
        # 软删除回收站（Web 端删除先进回收站，deleted=1；桌面端仅读取过滤）
        ColumnDef("deleted", "INTEGER", "TINYINT", "0", "0", not_null=True),
        ColumnDef("deleted_at", "TEXT", "DATETIME", None, None),
    ],
    # 跑视频记录（跑视频面板，双后端）：字段来源 在线模板.xlsx 的
    # 问题/未复现/精度/使用 四个数据 sheet（sheet 名即 category 分类；
    # 精度/使用 多一列「复现」）。description/repro/remark 为长文本，
    # MySQL TEXT 不允许 DEFAULT 子句（与 aftersale_records 口径一致）。
    "ledger_records": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        # 建表默认生成 32 位非空 hex，避免裸 INSERT 省略身份列时撞上 length>0 CHECK；
        # 老库 ADD COLUMN 迁移仍走 MIGRATIONS 的常量 '' 再统一回填。
        ColumnDef("record_uuid", "TEXT", "CHAR(64)", "(lower(hex(randomblob(16))))", "(UUID())", not_null=True),
        ColumnDef("category", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("kind", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("room_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("video_name", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("frame", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("description", "TEXT", "TEXT", "''", None),
        ColumnDef("repro", "TEXT", "TEXT", "''", None),
        ColumnDef("new_program", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("remark", "TEXT", "TEXT", "''", None),
        ColumnDef("signer", "TEXT", "VARCHAR(64)", "''", "''"),
        # 视频/记录日期（需求7：用户看昨天的视频时手动指定，默认当天；
        # 与 aftersale_records.occurred_at 同语义，按天统计据此过滤）
        ColumnDef("occurred_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
        # 墓碑删除：离线删除可随回写传播，避免恢复后物理删除记录复活。
        ColumnDef("deleted", "INTEGER", "TINYINT", "0", "0", not_null=True),
        ColumnDef("deleted_at", "TEXT", "DATETIME", None, None),
    ],
    # ==================== 工作留痕（量化记录，2026-11-06） ====================
    # 设计稿 design/worklog_hub_v1.html。work_date 定长 'YYYY-MM-DD' 字符串：
    # 字典序即时间序，日/周/月区间在 database/worklog_db.py 用纯 datetime 算好
    # 再下发，两方言都不需要 date()/strftime 这类 SQLite 专有函数。
    "worklog_records": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        ColumnDef("work_date", "TEXT", "VARCHAR(32)", "''", "''"),
        # member_id 关联 worklog_members.id；成员停用后历史记录仍指向它，
        # 故不加外键约束（停用 ≠ 删除，归属必须保住）
        ColumnDef("member_id", "INTEGER", "INT", "0", "0"),
        ColumnDef("title", "TEXT", "VARCHAR(512)", "''", "''"),
        ColumnDef("project", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("category", "TEXT", "VARCHAR(64)", "''", "''"),
        # hours 允许半天粒度（对话框步进 0.5），REAL/DOUBLE 而非整型
        ColumnDef("hours", "REAL", "DOUBLE", "0", "0"),
        ColumnDef("progress", "INTEGER", "INT", "0", "0"),
        ColumnDef("status", "TEXT", "VARCHAR(32)", "''", "''"),
        # note 是长文本：MySQL TEXT 不允许 DEFAULT 子句（同 ledger.description）
        ColumnDef("note", "TEXT", "TEXT", "''", None),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
        # 软删除（稿 §4.1）：列表与统计一律带 deleted = 0，删错可从库里捞回
        ColumnDef("deleted", "INTEGER", "TINYINT", "0", "0", not_null=True),
    ],
    "worklog_members": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        ColumnDef("name", "TEXT", "VARCHAR(128)", "''", "''"),
        ColumnDef("alias", "TEXT", "VARCHAR(128)", "''", "''"),
        # active=0 表示停用：不出现在录入下拉里，但既有记录的归属照常显示
        ColumnDef("active", "INTEGER", "TINYINT", "1", "1"),
        ColumnDef("sort", "INTEGER", "INT", "0", "0"),
    ],
    # ==================== 企微售后群消息归档（剪贴板采集器，2026-10-06） ====================
    # 入站契约与来源可插拔：source 区分采集适配器（wecom_clip = 企微客户端剪贴板
    # RPA / manual = 人工导出导入 / official = 官方会话存档 SDK），下游
    # 存储→打标→报告 零分支。设计见
    # docs/企微售后群消息归档-剪贴板采集器设计与落地2026-10-06.md
    "chat_archive_messages": [
        # msg_id：采集侧指纹 sha1[:20]（ContentFingerprint，刻意不含年份——
        # 年份由采集时刻推断，含年份会让推断口径变化时去重失效）。
        # 跨批次幂等 INSERT 的主键，同一批消息重复采集不会产生重复行。
        ColumnDef("msg_id", "TEXT", "VARCHAR(64)",
                  sqlite_extra="PRIMARY KEY", mysql_extra="PRIMARY KEY"),
        ColumnDef("source", "TEXT", "VARCHAR(32)", "''", "''"),
        # room_id 是唯一分组维度（room_name 会随群改名撕裂、重名会合并，
        # 仅作展示；见 database/aftersale_db.py 的 TRIM(room_name) 分组教训）
        ColumnDef("room_id", "TEXT", "VARCHAR(128)", "''", "''"),
        ColumnDef("room_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("sender_id", "TEXT", "VARCHAR(128)", "''", "''"),
        # sender_name = 剥离外部联系人后缀的显示名；
        # sender_raw = 剪贴板原文（如「江苏~朱华国@微信@微信联系人」）
        ColumnDef("sender_name", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("sender_raw", "TEXT", "VARCHAR(255)", "''", "''"),
        # sender_kind：internal（企业内成员）/ external（@微信@微信联系人 后缀）
        ColumnDef("sender_kind", "TEXT", "VARCHAR(32)", "''", "''"),
        # msg_type：text / image / video / file / voice / link / empty / other
        ColumnDef("msg_type", "TEXT", "VARCHAR(32)", "''", "''"),
        # MySQL TEXT 不允许 DEFAULT（与 ledger_records.description 口径一致）
        ColumnDef("content", "TEXT", "TEXT", "''", None),
        # 媒体文件 P0 只存计数不拉取（设计文档 §四 R4：避免库内含客户 PII 介质）
        ColumnDef("media_count", "INTEGER", "INT", "0", "0"),
        # msg_ts 定长 'YYYY-MM-DD HH:MM:SS'（字符串排序即时间排序）
        ColumnDef("msg_ts", "TEXT", "VARCHAR(32)", "''", "''"),
        # 剪贴板时间戳只有 M/D；本列标记该条年份是否由采集时刻推断而来
        ColumnDef("msg_ts_inferred_year", "INTEGER", "TINYINT", "0", "0"),
        # mentions：@提及列表（TEXT + MySQL TEXT，口径同上）
        ColumnDef("mentions", "TEXT", "TEXT", "''", None),
        # 采集批次标识 out/<时间戳>/batch_NN，用于回溯与漏采核对
        ColumnDef("pull_batch", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
    "chat_archive_tags": [
        ColumnDef("id", "INTEGER", "INT", sqlite_extra="PRIMARY KEY",
                  mysql_extra="AUTO_INCREMENT PRIMARY KEY"),
        ColumnDef("msg_id", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("category", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("matched_rule", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("confidence", "REAL", "DOUBLE", "0", "0"),
        # tagged_by：rule（规则命中）/ llm（兜底分类）/ human（人工确认）
        ColumnDef("tagged_by", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
    "chat_archive_cursor": [
        # scope：断点作用域（如 after_sales）。本表是断档自愈的唯一依据，
        # 必须豁免 database/data_retention.py 的清理——该模块的表白名单
        # （_SIZE_TABLES / _STATUS_TABLES）为硬编码且不含本表，
        # 回归断言见 tests/test_chat_archive_db.py
        ColumnDef("scope", "TEXT", "VARCHAR(128)",
                  sqlite_extra="PRIMARY KEY", mysql_extra="PRIMARY KEY"),
        ColumnDef("next_cursor", "TEXT", "VARCHAR(255)", "''", "''"),
        ColumnDef("last_msg_ts", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("last_success_ts", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
    # 仅本地 SQLite 的离线写队列：不进 TABLE_NAMES，绝不在生产 MySQL 建表。
    "sync_outbox": [
        ColumnDef("seq", "INTEGER", "INT", sqlite_extra="PRIMARY KEY AUTOINCREMENT"),
        ColumnDef("op_uuid", "TEXT", "CHAR(64)", "''"),
        ColumnDef("table_name", "TEXT", "VARCHAR(32)", "''"),
        ColumnDef("row_key", "TEXT", "VARCHAR(64)", "''"),
        ColumnDef("op_type", "TEXT", "VARCHAR(16)", "''"),
        ColumnDef("payload_json", "TEXT", "TEXT", "''"),
        ColumnDef("status", "TEXT", "VARCHAR(16)", "'pending'"),
        ColumnDef("retry_count", "INTEGER", "INT", "0"),
        ColumnDef("last_error", "TEXT", "TEXT", "''"),
        ColumnDef("created_at", "TEXT", "VARCHAR(32)", "''"),
        ColumnDef("applied_at", "TEXT", "VARCHAR(32)", None),
    ],
    # ToDesk 当前态物化表（P1-6）：把每设备最新非空 todesk_id/status/action 预聚合，
    # 读取侧不再每次全扫 xqzg_status 历史分区。区分指令态 todesk_action 与上报态
    # todesk_status（关闭不上报），source_file_path 防止补拉旧分区覆盖新值。
    "device_todesk_current": [
        ColumnDef("device_code", "TEXT", "VARCHAR(255)", sqlite_extra="PRIMARY KEY",
                  mysql_extra="PRIMARY KEY"),
        ColumnDef("todesk_id", "TEXT", "VARCHAR(64)", "''", "''"),
        ColumnDef("todesk_status", "TEXT", "VARCHAR(16)", "''", "''"),
        ColumnDef("todesk_action", "TEXT", "VARCHAR(16)", "''", "''"),
        ColumnDef("source_file_path", "TEXT", "VARCHAR(32)", "''", "''"),
        ColumnDef("updated_at", "TEXT", "VARCHAR(32)", "''", "''"),
    ],
}

# 只存在于本地 SQLite，不参与生产 MySQL 建表。
LOCAL_ONLY_TABLES = ("sync_outbox",)

# 辅助派生表：双方言都建（由 table_db 初始化显式创建），不进 TABLE_NAMES，
# 不参与对外同步契约，也不占用 TABLE_NAMES 尾部归档表的位置约束。
AUX_TABLES: Tuple[str, ...] = ("device_todesk_current",)

# 第二批统一业务约束：(约束名, 双方言 CHECK 表达式)。表达式显式含 IS NOT NULL，
# 防止 SQL CHECK 对 NULL 默认放行；MySQL 8.0.43 与 SQLite 都会强制执行。
TABLE_CHECKS = {
    "aftersale_records": [
        ("chk_aftersale_record_uuid", "length(record_uuid) > 0"),
        ("chk_aftersale_flags",
         "resolved IS NOT NULL AND resolved IN ('是','否') AND "
         "is_initiative IS NOT NULL AND is_initiative IN ('是','否') AND "
         "is_our_problem IS NOT NULL AND is_our_problem IN ('是','否')"),
        ("chk_aftersale_deleted_flags",
         "deleted IS NOT NULL AND is_important IS NOT NULL AND "
         "deleted IN (0,1) AND is_important IN (0,1)"),
        ("chk_aftersale_deleted_at_state",
         "(deleted = 0 AND deleted_at IS NULL) OR "
         "(deleted = 1 AND deleted_at IS NOT NULL)"),
    ],
    "ledger_records": [
        ("chk_ledger_record_uuid", "length(record_uuid) > 0"),
        ("chk_ledger_deleted_flags", "deleted IS NOT NULL AND deleted IN (0,1)"),
        ("chk_ledger_deleted_at_state",
         "(deleted = 0 AND deleted_at IS NULL) OR "
         "(deleted = 1 AND deleted_at IS NOT NULL)"),
    ],
    "worklog_records": [
        ("chk_worklog_deleted", "deleted IS NOT NULL AND deleted IN (0,1)"),
        ("chk_worklog_progress", "progress IS NOT NULL AND progress BETWEEN 0 AND 100"),
        ("chk_worklog_hours", "hours IS NOT NULL AND hours >= 0 AND hours <= 24"),
    ],
}

# (约束名, 子表列, 父表, 父表列, 引用动作)：仅限明确父子关系的归档标签。
TABLE_FOREIGN_KEYS = {
    "chat_archive_tags": [
        ("fk_chat_tags_message", "msg_id", "chat_archive_messages", "msg_id",
         "ON DELETE CASCADE"),
    ],
}

# ==================== 索引元数据（单一来源） ====================

TABLE_INDEXES = {
    "billiard_tables": [
        # 设备反查（非唯一：snk_code/code 均可能存在占位或历史重复值，不加 UNIQUE）
        IndexDef("idx_billiard_snk_code", ("snk_code",),
                 "idx_billiard_snk_code", ("snk_code",)),
        IndexDef("idx_billiard_code", ("code",),
                 "idx_billiard_code", ("code",)),
    ],
    "xqzg_status": [
        # 日期分区列表/分页与单设备最新分区：生产大表必须覆盖的两条主查询。
        IndexDef("idx_xqzg_file_path_id", ("file_path", "id"),
                 "idx_xqzg_file_path_id", ("file_path", "id")),
        IndexDef("idx_xqzg_device_path_id", ("device_code", "file_path", "id"),
                 "idx_xqzg_device_path_id", ("device_code", "file_path", "id")),
    ],
    "kd_status": [
        # SQLite 覆盖索引 (file_path, id)：日期分区 + 默认 id 排序的分页
        # 查询无需回表；MySQL 侧为单列索引（历史 DDL 保持一致）
        IndexDef("idx_kd_status_path_id", ("file_path", "id"),
                 "idx_kd_file_path", ("file_path",)),
        # P2-8：设备趋势/最新状态用 (device_code, file_path, id) 复合索引替代单列 device_code
        IndexDef("idx_kd_device_path_id", ("device_code", "file_path", "id"),
                 "idx_kd_device_path_id", ("device_code", "file_path", "id")),
        # device_uid 为 NULL 的占位行可并存；真实设备在日期分区唯一。
        IndexDef("uk_kd_file_device_uid", ("file_path", "device_uid"),
                 "uk_kd_file_device_uid", ("file_path", "device_uid"),
                 sqlite_unique=True, mysql_unique=True),
    ],
    "submission_log": [
        IndexDef("idx_submission_device_time", ("device_code", "created_at"),
                 "idx_sub_device_time", ("device_code", "created_at")),
        IndexDef("uk_submission_log_uuid", ("log_uuid",),
                 "uk_submission_log_uuid", ("log_uuid",),
                 sqlite_unique=True, mysql_unique=True),
        # P2-8：近 N 天 created_at 过滤 + device/table 分组统计的覆盖索引
        IndexDef("idx_sub_created_cover", ("created_at", "device_code", "table_id"),
                 "idx_sub_created_cover", ("created_at", "device_code", "table_id")),
    ],
    "aftersale_records": [
        # SQLite 覆盖索引含 id；MySQL 侧仅为 cycle_start（历史 DDL 保持一致）
        IndexDef("idx_aftersale_cycle", ("cycle_start", "id"),
                 "idx_aftersale_cycle", ("cycle_start",)),
        IndexDef("idx_aftersale_table_no", ("table_no",),
                 "idx_aftersale_table_no", ("table_no",)),
        # /api/sync 增量游标：updated_at + id 等值/范围排序共用。
        IndexDef("idx_aftersale_updated_id", ("updated_at", "id"),
                 "idx_aftersale_updated_id", ("updated_at", "id")),
        # P2-8：默认列表 WHERE deleted=0 ORDER BY created_at DESC, id DESC 消除 filesort
        IndexDef("idx_aftersale_deleted_created", ("deleted", "created_at", "id"),
                 "idx_aftersale_deleted_created", ("deleted", "created_at", "id")),
        # Web 生产补充索引回填到统一元数据；SQLite 保持原有轻量索引集。
        IndexDef("", (), "idx_occurred", ("occurred_at",)),
        IndexDef("", (), "idx_aftersale_region", ("region",)),
        IndexDef("", (), "idx_aftersale_issue_type", ("issue_type",)),
        IndexDef("", (), "idx_aftersale_record_date", (),
                 mysql_expression=("substr(CASE WHEN occurred_at LIKE '____-__-__%' "
                                   "THEN occurred_at ELSE created_at END, 1, 10)")),
        IndexDef("uk_aftersale_record_uuid", ("record_uuid",),
                 "uk_aftersale_record_uuid", ("record_uuid",),
                 sqlite_unique=True, mysql_unique=True),
    ],
    "ledger_records": [
        # 分类筛选与署名统计（模板「计数」sheet 按署名汇总四分类）
        IndexDef("idx_ledger_category", ("category", "id"),
                 "idx_ledger_category", ("category",)),
        IndexDef("idx_ledger_signer", ("signer",),
                 "idx_ledger_signer", ("signer",)),
        IndexDef("idx_ledger_updated_id", ("updated_at", "id"),
                 "idx_ledger_updated_id", ("updated_at", "id")),
        IndexDef("uk_ledger_record_uuid", ("record_uuid",),
                 "uk_ledger_record_uuid", ("record_uuid",),
                 sqlite_unique=True, mysql_unique=True),
    ],
    "worklog_records": [
        # P2-8：等值软删除在前、范围日期在后（记录/时间轴/思维导图/统计四页共用）
        IndexDef("idx_worklog_deleted_date", ("deleted", "work_date"),
                 "idx_worklog_deleted_date", ("deleted", "work_date")),
        # 成员维度：member_id 等值 + deleted 等值 + work_date 范围
        IndexDef("idx_worklog_member_deleted_date", ("member_id", "deleted", "work_date"),
                 "idx_worklog_member_deleted_date",
                 ("member_id", "deleted", "work_date")),
    ],
    "chat_archive_messages": [
        # 报告主查询：按群 + 时间段（room_id 分组，room_name 仅展示）
        IndexDef("idx_chat_archive_room_ts", ("room_id", "msg_ts"),
                 "idx_chat_archive_room_ts", ("room_id", "msg_ts")),
        # 增量采集断点探测：按来源取已归档最大 msg_ts
        IndexDef("idx_chat_archive_source_ts", ("source", "msg_ts"),
                 "idx_chat_archive_source_ts", ("source", "msg_ts")),
    ],
    "chat_archive_tags": [
        # 报告维度：按问题类型 × id 分页；按 msg_id 回查消息
        IndexDef("idx_chat_tags_msg", ("msg_id",),
                 "idx_chat_tags_msg", ("msg_id",)),
        IndexDef("idx_chat_tags_category", ("category", "id"),
                 "idx_chat_tags_category", ("category",)),
        IndexDef("uk_chat_tags_msg_category_by", ("msg_id", "category", "tagged_by"),
                 "uk_chat_tags_msg_category_by", ("msg_id", "category", "tagged_by"),
                 sqlite_unique=True, mysql_unique=True),
    ],
    "sync_outbox": [
        IndexDef("idx_sync_outbox_status_seq", ("status", "seq")),
    ],
}

# 已被新复合索引替代的旧索引：{表: {旧索引名: 必须已存在的新索引名}}，先验新再删旧。
OBSOLETE_INDEXES = {
    "kd_status": {"idx_kd_device_code": "idx_kd_device_path_id"},
    "worklog_records": {
        "idx_worklog_date_deleted": "idx_worklog_deleted_date",
        "idx_worklog_member_date": "idx_worklog_member_deleted_date",
    },
}


# ==================== 迁移注册表（列级元数据单一来源） ====================

# 历史迁移（table_db._ensure_initialized SQLite 侧 / _ensure_mysql_tables
# MySQL 侧）把「旧库补列」的列级元数据散落在两处 ALTER/DROP 块里。此处按
# 表按列统一登记：SQLite 侧与 MySQL 侧共用同一列集合，各自方言的
# ALTER TABLE ADD COLUMN 由 sqlite_alter_sql/mysql_alter_sql 生成。
#
# 部署约定不变（红线）：SQLite 模式由 _ensure_initialized 自动迁移；
# MySQL 模式不自动 DDL（表结构上线时人工 ALTER），_ensure_mysql_tables
# 的补列逻辑仅作幂等兜底，不影响「上线手动 ALTER」的既有流程。
#
# 注意：非「简单补列」的迁移不在此登记——billiard_tables 缺 name 的
# DROP 重建、xqzg_fts 缺列时删除由 _setup_fts 重建等结构性修复仍由
# table_db 迁移函数内联处理。
@dataclass(frozen=True)
class ColumnMigration:
    """列级迁移注册条目（两方言共用同一列，各带方言类型/默认值）

    Attributes:
        table: 表名
        col: 列名
        sqlite_type: SQLite ADD COLUMN 类型（TEXT / INTEGER / REAL）
        sqlite_default: SQLite DEFAULT 字面量；None 表示不写 DEFAULT
        mysql_type: MySQL ADD COLUMN 类型（VARCHAR(n) / LONGTEXT /
            TINYINT / DOUBLE）
        mysql_default: MySQL DEFAULT 字面量；None 表示不写 DEFAULT
            （MySQL TEXT/LONGTEXT 列不允许 DEFAULT 子句）
    """

    table: str
    col: str
    sqlite_type: str
    sqlite_default: str | None
    mysql_type: str
    mysql_default: str | None
    not_null: bool = False


# 按表登记：列顺序与历史迁移执行顺序一致（KD_EXTRA_FIELDS 在前、
# file_path 在后，保证旧库补列后的最终列集合与历史一致）。
MIGRATIONS: dict = {
    "billiard_tables": [
        ColumnMigration("billiard_tables", "snk_code", "TEXT", "''",
                        "VARCHAR(128)", "''"),
        ColumnMigration("billiard_tables", "code", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        ColumnMigration("billiard_tables", "city", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        ColumnMigration("billiard_tables", "deviceVersion", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        ColumnMigration("billiard_tables", "status", "TEXT", "''",
                        "VARCHAR(16)", "''"),
        # 安装清单三列（2026-10-11 安装清单页）：SQLite 侧由
        # _migrate_sqlite_add_columns 自动补列；MySQL 侧上线时人工 ALTER，
        # 此处登记幂等兜底（与既有部署约定一致）
        ColumnMigration("billiard_tables", "createTime", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        ColumnMigration("billiard_tables", "roomAddress", "TEXT", "''",
                        "TEXT", None),
        ColumnMigration("billiard_tables", "sales", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        # 销售转移（xqzg status/ 回填，2026-10-11 二期）
        ColumnMigration("billiard_tables", "sales_transfer", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        # 球桌类型（手动版本筛选判定依据，见 TABLE_COLUMNS 注释）
        ColumnMigration("billiard_tables", "tableType", "TEXT", "''",
                        "VARCHAR(16)", "''"),
    ],
    "health_alerts": [
        # 旧库补 device_code（xqzg update_health 接口入参，见 TABLE_COLUMNS）
        ColumnMigration("health_alerts", "device_code", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        # 旧库补 resolved_at（已处理时间快照，48 小时 stale 判定用）
        ColumnMigration("health_alerts", "resolved_at", "TEXT", "''",
                        "VARCHAR(32)", "''"),
    ],
    "aftersale_records": [
        ColumnMigration("aftersale_records", "is_initiative", "TEXT", "'否'",
                        "VARCHAR(255)", "'否'"),
        ColumnMigration("aftersale_records", "is_our_problem", "TEXT", "'是'",
                        "VARCHAR(255)", "'是'"),
        ColumnMigration("aftersale_records", "occurred_at", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        ColumnMigration("aftersale_records", "updated_at", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        # 重要标记列（SQLite 自动补列；MySQL 上线时人工 ALTER，此处登记幂等兜底）
        ColumnMigration("aftersale_records", "is_important", "INTEGER", "0",
                        "TINYINT", "0", not_null=True),
        # 软删除列也必须进入老库迁移：查询层固定过滤 deleted=0，缺列会让
        # SQLite 兜底直接报 no such column；类型与 TABLE_COLUMNS 保持一致。
        ColumnMigration("aftersale_records", "deleted", "INTEGER", "0",
                        "TINYINT", "0", not_null=True),
        ColumnMigration("aftersale_records", "deleted_at", "TEXT", None,
                        "DATETIME", None),
        ColumnMigration("aftersale_records", "record_uuid", "TEXT", "''",
                        "CHAR(64)", "''", not_null=True),
    ],
    "xqzg_status": [
        ColumnMigration("xqzg_status", "device_code", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        ColumnMigration("xqzg_status", "target_directory", "TEXT", "''",
                        "VARCHAR(512)", "''"),
        ColumnMigration("xqzg_status", "status", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        # 8 类文件清单 JSON：SQLite TEXT 默认 '[]'；MySQL LONGTEXT 无默认
        ColumnMigration("xqzg_status", "normal_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "except_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "untreated_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "operation_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "accuracy_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "already_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "rubbish_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "version_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("xqzg_status", "file_path", "TEXT", "''",
                        "VARCHAR(64)", "''"),
        ColumnMigration("xqzg_status", "todesk_id", "TEXT", "''",
                        "VARCHAR(64)", "''"),
        ColumnMigration("xqzg_status", "todesk_status", "TEXT", "''",
                        "VARCHAR(8)", "''"),
        ColumnMigration("xqzg_status", "todesk_action", "TEXT", "''",
                        "VARCHAR(8)", "''"),
    ],
    "kd_status": [
        ColumnMigration("kd_status", "device_uid", "TEXT", None,
                        "VARCHAR(255)", None),
        ColumnMigration("kd_status", "device_code", "TEXT", "''",
                        "VARCHAR(255)", "''"),
        ColumnMigration("kd_status", "target_directory", "TEXT", "''",
                        "VARCHAR(512)", "''"),
        ColumnMigration("kd_status", "status", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        ColumnMigration("kd_status", "normal_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "except_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "untreated_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "operation_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "accuracy_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "already_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "rubbish_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "version_files", "TEXT", "'[]'",
                        "LONGTEXT", None),
        ColumnMigration("kd_status", "file_path", "TEXT", "''",
                        "VARCHAR(64)", "''"),
    ],
    "ledger_records": [
        # 视频/记录日期（需求7）：与 aftersale_records.occurred_at 同语义
        ColumnMigration("ledger_records", "occurred_at", "TEXT", "''",
                        "VARCHAR(32)", "''"),
        ColumnMigration("ledger_records", "record_uuid", "TEXT", "''",
                        "CHAR(64)", "''", not_null=True),
        ColumnMigration("ledger_records", "deleted", "INTEGER", "0",
                        "TINYINT", "0", not_null=True),
        ColumnMigration("ledger_records", "deleted_at", "TEXT", None,
                        "DATETIME", None),
    ],
    "submission_log": [
        ColumnMigration("submission_log", "log_uuid", "TEXT", "''",
                        "CHAR(64)", "''"),
    ],
}


def sqlite_alter_sql(m: ColumnMigration) -> str:
    """生成 SQLite 方言 ALTER TABLE ADD COLUMN"""
    ddl = f"ALTER TABLE {m.table} ADD COLUMN {m.col} {m.sqlite_type}"
    if m.not_null:
        ddl += " NOT NULL"
    if m.sqlite_default is not None:
        ddl += f" DEFAULT {m.sqlite_default}"
    return ddl


def mysql_alter_sql(m: ColumnMigration) -> str:
    """生成 MySQL 方言 ALTER TABLE ADD COLUMN"""
    ddl = f"ALTER TABLE {m.table} ADD COLUMN {_quote_mysql_name(m.col)} {m.mysql_type}"
    if m.not_null:
        ddl += " NOT NULL"
    if m.mysql_default is not None:
        ddl += f" DEFAULT {m.mysql_default}"
    return ddl


def sqlite_alter_for(table: str, col: str) -> str:
    """按表+列名取 SQLite ALTER SQL（迁移函数内特殊补列场景用）"""
    for m in MIGRATIONS.get(table, []):
        if m.col == col:
            return sqlite_alter_sql(m)
    raise KeyError(f"迁移注册表未登记列: {table}.{col}")


def mysql_alter_for(table: str, col: str) -> str:
    """按表+列名取 MySQL ALTER SQL（迁移函数内特殊补列场景用）"""
    for m in MIGRATIONS.get(table, []):
        if m.col == col:
            return mysql_alter_sql(m)
    raise KeyError(f"迁移注册表未登记列: {table}.{col}")


# ==================== DDL 生成 ====================

def _quote_mysql_name(name: str) -> str:
    """MySQL 列名加反引号（仅保留字列，如 sync_meta.key）"""
    return f"`{name}`" if name in _MYSQL_RESERVED_COLUMNS else name


def _render_sqlite_column(col: ColumnDef) -> str:
    """渲染 SQLite 单列定义"""
    parts = [col.name, col.sqlite_type]
    if col.not_null:
        parts.append("NOT NULL")
    if col.sqlite_default is not None:
        parts.append(f"DEFAULT {col.sqlite_default}")
    if col.sqlite_extra:
        parts.append(col.sqlite_extra)
    return " ".join(parts)


def _render_mysql_column(col: ColumnDef) -> str:
    """渲染 MySQL 单列定义"""
    parts = [_quote_mysql_name(col.name), col.mysql_type]
    if col.not_null:
        parts.append("NOT NULL")
    if col.mysql_default is not None:
        parts.append(f"DEFAULT {col.mysql_default}")
    if col.mysql_extra:
        parts.append(col.mysql_extra)
    return " ".join(parts)


def sqlite_create_index_sql(table: str, idx: IndexDef) -> str:
    """生成幂等 SQLite 索引 SQL；老库须先补列/回填再调用。"""
    if table not in TABLE_COLUMNS:
        raise KeyError(f"未知表名: {table}")
    if not idx.sqlite_name or not idx.sqlite_cols:
        raise ValueError(f"{table} 的索引缺少 SQLite 名称或列")
    unique = "UNIQUE " if idx.sqlite_unique else ""
    return (f"CREATE {unique}INDEX IF NOT EXISTS {idx.sqlite_name} "
            f"ON {table}({', '.join(idx.sqlite_cols)})")


def mysql_column_ddl(col: ColumnDef) -> str:
    """公开完整 MySQL 列定义（供历史列 NOT NULL/DEFAULT 幂等迁移复用）。"""
    return _render_mysql_column(col)


def _table_constraint_lines(table: str) -> List[str]:
    lines = []
    for name, expr in TABLE_CHECKS.get(table, []):
        lines.append(f"    CONSTRAINT {name} CHECK ({expr})")
    for name, col, ref_table, ref_col, action in TABLE_FOREIGN_KEYS.get(table, []):
        lines.append(
            f"    CONSTRAINT {name} FOREIGN KEY ({col}) "
            f"REFERENCES {ref_table} ({ref_col}) {action}")
    return lines


def to_sqlite_ddl(table: str, include_indexes: bool = True) -> str:
    """生成指定表的 SQLite 方言 DDL

    CREATE TABLE IF NOT EXISTS ...（幂等）；索引以独立
    CREATE INDEX IF NOT EXISTS 语句追加。老库迁移可将 include_indexes=False，
    先补列和回填唯一身份，再逐个调用 sqlite_create_index_sql。
    """
    if table not in TABLE_COLUMNS:
        raise KeyError(f"未知表名: {table}")
    cols = [_render_sqlite_column(c) for c in TABLE_COLUMNS[table]]
    extra = [line.strip() for line in _table_constraint_lines(table)]
    col_block = ",\n".join(f"    {c}" for c in (cols + extra))
    ddl = f"CREATE TABLE IF NOT EXISTS {table} (\n{col_block}\n);"
    if include_indexes:
        for idx in TABLE_INDEXES.get(table, []):
            if idx.sqlite_name and idx.sqlite_cols:
                ddl += "\n" + sqlite_create_index_sql(table, idx) + ";"
    return ddl


def mysql_create_index_sql(table: str, idx: IndexDef) -> str:
    """生成已有 MySQL 表的显式索引迁移 SQL。

    MySQL 的 CREATE INDEX 没有可移植的 IF NOT EXISTS；调用方必须先查
    information_schema.STATISTICS，避免重复执行和并发误报。
    """
    if table not in TABLE_COLUMNS:
        raise KeyError(f"未知表名: {table}")
    if not idx.mysql_name or not (idx.mysql_cols or idx.mysql_expression):
        raise ValueError(f"{table} 的索引缺少 MySQL 名称、列或表达式")
    unique = "UNIQUE " if idx.mysql_unique else ""
    target = idx.mysql_expression or ", ".join(idx.mysql_cols)
    # 表达式索引在 MySQL DDL 中需要额外一层括号。
    if idx.mysql_expression:
        target = f"({target})"
    return f"CREATE {unique}INDEX {idx.mysql_name} ON {table} ({target})"


def to_mysql_ddl(table: str) -> str:
    """生成指定表的 MySQL 方言 DDL

    CREATE TABLE IF NOT EXISTS ...（幂等）；索引内联为 INDEX 行；
    表尾追加 ENGINE/CHARSET 表选项。MySQL 表不允许 DEFAULT 子句的
    TEXT/LONGTEXT 列保持无 DEFAULT（由 ColumnDef.mysql_default=None 表达）。
    """
    if table not in TABLE_COLUMNS:
        raise KeyError(f"未知表名: {table}")
    lines = [f"    {_render_mysql_column(c)}" for c in TABLE_COLUMNS[table]]
    # 索引内联为表内 INDEX 行（与历史 MYSQL_DDL 布局一致：列尾 + 索引行
    # 统一用 ",\\n" 分隔，无需手动补列尾逗号，避免双逗号）
    for idx in TABLE_INDEXES.get(table, []):
        if idx.mysql_name and (idx.mysql_cols or idx.mysql_expression):
            unique = "UNIQUE " if idx.mysql_unique else ""
            target = idx.mysql_expression or ", ".join(idx.mysql_cols)
            if idx.mysql_expression:
                target = f"({target})"
            lines.append(f"    {unique}INDEX {idx.mysql_name} ({target})")
    lines.extend(_table_constraint_lines(table))
    col_block = ",\n".join(lines)
    return (f"CREATE TABLE IF NOT EXISTS {table} (\n{col_block}\n) "
            f"{_MYSQL_TABLE_OPTIONS}")
