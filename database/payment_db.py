"""设备收款共用项目的 MySQL 连接，按整份台账的版本提交修改。"""

import json
from contextlib import closing, contextmanager, suppress

from core.payment_ledger import Ledger
from database import backend, payment_codec as codec


class PaymentStoreError(ValueError):
    """共享台账不可用，不能用本地旧快照替代。"""


class RevisionConflict(PaymentStoreError):
    """另一台电脑已提交新版本。"""


def enabled() -> bool:
    return backend.is_mysql_test_mode()


@contextmanager
def _transaction():
    # 工厂的默认连接会自动提交。多表读也要用同一个快照，避免账单和桌号来自不同版本。
    generation = backend.mysql_settings_generation()
    if not enabled():
        raise PaymentStoreError("MySQL 已停用，请检查数据库设置并重新打开设备收款。")
    try:
        with closing(backend.create_mysql_connection()) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ").close()
            conn.begin()
            try:
                yield conn
                if generation != backend.mysql_settings_generation() or not enabled():
                    raise PaymentStoreError("数据库设置已变化，请重新打开设备收款。")
                conn.commit()
            except BaseException:
                with suppress(Exception):
                    conn.rollback()
                raise
    except PaymentStoreError:
        raise
    except Exception as exc:
        # 驱动错误可能包含数据库地址和 SQL 内容，不直接传给界面。
        raise PaymentStoreError("共享收款数据读写失败，请检查 MySQL 连接并重新读取。") from exc


def _one(conn, sql):
    with closing(conn.execute(sql)) as cur:
        return cur.fetchone()


def _state(conn, *, lock=False, version_only=False):
    fields = "revision, schema_version" if version_only else "revision, schema_version, table_meta"
    sql = f"SELECT {fields} FROM payment_ledger_state WHERE state_id=1"
    row = _one(conn, sql + (" FOR UPDATE" if lock else ""))
    if not row:
        raise PaymentStoreError("共享收款数据尚未迁移。")
    if row[1] != 1 or row[0] < 1:
        raise PaymentStoreError("共享收款数据版本不兼容，请检查客户端版本。")
    return row


def _read(conn, meta):
    if not isinstance(meta, dict):
        meta = json.loads(meta)
    if not isinstance(meta, dict):
        raise PaymentStoreError("共享设备清单格式错误。")
    rows = {}
    for table, columns in codec.TABLE_COLUMNS.items():
        with closing(conn.execute(f"SELECT {', '.join(columns)} FROM {table}")) as cur:
            rows[table] = cur.fetchall()
    if not rows["payment_bindings"]:
        raise PaymentStoreError("共享收款历史台账为空，请核对迁移结果。")
    return codec.decode(meta, rows)


def revision() -> int:
    """轮询时仅读取版本，不传输设备清单。"""
    with _transaction() as conn:
        return _state(conn, version_only=True)[0]


def load() -> tuple[Ledger, int]:
    with _transaction() as conn:
        version, _, meta = _state(conn)
        return _read(conn, meta), version


def _write_rows(conn, ledger, previous=None):
    # 同组主表和子表受外键约束。人工归属、起收月各自独立，修改它们不重写历史或账单。
    new = codec.encode(ledger)
    changed = set(new)
    if previous is not None:
        old = codec.encode(previous)
        changed = {name for name, rows in new.items() if rows != old[name]}
        if "payment_bindings" in changed:
            changed.add("payment_history")
        if "payment_months" in changed:
            changed.update(("payment_bills", "payment_contract_tables"))
        if "payment_manual_links" in changed:
            changed.add("payment_manual_desks")
        for table in reversed(codec.TABLE_COLUMNS):
            if table in changed:
                conn.execute(f"DELETE FROM {table}").close()

    # 使用同一个事务批量写明细，不能用会隐式提交的 TRUNCATE。
    for table, columns in codec.TABLE_COLUMNS.items():
        if table in changed and new[table]:
            args = ", ".join("?" for _ in columns)
            sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({args})"
            conn.executemany(sql, new[table]).close()


def _meta(ledger):
    if not ledger.bindings:
        raise PaymentStoreError("历史台账为空，不能写入共享收款数据。")
    return json.dumps(codec.pack_meta(ledger), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _verify(conn, ledger, expected):
    # 在提交前从数据库还原对象，拦截字段截断、漏写和跨月明细丢失。
    actual, _, meta = _state(conn)
    if actual != expected or _read(conn, meta) != ledger:
        raise PaymentStoreError("共享收款数据回读不一致，本次写入已撤销。")
    return actual


def initialize(ledger: Ledger) -> int:
    """仅供首次迁移，服务器已有任何收款数据时拒绝覆盖。"""
    with _transaction() as conn:
        meta = _meta(ledger)
        for table in ("payment_ledger_state", *codec.TABLE_COLUMNS):
            if _one(conn, f"SELECT 1 FROM {table} LIMIT 1 FOR UPDATE"):
                raise PaymentStoreError("服务器已有收款数据，不能重复迁移。")
        conn.execute("INSERT INTO payment_ledger_state (state_id, revision, schema_version, table_meta) "
                     "VALUES (1, 1, 1, ?)", (meta,)).close()
        _write_rows(conn, ledger)
        return _verify(conn, ledger, 1)


def save(ledger: Ledger, expected_revision: int) -> int:
    """仅接受基于当前版本的修改，重复保存相同内容不增加版本。"""
    with _transaction() as conn:
        version, _, meta = _state(conn, lock=True)
        if version != expected_revision:
            raise RevisionConflict("共享收款数据已更新，请重新读取后再保存。")
        previous = _read(conn, meta)
        if previous == ledger:
            return version

        # 行锁覆盖整个校验和更新过程，先取锁的客户端提交后，后一个客户端会看到新版本。
        payload = _meta(ledger)
        _write_rows(conn, ledger, previous)
        conn.execute("UPDATE payment_ledger_state SET revision=revision+1, table_meta=? "
                     "WHERE state_id=1 AND revision=?", (payload, version)).close()
        return _verify(conn, ledger, version + 1)
