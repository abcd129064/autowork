# -*- coding: utf-8 -*-
"""快捷键作用域、重建生命周期、冲突校验与 Ctrl+F/Esc/Ctrl+C 分发的离屏回归。

覆盖的真实 Qt 分发走 windowHandle 的 KeyPress + KeyRelease，确保经过 ShortcutOverride -> QShortcutMap 完整链路。
"""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QLineEdit, QListWidget,
    QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
from qfluentwidgets import SearchLineEdit

from core.table_shortcuts import bind_table_copy_shortcut, selected_table_text
from main_window.settings_mixin import SettingsMixin
from main_window.shortcut_policy import (
    SHORTCUT_DEFAULTS, SHORTCUT_SPECS, canonical_key, should_yield_bare_key, validate_shortcuts,
)

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


def _send(win, key, mods=Qt.NoModifier, text=""):
    wh = win.windowHandle()
    assert wh is not None
    QApplication.sendEvent(wh, QKeyEvent(QEvent.Type.KeyPress, key, mods, text))
    QApplication.sendEvent(wh, QKeyEvent(QEvent.Type.KeyRelease, key, mods, text))
    QApplication.processEvents()


class _TestHost(SettingsMixin, QWidget):
    def __init__(self, shortcuts=None):
        QWidget.__init__(self)
        self.resize(1100, 760)
        self._sc = dict(SHORTCUT_DEFAULTS if shortcuts is None else shortcuts)
        self.calls = []
        self.logs = []
        self.bars = []

        self.stackedWidget = QStackedWidget(self)
        lay = QVBoxLayout(self)
        lay.addWidget(self.stackedWidget)

        self.homeInterface = QWidget(self.stackedWidget)
        home_lay = QVBoxLayout(self.homeInterface)
        self.other_page = QWidget(self.stackedWidget)
        other_lay = QVBoxLayout(self.other_page)
        self.stackedWidget.addWidget(self.homeInterface)
        self.stackedWidget.addWidget(self.other_page)

        ui_ns = {}
        ui_ns["input_frame"] = QLineEdit(self.homeInterface)
        ui_ns["input_frame_custom"] = QCheckBox(self.homeInterface)
        ui_ns["p2p_btn"] = QCheckBox(self.homeInterface)
        ui_ns["p2p_panel"] = QWidget(self.homeInterface)
        ui_ns["p2p_search"] = QLineEdit(ui_ns["p2p_panel"])
        self.work_btn = QPushButton("pause-btn", self.homeInterface)
        self.work_btn.clicked.connect(lambda: self.calls.append("button_clicked"))
        self.work_check = QCheckBox(self.homeInterface)
        self.work_combo = QComboBox(self.homeInterface)
        self.work_combo.addItems(["Pexe", "Zexe"])
        self.work_edit = QLineEdit(self.homeInterface)
        self.work_list = QListWidget(self.homeInterface)
        for w in (ui_ns["input_frame"], ui_ns["input_frame_custom"], ui_ns["p2p_btn"],
                  ui_ns["p2p_panel"], self.work_btn, self.work_check, self.work_combo,
                  self.work_edit, self.work_list):
            home_lay.addWidget(w)
        self.ui = SimpleNamespace(**ui_ns)

        self.other_btn = QPushButton("other-btn", self.other_page)
        self.other_btn.clicked.connect(lambda: self.calls.append("other_btn_clicked"))
        self.other_edit = QLineEdit(self.other_page)
        other_lay.addWidget(self.other_btn)
        other_lay.addWidget(self.other_edit)
        self.homeInterface.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.stackedWidget.currentChanged.connect(lambda _i: self._on_page_changed_test())

    def _on_page_changed_test(self):
        pass

    def _load_settings(self):
        return dict(self._sc)

    def _append_log(self, text):
        self.logs.append(text)

    def _show_info_bar(self, msg, kind="info"):
        self.bars.append((kind, msg))

    def on_start_clicked(self):
        self.calls.append("start")

    def _on_pause_clicked(self):
        self.calls.append("pause")

    def on_flush_clicked(self):
        self.calls.append("flush")

    def on_open_dir_clicked(self):
        self.calls.append("open_dir")

    def on_open_daily_clicked(self):
        self.calls.append("daily")

    def on_start_three_clicked(self):
        self.calls.append("three")

    def _on_open_ledger(self):
        self.calls.append("ledger")

    def _on_open_aftersale(self):
        self.calls.append("aftersale")

    def _on_open_table_panel(self):
        self.calls.append("table_panel")

    def _open_config_file(self, name):
        self.calls.append("open_config:" + name)


@pytest.fixture
def host(qapp):
    h = _TestHost()
    h.show()
    h.activateWindow()
    qapp.processEvents()
    h.stackedWidget.setCurrentWidget(h.homeInterface)
    h._init_shortcuts()
    qapp.processEvents()
    yield h
    h._cleanup_shortcut_hooks()
    h.close()
    h.deleteLater()
    qapp.processEvents()


def test_defaults_pass_validation():
    assert validate_shortcuts(SettingsMixin.DEFAULT_SHORTCUTS) == {}


def test_validate_shortcuts_rejects_conflicts_and_unsafe_keys():
    for bad_key, bad_val in [
            ("shortcut_pause", "F5"),                       # 与刷新重复
            ("shortcut_flush", "Ctrl+F"),                   # 与查找快捷键冲突
            ("shortcut_start", "Esc"),                      # 裸 Esc 禁绑
            ("shortcut_pause", "Tab"),                      # 裸 Tab 禁绑
            ("shortcut_start_three", "Enter"),              # 裸回车禁绑
            ("shortcut_ledger_panel", "A"),                 # 窗口作用域禁裸字母
        ]:
        sc = dict(SHORTCUT_DEFAULTS)
        sc[bad_key] = bad_val
        errs = validate_shortcuts(sc)
        assert bad_key in errs


def test_validate_shortcuts_allows_empty_and_function_keys():
    sc = dict(SHORTCUT_DEFAULTS)
    sc["shortcut_pause"] = ""
    sc["shortcut_ledger_panel"] = "F10"
    assert validate_shortcuts(sc) == {}


def _flush_deferred_delete(qapp):
    from PySide6.QtCore import QCoreApplication
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_shortcut_rebuild_disposes_old_objects_and_keeps_single_fire(qapp, host):
    # 同键重复注册两次：旧对象未销毁时 Qt 会判歧义导致 Space 完全失效
    host._init_shortcuts()
    _flush_deferred_delete(qapp)
    managed = [c for c in host.findChildren(QShortcut) if c.property("aw_shortcut_managed")]
    assert len(managed) == len(SHORTCUT_SPECS)

    host.homeInterface.setFocus()
    qapp.processEvents()
    _send(host, Qt.Key.Key_Space, text=" ")
    assert host.calls == ["start"]

    # 改键后旧键必须失效，新键生效且不重复触发
    host.calls.clear()
    host._sc["shortcut_start"] = "Ctrl+Alt+S"
    host._init_shortcuts()
    # 不等 DeferredDelete 也先验功能（setEnabled(False) 应立即从 QShortcutMap 摘除）
    host.homeInterface.setFocus()
    _send(host, Qt.Key.Key_Space, text=" ")
    assert "start" not in host.calls
    _send(host, Qt.Key.Key_S, Qt.ControlModifier | Qt.AltModifier, "")
    assert host.calls.count("start") == 1

    host.calls.clear()
    _flush_deferred_delete(qapp)
    managed = [c for c in host.findChildren(QShortcut) if c.property("aw_shortcut_managed")]
    assert len(managed) == len(SHORTCUT_SPECS)
    host.homeInterface.setFocus()
    qapp.processEvents()

    host.homeInterface.setFocus()
    _send(host, Qt.Key.Key_Space, text=" ")
    assert "start" not in host.calls
    _send(host, Qt.Key.Key_S, Qt.ControlModifier | Qt.AltModifier, "")
    assert host.calls.count("start") == 1


def test_empty_shortcut_disables_binding(host, qapp):
    host._sc["shortcut_flush"] = ""
    host._init_shortcuts()
    qapp.processEvents()
    host.work_list.setFocus()
    _send(host, Qt.Key.Key_F5)
    assert "flush" not in host.calls


def test_workbench_shortcuts_do_not_leak_into_other_hub(host, qapp):
    host.stackedWidget.setCurrentWidget(host.other_page)
    qapp.processEvents()

    host.other_btn.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_Space, text=" ")
    _send(host, Qt.Key.Key_P, text="p")
    _send(host, Qt.Key.Key_F5)
    _send(host, Qt.Key.Key_F9)
    _send(host, Qt.Key.Key_G, Qt.ControlModifier)
    _send(host, Qt.Key.Key_O, Qt.ControlModifier)
    _send(host, Qt.Key.Key_L, Qt.ControlModifier)
    assert "start" not in host.calls
    assert "pause" not in host.calls
    assert "flush" not in host.calls
    assert "open_dir" not in host.calls
    assert "daily" not in host.calls
    assert "three" not in host.calls
    assert "other_btn_clicked" in host.calls
    assert not host.ui.p2p_btn.isChecked()

    # Ctrl+T 在输入框里也会触发窗口快捷键，这是最危险的跨页误启动
    host.other_edit.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_T, Qt.ControlModifier, "\x14")
    assert host.calls == []

    # Ctrl+G 不能把焦点偷到隐藏页的 input_frame 上
    _send(host, Qt.Key.Key_G, Qt.ControlModifier)
    assert QApplication.focusWidget() is not host.ui.input_frame


def test_window_scope_navigation_still_works_in_other_hub(host, qapp):
    host.stackedWidget.setCurrentWidget(host.other_page)
    host.other_edit.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_1, Qt.ControlModifier)
    _send(host, Qt.Key.Key_2, Qt.ControlModifier)
    _send(host, Qt.Key.Key_3, Qt.ControlModifier)
    assert host.calls == ["ledger", "aftersale", "table_panel"]


def test_workbench_actions_fire_inside_workbench(host, qapp):
    host.stackedWidget.setCurrentWidget(host.homeInterface)
    host.work_list.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_Space, text=" ")
    _send(host, Qt.Key.Key_P, text="p")
    _send(host, Qt.Key.Key_F5)
    assert host.calls == ["start", "pause", "flush"]


def test_space_and_p_yield_to_focused_controls_on_workbench(host, qapp):
    host.stackedWidget.setCurrentWidget(host.homeInterface)
    host.work_btn.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_Space, text=" ")
    assert "button_clicked" in host.calls
    assert "start" not in host.calls

    host.work_check.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_Space, text=" ")
    assert host.work_check.isChecked()
    assert "start" not in host.calls

    # 在下拉框按 P 用于跳选项，不能挂起进程
    host.work_combo.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_P, text="p")
    assert host.calls == []

    # 在工作台其他输入框里打字不能误启停或误挂起
    host.work_edit.setFocus()
    qapp.processEvents()
    host.calls.clear()
    _send(host, Qt.Key.Key_P, text="p")
    _send(host, Qt.Key.Key_Space, text=" ")
    assert host.work_edit.text() == "p "
    assert host.calls == []
    assert should_yield_bare_key(Qt.Key.Key_Space, host.work_combo) is True


def test_workbench_shortcuts_blocked_while_modal_dialog_open(host, qapp):
    dlg = QDialog(host)
    dl = QVBoxLayout(dlg)
    edit = QLineEdit(dlg)
    btn = QPushButton("ok", dlg)
    dl.addWidget(edit)
    dl.addWidget(btn)
    dlg.setModal(True)
    dlg.show()
    edit.setFocus()
    qapp.processEvents()

    host.calls.clear()
    _send(host, Qt.Key.Key_T, Qt.ControlModifier)
    _send(host, Qt.Key.Key_1, Qt.ControlModifier)
    _send(host, Qt.Key.Key_F5)
    assert host.calls == []
    dlg.close()
    dlg.deleteLater()
    qapp.processEvents()


def test_p2p_search_methods_work_without_own_qshortcuts(host, qapp):
    # 直接复用 RemoteMixin 的 P2P 搜索显隐逻辑，确认不再依赖 _p2p_search_esc 对象
    from windows.remote_session.remote_mixin import RemoteMixin
    host._on_p2p_search_changed = lambda _t: None
    host._on_p2p_search_edited = lambda t: RemoteMixin._on_p2p_search_edited(host, t)
    host._sync_p2p_search_esc_state = lambda: RemoteMixin._sync_p2p_search_esc_state(host)
    RemoteMixin._init_p2p_search_shortcuts(host)
    assert not host.ui.p2p_search.isVisible()
    RemoteMixin._toggle_p2p_search(host)
    qapp.processEvents()
    assert host.ui.p2p_search.isVisible()
    RemoteMixin._hide_p2p_search(host)
    qapp.processEvents()
    assert not host.ui.p2p_search.isVisible()


# ==================== 真实 MainWindow 的 Ctrl+F / Esc 单点分发 ====================


@pytest.fixture
def real_win(qapp, tmp_path, monkeypatch):
    from core import app_settings, app_paths
    from database import backend, table_db

    orig_db_path = table_db.DB_PATH
    orig_mysql_flag = backend.is_mysql_test_mode
    cache_backup = dict(app_settings._cache)
    get_app_dir_backup = app_paths.get_app_dir

    app_paths.get_app_dir = lambda: str(tmp_path)
    table_db.DB_PATH = str(tmp_path / "tables.db")
    backend.is_mysql_test_mode = lambda: False
    app_settings._cache.clear()
    app_settings.set("startup_default_page", "homeInterface")

    from main_window import MainWindow
    w = MainWindow()
    w.resize(1400, 880)
    w.show()
    w.activateWindow()
    qapp.processEvents()
    if w.stackedWidget.currentWidget() is not w.homeInterface:
        w.switchTo(w.homeInterface)
    qapp.processEvents()

    yield w

    w._cleanup_shortcut_hooks()
    w.close()
    w.deleteLater()
    for _ in range(5):
        qapp.processEvents()
    table_db.DB_PATH = orig_db_path
    backend.is_mysql_test_mode = orig_mysql_flag
    app_paths.get_app_dir = get_app_dir_backup
    app_settings._cache.clear()
    app_settings._cache.update(cache_backup)


def test_mainwindow_single_ctrl_f_and_esc_dispatch(real_win, qapp):
    w = real_win
    # p2p_panel 及其外层滚动容器都展开
    w._on_p2p_toggled(True)
    w.stackedWidget.setCurrentWidget(w.homeInterface)
    w.homeInterface.setFocus()
    qapp.processEvents()

    # Ctrl+F 全窗口只允许一个快捷键参与匹配；p2p 不再有自己的 QShortcut
    p2p_scs = [c for c in w.ui.p2p_panel.findChildren(QShortcut)
               if c.key().toString() in ("Ctrl+F", "Esc", "Escape")]
    assert p2p_scs == []

    # 焦点在 P2P 面板内按 Ctrl+F：打开的是 P2P 搜索而不是工作台设备搜索
    focus_target = w.ui.p2p_ssh_user
    focus_target.setFocus()
    qapp.processEvents()
    _send(w, Qt.Key.Key_F, Qt.ControlModifier)
    assert w.ui.p2p_search.isVisible()
    assert not w.ui.id_search.isVisible()

    # P2P 搜索打开时按 Esc：关闭 P2P 搜索，关闭后 Esc 快捷键自动停用
    _send(w, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not w.ui.p2p_search.isVisible()
    assert not w._id_search_esc.isEnabled()

    # 工作台按 Ctrl+F 打开设备搜索，Esc 关闭；再按 Esc 应直达控件 keyPress 而不是被快捷键吞掉
    w.ui.id_list.setFocus()
    qapp.processEvents()
    esc_seen = []

    class _Spy(QObject):
        def eventFilter(self, watched, ev):
            if ev.type() == QEvent.Type.KeyPress and ev.key() == Qt.Key.Key_Escape:
                esc_seen.append("esc")
            return False

    spy = _Spy(w)
    w.ui.id_list.installEventFilter(spy)
    _send(w, Qt.Key.Key_F, Qt.ControlModifier)
    assert w.ui.id_search.isVisible()
    assert w._id_search_esc.isEnabled()

    _send(w, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not w.ui.id_search.isVisible()
    assert not w._id_search_esc.isEnabled()

    esc_seen.clear()
    w.ui.id_list.setFocus()
    qapp.processEvents()
    _send(w, Qt.Key.Key_Escape)
    assert esc_seen == ["esc"]
    w.ui.id_list.removeEventFilter(spy)


def test_workbench_column_search_survives_layout_switch(real_win, qapp):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLabel
    from qfluentwidgets import TransparentToolButton

    ui = real_win.ui
    columns = ((ui.id_list, ui.id_search), (ui.local_video_list, ui.video_search),
               (ui.log_list, ui.log_filter))
    # 列表和日志框跨布局复用，反复切换不应增加标题或丢掉搜索入口。
    for classic in (True, False, True, False):
        ui.switch_layout(classic=classic)
        qapp.processEvents()
        headings = ui.splitter.findChildren(QLabel, "workbenchHeading")
        assert sorted(h.text() for h in headings if h.isVisible()) == sorted(
            ["设备", "日志文件", "日志内容", "运行日志"])
        assert ui.show_log.isVisible()

    # 三个输入框在同一个防抖周期内输入，过滤结果仍应互相独立。
    for view, edit in columns:
        view.clear()
        view.addItems(["AW1026", "AW1128"])
        button = view.parentWidget().findChild(TransparentToolButton)
        button.click()
        assert edit.isVisible()
        edit.setText("1128")
    QTest.qWait(250)
    for view, edit in columns:
        assert view.item(0).isHidden()
        assert not view.item(1).isHidden()

    # 收起时还有待处理的输入，定时回调不能恢复已清除的条件。
    ui.id_search.setText("1026")
    _send(real_win, Qt.Key.Key_Escape)
    QTest.qWait(250)
    for view, edit in columns:
        assert not edit.isVisible()
        assert not any(view.item(i).isHidden() for i in range(view.count()))


def test_workbench_date_arrows_follow_saved_switch(real_win, tmp_path, monkeypatch):
    from PySide6.QtCore import QDate
    from qfluentwidgets import SwitchButton
    from main_window.hub_pages import SettingsHubPage
    from main_window.ui import log_calendar

    # 保留真实的设置行、按钮和日期加载链，单独控制后台查找的完成时机。
    w, ui = real_win, real_win.ui
    tasks, messages = [], []
    pool = SimpleNamespace(start=tasks.append)
    monkeypatch.setattr(log_calendar, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(w, "_show_status_message", lambda msg, timeout: messages.append(msg))
    monkeypatch.setattr(w, "_show_info_bar", lambda *args, **kwargs: None)
    w.videos_dir = str(tmp_path / "videos")
    for name in ("A/20260830_old.log", "A/2026-12-11/match.txt", "A/20261214_x.log", "B/20261212_b.log"):
        path = tmp_path / "videos" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    w._load_device_list()
    group = SettingsHubPage._group_paths(SimpleNamespace(_win=w), w)
    switch = group.findChild(SwitchButton)
    assert not switch.isChecked()
    ui.date.setDate(QDate(2026, 12, 10))
    ui.id_list.setCurrentRow(0)
    ui.date_prev.click()
    assert ui.date.date == QDate(2026, 12, 9) and not tasks

    # 开关即时生效，读回持久值后仍然开启。只在目标日期加载一次文件。
    switch.setChecked(True)
    w._reload_settings_cache()
    assert w._load_settings()[log_calendar.SKIP_EMPTY_DATES] is True
    assert ui.date_next.toolTip() == "下一个有日志的日期"
    changes = []
    ui.date.dateChanged.connect(changes.append)
    ui.date_next.click()
    tasks.pop()()
    assert changes == [QDate(2026, 12, 11)]
    assert ui.local_video_list.item(0).text() == "match.txt"
    ui.date_prev.click()
    tasks.pop()()
    assert ui.date.date == QDate(2026, 8, 30)
    ui.date_prev.click()
    tasks.pop()()
    assert messages[-1] == "没有更早的日志" and len(changes) == 2
    ui.date_next.click()
    ui.date_next.click()
    tasks.pop()()
    tasks.pop()()
    assert ui.date.date == QDate(2026, 12, 14)

    # 手选、换设备和关闭开关都要撤销尚未返回的查找。
    ui.date_prev.click()
    ui.date.setDate(QDate(2026, 12, 13))
    tasks.pop()()
    assert ui.date.date == QDate(2026, 12, 13)
    ui.date_prev.click()
    previous_arrow = tasks.pop()
    ui.id_list.setCurrentRow(1)
    previous_arrow()
    assert ui.date.date == QDate(2026, 12, 13)
    tasks.pop()()
    assert ui.date.date == QDate(2026, 12, 12)
    ui.id_list.setCurrentRow(-1)
    ui.date_next.click()
    assert not tasks and ui.date.date == QDate(2026, 12, 13)
    ui.id_list.setCurrentRow(0)
    ui.date_next.click()
    switch.setChecked(False)
    while tasks:
        tasks.pop()()
    assert ui.date.date == QDate(2026, 12, 13)
    ui.date_prev.click()
    assert not tasks and ui.date.date == QDate(2026, 12, 12)
    assert ui.date_prev.toolTip() == "前一天"

    # 写盘失败后开关回到已生效的值。
    monkeypatch.setattr(w, "_save_settings", lambda _: False)
    switch.setChecked(True)
    assert not switch.isChecked() and not ui.log_date_stepper.enabled


def test_workbench_switch_device_prefers_current_log_date(real_win, tmp_path, monkeypatch):
    from PySide6.QtCore import QDate
    from main_window.ui import log_calendar

    # 设备 A 当天有日志，B 最近的是后天，C 只有视频，D 是旧版根目录日志。
    w, ui = real_win, real_win.ui
    tasks, dates, messages, warnings = [], [], [], []
    pool = SimpleNamespace(start=tasks.append)
    monkeypatch.setattr(log_calendar, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    monkeypatch.setattr(w, "_show_status_message", lambda msg, timeout: messages.append(msg))
    monkeypatch.setattr(w, "_show_info_bar", lambda msg, kind, **kw: warnings.append(msg) if kind == "warning" else None)
    w.videos_dir = str(tmp_path / "videos")
    for name in ("A/2026-12-10/a.log", "B/20261110_past.txt", "B/2026-12-12/b.log",
                 "C/2026-12-10/c.mp4", "D/20261210_root.txt"):
        path = tmp_path / "videos" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    w._load_device_list()
    current = QDate(2026, 12, 10)
    ui.date.setDate(current)
    ui.date.dateChanged.connect(dates.append)
    ui.log_date_stepper.set_enabled(True)

    # 有日志时同步填充，日期信号不重复发。空日跳转只加载命中的日期。
    ui.id_list.setCurrentRow(0)
    assert ui.local_video_list.item(0).text() == "a.log"
    ui.id_list.setCurrentRow(3)
    assert ui.local_video_list.item(0).text() == "20261210_root.txt"
    assert not dates and not tasks
    ui.log_list.addItem("旧内容")
    ui.id_list.setCurrentRow(1)
    assert not ui.local_video_list.count() and not ui.log_list.count()
    tasks.pop()()
    assert dates == [QDate(2026, 12, 12)]
    assert ui.local_video_list.item(0).text() == "b.log"
    ui.id_list.setCurrentRow(2)
    tasks.pop()()
    assert messages[-1] == "当前设备暂无日志"
    assert ui.date.date == dates[-1] and len(dates) == 1
    assert not ui.local_video_list.count() and not warnings
    assert ui.local_video_list._empty_hint.text() == "暂无可显示的日志"

    # 上次切换的结果不能覆盖新设备、手选日期或用户随后按下的箭头。
    ui.id_list.setCurrentRow(0)
    ui.id_list.setCurrentRow(1)
    tasks.pop()()
    assert ui.date.date == QDate(2026, 12, 12) and ui.local_video_list.item(0).text() == "b.log"
    ui.id_list.setCurrentRow(0)
    ui.date.setDate(current.addDays(-1))
    tasks.pop()()
    assert ui.date.date == current.addDays(-1)
    ui.id_list.setCurrentRow(1)
    ui.date_prev.click()
    tasks.pop()()
    tasks.pop()()
    assert ui.date.date == QDate(2026, 11, 10)

    # 关闭时仍按当前日期显示空列表。
    ui.log_date_stepper.set_enabled(False)
    ui.id_list.setCurrentRow(0)
    assert ui.date.date == QDate(2026, 11, 10) and not ui.local_video_list.count() and not tasks


def test_workbench_playback_stays_next_to_frame_input(real_win, qapp):
    from PySide6.QtCore import QPoint, QRect
    from core.design_tokens import UI_V2

    ui = real_win.ui
    controls = (ui.input_frame, ui.start, ui.pause_btn, ui.start_three_btn)

    def bounds(widget):
        return QRect(widget.mapTo(ui.toolbar_scroll, QPoint()), widget.size())

    # 用固定宽度模拟长程序名，覆盖窄窗换行后再拉宽的视口高度回收。
    real_win.navigationInterface.panel.expandAni.setDuration(0)
    real_win.navigationInterface.panel.collapse()
    ui.choose_exe.setFixedWidth(320)
    for width in (1500, 1000, 1080, 1200, 1500):
        real_win.resize(width, 720)
        for _ in range(5):
            qapp.processEvents()
        for left, right in zip(controls, controls[1:]):
            assert bounds(left).center().y() == bounds(right).center().y()
            assert bounds(right).left() - bounds(left).right() - 1 == UI_V2["space"]["xs"]
        assert bounds(ui.start_three_btn).right() < bounds(ui.log_tools).left()
        assert all(ui.toolbar_scroll.rect().contains(bounds(c)) for c in controls)
        if width == 1000:
            assert ui.log_tools.moreButton.isVisible()
        elif width == 1500:
            assert all(b.isVisible() for b in ui.log_tools.commandButtons)


def test_workbench_log_tools_use_displayed_text(real_win, qapp, tmp_path, monkeypatch):
    from main_window.ui import workbench

    # 截住系统剪贴板和文件对话框，保存只写测试临时目录。
    copied = []
    clip = SimpleNamespace(setText=copied.append)
    monkeypatch.setattr(workbench, "QApplication", SimpleNamespace(clipboard=lambda: clip))
    path = tmp_path / "运行日志.txt"
    monkeypatch.setattr(workbench.QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    ui = real_win.ui
    log, tools = ui.show_log, ui.log_tools
    real_win._flush_log_batch()
    log.clear()
    assert not any(action.isEnabled() for action in tools.actions())

    # 回到最新只移动滚动条；复制尊重选区，保存始终包含完整的运行日志。
    text = "\n".join(f"第 {i} 条日志" for i in range(100))
    log.setPlainText(text)
    qapp.processEvents()
    log.verticalScrollBar().setValue(0)
    assert tools.latest.isEnabled()
    tools.latest.trigger()
    assert real_win._is_log_at_bottom() and not tools.latest.isEnabled()
    tools.copy_log.trigger()
    log.setTextCursor(log.document().find("第 3 条日志"))
    assert tools.copy_log.text() == "复制选中"
    tools.copy_log.trigger()
    assert copied == [text, "第 3 条日志"]
    tools.save_log.trigger()
    assert path.read_text(encoding="utf-8") == text


def test_mainwindow_ctrl_f_in_other_page_focuses_its_search(real_win, qapp):
    from qfluentwidgets import FluentIcon
    w = real_win
    page = QWidget()
    page.setObjectName("shortcutTestOtherPage")
    page._search_edit = SearchLineEdit(page)
    lay = QVBoxLayout(page)
    lay.addWidget(page._search_edit)
    w.addSubInterface(page, FluentIcon.SEARCH, "搜索测试")
    w.switchTo(page)
    page._search_edit.clearFocus()
    page.setFocus()
    qapp.processEvents()
    assert w.stackedWidget.currentWidget() is page

    _send(w, Qt.Key.Key_F, Qt.ControlModifier)
    assert QApplication.focusWidget() is page._search_edit
    assert not w.ui.id_search.isVisible()
    assert not w._id_search_esc.isEnabled()


# ==================== 快捷键设置对话框校验 ====================


def test_modify_shortcuts_refuses_to_save_conflicting_mapping(qapp, monkeypatch):
    from main_window.ui import settings_dialogs

    class _Host(QWidget):
        def __init__(self):
            super().__init__()
            self.saved = []
            self.logs = []
            self.bars = []
            self.rebuilt = 0

        def _get_shortcut_settings(self):
            return dict(SHORTCUT_DEFAULTS)

        def _save_settings(self, data):
            self.saved.append(data)

        def _init_shortcuts(self):
            self.rebuilt += 1

        def _append_log(self, msg):
            self.logs.append(msg)

        def _show_info_bar(self, msg, kind="info"):
            self.bars.append((kind, msg))

    host = _Host()

    def fake_exec(self):
        self.editors["shortcut_pause"].setSequence("F5")
        return 1

    monkeypatch.setattr(settings_dialogs.MessageBoxBase, "exec", fake_exec)
    settings_dialogs.modify_shortcuts(host)
    assert host.saved == []
    assert host.rebuilt == 0
    assert host.bars and host.bars[-1][0] == "warning"


def test_modify_shortcuts_dialog_validate_and_reset_defaults(qapp, monkeypatch):
    from main_window.ui import settings_dialogs

    class _Host(QWidget):
        def _get_shortcut_settings(self):
            return dict(SHORTCUT_DEFAULTS)

        def _save_settings(self, data):
            pass

        def _init_shortcuts(self):
            pass

        def _append_log(self, msg):
            pass

    host = _Host()
    host.resize(1500, 900)
    host.show()
    qapp.processEvents()
    seen = {}

    def fake_exec(self):
        seen["dlg"] = self
        # 父宿主显示在 1500x900 时遮罩会自动铺满宿主，此处验证冲突提示展开后行高与底部按钮互不重叠
        from PySide6.QtTest import QTest
        self.show()
        QTest.qWait(50)
        self.editors["shortcut_flush"].setSequence("Space")
        seen["conflict_valid"] = self.validate()
        seen["conflict_msg"] = self.errorLabel.text()
        QTest.qWait(50)

        w = self.widget
        last_edit = self.editors["shortcut_open_config"]
        last_bottom = last_edit.mapTo(w, last_edit.rect().bottomLeft()).y()
        btn_top = self.buttonGroup.mapTo(w, self.buttonGroup.rect().topLeft()).y()
        err_top = self.errorLabel.mapTo(w, self.errorLabel.rect().topLeft()).y()
        err_bottom = self.errorLabel.mapTo(w, self.errorLabel.rect().bottomLeft()).y()
        seen["layout_ok"] = (
            all(ed.height() >= 32 for ed in self.editors.values())
            and last_bottom <= err_top
            and err_bottom <= btn_top
        )

        self._reset_defaults()
        seen["after_reset_valid"] = self.validate()
        return 0

    monkeypatch.setattr(settings_dialogs.MessageBoxBase, "exec", fake_exec)
    settings_dialogs.modify_shortcuts(host)
    assert seen["conflict_valid"] is False
    assert "重复" in seen["conflict_msg"]
    assert seen["layout_ok"] is True
    assert seen["after_reset_valid"] is True
    assert seen["dlg"].editors["shortcut_flush"].keySequence().toString() == SHORTCUT_DEFAULTS["shortcut_flush"]
    seen["dlg"].close()
    seen["dlg"].deleteLater()
    host.close()
    host.deleteLater()
    qapp.processEvents()


def test_shortcut_edit_tab_and_escape_do_not_record(qapp):
    from main_window.ui.shortcut_edit import _ShortcutKeyEdit
    from PySide6.QtGui import QKeyEvent

    e1 = _ShortcutKeyEdit("Ctrl+K")
    e2 = _ShortcutKeyEdit("Ctrl+L")
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.addWidget(e1)
    lay.addWidget(e2)
    host.show()
    e1.setFocus()
    qapp.processEvents()

    e1.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.NoModifier))
    assert e1.keySequence().toString() == "Ctrl+K"
    assert QApplication.focusWidget() is e2

    e2.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.NoModifier))
    assert e2.keySequence().toString() == "Ctrl+L"
    assert QApplication.focusWidget() is not e2
    host.close()
    host.deleteLater()
    qapp.processEvents()


# ==================== 表格 Ctrl+C 与记录页 F5 ====================


def test_two_overlapping_tables_ctrl_c_not_ambiguous(qapp):
    win = QWidget()
    win.resize(800, 600)
    bottom = QTableWidget(2, 2)
    top = QTableWidget(1, 2)
    bottom.setItem(0, 0, QTableWidgetItem("b0"))
    bottom.setItem(0, 1, QTableWidgetItem("b1"))
    top.setItem(0, 0, QTableWidgetItem("t0"))
    top.setItem(0, 1, QTableWidgetItem("t1"))
    lay = QVBoxLayout(win)
    lay.addWidget(bottom)
    lay.addWidget(top)
    win.show()
    outside = QPushButton("outside", win)
    outside.show()

    sc1 = bind_table_copy_shortcut(bottom)
    sc2 = bind_table_copy_shortcut(top)
    assert sc1.context() == Qt.ShortcutContext.WidgetWithChildrenShortcut

    bottom.setFocus()
    bottom.selectRow(0)
    qapp.processEvents()
    QApplication.clipboard().clear()
    _send(win, Qt.Key.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "b0\tb1"

    top.setFocus()
    top.selectRow(0)
    qapp.processEvents()
    QApplication.clipboard().clear()
    _send(win, Qt.Key.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "t0\tt1"

    # 焦点在表格外按钮上时，Ctrl+C 不应把表格旧选中内容写进剪贴板
    outside.setFocus()
    qapp.processEvents()
    QApplication.clipboard().setText("KEEP")
    _send(win, Qt.Key.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "KEEP"

    win.close()
    win.deleteLater()
    qapp.processEvents()


def test_sftp_esc_shortcut_only_enabled_when_search_visible(qapp):
    from windows.remote_session.sftp_window import SFTPPanel

    local_f = QWidget()
    remote_f = QWidget()
    esc_sc = QShortcut(QKeySequence("Escape"), local_f)
    esc_sc.setEnabled(False)
    stub = SimpleNamespace(_local_search_frame=local_f, _remote_search_frame=remote_f, _search_esc_sc=esc_sc)
    SFTPPanel._sync_search_esc_sc(stub)
    assert not esc_sc.isEnabled()

    local_f.setVisible(True)
    SFTPPanel._sync_search_esc_sc(stub)
    assert esc_sc.isEnabled()

    local_f.setVisible(False)
    SFTPPanel._sync_search_esc_sc(stub)
    assert not esc_sc.isEnabled()


def test_real_mainwindow_space_in_other_page_does_not_start_program(real_win, qapp, monkeypatch):
    from qfluentwidgets import FluentIcon
    w = real_win
    hits = []
    monkeypatch.setattr(w, "on_start_clicked", lambda: hits.append("start"))
    monkeypatch.setattr(w, "_on_pause_clicked", lambda: hits.append("pause"))
    monkeypatch.setattr(w, "on_flush_clicked", lambda: hits.append("flush"))
    monkeypatch.setattr(w, "on_start_three_clicked", lambda: hits.append("three"))
    w._init_shortcuts()

    page = QWidget()
    page.setObjectName("shortcutTestNoPlayPage")
    btn = QPushButton("x", page)
    lay = QVBoxLayout(page)
    lay.addWidget(btn)
    w.addSubInterface(page, FluentIcon.FOLDER, "非工作台")
    w.switchTo(page)
    qapp.processEvents()
    assert w.stackedWidget.currentWidget() is page

    btn.setFocus()
    qapp.processEvents()
    _send(w, Qt.Key.Key_Space, text=" ")
    _send(w, Qt.Key.Key_P, text="p")
    _send(w, Qt.Key.Key_F5)
    assert hits == []

    edit = QLineEdit(page)
    lay.addWidget(edit)
    edit.setFocus()
    qapp.processEvents()
    _send(w, Qt.Key.Key_T, Qt.ControlModifier)
    _send(w, Qt.Key.Key_P, text="p")
    assert hits == []


def test_device_file_list_panel_copy_shortcut_scoped_to_list(qapp):
    from windows.management.device_page import FileListPanel

    dev_page = QWidget()
    fp = FileListPanel(dev_page)
    scs = list(fp.findChildren(QShortcut))
    assert len(scs) == 1
    assert scs[0].context() == Qt.ShortcutContext.WidgetWithChildrenShortcut

    # 模拟 DevicePage 底层主表也存在一个 Copy 快捷键：焦点在滑出面板列表时不能互判歧义
    main_table = QTableWidget(1, 1, dev_page)
    main_table.setItem(0, 0, QTableWidgetItem("main-cell"))
    main_sc = QShortcut(QKeySequence.StandardKey.Copy, main_table)
    main_sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    main_sc.activated.connect(lambda: QApplication.clipboard().setText("WRONG_MAIN"))

    dev_page.resize(800, 500)
    dev_page.show()
    fp.move(400, 0)
    fp.show()
    qapp.processEvents()

    fp._entries = [("abc.png", "normal")]
    fp._list.setRowCount(1)
    fp._list.setItem(0, 0, QTableWidgetItem("abc.png"))
    fp._list.setFocus()
    fp._list.selectRow(0)
    qapp.processEvents()

    QApplication.clipboard().clear()
    _send(dev_page, Qt.Key.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "abc.png"

    dev_page.close()
    dev_page.deleteLater()
    qapp.processEvents()


def test_management_copy_shortcuts_all_use_widget_scope():
    for rel_path in [
            "windows/management/table_page.py",
            "windows/management/room_page.py",
            "windows/management/install_page.py",
            "windows/management/device_page.py",
        ]:
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        tree = ast.parse(open(os.path.join(root, rel_path), "rb").read().decode("utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == "QShortcut":
                seg = ast.unparse(node)
                if "Copy" in seg:
                    assert "self._" in seg
        # 源码中每个 StandardKey.Copy 的 QShortcut 都必须紧跟 WidgetWithChildrenShortcut 上下文
        text = open(os.path.join(root, rel_path), encoding="utf-8").read()
        copy_calls = text.count("QShortcut(QKeySequence.StandardKey.Copy")
        scoped_calls = text.count("sc_copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)")
        assert copy_calls >= 1
        assert copy_calls == scoped_calls


def test_bind_refresh_shortcut_scoped_to_page(qapp):
    from core.table_shortcuts import bind_refresh_shortcut
    win = QWidget()
    win.resize(600, 400)
    page = QWidget(win)
    outside = QPushButton("out", win)
    outside.show()
    page.setGeometry(0, 0, 400, 300)
    page.show()
    win.show()
    hits = []
    bind_refresh_shortcut(page, lambda: hits.append("refresh"))

    page.setFocus()
    qapp.processEvents()
    _send(win, Qt.Key.Key_F5)
    assert hits == ["refresh"]

    outside.setFocus()
    qapp.processEvents()
    hits.clear()
    _send(win, Qt.Key.Key_F5)
    assert hits == []
    win.close()
    win.deleteLater()
    qapp.processEvents()
