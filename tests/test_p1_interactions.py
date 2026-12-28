# -*- coding: utf-8 -*-
"""交互整改第二批（较大 P1）回归

覆盖：
- 双入口/双实例收敛：入口恒走主窗口 Hub；弹窗统一 HubPopoutWindow 且页面集合一致
- 写操作撤销：restore_resolved 只恢复 resolved；quick/batch 标记已解决提示条带「撤销」
- 录入草稿与离开保护：草稿落盘/恢复/丢弃、清空确认、编辑弹窗未保存确认、球房改动保留桌号
- 球桌管理操作列：行尾「操作」列 + 整行菜单（SNX/ToDesk/远程/售后）
- 健康度/趋势错误条：失败原因常驻 + 重试，成功收起
"""
import os
import sqlite3
import sys
import tempfile
import types
import uuid
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import FluentIcon

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema
from main_window.hub_popout import HubPopoutWindow
from windows.pivot_page import PivotPage

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


@pytest.fixture
def workdir():
    d = os.path.join(tempfile.gettempdir(),
                     "autowork_p1_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    yield d
    import shutil
    shutil.rmtree(d, ignore_errors=True)


def _wait(cond, timeout_ms=5000):
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(25)
    state = {"ok": False}

    def _check():
        if cond():
            state["ok"] = True
            loop.quit()

    timer.timeout.connect(_check)
    guard = QTimer(loop)
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    timer.start()
    guard.start(timeout_ms)
    _check()
    if not state["ok"]:
        loop.exec()
    timer.stop()
    return state["ok"]


def _sig():
    class _S:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

    return _S()


# ==================== 1. 双入口/双实例收敛 ====================

class _FakeHub(PivotPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("fakeHub")
        self.p1 = QWidget(self)
        self.p1.setObjectName("p1")
        self.p2 = QWidget(self)
        self.p2.setObjectName("p2")
        self.addPage(self.p1, "页一", FluentIcon.HOME)
        self.addPage(self.p2, "页二", FluentIcon.HOME)
        self.records_page = object()


def test_popout_window_hosts_same_pages_and_routes(qapp):
    main_calls = []

    class _Main:
        def open_aftersale_records_for(self, table_no):
            main_calls.append(("records", table_no))

        def raise_(self):
            main_calls.append(("raise", None))

        def activateWindow(self):
            main_calls.append(("activate", None))

    win = HubPopoutWindow(
        _FakeHub, _Main(), "售后测试",
        nav_icons={"页一": FluentIcon.HOME, "页二": FluentIcon.HOME})
    try:
        win.show()
        qapp.processEvents()
        # 左侧子导航形态：两页都挂到窗口，页面集合与 Hub 一致
        assert win.stackedWidget.count() == 2
        assert win.records_page is win.hub.records_page
        # 页面内路由：直接切到目标子页
        win.switch_to_page(win.hub.p2)
        assert win.stackedWidget.currentWidget() is win.hub.p2
        # 球桌管理「查看售后记录」转发主窗口，不再另开旧面板
        win.open_aftersale_records_for("A01")
        assert ("records", "A01") in main_calls
        assert ("raise", None) in main_calls
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_popout_window_pivot_form_switch_to_page(qapp):
    win = HubPopoutWindow(_FakeHub, types.SimpleNamespace(), "内嵌形态")
    try:
        win.show()
        qapp.processEvents()
        win.switch_to_page(win.hub.p2)
        assert win.stackedWidget.currentWidget() is win.hub
        assert win.hub.stack.currentWidget() is win.hub.p2
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_open_hub_popout_uses_generic_window_for_aftersale(qapp, monkeypatch):
    import main_window.hub_popout as hp
    from main_window.main_window import MainWindow

    assert MainWindow._POPOUT_LEGACY == {}

    class _FakeWin:
        instances = []

        def __init__(self, hub_cls, main_win, title, nav_icons=None):
            self.hub_cls = hub_cls
            self.title = title
            self.nav_icons = nav_icons
            self.destroyed = _sig()
            self.shown = 0
            _FakeWin.instances.append(self)

        def show(self):
            self.shown += 1

        def raise_(self):
            pass

        def activateWindow(self):
            pass

        def windowTitle(self):
            return self.title

    monkeypatch.setattr(hp, "HubPopoutWindow", _FakeWin)
    hub = _FakeHub()
    hub.setObjectName("aftersaleHub")
    logs = []

    class _Main:
        def _show_info_bar(self, *a, **k):
            pass

        def _append_log(self, msg):
            logs.append(msg)

    fake_main = _Main()
    win = MainWindow.open_hub_popout(fake_main, hub)
    try:
        assert len(_FakeWin.instances) == 1
        assert win.title == "售后面板"
        assert set(win.nav_icons) == {"页一", "页二"} or win.nav_icons is not None
        # 再次弹出复用同一窗口
        win2 = MainWindow.open_hub_popout(fake_main, hub)
        assert win2 is win and win.shown == 2
        assert any("售后面板" in s for s in logs)
    finally:
        hub.close()
        hub.deleteLater()
        qapp.processEvents()


def test_open_hub_popout_nav_icons_cover_management_and_aftersale(qapp, monkeypatch):
    """弹窗 nav_icons 必须覆盖 Hub 全部页签，否则退回内嵌 Pivot（页面集合分叉）"""
    import main_window.hub_popout as hp
    from main_window.main_window import MainWindow

    captured = {}

    class _FakeWin:
        def __init__(self, hub_cls, main_win, title, nav_icons=None):
            captured["nav_icons"] = nav_icons
            captured["title"] = title
            self.destroyed = _sig()

        def show(self):
            pass

        def windowTitle(self):
            return captured["title"]

    monkeypatch.setattr(hp, "HubPopoutWindow", _FakeWin)

    class _Main:
        def _show_info_bar(self, *a, **k):
            pass

        def _append_log(self, msg):
            pass

    for key, expected in (
            ("managementHub", {"球桌管理", "球房管理", "安装清单", "设备状态",
                               "设备健康度", "小游戏"}),
            ("componentGalleryHub", {"样式与令牌", "图标库",
                                     "qfw 组件", "自定义控件"}),
            ("aftersaleHub", {"填写录入", "记录与统计", "售后排行"}),
            ("ledgerHub", {"填写录入", "记录与统计"})):
        hub = _FakeHub()
        hub.setObjectName(key)
        try:
            MainWindow.open_hub_popout(_Main(), hub)
            assert set(captured["nav_icons"]) == expected, key
        finally:
            hub.close()
            hub.deleteLater()
            qapp.processEvents()


def test_open_ledger_entry_goes_inline_with_context():
    from main_window.main_window import MainWindow

    calls = []
    ctx = {"room_name": "甲球房", "video_name": "v.mp4", "frame": 10}
    hub = types.SimpleNamespace(
        open_entry_with_context=lambda c: calls.append(("ctx", c)))

    class _Host:
        ledger_hub = hub

        def _current_ledger_context(self):
            return ctx

        def switchTo(self, h):
            calls.append(("switch", h))

        def _append_log(self, s):
            calls.append(("log", s))

    MainWindow._on_open_ledger(_Host())
    assert calls[0] == ("switch", hub)
    assert calls[1] == ("ctx", ctx)


# ==================== 2. 写操作撤销 ====================

def _isolate_aftersale_db(monkeypatch, workdir):
    path = os.path.join(workdir, "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    fas.invalidate_cache()
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("aftersale_records"))
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.executescript(schema.to_sqlite_ddl("sync_meta"))
    sl.commit()
    sl.close()
    return path


def test_restore_resolved_only_touches_resolved(qapp, workdir, monkeypatch):
    _isolate_aftersale_db(monkeypatch, workdir)
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        i1 = adb.insert_record({"occurred_at": today, "room_name": "甲",
                                "problem": "p1", "resolved": "否"})
        i2 = adb.insert_record({"occurred_at": today, "room_name": "甲",
                                "problem": "p2", "resolved": "是"})
        adb.mark_resolved_batch([i1, i2])
        assert all(r["resolved"] == "是" for r in adb.query_page(1, 10)[1])
        n = adb.restore_resolved({i1: "否", i2: "是"})
        assert n == 2
        rows = {r["id"]: r for r in adb.query_page(1, 10)[1]}
        assert rows[i1]["resolved"] == "否"
        assert rows[i2]["resolved"] == "是"
        # 其它字段未被整行覆盖
        assert rows[i1]["problem"] == "p1"
    finally:
        table_db.close()


def test_quick_resolve_info_bar_offers_undo(qapp, workdir, monkeypatch):
    _isolate_aftersale_db(monkeypatch, workdir)
    import windows.aftersale.records.page as page_mod
    from windows.aftersale.common import TABLE_COLUMNS, _COL_CHECK
    from windows.aftersale.records import RecordsPage

    today = datetime.now().strftime("%Y-%m-%d")
    adb.insert_record({"occurred_at": today, "room_name": "甲",
                       "problem": "p1", "resolved": "否"})
    bars = []
    real_show = page_mod.show_info_bar

    def _cap(*a, **k):
        bar = real_show(*a, **k)
        bars.append(bar)
        return bar

    monkeypatch.setattr(page_mod, "show_info_bar", _cap)
    page = RecordsPage()
    page.show()
    try:
        assert _wait(lambda: (not page._loading and page._table.rowCount() == 1))
        ops_col = _COL_CHECK + 1 + [c[0] for c in TABLE_COLUMNS].index("ops")
        page._on_ops_link(0, ops_col, "resolve")
        assert _wait(lambda: page._rows and page._rows[0]["resolved"] == "是")
        assert _wait(lambda: any(hasattr(b, "actionButton") for b in bars))
        bar = [b for b in bars if hasattr(b, "actionButton")][-1]
        assert bar.duration == 8000
        assert bar.actionButton.text() == "撤销"
        bar.actionButton.click()
        assert _wait(lambda: page._rows and page._rows[0]["resolved"] == "否")
        assert adb.query_page(1, 10)[1][0]["resolved"] == "否"
    finally:
        page.hide()
        page._controller.stop_all()
        for attr in dir(page._controller):
            if attr.endswith("_worker"):
                w = getattr(page._controller, attr, None)
                if w is not None and hasattr(w, "wait"):
                    try:
                        w.wait(3000)
                    except RuntimeError:
                        pass
        page.deleteLater()
        qapp.processEvents()
        table_db.close()


# ==================== 3. 草稿 / 离开保护 / 关联失效 ====================

def _new_entry_page(qapp, monkeypatch, workdir):
    _isolate_aftersale_db(monkeypatch, workdir)
    import windows.aftersale.entry as entry_mod
    # 候选拉取走后台查库，测试里不需要
    monkeypatch.setattr(entry_mod.EntryPage, "_refresh_candidates",
                        lambda self: None)
    page = entry_mod.EntryPage()
    return page


def test_entry_draft_saved_and_restored_without_banner(qapp, workdir, monkeypatch):
    import windows.aftersale.entry as entry_mod
    monkeypatch.setattr(entry_mod.EntryPage, "_refresh_candidates",
                        lambda self: None)
    _isolate_aftersale_db(monkeypatch, workdir)
    try:
        page = entry_mod.EntryPage()
        page.show()
        page.form.type_combo.setText("类型A")
        page.form.room_edit.setText("甲球房")
        page.form.problem_combo.setText("问题一")
        page.form.cause_edit.setPlainText("原因一")
        page._save_draft_now()
        draft = adb.load_entry_draft()
        assert draft["problem"] == "问题一" and draft["room_name"] == "甲球房"
        page.hide()
        page.deleteLater()
        qapp.processEvents()

        # 重新进入：草稿直接回填，顶部不再挂草稿提示长条（下方「清空」是唯一出口）
        page2 = entry_mod.EntryPage()
        page2.show()
        qapp.processEvents()
        assert page2.form.problem_combo.currentText() == "问题一"
        assert page2.form.room_edit.text() == "甲球房"
        assert not hasattr(page2, "_draft_bar")
        assert not hasattr(page2, "_draft_label")
        assert not hasattr(page2, "_on_discard_draft")
        assert page2.findChild(QWidget, "aftersaleDraftBar") is None
        # 回填期间已屏蔽自动保存且恢复后停表：不会立刻又写一遍草稿
        assert page2._draft_timer.isActive() is False
        page2._draft_timer.stop()
        page2.close()
        page2.deleteLater()
        qapp.processEvents()
    finally:
        table_db.close()


def test_entry_hide_event_flushes_pending_draft(qapp, workdir, monkeypatch):
    import windows.aftersale.entry as entry_mod
    monkeypatch.setattr(entry_mod.EntryPage, "_refresh_candidates",
                        lambda self: None)
    _isolate_aftersale_db(monkeypatch, workdir)
    try:
        page = entry_mod.EntryPage()
        page.show()
        page.form.problem_combo.setText("未落盘问题")
        # 防抖计时器在跑但尚未到点：hideEvent 必须立即落盘
        assert page._draft_timer.isActive() is True
        page.hide()
        assert adb.load_entry_draft().get("problem") == "未落盘问题"
        page.deleteLater()
        qapp.processEvents()
    finally:
        table_db.close()


def test_entry_clear_requires_confirm_when_has_content(qapp, workdir, monkeypatch):
    import windows.aftersale.entry as entry_mod
    monkeypatch.setattr(entry_mod.EntryPage, "_refresh_candidates",
                        lambda self: None)
    _isolate_aftersale_db(monkeypatch, workdir)
    try:
        page = entry_mod.EntryPage()
        page.show()
        page.form.problem_combo.setText("待清空")
        page._save_draft_now()
        answer = {"ok": False}
        asked = []

        class _Box:
            def __init__(self, *a, **k):
                asked.append(a)
                self.yesButton = types.SimpleNamespace(setText=lambda t: None)
                self.cancelButton = types.SimpleNamespace(setText=lambda t: None)

            def exec(self):
                return answer["ok"]

        monkeypatch.setattr(entry_mod, "MessageBox", _Box)
        page._on_clear()
        assert asked and page.form.problem_combo.currentText() == "待清空"
        answer["ok"] = True
        page._on_clear()
        assert page.form.problem_combo.currentText() == ""
        assert adb.load_entry_draft() == {}
        page._draft_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
    finally:
        table_db.close()


def test_edit_dialog_confirm_on_unsaved_close(qapp, workdir, monkeypatch):
    import windows.aftersale.dialogs as dlg_mod
    _isolate_aftersale_db(monkeypatch, workdir)
    asked = []
    answer = {"ok": False}

    class _Box:
        def __init__(self, *a, **k):
            asked.append(a[0] if a else "")
            self.yesButton = types.SimpleNamespace(setText=lambda t: None)
            self.cancelButton = types.SimpleNamespace(setText=lambda t: None)

        def exec(self):
            return answer["ok"]

    monkeypatch.setattr(dlg_mod, "MessageBox", _Box)
    try:
        host = QWidget()
        host.resize(900, 700)
        host.show()
        dlg = dlg_mod.EditRecordDialog({}, parent=host, title="新增售后记录")
        dlg.show()
        qapp.processEvents()
        assert dlg._is_dirty() is False
        dlg.form.problem_combo.setText("填了一半")
        assert dlg._is_dirty() is True
        # 选择「继续编辑」：弹窗不关闭
        dlg.reject()
        assert asked and dlg.isVisible() is True
        # 选择「放弃」：关闭（MaskDialogBase 渐隐 100ms 后才真正 hide）
        answer["ok"] = True
        dlg.reject()
        assert _wait(lambda: dlg.isVisible() is False, 2000)
        dlg.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()
    finally:
        table_db.close()


def test_room_change_keeps_table_no_and_shows_stale_hint(qapp, workdir, monkeypatch):
    import windows.aftersale.entry as entry_mod
    monkeypatch.setattr(entry_mod.EntryPage, "_refresh_candidates",
                        lambda self: None)
    _isolate_aftersale_db(monkeypatch, workdir)
    try:
        page = entry_mod.EntryPage()
        page.show()
        f = page.form
        f._apply_table({"name": "01", "roomName": "甲球房",
                        "city": "上海", "snk_code": "SNK1"})
        assert f.table_no_edit.text() == "01"
        assert f._stale_bar.isVisible() is False
        # 改球房错别字：桌号保留，显示琥珀色失效提示，SNK 关联作废
        f.room_edit.setText("甲球房二店")
        assert f.table_no_edit.text() == "01"
        assert f._snk_code == ""
        assert f._stale_bar.isVisible() is True
        # 重新选桌：提示收起
        f._apply_table({"name": "02", "roomName": "甲球房二店",
                        "city": "上海", "snk_code": "SNK2"})
        assert f._stale_bar.isVisible() is False
        assert f.table_no_edit.text() == "02"
        # 必须停掉防抖计时器并关闭：否则 deleteLater 后 400ms 计时器才触发，
        # 那时 monkeypatch 已撤，草稿会写穿真实 config/aftersale.json
        page._draft_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
    finally:
        table_db.close()


# ==================== 4. 球桌管理操作列 ====================

def test_table_page_ops_column_and_row_menu(qapp, workdir, monkeypatch):
    import windows.management.table_page as tp
    from windows.management.common import TABLE_COLUMNS

    _isolate_aftersale_db(monkeypatch, workdir)
    # 种子一条球桌，避免构造期因空库触发自动同步
    conn = sqlite3.connect(table_db.DB_PATH)
    conn.execute("INSERT INTO billiard_tables (name, roomName, remark, "
                 "snk_code, code) VALUES (?, ?, ?, ?, ?)",
                 ("01", "甲球房", "todesk：122 338457", "SNK1", "CODE1"))
    conn.commit()
    conn.close()
    monkeypatch.setattr(tp.TablePage, "_load_local", lambda self: None)

    class _Frps:
        def __init__(self):
            self.proxies_changed = _sig()

        def start(self):
            pass

        def online(self, snk):
            return None

    monkeypatch.setattr(tp, "get_frps_client", lambda: _Frps())
    page = tp.TablePage()
    page.show()
    try:
        assert page._table.columnCount() == len(TABLE_COLUMNS) + 1
        labels = [page._table.horizontalHeaderItem(i).text()
                  for i in range(page._table.columnCount())]
        assert labels[-1] == "操作"
        page._populate([{
            "name": "01", "roomName": "甲球房", "snk_code": "SNK1",
            "todesk_id": "122338457", "code": "CODE1",
            "todesk_status": "0", "onlineStatusName": "运行中",
        }])
        ops_item = page._table.item(0, page._ops_col)
        assert ops_item.text() == "操作"
        assert "修改 SNK" in ops_item.toolTip()
        # 整行菜单包含全部显性动作（无需右键特定列）
        menu = page._build_row_menu(0, None)
        texts = [a.text() for a in menu.actions()]
        for want in ("复制", "修改 SNK 标识", "打开 ToDesk",
                     "SSH 终端", "SFTP 文件管理", "查看售后记录"):
            assert want in texts, (want, texts)
        assert "关闭 ToDesk" not in texts and "开启 ToDesk" not in texts
        # 右键 ToDesk 列固定只给「打开 ToDesk」，不随状态切出关闭项
        td_col = [c[0] for c in TABLE_COLUMNS].index("todesk_id")
        menu_td = page._build_row_menu(0, "todesk_id")
        texts_td = [a.text() for a in menu_td.actions()]
        assert "打开 ToDesk" in texts_td
        assert "关闭 ToDesk" not in texts_td and "开启 ToDesk" not in texts_td
        assert "修改 SNK 标识" not in texts_td
        # 点击操作列 → 走整行菜单（菜单 exec 打桩）
        called = []

        class _FakeMenu:
            def exec_(self, *a, **k):
                called.append(True)

        page._build_row_menu = lambda row, col_key=None: (
            called.append((row, col_key)) or _FakeMenu())
        page._on_ops_clicked(0, page._ops_col)
        assert called == [(0, None), True]
        page._on_ops_clicked(0, 1)
        assert len(called) == 2
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
        table_db.close()


# ==================== 5. 健康度 / 趋势错误条 ====================


def _health_page_ui(qapp, monkeypatch):
    import time as _time
    import windows.management.health_page as hp

    class _Page(hp.HealthPage):
        def __init__(self):
            QWidget.__init__(self)
            self._fetch_worker = None
            self._health_worker = None
            self._mark_worker = None
            self._sync_worker = None
            self._rows = []
            self._last_fetch_ts = 0.0
            self._last_display_ts = 0.0
            self._sync_base_text = ""
            self._init_ui()

    page = _Page()
    # showEvent 见 0 时间戳会去拉接口并起查库线程；本用例只验错误条，
    # 先打桩再显示，避免遗留运行中的 QThread 在退出时触发 0xC0000409
    monkeypatch.setattr(page, "_fetch_health_data", lambda: None)
    monkeypatch.setattr(page, "_refresh_display", lambda: None)
    page._last_fetch_ts = _time.monotonic()
    page._last_display_ts = _time.monotonic()
    page.show()
    return page


def test_health_page_failure_banner_and_retry(qapp, monkeypatch):
    import windows.management.health_page as hp
    monkeypatch.setattr(hp, "show_info_bar", lambda *a, **k: None)
    page = _health_page_ui(qapp, monkeypatch)
    try:
        assert page._error_bar.isVisible() is False
        page._on_fetch_fail("拉取超时\n详细堆栈第二行")
        assert page._error_bar.isVisible() is True
        assert "拉取超时" in page._error_label.text()
        assert "详细堆栈" not in page._error_label.text()
        assert page._lbl_sync.text().startswith("获取失败: 拉取超时")
        # 重试按钮调用记录的回调
        calls = []
        page._retry_failed = lambda: calls.append(1)
        page._btn_retry.click()
        assert calls == [1]
        # 成功路径收起错误条（_refresh_display 已在建页时打桩为空操作）
        page._on_fetch_fail("再次失败")
        page._on_sync_done(3)
        assert page._error_bar.isVisible() is False
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_trend_page_failure_banner_and_retry(qapp, monkeypatch):
    import windows.management.health_page as hp

    # 页面懒构建：手动触发 _lazy_init，并把首轮查询打桩避免碰真库/网络
    page = hp.TrendPage()
    monkeypatch.setattr(page, "_load_alerts", lambda: None)
    monkeypatch.setattr(page, "_load_ranking", lambda: None)
    page._lazy_init()
    try:
        assert page._error_bar.isHidden() is True
        calls = []
        page._on_query_error("查询超时\n堆栈", lambda: calls.append(1))
        assert page._error_bar.isHidden() is False
        assert "查询超时" in page._error_label.text()
        assert "堆栈" not in page._error_label.text()
        page._btn_retry.click()
        assert calls == [1]
        page._hide_query_error()
        assert page._error_bar.isHidden() is True
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
