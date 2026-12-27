# -*- coding: utf-8 -*-
"""跑视频重构第①步回归测试：软删计数、提交后刷新连线、预填口径、线程与在途防重。

隔离约定与 test_run_video_records_page.py 一致：临时 SQLite + 临时 get_app_dir +
monkeypatch backend.is_mysql_test_mode，绝不读写真实 config/ 与 database/ 或生产 MySQL。
"""
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from qfluentwidgets import MenuAnimationType

import core.app_paths
import core.app_settings as app_settings
import database.backend as backend
import database.ledger_db as ledger_db
import database.table_db as table_db
from database import schema


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def db_env(monkeypatch):
    d = os.path.join(tempfile.gettempdir(), "rv_s1_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    monkeypatch.setattr(table_db, "DB_PATH", os.path.join(d, "t.db"))
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: d)
    app_settings.invalidate_cache()
    conn = sqlite3.connect(table_db.DB_PATH)
    conn.executescript(schema.to_sqlite_ddl("ledger_records"))
    conn.commit()
    conn.close()
    try:
        yield d
    finally:
        _flush_deletes()
        app_settings.invalidate_cache()
        table_db.close()
        gc_collect = __import__("gc").collect
        gc_collect()
        shutil.rmtree(d, ignore_errors=True)


def _flush_deletes():
    from PySide6.QtCore import QCoreApplication, QEvent
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _spin(20)


def _spin(ms: int):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def test_count_by_category_excludes_soft_deleted(qapp, db_env):
    from windows.run_video.records.controller import _count_by_category
    today = time.strftime("%Y-%m-%d")
    ledger_db.insert_record({"category": "问题", "kind": "遮挡问题", "occurred_at": today})
    rid = ledger_db.insert_record({"category": "问题", "kind": "丢杆", "occurred_at": today})
    ledger_db.insert_record({"category": "精度", "kind": "轻贴:不动", "occurred_at": today})
    ledger_db.delete_record(rid)

    total_live, _rows = ledger_db.query_page(1, 50, date_from=today, date_to=today)
    counts = _count_by_category(today, today)
    assert total_live == 2
    assert counts["total"] == 2
    assert counts["问题"] == 1
    assert counts["精度"] == 1


def test_ledger_hub_saved_refreshes_records(qapp, db_env, monkeypatch):
    import windows.run_video.records.page as rv_page_mod
    calls = []
    monkeypatch.setattr(rv_page_mod.RecordsPage, "refresh_async",
                        lambda self: calls.append(1))
    from main_window.hub_pages import LedgerHub
    hub = LedgerHub()
    try:
        hub.entry_page.saved.emit()
        assert calls == [1], "LedgerHub 必须把录入页 saved 信号接到记录页静默刷新"
    finally:
        hub.detach_workers()
        hub.close()
        hub.deleteLater()
        _flush_deletes()
        _spin(80)  # 在 db_env 与临时配置仍生效时排空析构与迟到信号


def test_prefill_p1_overwrites_nonempty_keeps_user_input_and_category(qapp, db_env):
    from windows.run_video.form import LedgerForm
    form = LedgerForm()
    try:
        form.category_combo.setCurrentText("精度")
        form.room_edit.setText("我手输的球房")
        form.video_edit.setText("keep.mp4")
        # 空 ctx 不清手输、不改当前分类；非空会话字段覆盖旧值
        form.prefill({"category": "问题", "room_name": "", "video_name": "",
                      "frame": "400", "signer": ""})
        assert form.room_edit.text() == "我手输的球房"
        assert form.video_edit.text() == "keep.mp4"
        assert form.category_combo.currentText() == "精度"

        form.prefill({"room_name": "乙球房", "video_name": "new.mp4", "frame": "512"})
        assert form.room_edit.text() == "乙球房"
        assert form.video_edit.text() == "new.mp4"
        assert form.frame_edit.text() == "512"
        assert form.category_combo.currentText() == "精度"
    finally:
        form.detach_workers()
        form.deleteLater()
        _flush_deletes()


def test_candidate_workers_stopped_and_no_callback_after_destroy(qapp, db_env, monkeypatch):
    """Bug 4：连续切分类覆盖旧 worker 后销毁表单，回调晚到不得抛已删 C++ 对象 RuntimeError。"""
    from windows.run_video.form import LedgerForm

    def slow_candidates(cat):
        time.sleep(0.35)
        return ["候选A"]

    monkeypatch.setattr(ledger_db, "get_kind_candidates", slow_candidates)
    caught = []
    old_hook = sys.excepthook
    import traceback as _tb

    def _hook(t, v, tb):
        # 只统计本测试目标（windows/run_video）栈帧；其它模块（如测试套件中并发的售后候选回包）
        # 的跨用例异常不混入本用例判定，必要时由框架默认 hook 处理
        files = [f.filename.replace("\\", "/") for f in _tb.extract_tb(tb)]
        if any("windows/run_video/" in f for f in files):
            caught.append("".join(_tb.format_tb(tb)))

    sys.excepthook = _hook

    # 路径 A：主动 detach_workers（模拟 Hub / 窗口正常清理链）
    f1 = LedgerForm()
    f1._load_kind_candidates("问题")
    f1._load_kind_candidates("精度")
    f1.detach_workers()
    f1.close()
    f1.deleteLater()
    _flush_deletes()

    # 路径 B：未调 detach_workers 直接 deleteLater（模拟弹窗强关），靠弱引用与 RuntimeError 守卫兜底
    f2 = LedgerForm()
    f2._load_kind_candidates("使用")
    f2.close()
    f2.deleteLater()
    _flush_deletes()

    try:
        _spin(700)
    finally:
        sys.excepthook = old_hook
    assert caught == [], "销毁后仍有候选回调异常:\n" + "\n".join(caught)


def test_save_controller_dedup_and_recovery(qapp, db_env, monkeypatch):
    from windows.run_video.save_controller import FormSaveController

    calls = {"n": 0}

    def slow_insert(rec):
        calls["n"] += 1
        time.sleep(0.2)
        return 99

    monkeypatch.setattr(ledger_db, "insert_record", slow_insert)
    ctrl = FormSaveController()
    ok = []
    fail = []
    ctrl.succeeded.connect(lambda rid, occ: ok.append(rid))
    ctrl.failed.connect(lambda m: fail.append(m))

    assert ctrl.submit({"occurred_at": "2026-12-27"}) is True
    assert ctrl.submit({"occurred_at": "2026-12-27"}) is False, "在途写库必须防重"
    _spin(450)
    assert calls["n"] == 1 and ok == [99]
    assert not ctrl.is_running()

    # 失败后能再次提交（不卡死在 busy 态）
    def fail_insert(rec):
        raise ValueError("磁盘只读")

    monkeypatch.setattr(ledger_db, "insert_record", fail_insert)
    assert ctrl.submit({"occurred_at": "2026-12-27"}) is True
    _spin(300)
    assert fail and "磁盘只读" in fail[0]
    ctrl.detach()


def test_export_and_signer_stats_inflight_guard(qapp, db_env, monkeypatch):
    from windows.run_video.records.controller import RecordsController

    ctrl = RecordsController()

    def slow_export(path):
        time.sleep(0.25)
        return 3

    monkeypatch.setattr(ledger_db, "export_xlsx", slow_export)
    monkeypatch.setattr(ledger_db, "stats_by_signer",
                        lambda: (time.sleep(0.25), [{"signer": "甲", "total": 1}])[1])

    exp_done = []
    st_done = []
    ctrl.export_done.connect(lambda c: exp_done.append(c))
    ctrl.signer_stats_ready.connect(lambda s: st_done.append(s))

    assert ctrl.export_xlsx(os.path.join(db_env, "a.xlsx")) is True
    assert ctrl.export_xlsx(os.path.join(db_env, "b.xlsx")) is False
    assert ctrl.signer_stats() is True
    assert ctrl.signer_stats() is False
    _spin(450)
    assert exp_done == [3] and len(st_done) == 1
    ctrl.stop_all()


def test_hidden_columns_persist_isolated_from_aftersale(qapp, db_env):
    assert ledger_db.default_hidden_table_columns() == []
    assert ledger_db.load_hidden_table_columns() == []
    ledger_db.save_hidden_table_columns(["remark", "video_name"])
    assert ledger_db.load_hidden_table_columns() == ["remark", "video_name"]

    misc = app_settings.get_domain("misc")
    assert misc.get("ledger_hidden_table_columns") == ["remark", "video_name"]
    assert "aftersale_hidden_columns" not in misc, "跑视频列显隐绝不能写售后键"


def test_motion_guard_respects_switches(qapp, monkeypatch):
    import core.perf as perf
    from windows.run_video import motion

    monkeypatch.setattr(perf, "get_animation", lambda panel=None: False)
    assert motion.menu_ani_type("video") == MenuAnimationType.NONE

    monkeypatch.setattr(perf, "get_animation", lambda panel=None: True)
    monkeypatch.setattr(perf, "is_bigscreen_mode", lambda: False)
    monkeypatch.setattr(motion, "is_system_animation_enabled", lambda: True)
    assert motion.menu_ani_type("video") == MenuAnimationType.DROP_DOWN

    monkeypatch.setattr(motion, "is_system_animation_enabled", lambda: False)
    assert motion.menu_ani_type("video") == MenuAnimationType.NONE


def test_db_worker_resolution_returns_usable_qthread(qapp):
    from workers.db_worker import DBWorker
    from PySide6.QtCore import QThread
    assert issubclass(DBWorker, QThread)
    from windows.run_video.save_controller import DBWorker as SaveWorker
    assert SaveWorker is DBWorker


def test_theme_switch_after_form_destroy_no_dead_label_error(qapp, db_env, monkeypatch):
    """run_video 的字段标签与分组卡在表单销毁后切主题/主题色不得抛 RuntimeError 或泄漏。"""
    from qfluentwidgets import Theme, qconfig, setTheme, setThemeColor
    from windows.run_video.form import LedgerForm
    setTheme(Theme.LIGHT)
    f = LedgerForm()
    f.detach_workers()
    f.close()
    f.deleteLater()
    _flush_deletes()

    errs = []
    old_hook = sys.excepthook
    import traceback as _tb

    def _hook(t, v, tb):
        files = [f.filename.replace("\\", "/") for f in _tb.extract_tb(tb)]
        # 本用例只验证 run_video 自身的工厂已做弱引用防呆；
        # 其它测试文件遗留的售后 _field_label 全局 lambda 不在红线修改范围内
        if any("windows/run_video/" in f for f in files):
            errs.append("".join(_tb.format_tb(tb)))

    sys.excepthook = _hook
    try:
        setTheme(Theme.DARK)
        setThemeColor("#0078d4", lazy=True)
        _spin(60)
        setTheme(Theme.LIGHT)
        setThemeColor("#00BCD4", lazy=True)
    finally:
        sys.excepthook = old_hook
    assert errs == [], f"销毁后切换主题触发死控件异常: {errs}"
