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
        client.sign_in("offline")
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


@pytest.fixture
def difference(store):
    # 只有第一桌仍在球桌管理，第二桌可以确认原表多录。
    row = store.ledger.bindings[0]
    store.ledger = store.ledger.with_roster([
        dict(id=101, name=row.no, roomName=row.club, roomCode=row.venue, status=0)])
    entry, = store.ledger.roster().differences
    return entry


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
        local.sign_in("offline")
        assert not local.shared and local.apply_local(_ledger())
        assert local.cache.exists() and "本机" in PaymentPage(host, TABLES).info.text()
    finally:
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_two_clients_revision_check_does_not_write_or_reload_unchanged_data(store, difference):
    office, home = store.open(), store.open()
    assert store.reads == 2
    office.poll_now()
    office._probe.run()
    assert store.probes == 1 and store.reads == 2 and office.task is None

    # 发起保存时首页仍显示上次成功的结果，数据库确认后才更新两个窗口。
    updated = office.ledger.with_difference_resolution(difference)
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
    january = replace(original.snapshots[CUTOVER][0], id="102")
    client.run(lambda *_: original.synced("2027-01", [january]), "同步")
    client.task.run()
    store.error = "共享收款数据写入失败"
    client.task.run()
    assert client.task is None and client.message == store.error
    assert store.ledger == client.ledger == original and not client.cache.exists()
    client.poll_now()
    client._probe.run()
    assert store.writes == [4] and client.message == store.error


def test_stale_save_reloads_new_version_without_replaying_edits(store, difference):
    office, home = store.open(), store.open()
    original = office.ledger
    assert office.apply_local(office.ledger.with_difference_resolution(difference, "公司已核实"))
    assert home.apply_local(home.ledger.with_difference_resolution(difference, "家中核对"))
    office.task.run()
    home.task.run()
    assert home.needs_reload and "未保存" in home.message
    home.task.run()
    assert "未保存" in home.message and home.ledger == office.ledger
    assert "公司已核实" in home.model.difference_note(difference) and store.writes == [4, 4]
    assert home.apply_local(home.ledger.with_difference_resolution(difference, None))
    home.task.run()
    assert store.ledger == original and store.writes == [4, 4, 5]


def test_changes_to_connection_require_a_fresh_read_even_with_same_revision(store, difference, monkeypatch):
    monkeypatch.setattr(store.api.backend, "mysql_settings_generation", lambda: 1)
    client = store.open()
    assert client.apply_local(client.ledger.with_difference_resolution(difference, "原连接"))
    monkeypatch.setattr(store.api.backend, "mysql_settings_generation", lambda: 2)
    store.ledger = store.ledger.with_difference_resolution(difference, "新连接")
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


def test_locked_session_does_not_read_shared_data_or_accept_a_late_result(store):
    client = store.api.PaymentSession(None, None, None)
    store.clients.append(client)
    client.start()
    client.poll_now()
    client._state_changed(Qt.ApplicationState.ApplicationActive)
    assert not client.task and not client._probe and not client._poll_timer.isActive()
    assert not store.reads and not store.probes

    client.sign_in("offline")
    client.start()
    task = client.task
    result = task.action(None, None)
    client.lock()
    client._done(result)
    assert not client.model.current and not client.task and not client._poll_timer.isActive()
    client.sign_in("new")
    client.start()
    client.task.run()
    assert client.ledger == store.ledger and store.reads == 2
    client.poll_now()
    probe = client._probe
    client.lock()
    probe.run()
    assert not client._probe and not client.task and not client.model.current


def test_relogin_waits_for_inflight_commit_and_reads_confirmed_snapshot(store, difference):
    client = store.open()
    updated = client.ledger.with_difference_resolution(difference)
    assert client.apply_local(updated)
    pending = client.task
    client.lock()
    assert not pending.cancel.is_set() and not client.model.current
    client.sign_in("new")
    client.start()
    pending.run()
    assert not client.model.current and client.task is not pending
    client.task.run()
    assert client.ledger == updated and store.reads == 2 and store.writes == [4]


def test_mysql_reads_probes_and_commits_run_outside_ui_thread(store, difference, monkeypatch):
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
    client.sign_in("offline")
    store.clients.append(client)
    updated = []
    client.changed.connect(lambda *_: updated.append(get_ident()))
    client.start()
    assert pool.waitForDone(2000)
    store.app.processEvents()
    client.poll_now()
    assert pool.waitForDone(2000)
    store.app.processEvents()
    assert client.apply_local(client.ledger.with_difference_resolution(difference))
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
    batches = {CUTOVER: client.ledger.snapshots[CUTOVER], "2027-01": [january], "2027-02": []}
    monkeypatch.setattr(store.api, "fetch_bill_window", lambda *a: (batches, {}))
    client.sync_month(None, "2027-01", token="test")
    client.task.run()
    client.task.run()
    assert store.ledger.snapshots == batches
    assert store.ledger.table_meta["roster"] == devices and store.writes == [4, 5, 6]
    assert not client.cache.exists()


@pytest.mark.parametrize("month", [None, HISTORY[-1]])
def test_desk_edit_retries_shared_save_without_losing_input(store, month):
    from windows.payment.dialogs import DeskEditDialog

    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.session = client = store.open()
    original = store.ledger
    row = original.bindings[0]
    dialog = DeskEditDialog(host, client.model, row, month)
    try:
        if month:
            dialog.edit.setCurrentText("已付")
        else:
            dialog.edit.setPlainText("已确认桌号")
        store.error = "服务器连接失败"
        dialog.yesButton.click()
        assert not dialog.yesButton.isEnabled() and client.saving
        client.task.run()
        assert dialog.message.text() == store.error and dialog.edit.isEnabled()
        assert client.ledger is store.ledger is original and not client.cache.exists()
        store.error = ""
        dialog.yesButton.click()
        client.task.run()
        assert client.ledger is store.ledger and store.writes == [4, 4]
        other = store.open().model
        if month:
            assert other.payment(row, month) == "已付" and row.history[month] == "未付"
        else:
            assert other.remark(row) == "已确认桌号"
    finally:
        dialog.close()
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_difference_resolution_failure_preserves_note_and_can_retry(store, difference):
    from windows.payment.assignment import ConflictDialog

    host = QWidget()
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    host.session = client = store.open()
    dialog = ConflictDialog(host, CUTOVER)
    try:
        dialog.pivot.setCurrentItem("devices")
        review = dialog.difference_page
        review.note.setText("原表重复录入")
        store.error = "服务器连接失败"
        review.confirm_btn.click()
        assert not review.confirm_btn.isEnabled() and client.saving
        client.task.run()
        assert review.message.text() == store.error and review.confirm_btn.isEnabled()
        assert review.note.text() == "原表重复录入" and client.model.differences == [difference]
        assert not client.model.resolved_differences and not client.cache.exists()
        store.error = ""
        review.confirm_btn.click()
        client.task.run()
        assert not client.model.differences and client.model.resolved_differences == [difference]
        assert "原表重复录入" in client.model.difference_note(difference)
        assert client.ledger == store.ledger and store.writes == [4, 4] and not store.ledger.manual_links
    finally:
        dialog.close()
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)


def test_shared_gift_filter_and_legacy_assignment_kept_for_review_only(store, monkeypatch):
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
        page.set_period(CUTOVER)
        page.pay_state.setCurrentIndex(page.pay_state.findText("免赠"))
        assert [r.no for r in page.filtered_rows] == ["002"]
        assert page.table.item(0, page.headers.index("收费模式")).text() == "免赠"
        assert page.mode.findText("免赠") > 0
        # 旧版曾把账单分给免赠桌。当期后台绑定和收费数已核实，原记录只供核对。
        number = page.filtered_rows[0].row
        store.ledger = replace(store.ledger, manual_links={bill.id: [number]})
        store.version += 1
        client.poll_now()
        client._probe.run()
        client.task.run()
        charged, gift = sorted(client.model.current, key=lambda row: row.no)
        assert client.model.payment(charged, CUTOVER) == "已付"
        assert client.model.payment(gift, CUTOVER) == "免赠"
        assert (number, CUTOVER) not in client.model.manual_matched
        dialog = ConflictDialog(host, CUTOVER)
        dialog.scope.setCurrentIndex(1)
        assert dialog.current_bill() == bill
        assert all(word in dialog.reason.text() for word in ("按后台绑定", "原人工归属", gift.no))
        item = next(dialog.candidates.item(i) for i in range(dialog.candidates.count())
                    if dialog.candidates.item(i).data(Qt.ItemDataRole.UserRole) == number)
        assert "免赠" in item.text() and item.flags() & Qt.ItemFlag.ItemIsEnabled
        assert not item.flags() & Qt.ItemFlag.ItemIsUserCheckable
        assert item.data(Qt.ItemDataRole.CheckStateRole) is None
        assert not hasattr(dialog, "clear_btn") and not hasattr(dialog, "save_btn")
        dialog.close()
        assert client.ledger.manual_links == store.ledger.manual_links == {bill.id: [number]}
        assert not store.writes and client.task is None
    finally:
        host.deleteLater()
        store.app.sendPostedEvents(host, QEvent.Type.DeferredDelete)
