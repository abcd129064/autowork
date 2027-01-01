# -*- coding: utf-8 -*-
"""database/backend.py SQL 方言转换层单元测试

这些纯字符串转换函数是 SQLite→MySQL 双后端切换的核心，也是任何数据库
迁移/重构最易踩坑的地方（占位符、ON CONFLICT、保留字、date() 函数、
COLLATE NOCASE）。本文件不依赖 PySide6 / 数据库环境即可运行。

运行：在项目根目录执行
  py -m pytest tests/test_backend_sql_convert.py -v
"""

from database import backend


# ==================== convert_placeholders ====================

def test_placeholders_parsing():
    assert backend.convert_placeholders(
        "SELECT * FROM t WHERE a=? AND b=?"
    ) == "SELECT * FROM t WHERE a=%s AND b=%s"
    # 字符串字面量内的 ? 不应被转换
    assert backend.convert_placeholders(
        "INSERT INTO t VALUES ('a?b', ?)"
    ) == "INSERT INTO t VALUES ('a?b', %s)"
    assert backend.convert_placeholders(
        "SELECT '?' WHERE x=?"
    ) == "SELECT '?' WHERE x=%s"
    assert backend.convert_placeholders("SELECT 1") == "SELECT 1"
    # SQL 字面量中的裸 % 须转义为 %%，否则 pymysql `query % args`
    # 会把 %' 当格式符抛 ValueError: unsupported format character
    assert backend.convert_placeholders(
        "SELECT * FROM t WHERE a LIKE '____-__-__%' AND b = ?"
    ) == "SELECT * FROM t WHERE a LIKE '____-__-__%%' AND b = %s"


# ==================== convert_on_conflict ====================

def test_on_conflict_conversion():
    sql = ("INSERT INTO device_mapping(device_code, local_dir) VALUES(?, ?) "
           "ON CONFLICT(device_code) DO UPDATE SET local_dir=excluded.local_dir")
    # 替换为 "col = VALUES(col)"（= 两侧带空格，见 regex 替换串）
    expected = ("INSERT INTO device_mapping(device_code, local_dir) VALUES(?, ?) "
                "ON DUPLICATE KEY UPDATE local_dir = VALUES(local_dir)")
    assert backend.convert_on_conflict(sql) == expected
    plain = "SELECT * FROM t"
    assert backend.convert_on_conflict(plain) == plain


# ==================== escape_literal_percent ====================

def test_escape_literal_percent_behaviours():
    """字面量内的单个 % 转义为 %%，已成对的 %% 与字面量外的 %s 不动。

    回归背景：aftersale_db._RECORD_DATE_EXPR 的周期筛选在 MySQL
    参数化路径触发 ValueError: unsupported format character "'"。
    """
    sql = ("SELECT COUNT(*) FROM aftersale_records "
           "WHERE substr(CASE WHEN occurred_at LIKE '____-__-__%' "
           "THEN occurred_at ELSE created_at END, 1, 10) >= ?")
    # 真实执行顺序：先方言转换（? → %s），再在参数化路径转义字面量 %
    escaped = backend.escape_literal_percent(backend._convert_sql(sql))
    assert "'____-__-__%%'" in escaped
    # 模拟 pymysql 参数化路径的 `query % args` 格式化：还原为单个 %，不报错
    rendered = escaped % ("2026/08/01",)
    assert "'____-__-__%'" in rendered
    assert "2026/08/01" in rendered

    # 已成对的 %%（日期格式符）不再重复转义；字面量外的 %s 占位符不动
    paired = "SELECT DATE_FORMAT(d, '%%Y/%%m/%%d') FROM t WHERE a = %s"
    assert backend.escape_literal_percent(paired) == paired
    # 同一字面量内多个单 %
    assert backend.escape_literal_percent(
        "SELECT * FROM t WHERE a LIKE 'x%y%' AND b = ?"
    ) == "SELECT * FROM t WHERE a LIKE 'x%%y%%' AND b = ?"
    assert backend.escape_literal_percent("") == ""
    assert backend.escape_literal_percent("SELECT 1") == "SELECT 1"


# ==================== convert_insert_or_replace ====================

def test_insert_or_replace_conversion():
    assert backend.convert_insert_or_replace(
        "INSERT OR REPLACE INTO t(a) VALUES(?)"
    ) == "INSERT INTO t(a) VALUES(?)"
    # re.sub 替换串为字面量 "INSERT"（大写），仅匹配部分被替换，其余保留原大小写
    assert backend.convert_insert_or_replace(
        "insert or replace into t(a) values(?)"
    ) == "INSERT into t(a) values(?)"


# ==================== _strip_collate_nocase ====================

def test_strip_collate_nocase_conversion():
    assert backend._strip_collate_nocase(
        "WHERE a COLLATE NOCASE = ?"
    ) == "WHERE a = ?"
    assert backend._strip_collate_nocase(
        "WHERE a collate nocase = ?"
    ) == "WHERE a = ?"


# ==================== _quote_reserved_words ====================

def test_quote_reserved_words_positions():
    assert backend._quote_reserved_words("WHERE key = ?") == "WHERE `key` = ?"
    assert backend._quote_reserved_words(
        "WHERE key LIKE ?") == "WHERE `key` LIKE ?"
    assert backend._quote_reserved_words(
        "SELECT key FROM sync_meta") == "SELECT `key` FROM sync_meta"
    assert backend._quote_reserved_words(
        "(key, value) VALUES (?, ?)") == "(`key`, `value`) VALUES (?, ?)"


# ==================== _convert_sqlite_date_functions ====================

def test_convert_date_function_conversion():
    sql = "replace(date(replace(col, '/', '-'), '-3 days'), '-', '/')"
    expected = ("DATE_FORMAT(DATE_SUB(STR_TO_DATE(REPLACE(col, '/', '-'), "
                "'%%Y-%%m-%%d'), INTERVAL 3 DAY), '%%Y/%%m/%%d')")
    assert backend._convert_sqlite_date_functions(sql) == expected
    plain = "SELECT date('now')"
    assert backend._convert_sqlite_date_functions(plain) == plain


# ==================== _convert_sql (端到端管线) ====================

def test_convert_sql_literal_percent_and_kd_alerts_no_double_percent():
    """售后周期筛选 LLIKE 字面 % 与 query_kd_alerts 原文，经管线转义后
    pymysql 格式化能还原、且无 %% 残留。"""
    sql = ("SELECT COUNT(*) FROM aftersale_records "
           "WHERE substr(CASE WHEN occurred_at LIKE '____-__-__%' "
           "THEN occurred_at ELSE created_at END, 1, 10) >= ? "
           "AND substr(CASE WHEN occurred_at LIKE '____-__-__%' "
           "THEN occurred_at ELSE created_at END, 1, 10) < ?")
    converted = backend._convert_sql(sql)
    # 转义后的 %% 经 pymysql 格式化还原为单个 %，%s 被参数替换
    rendered = converted % ("2026/08/01", "2026/09/01")
    assert "LIKE '____-__-__%'" in rendered
    assert "%%" not in rendered
    assert "%s" not in rendered
    # 不再触发 unsupported format character（%' 已被转义）
    try:
        converted % ("2026/08/01", "2026/09/01")
    except ValueError as e:
        raise AssertionError(f"pymysql 格式化报错: {e}")

    kd_sql = """
    WITH latest(fp) AS (
        SELECT MAX(file_path) FROM kd_status WHERE file_path != ''
    ),
    cutoff(c) AS (
        SELECT replace(date(replace(fp, '/', '-'), '-7 days'), '-', '/')
        FROM latest
    )
    SELECT device_code FROM kd_status
    WHERE file_path >= (SELECT c FROM cutoff)
    """
    converted = backend._convert_sql(kd_sql)
    assert "DATE_FORMAT" in converted
    assert "%%Y" in converted
    restored = converted % ()
    assert "%%" not in restored
    assert "%Y-%m-%d" in restored


def test_convert_sql_date_format_escaped_and_restored():
    """_convert_sql 输出含 %%Y，经 pymysql 的 `query % ()` 格式化后还原为 %Y。"""
    converted = backend._convert_sql(
        "replace(date(replace(fp, '/', '-'), '-7 days'), '-', '/')")
    assert "%%Y-%%m-%%d" in converted
    assert "%%Y/%%m/%%d" in converted
    # 模拟 pymysql 无参数路径：execute 检测到 %% 时传空元组触发格式化
    restored = converted % ()
    assert "%Y-%m-%d" in restored
    assert "%Y/%m/%d" in restored
    assert "%%" not in restored


def test_convert_sql_chain_combination():
    """组合场景：? 占位符（→%s）、日期函数、保留字、INSERT OR REPLACE、
    ON CONFLICT、COLLATE NOCASE 在同一条/多条 SQL 上的端到端结果。"""
    sql = ("SELECT key, replace(date(replace(fp, '/', '-'), '-7 days'), '-', '/') "
           "FROM kd_status WHERE key = ?")
    converted = backend._convert_sql(sql)
    assert "`key`" in converted
    assert "%s" in converted
    assert "%%Y-%%m-%%d" in converted
    # 带参数路径：sql % (值,) 后 %% 还原为 %、%s 替换为值（纯 % 格式化不加引号，
    # 引号由 pymysql escape 负责，这里只验证值替换本身）
    rendered = converted % ("abc",)
    assert "%Y-%m-%d" in rendered
    assert "%%" not in rendered
    assert "%s" not in rendered
    assert "abc" in rendered

    assert backend._convert_sql(
        "SELECT key FROM sync_meta WHERE key = ?"
    ) == "SELECT `key` FROM sync_meta WHERE `key` = %s"

    insert_sql = ("INSERT OR REPLACE INTO device_mapping(device_code, local_dir) "
                  "VALUES(?, ?) ON CONFLICT(device_code) DO UPDATE SET "
                  "local_dir=excluded.local_dir")
    assert backend._convert_sql(insert_sql) == (
        "INSERT INTO device_mapping(device_code, local_dir) "
        "VALUES(%s, %s) ON DUPLICATE KEY UPDATE "
        "local_dir = VALUES(local_dir)")

    assert backend._convert_sql(
        "SELECT a FROM t WHERE a COLLATE NOCASE = ?"
    ) == "SELECT a FROM t WHERE a = %s"
