"""用同一份内存账本核对两台电脑的收款读取、保存和冲突恢复。"""
from dataclasses import replace
from threading import get_ident
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt, QThreadPool
from PySide6.QtWidgets import QApplication, QWidget

from core.payment_ledger import Bill, Binding, CUTOVER, HISTORY, Ledger


def _ledger():
    row = Binding(2, "甲球房", "01", "001", "", "小王", "月收", "生效中", "普通",
                  {month: "未付" for month in HISTORY})
    bill = Bill("101", "B1", row.club, "", 1, "1", False, "350", "36")
    return Ledger([row, replace(row, row=3, no="002")]).synced(CUTOVER, [bill])


@pytest.fixture
def store(tmp_path, monkeypatch):
    from core import app_paths, perf
    from database import backend, table_db, payment_db

    # 仅收款存储模拟为 MySQL，其他组件不得访问真实配置和数据库。
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(perf, "get_animation", lambda *_: False)
    monkeypatch.setattr(perf, "_over_dpi_degrade", lambda *_: False)
    app = QApplication.instance() or QApplication([])
    from windows.payment import session as api

    db = SimpleNamespace(ledger=_ledger(), version=4, reads=0, probes=0, writes=[], error="",
                         api=api, app=app, clients=[])

    def load():
        db.reads += 1
        if db.error:
            raise payment_db.PaymentStoreError(db.error)
        return db.ledger, db.version

    def revision():
        db.probes += 1
        return db.version

    def save(ledger, expected_revision):
        db.writes.append(expected_revision)
        if db.error:
            raise payment_db.PaymentStoreError(db.error)
        if expected_revision != db.version:
            raise payment_db.RevisionConflict("版本不符")
        db.ledger = ledger
        db.version += 1
        return db.version

    # 任务在断言之间手动完成，保留真实的取消、信号和版本检查逻辑。
    pool = SimpleNamespace(start=lambda task: None)
    monkeypatch.setattr(api, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(api, "QStandardPaths", SimpleNamespace(
        StandardLocation=api.QStandardPaths.StandardLocation, writableLocation=lambda *_: str(tmp_path)))
    monkeypatch.setattr(payment_db, "enabled", lambda: True)
    monkeypatch.setattr(payment_db, "load", load)
    monkeypatch.setattr(payment_db, "revision", revision)
    monkeypatch.setattr(payment_db, "save", save)
    monkeypatch.setattr(api, "fetch_roster", lambda *_: pytest.fail("未手动更新清单"))
    monkeypatch.setattr(api, "read_history", lambda *_: pytest.fail("未手动预填历史"))

    def open_session():
        client = api.PaymentSession(None, None, None)
        db.clients.append(client)
        client.start()
        client.task.run()
        return client

    db.open = open_session
    yield db
    for client in db.clients:
        client.shutdown()
        client.deleteLater()
        app.sendPostedEvents(client, QEvent.Type.DeferredDelete)


def test_empty_server_never_imports_local_files_and_can_retry(store, tmp_path):
    cache = tmp_path / "AutoWork" / "device_payments.json"
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b"old")
    (tmp_path / "设备支付状态.xlsx").touch()
    store.error = "共享收款数据尚未初始化"
    client = store.open()
    assert client.shared and client.needs_reload and not client.auto_roster
    assert client.ledger == Ledger() and store.error in client.message
    assert not client.apply_local(_ledger())
    client.task.run()
    store.error = ""
    client.poll_now()
    client.task.run()
    assert client.ledger == store.ledger and not client.needs_reload
    assert not store.writes and cache.read_bytes() == b"old"


def test_page_reload_after_read_failure_and_local_mode_label(store, monkeypatch):
    from windows.payment.common import TABLES
    from windows.payment.page import PaymentPage

    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    store.error = "无法读取共享收款数据"
    host.session = client = store.open()
    try:
        page = PaymentPage(host, TABLES)
        assert store.error in page.info.text() and "MySQL" in page.info.text()
        assert not page.import_btn.isEnabled() and page.sync.text() == "重新读取"
        store.error = ""
        page.sync.click()
        client.task.run()
        assert page.ledger == store.ledger and page.import_btn.isEnabled()
        assert page.sync.text() == "同步账单" and not store.writes
        monkeypatch.setattr(store.api.payment_db, "enabled", lambda: False)
        host.session = local = store.api.PaymentSession(host, None, None)
        assert not local.shared and local.apply_local(_ledger())
        assert local.cache.exists() and "本机" in PaymentPage(host, TABLES).info.text()
    finally:
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_two_clients_revision_check_does_not_write_or_reload_unchanged_data(store):
    office, home = store.open(), store.open()
    assert store.reads == 2
    office.poll_now()
    office._probe.run()
    assert store.probes == 1 and store.reads == 2 and office.task is None

    # 发起保存时首页仍显示上次成功的结果，数据库确认后才更新两个窗口。
    updated = office.ledger.with_manual_link("101", [2])
    assert office.apply_local(updated) and office.saving
    assert not store.writes and office.ledger == home.ledger != updated
    office.cancel()
    office.task.run()
    assert office.ledger == updated and not office.saving
    home.poll_now()
    home._probe.run()
    home.task.run()
    assert home.ledger == office.ledger == store.ledger and store.reads == 3
    assert store.writes == [4] and not home.cache.exists()
    home.shutdown()
    home.poll_now()
    assert home._probe is None and not home._poll_timer.isActive()


def test_empty_change_and_interrupted_sync_do_not_publish_or_fall_back_to_local(store):
    client = store.open()
    original = client.ledger
    assert not client.apply_local(Ledger())
    assert "为空" in client.message and not store.writes
    client.run(lambda *_: original.with_manual_link("101", [2]), "同步")
    client.task.run()
    store.error = "共享收款数据写入失败"
    client.task.run()
    assert client.task is None and client.message == store.error
    assert store.ledger == client.ledger == original and not client.cache.exists()
    client.poll_now()
    client._probe.run()
    assert store.writes == [4] and client.message == store.error


def test_stale_save_reloads_new_version_without_replaying_edits(store):
    office, home = store.open(), store.open()
    assert office.apply_local(office.ledger.with_manual_link("101", [2]))
    assert home.apply_local(home.ledger.with_manual_link("101", [3]))
    office.task.run()
    home.task.run()
    assert home.needs_reload and "未保存" in home.message
    home.task.run()
    assert "未保存" in home.message and home.ledger == office.ledger
    assert store.ledger.manual_links == {"101": [2]} and store.writes == [4, 4]
    assert home.apply_local(home.ledger.with_manual_link("101", []))
    home.task.run()
    assert not store.ledger.manual_links and store.writes == [4, 4, 5]


def test_changes_to_connection_require_a_fresh_read_even_with_same_revision(store, monkeypatch):
    monkeypatch.setattr(store.api.backend, "mysql_settings_generation", lambda: 1)
    client = store.open()
    assert client.apply_local(client.ledger.with_manual_link("101", [2]))
    monkeypatch.setattr(store.api.backend, "mysql_settings_generation", lambda: 2)
    store.ledger = store.ledger.with_manual_link("101", [3])
    client.task.run()
    assert not store.writes and client.needs_reload
    client.task.run()
    assert not client.needs_reload and client.ledger == store.ledger
    assert "数据库设置" in client.message


def test_background_check_is_deferred_while_dialog_is_open(store, monkeypatch):
    client = store.open()
    store.version += 1
    client.poll_now()
    monkeypatch.setattr(client, "_dialog_open", lambda: True)
    client._probe.run()
    client.poll_now()
    assert client._probe is None and client.task is None and store.reads == 1
    monkeypatch.setattr(client, "_dialog_open", lambda: False)
    client.poll_now()
    client._probe.run()
    client.task.run()
    assert store.reads == 2 and not store.writes


def test_mysql_reads_probes_and_commits_run_outside_ui_thread(store, monkeypatch):
    pool = QThreadPool()
    monkeypatch.setattr(store.api, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    calls = {}

    def track(name, method):
        def record(*args):
            calls[name] = get_ident()
            return method(*args)
        return record

    for name in ("load", "save", "revision"):
        fn = getattr(store.api.payment_db, name)
        monkeypatch.setattr(store.api.payment_db, name, track(name, fn))

    # 真实工作线程只操作存储，更新界面所用的 changed 必须回到主线程。
    client = store.api.PaymentSession(None, None, None)
    store.clients.append(client)
    updated = []
    client.changed.connect(lambda *_: updated.append(get_ident()))
    client.start()
    assert pool.waitForDone(2000)
    store.app.processEvents()
    client.poll_now()
    assert pool.waitForDone(2000)
    store.app.processEvents()
    assert client.apply_local(client.ledger.with_manual_link("101", [2]))
    assert pool.waitForDone(2000)
    store.app.processEvents()
    assert calls.keys() == {"load", "revision", "save"} and get_ident() not in calls.values()
    assert updated == [get_ident(), get_ident()]


def test_explicit_import_roster_and_bills_write_only_after_success(store, monkeypatch):
    client = store.open()
    history = [replace(r, owner="小李") for r in client.ledger.bindings]
    monkeypatch.setattr(store.api, "read_history", lambda _: history)
    client.import_history(client.source)
    client.cancel()
    client.task.run()
    assert not store.writes and client.task is None
    client.import_history(client.source)
    client.task.run()
    assert client.saving and not store.writes and client.ledger.bindings != history
    client.task.run()
    assert client.ledger.bindings == history and CUTOVER in store.ledger.snapshots

    # 手动更新球桌清单、账单同步都要沿用上次写入返回的版本。
    devices = [{"id": "10", "name": "001", "roomName": "甲球房", "roomCode": "01"}]
    monkeypatch.setattr(store.api, "fetch_roster", lambda *_: devices)
    client.refresh_roster()
    client.task.run()
    client.task.run()
    january = replace(client.ledger.snapshots[CUTOVER][0], id="102")
    monkeypatch.setattr(store.api, "fetch_bills", lambda *a, **kw: ([january], {}))
    client.sync_month(None, "2027-01", token="test")
    client.task.run()
    client.task.run()
    assert store.ledger.snapshots["2027-01"] == [january]
    assert store.ledger.table_meta["roster"] == devices and store.writes == [4, 5, 6]
    assert not client.cache.exists()


def test_assignment_failure_keeps_checks_and_retry_updates_ledger(store):
    from windows.payment.assignment import ConflictDialog

    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.session = client = store.open()
    dialog = ConflictDialog(host, CUTOVER)
    try:
        item = dialog.candidates.item(0)
        item.setCheckState(Qt.CheckState.Checked)
        chosen = item.data(Qt.ItemDataRole.UserRole)
        assert "共享" in dialog.message.text() and "本机" not in dialog.message.text()
        store.error = "服务器连接失败"
        dialog.save_btn.click()
        assert not dialog.save_btn.isEnabled() and not client.ledger.manual_links
        client.task.run()
        assert dialog.message.text() == store.error and dialog.save_btn.isEnabled()
        assert dialog.checked_rows == dialog.drafts["101"] == {chosen}
        assert not client.ledger.manual_links and not client.cache.exists()
        store.error = ""
        dialog.save_btn.click()
        client.task.run()
        assert not dialog.drafts and dialog.splitter.isEnabled()
        assert store.ledger.manual_links == {"101": [chosen]} and store.writes == [4, 4]
    finally:
        dialog.close()
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_shared_gift_filter_and_legacy_gift_assignment_can_only_be_cleared(store, monkeypatch):
    from windows.payment.assignment import ConflictDialog
    from windows.payment.common import TABLES
    from windows.payment.page import PaymentPage

    monkeypatch.setattr(PaymentPage, "apply_smooth_mode", lambda self: None)
    bill = replace(store.ledger.snapshots[CUTOVER][0], count=2, pay_count=1)
    devices = [{"id": i, "name": no, "roomName": bill.club, "roomCode": "01", "status": 0,
                "feeStatus": fee} for i, no, fee in ((101, "001", 0), (102, "002", 50))]
    bindings = [{"contractNo": bill.contract, "tableNo": d["name"], "clubName": bill.club} for d in devices]
    store.ledger = store.ledger.synced(CUTOVER, [bill], {"roster": devices, "equipments": bindings})
    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.session = client = store.open()
    try:
        page = PaymentPage(host, TABLES)
        page.pay_state.setCurrentIndex(page.pay_state.findText("免赠"))
        assert [r.no for r in page.filtered_rows] == ["002"]
        assert page.table.item(0, page.headers.index("收费模式")).text() == "免赠"
        assert page.mode.findText("免赠") > 0
        # 另一台电脑同步了免赠资料，旧版人工归属仍引用这张桌，允许原地撤销。
        number = page.filtered_rows[0].row
        store.ledger = replace(store.ledger, manual_links={bill.id: [number]})
        store.version += 1
        client.poll_now()
        client._probe.run()
        client.task.run()
        dialog = ConflictDialog(host, CUTOVER)
        item = next(dialog.candidates.item(i) for i in range(dialog.candidates.count())
                    if dialog.candidates.item(i).data(Qt.ItemDataRole.UserRole) == number)
        assert "免赠" in item.text() and item.flags() & Qt.ItemFlag.ItemIsEnabled
        assert dialog.checked_rows == {number} and not dialog.save_btn.isEnabled()
        item.setCheckState(Qt.CheckState.Unchecked)
        assert not dialog.checked_rows and not item.flags() & Qt.ItemFlag.ItemIsEnabled
        item.setCheckState(Qt.CheckState.Checked)
        assert not dialog.checked_rows
        dialog.clear_btn.click()
        client.task.run()
        assert not store.ledger.manual_links
        dialog.close()
    finally:
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)
