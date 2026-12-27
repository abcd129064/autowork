# -*- coding: utf-8 -*-
"""第二批数据约束的幂等迁移。"""
from database import record_identity, schema


def _constraint_tables():
    return list(dict.fromkeys(list(schema.TABLE_CHECKS) + list(schema.TABLE_FOREIGN_KEYS)))


def _violation_count(conn, table: str, expr: str) -> int:
    row = conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE NOT COALESCE(({expr}), 0)").fetchone()
    return int(row[0] or 0)


def _mysql_constraint_exists(conn, table: str, name: str, ctype: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM information_schema.TABLE_CONSTRAINTS "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? "
        "AND CONSTRAINT_NAME=? AND CONSTRAINT_TYPE=? LIMIT 1",
        (table, name, ctype)).fetchone()
    return bool(row)


def _check_data_preclean_counts(conn) -> dict:
    """返回各类脏数据计数，供 MySQL/SQLite 迁移前统一阻断。"""
    result = {}
    for table, checks in schema.TABLE_CHECKS.items():
        for name, expr in checks:
            n = _violation_count(conn, table, expr)
            if n:
                result[f"{table}.{name}"] = n
    for table, fks in schema.TABLE_FOREIGN_KEYS.items():
        for name, col, ref_table, ref_col, _action in fks:
            row = conn.execute(
                f"SELECT COUNT(*) FROM {table} t LEFT JOIN {ref_table} r "
                f"ON r.{ref_col} = t.{col} "
                f"WHERE t.{col} IS NOT NULL AND r.{ref_col} IS NULL").fetchone()
            if row and int(row[0] or 0):
                result[f"{table}.{name}_orphans"] = int(row[0])
    for idx_table, idxs in schema.TABLE_INDEXES.items():
        for idx in idxs:
            if idx.mysql_unique and idx.mysql_cols and idx_table in schema.TABLE_FOREIGN_KEYS:
                # 把中间变量计算和数据库读写放在一起做，处理完的结果直接给后面用
                cols = ", ".join(idx.mysql_cols)
                row = conn.execute(
                    f"SELECT COUNT(*) FROM (SELECT {cols} FROM {idx_table} "
                    f"GROUP BY {cols} HAVING COUNT(*) > 1) d").fetchone()
                if row and int(row[0] or 0):
                    result[f"{idx_table}.{idx.mysql_name}_duplicates"] = int(row[0])
    return result


def ensure_mysql_constraints(conn) -> None:
    """幂等施加 MySQL NOT NULL、CHECK、FK；前置违规非 0 时一条 DDL 都不执行。"""
    dirty = _check_data_preclean_counts(conn)
    if dirty:
        raise RuntimeError(f"MySQL 约束上线前数据预检未通过: {dirty}")

    for table, cols in schema.TABLE_COLUMNS.items():
        not_null_cols = [c for c in cols if c.not_null]
        if not not_null_cols:
            continue
        for col in not_null_cols:
            row = conn.execute(
                "SELECT IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=? AND COLUMN_NAME=?",
                (table, col.name)).fetchone()
            if row and row[0] == "YES":
                conn.execute(f"ALTER TABLE {table} MODIFY COLUMN {schema.mysql_column_ddl(col)}")

    for table, checks in schema.TABLE_CHECKS.items():
        for name, expr in checks:
            if _mysql_constraint_exists(conn, table, name, "CHECK"):
                continue
            try:
                conn.execute(
                    f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr})")
            except Exception:
                # 多客户端同时首次启动可能并发补同名约束；只有确认已存在才忽略
                if not _mysql_constraint_exists(conn, table, name, "CHECK"):
                    raise

    for table, fks in schema.TABLE_FOREIGN_KEYS.items():
        for name, col, ref_table, ref_col, action in fks:
            if _mysql_constraint_exists(conn, table, name, "FOREIGN KEY"):
                continue
            conn.execute(
                f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({col}) "
                f"REFERENCES {ref_table} ({ref_col}) {action}")


def _needs_sqlite_rebuild(conn, table: str) -> bool:
    # 先把数据库读写准备好，再接着处理中间变量计算，几步连着做完
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,)).fetchone()
    sql = (row[0] if row else "") or ""
    for name, _expr in schema.TABLE_CHECKS.get(table, []):
        if f"CONSTRAINT {name}" not in sql:
            return True
    notnull = {r[1]: r[3] for r in conn.execute(f"PRAGMA table_info({table})")}
    for col in schema.TABLE_COLUMNS[table]:
        if col.not_null and not notnull.get(col.name, 0):
            return True
    fk_rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    for _name, col, ref_table, ref_col, _action in schema.TABLE_FOREIGN_KEYS.get(table, []):
        ok = any(r[2] == ref_table and r[3] == col and r[4] == ref_col
                 and str(r[6]).upper() == "CASCADE" for r in fk_rows)
        if not ok:
            return True
    return False


def _preclean_sqlite_values(conn) -> None:
    """换表前安全规范化默认值；不删除、不改写合法业务字段。"""
    from database import table_db
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    parent_tables = {ref for fks in schema.TABLE_FOREIGN_KEYS.values()
                     for _n, _c, ref, _rc, _a in fks}
    ordered_tables = sorted(parent_tables - set(_constraint_tables())) + _constraint_tables()
    for table in ordered_tables:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not exists:
            for stmt in schema.to_sqlite_ddl(table).split(";"):
                if stmt.strip():
                    conn.execute(stmt)
        else:
            table_db._migrate_sqlite_add_columns(conn, table)
        if table not in _constraint_tables():
            continue  # 父表仅确保存在，不改父表业务数据
        if table in ("aftersale_records", "ledger_records"):
            # 这一段处理数据库读写，把需要的行查出来存好
            record_identity.backfill_record_uuids(conn, table)
            conn.execute(f"UPDATE {table} SET deleted=0 WHERE deleted IS NULL")
            conn.execute(f"UPDATE {table} SET deleted_at=NULL WHERE deleted=0 "
                         "AND (deleted_at IS NULL OR CAST(deleted_at AS TEXT)='')")
            conn.execute(
                f"UPDATE {table} SET deleted_at=COALESCE(NULLIF(updated_at, ''), "
                "strftime('%Y-%m-%d %H:%M:%S', 'now')) "
                "WHERE deleted=1 AND (deleted_at IS NULL OR CAST(deleted_at AS TEXT)='')")
        if table == "aftersale_records":
            # 早期直插/外部写入可能没有走 INSERT 列默认值；只规范化 NULL/空串，非空非法取值仍交给下面预检报错，不静默篡改业务含义
            for col, default in (("resolved", "否"), ("is_initiative", "否"),
                                 ("is_our_problem", "是")):
                conn.execute(f"UPDATE {table} SET {col}=? WHERE {col} IS NULL OR {col}=''",
                             (default,))
            conn.execute("UPDATE aftersale_records SET is_important=0 WHERE is_important IS NULL")
        if table == "worklog_records":
            # 集中执行这几条数据库操作，查询结果在下面接着整理
            conn.execute("UPDATE worklog_records SET deleted=0 WHERE deleted IS NULL")
            conn.execute("UPDATE worklog_records SET progress=0 WHERE progress IS NULL")
            conn.execute("UPDATE worklog_records SET hours=0 WHERE hours IS NULL")
    conn.commit()


def ensure_sqlite_constraints(conn) -> list:
    """在单个 SQLite 事务内重建缺失 CHECK/NOT NULL/FK 的表，返回实际重建表名。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    rebuilt_needed = []
    _preclean_sqlite_values(conn)
    dirty = _check_data_preclean_counts(conn)
    if dirty:
        raise RuntimeError(f"SQLite 约束上线前数据预检未通过: {dirty}")
    for table in _constraint_tables():
        if _needs_sqlite_rebuild(conn, table):
            rebuilt_needed.append(table)
    if not rebuilt_needed:
        conn.execute("PRAGMA foreign_keys=ON")
        return []

    # PRAGMA foreign_keys 在事务中无效，必须在 BEGIN 前关闭，结束后恢复并做全库检查
    conn.execute("PRAGMA foreign_keys=OFF")
    # 数据库相关操作放进异常保护里，失败时走兜底分支
    try:
        conn.execute("BEGIN IMMEDIATE")
        for table in rebuilt_needed:
            legacy = f"{table}__b2_legacy"
            if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (legacy,)).fetchone():
                raise RuntimeError(f"发现未清理的迁移临时表: {legacy}")
            # 先取旧列再改名，避免依赖 sqlite 版本对 rename 后 pragma 的兼容差异
            legacy_cols = {r[1] for r in conn.execute(
                f"PRAGMA table_info({table})").fetchall()}
            conn.execute(f"ALTER TABLE {table} RENAME TO {legacy}")
            create_sql = schema.to_sqlite_ddl(table, include_indexes=False).strip().rstrip(";")
            create_sql = create_sql.replace(
                f"CREATE TABLE IF NOT EXISTS {table}", f"CREATE TABLE {table}", 1)
            conn.execute(create_sql)
            common = [c.name for c in schema.TABLE_COLUMNS[table] if c.name in legacy_cols]
            cols_sql = ", ".join(f'"{c}"' for c in common)
            conn.execute(f"INSERT INTO {table} ({cols_sql}) SELECT {cols_sql} FROM {legacy}")
            conn.execute(f"DROP TABLE {legacy}")
        conn.commit()
    except Exception:
        # 这一段连着处理业务方法调用和数据库读写，前后顺序接起来看更清楚
        conn.rollback()
        conn.execute("PRAGMA foreign_keys=ON")
        raise

    for table in rebuilt_needed:
        for idx in schema.TABLE_INDEXES.get(table, []):
            if idx.sqlite_name and idx.sqlite_cols:
                conn.execute(schema.sqlite_create_index_sql(table, idx))
    # 这一段处理数据库读写，把需要的行查出来存好
    conn.commit()
    conn.execute("PRAGMA foreign_keys=ON")
    fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_errors:
        raise RuntimeError(f"SQLite 迁移后 foreign_key_check 异常: {fk_errors[:5]}")
    return rebuilt_needed


# 第四批字段类型与旧索引收敛

def ensure_mysql_type_narrowing(conn) -> list:
    """收敛 aftersale 是/否标志列 VARCHAR(255) → VARCHAR(8)。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    changed = []
    target_cols = {c.name: c for c in schema.TABLE_COLUMNS["aftersale_records"]
                   if c.name in ("resolved", "is_initiative", "is_our_problem")}
    for name, col in target_cols.items():
        rows = conn.execute(
            "SELECT CHARACTER_MAXIMUM_LENGTH FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
            "AND COLUMN_NAME = ?", ("aftersale_records", name)).fetchall()
        if not rows:
            # 表/列尚不存在或测试假连接无元数据：跳过，不盲目 ALTER
            continue
        max_len = int(rows[0][0] or 0)
        if max_len == 8:
            continue
        # 连续完成数据库读写以及业务方法调用，每一步都在为下一句做铺垫
        conn.execute(f"ALTER TABLE aftersale_records MODIFY COLUMN {schema.mysql_column_ddl(col)}")
        changed.append(name)
    return changed


def drop_obsolete_mysql_indexes(conn) -> list:
    """确认替代新索引已存在后再删除旧索引。"""
    dropped = []
    for table, mapping in schema.OBSOLETE_INDEXES.items():
        for old_name, new_name in mapping.items():
            new_rows = conn.execute(
                "SELECT INDEX_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
                "AND INDEX_NAME = ? LIMIT 1", (table, new_name)).fetchall()
            if not new_rows or str(new_rows[0][0] or "") != new_name:
                continue  # 新索引未就位时绝不删旧索引
            old_rows = conn.execute(
                "SELECT INDEX_NAME FROM information_schema.STATISTICS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = ? "
                "AND INDEX_NAME = ? LIMIT 1", (table, old_name)).fetchall()
            if not old_rows or str(old_rows[0][0] or "") != old_name:
                continue
            # 先把数据库读写准备好，再接着处理业务方法调用，几步连着做完
            conn.execute(f"DROP INDEX `{old_name}` ON `{table}`")
            dropped.append((table, old_name))
    return dropped


def drop_obsolete_sqlite_indexes(conn) -> list:
    """SQLite 侧在替代索引已存在后幂等删除旧索引。"""
    dropped = []
    for table, mapping in schema.OBSOLETE_INDEXES.items():
        for old_name, new_name in mapping.items():
            new_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (new_name,)).fetchone()
            if not new_exists:
                continue
            old_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                (old_name,)).fetchone()
            if old_exists:
                # 这一段连着处理数据库读写和业务方法调用，前后顺序接起来看更清楚
                conn.execute(f'DROP INDEX IF EXISTS "{old_name}"')
                dropped.append((table, old_name))
    return dropped
