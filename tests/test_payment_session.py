"""设备收款会话在预填、取消和多个程序共享快照时保护已有账单。"""
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QLockFile

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger


def _row(state):
    return Binding(2, "甲球房", "01", "001", "B1", "小王", "月收", "生效中", "普通",
                   {m: state for m in HISTORY})


@pytest.fixture
def session(tmp_path, monkeypatch):
    from database import backend

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    from windows.payment import session as payment

    # 保留实际任务和信号，手动控制读写顺序，不依赖线程调度。
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(payment, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(payment, "read_history", lambda path: [_row("已付")])
    client = payment.PaymentSession(None, tmp_path / "收款.json", tmp_path / "支付.xlsx")
    client.sign_in("offline")
    return client


def _existing(session):
    row = _row("未付")
    bill = Bill("101", "B1", "甲球房", "", 1, "0", False, "350", "36")
    ledger = Ledger([row]).synced(CUTOVER, [bill]).with_manual_link(bill.id, [row.row])
    ledger.save(session.cache)
    return ledger


@pytest.mark.parametrize("failure", ["cancel", "cancel_after_read", "read_error"])
def test_reimport_recovers_existing_months_after_interrupted_start(session, monkeypatch, failure):
    old = _existing(session)
    session.start()
    if failure == "read_error":
        def unreadable(path):
            raise PermissionError

        with monkeypatch.context() as patch:
            patch.setattr(Ledger, "load", unreadable)
            session.task.run()
    elif failure == "cancel_after_read":
        # 读取已结束但完成信号还在队列里，这时取消也不能接受这份结果。
        result = session.task.action(None, None)
        session.cancel()
        session._done(result)
    else:
        session.cancel()
        session.task.run()
    assert session.task is None and session.ledger == Ledger()

    session.import_history(session.source)
    session.task.run()
    saved = Ledger.load(session.cache)
    assert saved == session.ledger
    assert saved.snapshots == old.snapshots and saved.manual_links == old.manual_links
    assert saved.bindings[0].history[HISTORY[-1]] == "已付"


def test_invalid_cache_blocks_import_and_preserves_bytes(session):
    damaged = b'{"bindings":'
    session.cache.write_bytes(damaged)
    session.start()
    session.task.run()
    session.import_history(session.source)
    session.task.run()
    assert session.cache.read_bytes() == damaged and session.ledger == Ledger()
    assert "无法读取" in session.message


def test_cache_replaced_while_reading_is_not_adopted(session, monkeypatch):
    old = _existing(session)
    updated = old.with_manual_link("101", [])
    load = Ledger.load

    def replace_during_load(path):
        original = load(path)
        updated.save(path)
        return original

    monkeypatch.setattr(Ledger, "load", replace_during_load)
    session.start()
    session.task.run()
    assert "读取期间" in session.message
    assert session.ledger == Ledger() and load(session.cache) == updated


@pytest.mark.parametrize("operation", ["local", "sync", "import"])
def test_older_session_cannot_overwrite_another_program(session, operation):
    old = _existing(session)
    other = type(session)(None, session.cache, session.source)
    other.sign_in("other")
    for reader in (session, other):
        reader.start()
        reader.task.run()

    # 一个程序刚同步新月份，另一个程序仍停留在旧版本。
    january = replace(old.snapshots[CUTOVER][0], id="102")
    other.run(lambda *_: old.synced("2027-01", [january]), "同步")
    other.task.run()
    assert "2027-01" in other.ledger.snapshots
    if operation == "local":
        assert not session.apply_local(old.with_manual_link("101", []))
    elif operation == "sync":
        session.run(lambda *_: old.synced("2027-02", [replace(january, id="103")]), "同步")
        session.task.run()
    else:
        session.import_history(session.source)
        session.task.run()
    assert "重新打开" in session.message and session.ledger == old
    assert Ledger.load(session.cache) == other.ledger


def test_lock_contention_allows_retry_and_subsequent_edits(session):
    old = _existing(session)
    session.start()
    session.task.run()
    cleared = old.with_manual_link("101", [])
    lock = QLockFile(f"{session.cache}.lock")
    assert lock.tryLock(0)
    try:
        assert not session.apply_local(cleared)
        assert "稍后重试" in session.message
        assert session.ledger == Ledger.load(session.cache) == old
    finally:
        lock.unlock()
    assert session.apply_local(cleared)
    assert session.apply_local(old)
    assert Ledger.load(session.cache) == old


@pytest.mark.parametrize("empty_file", [False, True])
def test_first_import_and_edit_without_previous_cache(session, empty_file):
    if empty_file:
        session.cache.touch()
    session.source.touch()
    session.start()
    session.task.run()
    assert session.ledger.bindings
    assert session.apply_local(session.ledger.synced(CUTOVER, []))
    assert Ledger.load(session.cache) == session.ledger


def test_local_edit_before_start_does_not_replace_an_unread_cache(session):
    old = _existing(session)
    assert not session.apply_local(Ledger([_row("已付")]))
    assert Ledger.load(session.cache) == old

    # 内存创建的会话没有历史快照时，允许直接保存第一份数据。
    fresh = type(session)(None, session.cache.with_name("新增.json"), session.source)
    fresh.sign_in("offline")
    assert fresh.apply_local(old)
    assert Ledger.load(fresh.cache) == old
