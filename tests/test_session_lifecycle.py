# -*- coding: utf-8 -*-
"""异步链路生命周期回归（2026-11-10 0xC0000409 崩溃修复）。

覆盖：QThread 保活函数幂等性、InfoBar 按 key 复用、frps 忙时回执、
预检挂起超时兜底、ToDesk 回调代次守卫、按设备编码定位行、Transport 超时保活。
这些点都是「线程对象被提前释放」或「一次操作弹多条提示/永久静默」的根因，
纯离线隔离，不碰真机与网络。
"""

import os
import time
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402


@pytest.fixture
def qapp():
    """本仓无全局 conftest qapp，需要构造控件/处理 queued 信号的用例自行依赖。"""
    app = QApplication.instance() or QApplication([])
    yield app


# ---------------- QThread 保活 ----------------

def test_safe_release_finished_worker_not_leaked():
    """已结束的 worker 直接 deleteLater，不能挂进集合等永不触发的 finished。"""
    from windows.remote_session import sftp_window

    w = MagicMock()
    w.isFinished.return_value = True
    before = len(sftp_window._pending_workers)
    sftp_window._safe_release_worker(w)
    w.deleteLater.assert_called_once()
    assert len(sftp_window._pending_workers) == before


def test_safe_release_started_worker_cleans_on_finish(qapp):
    """start 前挂保活，finished 回执后集合自动摘除，全程持有强引用。"""
    from windows.remote_session import sftp_window

    class _Quick(QThread):
        def run(self):
            pass

    w = _Quick()
    sftp_window._safe_release_worker(w)
    assert w in sftp_window._pending_workers
    w.start()
    w.wait(2000)
    for _ in range(20):
        QApplication.processEvents()
        time.sleep(0.01)
    assert w not in sftp_window._pending_workers


def test_safe_release_none_is_noop():
    from windows.remote_session import ssh_terminal

    before = len(ssh_terminal._pending_workers)
    ssh_terminal._safe_release_worker(None)
    assert len(ssh_terminal._pending_workers) == before


# ---------------- InfoBar 按 key 复用 ----------------

def test_show_info_bar_key_updates_in_place(qapp):
    """同一次操作的多个阶段只保留一条提示，文案就地更新。"""
    from core import utils

    parent = QWidget()
    key = "ut:lifecycle:infobar"
    utils._keyed_bars.pop(key, None)
    try:
        first = utils.show_info_bar("受理中", "info", title="阶段一",
                                    parent=parent, duration=5000, key=key)
        second = utils.show_info_bar("已确认", "success", title="阶段二",
                                     parent=parent, key=key)
        assert second is first
        assert second.contentLabel.text() == "已确认"
        assert second.titleLabel.text() == "阶段二"
        assert utils._keyed_bars[key] is first
    finally:
        utils._keyed_bars.pop(key, None)
        parent.deleteLater()


def test_show_info_bar_without_key_keeps_original_behavior(qapp):
    """不传 key 时每次都新建，保证既有调用点行为不变。"""
    from core import utils

    parent = QWidget()
    a = utils.show_info_bar("甲", "info", parent=parent, duration=-1)
    b = utils.show_info_bar("乙", "info", parent=parent, duration=-1)
    assert a is not b
    parent.deleteLater()


# ---------------- frps 回执 / 预检兜底 ----------------

def test_request_refresh_busy_still_emits_receipt(qapp):
    """后台忙时不能静默 return，等待 refresh_finished 的打开请求会永久挂起。"""
    from core.frps_admin import get_frps_client

    c = get_frps_client()
    hits = []
    slot = hits.append
    c.refresh_finished.connect(slot)
    old_busy = c._bg_busy
    c._bg_busy = True
    try:
        c.request_refresh()
    finally:
        c._bg_busy = old_busy
        try:
            c.refresh_finished.disconnect(slot)
        except (TypeError, RuntimeError):
            pass
    assert len(hits) == 1


def test_preflight_timeout_resume_is_generation_guarded(monkeypatch):
    """旧代次定时器不得重复续接；当前代次且仍挂起才 fail-open。"""
    import core.frps_admin
    from core.frp_remote import RemoteSessionManager

    # 让断连走 mock，避免 PySide6 对 MagicMock 槽报 disconnect 警告
    monkeypatch.setattr(core.frps_admin, "get_frps_client", lambda: MagicMock())
    m = MagicMock()
    m._pending_seq = 7
    m._pending_open = ("ssh", "SNK", "T1", "src", None)
    RemoteSessionManager._resume_pending_on_timeout(m, 6)
    assert m._open_after_preflight.call_count == 0
    assert m._pending_open is not None

    RemoteSessionManager._resume_pending_on_timeout(m, 7)
    assert m._open_after_preflight.call_count == 1
    assert m._pending_open is None


# ---------------- ToDesk 回调守卫 ----------------

def test_todesk_ctx_for_rejects_stale_worker():
    """被新指令取代的旧 worker 返回 None，late 信号不再弹提示/写反状态。"""
    from windows.management.table_page import TablePage

    p = MagicMock()
    p._todesk_ctx_map = {"D1": {"device_code": "D1", "seq": 2}}
    w = MagicMock()
    w.device_code = "D1"
    w._todesk_seq = 1
    assert TablePage._todesk_ctx_for(p, w) is None
    w._todesk_seq = 2
    assert TablePage._todesk_ctx_for(p, w)["seq"] == 2
    w.device_code = "DX"
    assert TablePage._todesk_ctx_for(p, w) == {}


def test_row_of_todesk_resolves_by_device_code():
    """翻页/同步后行号失效，回调必须按设备编码重新定位。"""
    from windows.management.table_page import TablePage

    p = MagicMock()
    p._table.rowCount.return_value = 3
    target = MagicMock()
    target.data.return_value = "D2"
    p._table.item.side_effect = lambda r, c: target if r == 2 else None
    assert TablePage._row_of_todesk(p, "D2", 5) == 2
    assert TablePage._row_of_todesk(p, "MISS", 5) == -1
    assert TablePage._row_of_todesk(p, 1, 5) == 1


def test_cleanup_todesk_worker_removes_ctx_by_generation():
    """只清同代次上下文，旧 worker 的 finished 不能删掉新操作的 ctx。"""
    from windows.management.table_page import TablePage

    p = MagicMock()
    w = MagicMock()
    p._todesk_workers = {"D1": w}
    p._todesk_ctx_map = {"D1": {"device_code": "D1", "seq": 3}}
    TablePage._cleanup_todesk_worker(p, w, "D1", 2)
    assert "D1" not in p._todesk_workers
    assert "D1" in p._todesk_ctx_map

    p._todesk_workers = {"D1": w}
    TablePage._cleanup_todesk_worker(p, w, "D1", 3)
    assert "D1" not in p._todesk_ctx_map


# ---------------- Transport 超时保活 ----------------

def test_safe_close_transport_keeps_active_until_inactive():
    """join 超时且线程仍活着时保留强引用，inactive 后惰性回收。"""
    from core import utils

    t = MagicMock()
    t.is_active.return_value = True
    utils._retired_transports.discard(t)
    utils.safe_close_transport(t, join_timeout=0)
    t.close.assert_called_once()
    assert t in utils._retired_transports

    t.is_active.return_value = False
    utils._reap_retired_transports()
    assert t not in utils._retired_transports


# ---------------- GUI 线程不做同步 DB IO ----------------

def test_todesk_confirmed_write_runs_in_worker(monkeypatch):
    """确认回写是 best-effort：必须在后台 worker 跑，不能同步卡住 GUI。"""
    from windows.management import table_page as tp
    from database import table_db

    created = []

    class _Sig:
        def connect(self, slot):
            self.slot = slot

    class _FakeWorker:
        def __init__(self, func, *args):
            created.append((func, args))
            self.result_ready = _Sig()
            self.error = _Sig()
            self.started = False

        def start(self):
            self.started = True

    monkeypatch.setattr(tp, "_DBQueryWorker", _FakeWorker)
    monkeypatch.setattr(tp, "show_info_bar", lambda *a, **k: None)
    direct = []
    monkeypatch.setattr(table_db, "update_todesk_status",
                        lambda *a: direct.append(a))

    p = MagicMock()
    p._todesk_ctx_for = lambda w: {"device_code": "D1", "name": "49-01"}
    worker = MagicMock()
    worker.device_code = "D1"
    tp.TablePage._on_todesk_confirmed(p, "1", worker)

    assert direct == [], "GUI 线程不得同步写库"
    assert len(created) == 1
    assert created[0][1] == ("D1", "1")
    assert callable(created[0][0])


def test_query_time_disconnect_marks_degraded(monkeypatch):
    """查询中途被 RST（2013/2006）也要降级，否则每次操作重撞 read_timeout。"""
    import pymysql
    from database import backend

    calls = []
    monkeypatch.setattr(backend, "mark_degraded",
                        lambda: calls.append(1) or False)
    a = backend.MysqlConnectionAdapter(MagicMock())
    a._mark_unhealthy_if_connection_error(
        pymysql.err.OperationalError(2013, "Lost connection"))
    assert a.healthy is False
    assert calls == [1]

    calls.clear()
    b = backend.MysqlConnectionAdapter(MagicMock())
    b._mark_unhealthy_if_connection_error(
        pymysql.err.OperationalError(1205, "Lock wait timeout"))
    assert b.healthy is False
    assert calls == [], "普通查询错误只标失效，不应触发全局降级"


# ---------------- 另外两处 GUI 线程同步 DB 的异步化 ----------------

class _FakeSignal:
    """记录 connect 进来的槽，便于手工触发 worker 回执。"""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)


class _RecordingDBWorker:
    """_DBQueryWorker 替身：只记录构造参数，不起真线程。"""

    created = []

    def __init__(self, func, *args):
        self.func, self.args = func, args
        self.result_ready = _FakeSignal()
        self.error = _FakeSignal()
        self.started = False
        _RecordingDBWorker.created.append(self)

    def start(self):
        self.started = True


@pytest.fixture
def fake_db_worker(monkeypatch):
    """把页面里的 _DBQueryWorker 换成记录型替身，并返回已创建实例列表。"""
    from windows.management import table_page as tp

    _RecordingDBWorker.created = []
    monkeypatch.setattr(tp, "_DBQueryWorker", _RecordingDBWorker)
    monkeypatch.setattr(tp, "show_info_bar", lambda *a, **k: None)
    return _RecordingDBWorker.created


def test_remote_precheck_runs_in_worker(fake_db_worker, monkeypatch):
    """SSH/SFTP 离线前置检查不得在 GUI 线程同步查库。"""
    from windows.management import table_page as tp
    from database import table_db

    direct = []
    monkeypatch.setattr(table_db, "get_latest_kd_status",
                        lambda t: direct.append(t) or {})
    p = MagicMock()
    p._remote_check_worker = None
    p._open_remote_after_check = MagicMock()
    tp.TablePage._open_remote_session(p, "ssh", "SNK1", "49-01")

    assert direct == [], "前置检查不得同步查库"
    assert len(fake_db_worker) == 1
    w = fake_db_worker[0]
    assert w.args == ("49-01",)
    assert w.started

    w.result_ready.slots[0]({"status": "0"})
    assert p._open_remote_after_check.call_count == 1
    # 查询失败沿用原语义：空结果照常续接，而不是放弃连接
    w.error.slots[0]("db down")
    assert p._open_remote_after_check.call_count == 2
    assert p._open_remote_after_check.call_args.args[3] == {}


def test_remote_precheck_dedupes_while_running(fake_db_worker, monkeypatch):
    """前一次检查还在跑时不重复起 worker，避免叠出多个离线确认框。"""
    from windows.management import table_page as tp

    busy = MagicMock()
    busy.isRunning.return_value = True
    p = MagicMock()
    p._remote_check_worker = busy
    tp.TablePage._open_remote_session(p, "ssh", "SNK1", "49-01")
    assert fake_db_worker == []


def test_open_remote_after_check_cancel_skips_connect(monkeypatch):
    """离线时取消确认则不发起连接；在线时直接交给会话中心。"""
    from windows.management import table_page as tp

    monkeypatch.setattr(tp, "_confirm_offline_connect", lambda *a: False)
    monkeypatch.setattr(tp, "show_info_bar", lambda *a, **k: None)
    p = MagicMock()
    bridge = p.window.return_value._remote_bridge

    tp.TablePage._open_remote_after_check(
        p, "ssh", "SNK1", "49-01",
        {"status": "0", "file_path": "2026/11/28"}, "k")
    assert bridge.open_session.call_count == 0

    tp.TablePage._open_remote_after_check(
        p, "ssh", "SNK1", "49-01", {"status": "1"}, "k")
    assert bridge.open_session.call_count == 1


def test_edit_snk_write_runs_in_worker(fake_db_worker, monkeypatch):
    """保存 SNK 的 UPDATE 放后台，成功/失败回执都有落点。"""
    from windows.management import table_page as tp
    from database import table_db

    class _FakeDlg:
        def __init__(self, parent, name, current):
            self.yesButton = MagicMock()
            self.cancelButton = MagicMock()
            self.edit = MagicMock()
            self.edit.text.return_value = "SNK-NEW"

        def exec(self):
            return True

    monkeypatch.setattr(tp, "EditSnkDialog", _FakeDlg)
    direct = []
    monkeypatch.setattr(table_db, "update_snk_by_id",
                        lambda *a: direct.append(a) or 1)
    p = MagicMock()
    p._on_snk_saved = MagicMock()
    p._on_snk_save_error = MagicMock()

    tp.TablePage._edit_snk(p, "49-01", "OLD", table_id=42)
    assert direct == [], "保存不得同步写库"
    assert len(fake_db_worker) == 1
    w = fake_db_worker[0]
    assert w.args == (42, "SNK-NEW")
    assert w.started

    w.result_ready.slots[0](1)
    assert p._on_snk_saved.call_count == 1
    w.error.slots[0]("db down")
    assert p._on_snk_save_error.call_count == 1


def test_on_snk_saved_refreshes_only_when_affected(monkeypatch):
    """0 行表示桌号已被同步改掉，不能刷新表格假装保存成功。"""
    from windows.management import table_page as tp

    monkeypatch.setattr(tp, "show_info_bar", lambda *a, **k: None)
    p = MagicMock()
    tp.TablePage._on_snk_saved(p, "49-01", "NEW", 1, "k")
    assert p._load_local.call_count == 1

    p._load_local.reset_mock()
    tp.TablePage._on_snk_saved(p, "49-01", "NEW", 0, "k")
    assert p._load_local.call_count == 0
