# -*- coding: utf-8 -*-
"""schema.py 双方言 DDL 生成等价性测试（GOLDEN 基线快照）

背景：schema.py 将表结构（当前 12 张，2026-10-06 起含 chat_archive_* 三张）的列元数据收敛为单一来源。为防止 T02 把
table_db._CREATE_* / backend.MYSQL_DDL 改为 schema 生成后测试失去独立
基线，本文件在模块内**内联**了每张表 GOLDEN 期望 DDL（不含注释），
以 **git HEAD 旧常量**（T02 改动前的 table_db.py / backend.py 源码）为
基准核验，逐表断言：

- normalize(schema.to_sqlite_ddl(t)) == normalize(GOLDEN_SQLITE_DDL[t])
- normalize(schema.to_mysql_ddl(t)) == normalize(GOLDEN_MYSQL_DDL[t])

normalize = 去首尾空白 + 合并连续空白（含换行），使对齐空格/换行差异
不影响语义等价判定。
"""

import re

from database import schema

# ==================== GOLDEN 基线：SQLite DDL（复制自 table_db.py） ====================

GOLDEN_SQLITE_DDL = {
    "billiard_tables": """
CREATE TABLE IF NOT EXISTS billiard_tables (
    id      INTEGER PRIMARY KEY,
    name    TEXT DEFAULT '',
    roomName TEXT DEFAULT '',
    onlineStatusName TEXT DEFAULT '',
    remark  TEXT DEFAULT '',
    cameraPassExt TEXT DEFAULT '',
    snk_code TEXT DEFAULT '',
    code    TEXT DEFAULT '',
    city    TEXT DEFAULT '',
    deviceVersion TEXT DEFAULT '',
    status  TEXT DEFAULT '',
    createTime TEXT DEFAULT '',
    roomAddress TEXT DEFAULT '',
    sales TEXT DEFAULT '',
    sales_transfer TEXT DEFAULT '',
    tableType TEXT DEFAULT ''
);
""",
    "sync_meta": """
CREATE TABLE IF NOT EXISTS sync_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
""",
    "xqzg_status": """
CREATE TABLE IF NOT EXISTS xqzg_status (
    id              INTEGER PRIMARY KEY,
    file_path       TEXT DEFAULT '',
    table_id        TEXT DEFAULT '',
    club_name       TEXT DEFAULT '',
    pic_total       TEXT DEFAULT '',
    normal_count    TEXT DEFAULT '',
    normal_total    TEXT DEFAULT '',
    except_count    TEXT DEFAULT '',
    operation_rate  TEXT DEFAULT '',
    untreated_count TEXT DEFAULT '',
    operation_count TEXT DEFAULT '',
    accuracy_count  TEXT DEFAULT '',
    already_count   TEXT DEFAULT '',
    rubbish_count   TEXT DEFAULT '',
    error_rate      TEXT DEFAULT '',
    device_code     TEXT DEFAULT '',
    target_directory TEXT DEFAULT '',
    status          TEXT DEFAULT '',
    todesk_id       TEXT DEFAULT '',
    todesk_status   TEXT DEFAULT '',
    todesk_action   TEXT DEFAULT '',
    normal_files    TEXT DEFAULT '[]',
    except_files    TEXT DEFAULT '[]',
    untreated_files TEXT DEFAULT '[]',
    operation_files TEXT DEFAULT '[]',
    accuracy_files  TEXT DEFAULT '[]',
    already_files   TEXT DEFAULT '[]',
    rubbish_files   TEXT DEFAULT '[]',
    version_files   TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_xqzg_file_path_id ON xqzg_status(file_path, id);
CREATE INDEX IF NOT EXISTS idx_xqzg_device_path_id ON xqzg_status(device_code, file_path, id);
""",
    "kd_status": """
CREATE TABLE IF NOT EXISTS kd_status (
    id              INTEGER PRIMARY KEY,
    device_uid      TEXT,
    file_path       TEXT DEFAULT '',
    table_id        TEXT DEFAULT '',
    club_name       TEXT DEFAULT '',
    pic_total       TEXT DEFAULT '',
    normal_count    TEXT DEFAULT '',
    normal_total    TEXT DEFAULT '',
    except_count    TEXT DEFAULT '',
    operation_rate  TEXT DEFAULT '',
    untreated_count TEXT DEFAULT '',
    operation_count TEXT DEFAULT '',
    accuracy_count  TEXT DEFAULT '',
    already_count   TEXT DEFAULT '',
    rubbish_count   TEXT DEFAULT '',
    error_rate      TEXT DEFAULT '',
    device_code     TEXT DEFAULT '',
    target_directory TEXT DEFAULT '',
    status          TEXT DEFAULT '',
    normal_files    TEXT DEFAULT '[]',
    except_files    TEXT DEFAULT '[]',
    untreated_files TEXT DEFAULT '[]',
    operation_files TEXT DEFAULT '[]',
    accuracy_files  TEXT DEFAULT '[]',
    already_files   TEXT DEFAULT '[]',
    rubbish_files   TEXT DEFAULT '[]',
    version_files   TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_kd_status_path_id ON kd_status(file_path, id);
CREATE UNIQUE INDEX IF NOT EXISTS uk_kd_file_device_uid ON kd_status(file_path, device_uid);
""",
    "submission_log": """
CREATE TABLE IF NOT EXISTS submission_log (
    id             INTEGER PRIMARY KEY,
    log_uuid       TEXT DEFAULT '',
    created_at     TEXT DEFAULT '',
    device_code    TEXT DEFAULT '',
    table_id       TEXT DEFAULT '',
    club_name      TEXT DEFAULT '',
    category       TEXT DEFAULT '',
    file_name      TEXT DEFAULT '',
    file_path_date TEXT DEFAULT '',
    collect_ok     INTEGER DEFAULT 0,
    upload_zip     TEXT,
    upload_ok      INTEGER
);
CREATE INDEX IF NOT EXISTS idx_submission_device_time
    ON submission_log(device_code, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS uk_submission_log_uuid ON submission_log(log_uuid);
""",
    "device_mapping": """
CREATE TABLE IF NOT EXISTS device_mapping (
    device_code TEXT PRIMARY KEY,
    local_dir   TEXT DEFAULT '',
    source      TEXT DEFAULT 'auto',
    created_at  TEXT DEFAULT '',
    updated_at  TEXT DEFAULT ''
);
""",
    "health_alerts": """
CREATE TABLE IF NOT EXISTS health_alerts (
    name            TEXT PRIMARY KEY,
    roomName        TEXT DEFAULT '',
    onlineStatusName TEXT DEFAULT '',
    health          REAL DEFAULT 0,
    resolved_health REAL,
    resolved_at     TEXT DEFAULT '',
    device_code     TEXT DEFAULT '',
    updated_at      TEXT DEFAULT ''
);
""",
    "aftersale_records": """
CREATE TABLE IF NOT EXISTS aftersale_records (
    id            INTEGER PRIMARY KEY,
    record_uuid   TEXT NOT NULL DEFAULT (lower(hex(randomblob(16)))),
    created_at    TEXT DEFAULT '',
    occurred_at   TEXT DEFAULT '',
    creator       TEXT DEFAULT '',
    issue_type    TEXT DEFAULT '',
    table_no      TEXT DEFAULT '',
    room_name     TEXT DEFAULT '',
    region        TEXT DEFAULT '',
    problem       TEXT DEFAULT '',
    cause         TEXT DEFAULT '',
    resolved      TEXT DEFAULT '否',
    is_initiative TEXT DEFAULT '否',
    is_our_problem TEXT DEFAULT '是',
    solution      TEXT DEFAULT '',
    resolver      TEXT DEFAULT '',
    response_time TEXT DEFAULT '',
    snk_code      TEXT DEFAULT '',
    device_code   TEXT DEFAULT '',
    cycle_start   TEXT DEFAULT '',
    updated_at    TEXT DEFAULT '',
    is_important INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    CONSTRAINT chk_aftersale_record_uuid CHECK (length(record_uuid) > 0),
    CONSTRAINT chk_aftersale_flags CHECK (resolved IS NOT NULL AND resolved IN ('是','否') AND is_initiative IS NOT NULL AND is_initiative IN ('是','否') AND is_our_problem IS NOT NULL AND is_our_problem IN ('是','否')),
    CONSTRAINT chk_aftersale_deleted_flags CHECK (deleted IS NOT NULL AND is_important IS NOT NULL AND deleted IN (0,1) AND is_important IN (0,1)),
    CONSTRAINT chk_aftersale_deleted_at_state CHECK ((deleted = 0 AND deleted_at IS NULL) OR (deleted = 1 AND deleted_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_aftersale_cycle
    ON aftersale_records(cycle_start, id);
CREATE INDEX IF NOT EXISTS idx_aftersale_table_no
    ON aftersale_records(table_no);
CREATE INDEX IF NOT EXISTS idx_aftersale_updated_id ON aftersale_records(updated_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS uk_aftersale_record_uuid ON aftersale_records(record_uuid);
""",
    "ledger_records": """
CREATE TABLE IF NOT EXISTS ledger_records (
    id INTEGER PRIMARY KEY,
    record_uuid TEXT NOT NULL DEFAULT (lower(hex(randomblob(16)))),
    category TEXT DEFAULT '',
    kind TEXT DEFAULT '',
    room_name TEXT DEFAULT '',
    video_name TEXT DEFAULT '',
    frame TEXT DEFAULT '',
    description TEXT DEFAULT '',
    repro TEXT DEFAULT '',
    new_program TEXT DEFAULT '',
    remark TEXT DEFAULT '',
    signer TEXT DEFAULT '',
    occurred_at TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0,
    deleted_at TEXT,
    CONSTRAINT chk_ledger_record_uuid CHECK (length(record_uuid) > 0),
    CONSTRAINT chk_ledger_deleted_flags CHECK (deleted IS NOT NULL AND deleted IN (0,1)),
    CONSTRAINT chk_ledger_deleted_at_state CHECK ((deleted = 0 AND deleted_at IS NULL) OR (deleted = 1 AND deleted_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_ledger_category ON ledger_records(category, id);
CREATE INDEX IF NOT EXISTS idx_ledger_signer ON ledger_records(signer);
CREATE INDEX IF NOT EXISTS idx_ledger_updated_id ON ledger_records(updated_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS uk_ledger_record_uuid ON ledger_records(record_uuid);
""",
    # ---- 工作留痕（2026-11-06 新增，design/worklog_hub_v1.html） ----
    "worklog_records": """
CREATE TABLE IF NOT EXISTS worklog_records (
    id INTEGER PRIMARY KEY,
    work_date TEXT DEFAULT '',
    member_id INTEGER DEFAULT 0,
    title TEXT DEFAULT '',
    project TEXT DEFAULT '',
    category TEXT DEFAULT '',
    hours REAL DEFAULT 0,
    progress INTEGER DEFAULT 0,
    status TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    updated_at TEXT DEFAULT '',
    deleted INTEGER NOT NULL DEFAULT 0,
    CONSTRAINT chk_worklog_deleted CHECK (deleted IS NOT NULL AND deleted IN (0,1)),
    CONSTRAINT chk_worklog_progress CHECK (progress IS NOT NULL AND progress BETWEEN 0 AND 100),
    CONSTRAINT chk_worklog_hours CHECK (hours IS NOT NULL AND hours >= 0 AND hours <= 24)
);
CREATE INDEX IF NOT EXISTS idx_worklog_date_deleted ON worklog_records(work_date, deleted);
CREATE INDEX IF NOT EXISTS idx_worklog_member_date ON worklog_records(member_id, work_date);
""",
    "worklog_members": """
CREATE TABLE IF NOT EXISTS worklog_members (
    id INTEGER PRIMARY KEY,
    name TEXT DEFAULT '',
    alias TEXT DEFAULT '',
    active INTEGER DEFAULT 1,
    sort INTEGER DEFAULT 0
);
""",
    # ---- 企微售后群消息归档（2026-10-06 新增，来源可插拔入站契约） ----
    "chat_archive_messages": """
CREATE TABLE IF NOT EXISTS chat_archive_messages (
    msg_id TEXT PRIMARY KEY,
    source TEXT DEFAULT '',
    room_id TEXT DEFAULT '',
    room_name TEXT DEFAULT '',
    sender_id TEXT DEFAULT '',
    sender_name TEXT DEFAULT '',
    sender_raw TEXT DEFAULT '',
    sender_kind TEXT DEFAULT '',
    msg_type TEXT DEFAULT '',
    content TEXT DEFAULT '',
    media_count INTEGER DEFAULT 0,
    msg_ts TEXT DEFAULT '',
    msg_ts_inferred_year INTEGER DEFAULT 0,
    mentions TEXT DEFAULT '',
    pull_batch TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_chat_archive_room_ts ON chat_archive_messages(room_id, msg_ts);
CREATE INDEX IF NOT EXISTS idx_chat_archive_source_ts ON chat_archive_messages(source, msg_ts);
""",
    "chat_archive_tags": """
CREATE TABLE IF NOT EXISTS chat_archive_tags (
    id INTEGER PRIMARY KEY,
    msg_id TEXT DEFAULT '',
    category TEXT DEFAULT '',
    matched_rule TEXT DEFAULT '',
    confidence REAL DEFAULT 0,
    tagged_by TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    CONSTRAINT fk_chat_tags_message FOREIGN KEY (msg_id) REFERENCES chat_archive_messages (msg_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_chat_tags_msg ON chat_archive_tags(msg_id);
CREATE INDEX IF NOT EXISTS idx_chat_tags_category ON chat_archive_tags(category, id);
CREATE UNIQUE INDEX IF NOT EXISTS uk_chat_tags_msg_category_by ON chat_archive_tags(msg_id, category, tagged_by);
""",
    "chat_archive_cursor": """
CREATE TABLE IF NOT EXISTS chat_archive_cursor (
    scope TEXT PRIMARY KEY,
    next_cursor TEXT DEFAULT '',
    last_msg_ts TEXT DEFAULT '',
    last_success_ts TEXT DEFAULT '',
    updated_at TEXT DEFAULT ''
);
""",
}

# ==================== GOLDEN 基线：MySQL DDL（复制自 backend.MYSQL_DDL） ====================

GOLDEN_MYSQL_DDL = {
    "billiard_tables": """
        CREATE TABLE IF NOT EXISTS billiard_tables (
            id               INT PRIMARY KEY,
            name             VARCHAR(255) DEFAULT '',
            roomName         VARCHAR(255) DEFAULT '',
            onlineStatusName VARCHAR(255) DEFAULT '',
            remark           TEXT,
            cameraPassExt    VARCHAR(512) DEFAULT '',
            snk_code         VARCHAR(128) DEFAULT '',
            code             VARCHAR(255) DEFAULT '',
            city             VARCHAR(255) DEFAULT '',
            deviceVersion    VARCHAR(255) DEFAULT '',
            status           VARCHAR(16) DEFAULT '',
            createTime       VARCHAR(32) DEFAULT '',
            roomAddress      TEXT,
            sales            VARCHAR(255) DEFAULT '',
            sales_transfer   VARCHAR(255) DEFAULT '',
            tableType        VARCHAR(16) DEFAULT ''
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "sync_meta": """
        CREATE TABLE IF NOT EXISTS sync_meta (
            `key`  VARCHAR(128) PRIMARY KEY,
            value  TEXT
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "xqzg_status": """
        CREATE TABLE IF NOT EXISTS xqzg_status (
            id               INT PRIMARY KEY,
            file_path        VARCHAR(64) DEFAULT '',
            table_id         VARCHAR(255) DEFAULT '',
            club_name        VARCHAR(255) DEFAULT '',
            pic_total        VARCHAR(64) DEFAULT '',
            normal_count     VARCHAR(64) DEFAULT '',
            normal_total     VARCHAR(64) DEFAULT '',
            except_count     VARCHAR(64) DEFAULT '',
            operation_rate   VARCHAR(64) DEFAULT '',
            untreated_count  VARCHAR(64) DEFAULT '',
            operation_count  VARCHAR(64) DEFAULT '',
            accuracy_count   VARCHAR(64) DEFAULT '',
            already_count    VARCHAR(64) DEFAULT '',
            rubbish_count    VARCHAR(64) DEFAULT '',
            error_rate       VARCHAR(64) DEFAULT '',
            device_code      VARCHAR(255) DEFAULT '',
            target_directory VARCHAR(512) DEFAULT '',
            status           VARCHAR(32) DEFAULT '',
            todesk_id        VARCHAR(64) DEFAULT '',
            todesk_status    VARCHAR(8) DEFAULT '',
            todesk_action    VARCHAR(8) DEFAULT '',
            normal_files     LONGTEXT,
            except_files     LONGTEXT,
            untreated_files  LONGTEXT,
            operation_files  LONGTEXT,
            accuracy_files   LONGTEXT,
            already_files    LONGTEXT,
            rubbish_files    LONGTEXT,
            version_files    LONGTEXT,
            INDEX idx_xqzg_file_path_id (file_path, id),
            INDEX idx_xqzg_device_path_id (device_code, file_path, id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "kd_status": """
        CREATE TABLE IF NOT EXISTS kd_status (
            id               INT AUTO_INCREMENT PRIMARY KEY,
            device_uid       VARCHAR(255),
            file_path        VARCHAR(64) DEFAULT '',
            table_id         VARCHAR(255) DEFAULT '',
            club_name        VARCHAR(255) DEFAULT '',
            pic_total        VARCHAR(64) DEFAULT '',
            normal_count     VARCHAR(64) DEFAULT '',
            normal_total     VARCHAR(64) DEFAULT '',
            except_count     VARCHAR(64) DEFAULT '',
            operation_rate   VARCHAR(64) DEFAULT '',
            untreated_count  VARCHAR(64) DEFAULT '',
            operation_count  VARCHAR(64) DEFAULT '',
            accuracy_count   VARCHAR(64) DEFAULT '',
            already_count    VARCHAR(64) DEFAULT '',
            rubbish_count    VARCHAR(64) DEFAULT '',
            error_rate       VARCHAR(64) DEFAULT '',
            device_code      VARCHAR(255) DEFAULT '',
            target_directory VARCHAR(512) DEFAULT '',
            status           VARCHAR(32) DEFAULT '',
            normal_files     LONGTEXT,
            except_files     LONGTEXT,
            untreated_files  LONGTEXT,
            operation_files  LONGTEXT,
            accuracy_files   LONGTEXT,
            already_files    LONGTEXT,
            rubbish_files    LONGTEXT,
            version_files    LONGTEXT,
            INDEX idx_kd_file_path (file_path),
            INDEX idx_kd_device_code (device_code),
            UNIQUE INDEX uk_kd_file_device_uid (file_path, device_uid)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "submission_log": """
        CREATE TABLE IF NOT EXISTS submission_log (
            id             INT AUTO_INCREMENT PRIMARY KEY,
            log_uuid       CHAR(64) DEFAULT (UUID()),
            created_at     VARCHAR(32) DEFAULT '',
            device_code    VARCHAR(255) DEFAULT '',
            table_id       VARCHAR(255) DEFAULT '',
            club_name      VARCHAR(255) DEFAULT '',
            category       VARCHAR(64) DEFAULT '',
            file_name      VARCHAR(512) DEFAULT '',
            file_path_date VARCHAR(64) DEFAULT '',
            collect_ok     TINYINT DEFAULT 0,
            upload_zip     VARCHAR(512),
            upload_ok      TINYINT,
            INDEX idx_sub_device_time (device_code, created_at),
            UNIQUE INDEX uk_submission_log_uuid (log_uuid)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "device_mapping": """
        CREATE TABLE IF NOT EXISTS device_mapping (
            device_code VARCHAR(255) PRIMARY KEY,
            local_dir   VARCHAR(512) DEFAULT '',
            source      VARCHAR(32) DEFAULT 'auto',
            created_at  VARCHAR(32) DEFAULT '',
            updated_at  VARCHAR(32) DEFAULT ''
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "health_alerts": """
        CREATE TABLE IF NOT EXISTS health_alerts (
            name             VARCHAR(255) PRIMARY KEY,
            roomName         VARCHAR(255) DEFAULT '',
            onlineStatusName VARCHAR(255) DEFAULT '',
            health           DOUBLE DEFAULT 0,
            resolved_health  DOUBLE,
            resolved_at      VARCHAR(32) DEFAULT '',
            device_code      VARCHAR(255) DEFAULT '',
            updated_at       VARCHAR(32) DEFAULT ''
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "aftersale_records": """
        CREATE TABLE IF NOT EXISTS aftersale_records (
            id            INT AUTO_INCREMENT PRIMARY KEY,
            record_uuid   CHAR(64) NOT NULL DEFAULT (UUID()),
            created_at    VARCHAR(32) DEFAULT '',
            occurred_at   VARCHAR(32) DEFAULT '',
            creator       VARCHAR(255) DEFAULT '',
            issue_type    VARCHAR(255) DEFAULT '',
            table_no      VARCHAR(255) DEFAULT '',
            room_name     VARCHAR(255) DEFAULT '',
            region        VARCHAR(255) DEFAULT '',
            problem       TEXT,
            cause         TEXT,
            resolved      VARCHAR(255) DEFAULT '否',
            is_initiative VARCHAR(255) DEFAULT '否',
            is_our_problem VARCHAR(255) DEFAULT '是',
            solution      TEXT,
            resolver      VARCHAR(255) DEFAULT '',
            response_time VARCHAR(255) DEFAULT '',
            snk_code      VARCHAR(255) DEFAULT '',
            device_code   VARCHAR(255) DEFAULT '',
            cycle_start   VARCHAR(32) DEFAULT '',
            updated_at    VARCHAR(32) DEFAULT '',
            is_important TINYINT NOT NULL DEFAULT 0,
            deleted TINYINT NOT NULL DEFAULT 0,
            deleted_at DATETIME,
            INDEX idx_aftersale_cycle (cycle_start),
            INDEX idx_aftersale_table_no (table_no),
            INDEX idx_aftersale_updated_id (updated_at, id),
            INDEX idx_occurred (occurred_at),
            INDEX idx_aftersale_region (region),
            INDEX idx_aftersale_issue_type (issue_type),
            INDEX idx_aftersale_record_date ((substr(CASE WHEN occurred_at LIKE '____-__-__%' THEN occurred_at ELSE created_at END, 1, 10))),
            UNIQUE INDEX uk_aftersale_record_uuid (record_uuid),
            CONSTRAINT chk_aftersale_record_uuid CHECK (length(record_uuid) > 0),
            CONSTRAINT chk_aftersale_flags CHECK (resolved IS NOT NULL AND resolved IN ('是','否') AND is_initiative IS NOT NULL AND is_initiative IN ('是','否') AND is_our_problem IS NOT NULL AND is_our_problem IN ('是','否')),
            CONSTRAINT chk_aftersale_deleted_flags CHECK (deleted IS NOT NULL AND is_important IS NOT NULL AND deleted IN (0,1) AND is_important IN (0,1)),
            CONSTRAINT chk_aftersale_deleted_at_state CHECK ((deleted = 0 AND deleted_at IS NULL) OR (deleted = 1 AND deleted_at IS NOT NULL))
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "ledger_records": """
        CREATE TABLE IF NOT EXISTS ledger_records (
            id INT AUTO_INCREMENT PRIMARY KEY,
            record_uuid CHAR(64) NOT NULL DEFAULT (UUID()),
            category VARCHAR(32) DEFAULT '',
            kind VARCHAR(255) DEFAULT '',
            room_name VARCHAR(255) DEFAULT '',
            video_name VARCHAR(512) DEFAULT '',
            frame VARCHAR(32) DEFAULT '',
            description TEXT,
            repro TEXT,
            new_program VARCHAR(32) DEFAULT '',
            remark TEXT,
            signer VARCHAR(64) DEFAULT '',
            occurred_at VARCHAR(32) DEFAULT '',
            created_at VARCHAR(32) DEFAULT '',
            updated_at VARCHAR(32) DEFAULT '',
            deleted TINYINT NOT NULL DEFAULT 0,
            deleted_at DATETIME,
            INDEX idx_ledger_category (category),
            INDEX idx_ledger_signer (signer),
            INDEX idx_ledger_updated_id (updated_at, id),
            UNIQUE INDEX uk_ledger_record_uuid (record_uuid),
            CONSTRAINT chk_ledger_record_uuid CHECK (length(record_uuid) > 0),
            CONSTRAINT chk_ledger_deleted_flags CHECK (deleted IS NOT NULL AND deleted IN (0,1)),
            CONSTRAINT chk_ledger_deleted_at_state CHECK ((deleted = 0 AND deleted_at IS NULL) OR (deleted = 1 AND deleted_at IS NOT NULL))
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # ---- 工作留痕（2026-11-06 新增） ----
    "worklog_records": """
        CREATE TABLE IF NOT EXISTS worklog_records (
            id INT AUTO_INCREMENT PRIMARY KEY,
            work_date VARCHAR(32) DEFAULT '',
            member_id INT DEFAULT 0,
            title VARCHAR(512) DEFAULT '',
            project VARCHAR(255) DEFAULT '',
            category VARCHAR(64) DEFAULT '',
            hours DOUBLE DEFAULT 0,
            progress INT DEFAULT 0,
            status VARCHAR(32) DEFAULT '',
            note TEXT,
            created_at VARCHAR(32) DEFAULT '',
            updated_at VARCHAR(32) DEFAULT '',
            deleted TINYINT NOT NULL DEFAULT 0,
            INDEX idx_worklog_date_deleted (work_date, deleted),
            INDEX idx_worklog_member_date (member_id, work_date),
            CONSTRAINT chk_worklog_deleted CHECK (deleted IS NOT NULL AND deleted IN (0,1)),
            CONSTRAINT chk_worklog_progress CHECK (progress IS NOT NULL AND progress BETWEEN 0 AND 100),
            CONSTRAINT chk_worklog_hours CHECK (hours IS NOT NULL AND hours >= 0 AND hours <= 24)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "worklog_members": """
        CREATE TABLE IF NOT EXISTS worklog_members (
            id INT AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(128) DEFAULT '',
            alias VARCHAR(128) DEFAULT '',
            active TINYINT DEFAULT 1,
            sort INT DEFAULT 0
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # ---- 企微售后群消息归档（2026-10-06 新增） ----
    "chat_archive_messages": """
        CREATE TABLE IF NOT EXISTS chat_archive_messages (
            msg_id VARCHAR(64) PRIMARY KEY,
            source VARCHAR(32) DEFAULT '',
            room_id VARCHAR(128) DEFAULT '',
            room_name VARCHAR(255) DEFAULT '',
            sender_id VARCHAR(128) DEFAULT '',
            sender_name VARCHAR(255) DEFAULT '',
            sender_raw VARCHAR(255) DEFAULT '',
            sender_kind VARCHAR(32) DEFAULT '',
            msg_type VARCHAR(32) DEFAULT '',
            content TEXT,
            media_count INT DEFAULT 0,
            msg_ts VARCHAR(32) DEFAULT '',
            msg_ts_inferred_year TINYINT DEFAULT 0,
            mentions TEXT,
            pull_batch VARCHAR(64) DEFAULT '',
            created_at VARCHAR(32) DEFAULT '',
            INDEX idx_chat_archive_room_ts (room_id, msg_ts),
            INDEX idx_chat_archive_source_ts (source, msg_ts)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "chat_archive_tags": """
        CREATE TABLE IF NOT EXISTS chat_archive_tags (
            id INT AUTO_INCREMENT PRIMARY KEY,
            msg_id VARCHAR(64) DEFAULT '',
            category VARCHAR(64) DEFAULT '',
            matched_rule VARCHAR(255) DEFAULT '',
            confidence DOUBLE DEFAULT 0,
            tagged_by VARCHAR(32) DEFAULT '',
            created_at VARCHAR(32) DEFAULT '',
            INDEX idx_chat_tags_msg (msg_id),
            INDEX idx_chat_tags_category (category),
            UNIQUE INDEX uk_chat_tags_msg_category_by (msg_id, category, tagged_by),
            CONSTRAINT fk_chat_tags_message FOREIGN KEY (msg_id) REFERENCES chat_archive_messages (msg_id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    "chat_archive_cursor": """
        CREATE TABLE IF NOT EXISTS chat_archive_cursor (
            scope VARCHAR(128) PRIMARY KEY,
            next_cursor VARCHAR(255) DEFAULT '',
            last_msg_ts VARCHAR(32) DEFAULT '',
            last_success_ts VARCHAR(32) DEFAULT '',
            updated_at VARCHAR(32) DEFAULT ''
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
}


def normalize(sql: str) -> str:
    """去首尾空白 + 合并连续空白（对齐/换行差异不影响语义等价）"""
    return re.sub(r"\s+", " ", sql.strip())


def test_table_names_cover_all_dual_dialect_tables():
    """TABLE_NAMES 覆盖全部双方言表（todesk_override 覆盖层已弃用：
    显示口径改用 xqzg todesk_action，与网页端一致）"""
    assert schema.TABLE_NAMES == [
        "billiard_tables", "sync_meta", "xqzg_status", "kd_status",
        "submission_log", "device_mapping", "health_alerts",
        "aftersale_records", "ledger_records",
        "worklog_records", "worklog_members",
        "chat_archive_messages", "chat_archive_tags", "chat_archive_cursor",
    ]
    assert set(schema.TABLE_NAMES) == set(GOLDEN_SQLITE_DDL) == set(GOLDEN_MYSQL_DDL)
    # 归档表分组常量与 TABLE_NAMES 尾部一致（table_db 建表脚本按它取表名）
    assert tuple(schema.TABLE_NAMES[-3:]) == schema.CHAT_ARCHIVE_TABLES
    # 工作留痕两表必须排在归档三表之前，否则上面那条尾部断言就废了
    assert list(schema.WORKLOG_TABLES) == ["worklog_records", "worklog_members"]
    tail = schema.TABLE_NAMES[-len(schema.CHAT_ARCHIVE_TABLES
                                     ) - len(schema.WORKLOG_TABLES):]
    assert tail == list(schema.WORKLOG_TABLES) + list(schema.CHAT_ARCHIVE_TABLES)


# ==================== SQLite 方言逐表等价 ====================

def test_sqlite_ddl_billiard_tables():
    assert normalize(schema.to_sqlite_ddl("billiard_tables")) == normalize(
        GOLDEN_SQLITE_DDL["billiard_tables"])


def test_sqlite_ddl_sync_meta():
    assert normalize(schema.to_sqlite_ddl("sync_meta")) == normalize(
        GOLDEN_SQLITE_DDL["sync_meta"])


def test_sqlite_ddl_xqzg_status():
    assert normalize(schema.to_sqlite_ddl("xqzg_status")) == normalize(
        GOLDEN_SQLITE_DDL["xqzg_status"])


def test_sqlite_ddl_kd_status():
    assert normalize(schema.to_sqlite_ddl("kd_status")) == normalize(
        GOLDEN_SQLITE_DDL["kd_status"])


def test_sqlite_ddl_submission_log():
    assert normalize(schema.to_sqlite_ddl("submission_log")) == normalize(
        GOLDEN_SQLITE_DDL["submission_log"])


def test_sqlite_ddl_device_mapping():
    assert normalize(schema.to_sqlite_ddl("device_mapping")) == normalize(
        GOLDEN_SQLITE_DDL["device_mapping"])


def test_sqlite_ddl_health_alerts():
    assert normalize(schema.to_sqlite_ddl("health_alerts")) == normalize(
        GOLDEN_SQLITE_DDL["health_alerts"])


def test_sqlite_ddl_aftersale_records():
    assert normalize(schema.to_sqlite_ddl("aftersale_records")) == normalize(
        GOLDEN_SQLITE_DDL["aftersale_records"])


def test_sqlite_ddl_ledger_records():
    assert normalize(schema.to_sqlite_ddl("ledger_records")) == normalize(
        GOLDEN_SQLITE_DDL["ledger_records"])


def test_sqlite_ddl_worklog_records():
    assert normalize(schema.to_sqlite_ddl("worklog_records")) == normalize(
        GOLDEN_SQLITE_DDL["worklog_records"])


def test_sqlite_ddl_worklog_members():
    assert normalize(schema.to_sqlite_ddl("worklog_members")) == normalize(
        GOLDEN_SQLITE_DDL["worklog_members"])


def test_worklog_records_indexes_cover_query_paths():
    """两条索引对应记录页的两条主查询：区间+软删除、成员维度汇总"""
    idx = {(i.sqlite_name, i.sqlite_cols)
           for i in schema.TABLE_INDEXES["worklog_records"]}
    assert ("idx_worklog_date_deleted", ("work_date", "deleted")) in idx
    assert ("idx_worklog_member_date", ("member_id", "work_date")) in idx


def test_worklog_records_has_soft_delete_column():
    """软删除是稿 §4.1 的硬要求：物理删除会让误删无从恢复"""
    cols = {c.name for c in schema.TABLE_COLUMNS["worklog_records"]}
    assert "deleted" in cols
    deleted = next(c for c in schema.TABLE_COLUMNS["worklog_records"]
                   if c.name == "deleted")
    assert (deleted.sqlite_type, deleted.mysql_type) == ("INTEGER", "TINYINT")
    assert deleted.sqlite_default == deleted.mysql_default == "0"


def test_worklog_note_has_no_mysql_default():
    """MySQL TEXT 列不允许 DEFAULT 子句（同 ledger_records.description 口径）"""
    note = next(c for c in schema.TABLE_COLUMNS["worklog_records"]
                if c.name == "note")
    assert note.mysql_type == "TEXT"
    assert note.mysql_default is None
    assert note.sqlite_default == "''"
    assert "note TEXT," in schema.to_mysql_ddl("worklog_records")


# ==================== 企微售后群消息归档表（2026-10-06 新增） ====================

def test_sqlite_ddl_chat_archive_messages():
    assert normalize(schema.to_sqlite_ddl("chat_archive_messages")) == normalize(
        GOLDEN_SQLITE_DDL["chat_archive_messages"])


def test_sqlite_ddl_chat_archive_tags():
    assert normalize(schema.to_sqlite_ddl("chat_archive_tags")) == normalize(
        GOLDEN_SQLITE_DDL["chat_archive_tags"])


def test_sqlite_ddl_chat_archive_cursor():
    assert normalize(schema.to_sqlite_ddl("chat_archive_cursor")) == normalize(
        GOLDEN_SQLITE_DDL["chat_archive_cursor"])


def test_chat_archive_msg_id_is_primary_key():
    """msg_id 必须是双方言主键：跨批次幂等 INSERT 的去重依据"""
    sqlite = schema.to_sqlite_ddl("chat_archive_messages")
    mysql = schema.to_mysql_ddl("chat_archive_messages")
    assert "msg_id TEXT PRIMARY KEY" in sqlite
    assert "msg_id VARCHAR(64) PRIMARY KEY" in mysql


def test_chat_archive_content_has_no_mysql_default():
    """MySQL TEXT 列不允许 DEFAULT 子句（与 ledger_records.description 同口径）"""
    assert "content VARCHAR" not in schema.to_mysql_ddl("chat_archive_messages")
    assert "content TEXT," in schema.to_mysql_ddl("chat_archive_messages")


# ==================== MySQL 方言逐表等价 ====================

def test_mysql_ddl_billiard_tables():
    assert normalize(schema.to_mysql_ddl("billiard_tables")) == normalize(
        GOLDEN_MYSQL_DDL["billiard_tables"])


def test_mysql_ddl_sync_meta():
    assert normalize(schema.to_mysql_ddl("sync_meta")) == normalize(
        GOLDEN_MYSQL_DDL["sync_meta"])


def test_mysql_ddl_xqzg_status():
    assert normalize(schema.to_mysql_ddl("xqzg_status")) == normalize(
        GOLDEN_MYSQL_DDL["xqzg_status"])


def test_mysql_ddl_kd_status():
    assert normalize(schema.to_mysql_ddl("kd_status")) == normalize(
        GOLDEN_MYSQL_DDL["kd_status"])


def test_mysql_ddl_submission_log():
    assert normalize(schema.to_mysql_ddl("submission_log")) == normalize(
        GOLDEN_MYSQL_DDL["submission_log"])


def test_mysql_ddl_device_mapping():
    assert normalize(schema.to_mysql_ddl("device_mapping")) == normalize(
        GOLDEN_MYSQL_DDL["device_mapping"])


def test_mysql_ddl_health_alerts():
    assert normalize(schema.to_mysql_ddl("health_alerts")) == normalize(
        GOLDEN_MYSQL_DDL["health_alerts"])


def test_mysql_ddl_aftersale_records():
    assert normalize(schema.to_mysql_ddl("aftersale_records")) == normalize(
        GOLDEN_MYSQL_DDL["aftersale_records"])


def test_mysql_ddl_ledger_records():
    assert normalize(schema.to_mysql_ddl("ledger_records")) == normalize(
        GOLDEN_MYSQL_DDL["ledger_records"])


def test_mysql_ddl_worklog_records():
    assert normalize(schema.to_mysql_ddl("worklog_records")) == normalize(
        GOLDEN_MYSQL_DDL["worklog_records"])


def test_mysql_ddl_worklog_members():
    assert normalize(schema.to_mysql_ddl("worklog_members")) == normalize(
        GOLDEN_MYSQL_DDL["worklog_members"])


def test_worklog_tables_in_backend_mysql_ddl():
    """MySQL 侧建表由 backend.MYSQL_DDL 派生自 TABLE_NAMES，漏登记就永远建不出来"""
    from database import backend
    for table in schema.WORKLOG_TABLES:
        assert table in backend.MYSQL_DDL
        assert backend.MYSQL_DDL[table] == schema.to_mysql_ddl(table)


def test_mysql_ddl_chat_archive_messages():
    assert normalize(schema.to_mysql_ddl("chat_archive_messages")) == normalize(
        GOLDEN_MYSQL_DDL["chat_archive_messages"])


def test_mysql_ddl_chat_archive_tags():
    assert normalize(schema.to_mysql_ddl("chat_archive_tags")) == normalize(
        GOLDEN_MYSQL_DDL["chat_archive_tags"])


def test_mysql_ddl_chat_archive_cursor():
    assert normalize(schema.to_mysql_ddl("chat_archive_cursor")) == normalize(
        GOLDEN_MYSQL_DDL["chat_archive_cursor"])


# ==================== 漂移修复回归 ====================

def test_mysql_xqzg_status_contains_file_path():
    """回归：xqzg_status MySQL DDL 必须含 file_path（此前镜像 DDL 缺列漂移）"""
    assert "file_path" in schema.to_mysql_ddl("xqzg_status")


def test_mysql_xqzg_status_file_path_matches_sqlite():
    """双方言 file_path 列语义一致：SQLite TEXT / MySQL VARCHAR(64)"""
    assert "file_path TEXT DEFAULT ''" in schema.to_sqlite_ddl("xqzg_status")
    assert "file_path VARCHAR(64) DEFAULT ''" in schema.to_mysql_ddl("xqzg_status")


def test_sqlite_ddl_unknown_table_raises():
    import pytest
    with pytest.raises(KeyError):
        schema.to_sqlite_ddl("no_such_table")


def test_mysql_ddl_unknown_table_raises():
    import pytest
    with pytest.raises(KeyError):
        schema.to_mysql_ddl("no_such_table")


def test_mysql_create_index_sql_for_existing_table():
    idx = next(i for i in schema.TABLE_INDEXES["xqzg_status"]
               if i.mysql_name == "idx_xqzg_device_path_id")
    assert schema.mysql_create_index_sql("xqzg_status", idx) == (
        "CREATE INDEX idx_xqzg_device_path_id ON xqzg_status "
        "(device_code, file_path, id)")


def test_mysql_expression_index_migration_sql():
    idx = next(i for i in schema.TABLE_INDEXES["aftersale_records"]
               if i.mysql_name == "idx_aftersale_record_date")
    sql = schema.mysql_create_index_sql("aftersale_records", idx)
    assert sql.startswith("CREATE INDEX idx_aftersale_record_date ON aftersale_records ((substr(")
    assert "CASE WHEN occurred_at LIKE '____-__-__%'" in sql
    assert sql.endswith("END, 1, 10)))")


def test_mysql_create_index_sql_rejects_empty_mysql_definition():
    from dataclasses import replace
    import pytest
    idx = schema.TABLE_INDEXES["kd_status"][0]
    with pytest.raises(ValueError):
        schema.mysql_create_index_sql("kd_status", replace(idx, mysql_cols=()))
