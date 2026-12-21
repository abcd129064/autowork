# -*- coding: utf-8 -*-
"""交互反馈第一批 P1 回归

覆盖：
- 记录页 set_keyword 跳转前清掉类型/三组判定并把周期放宽为全部（避免残留筛选导致 0 条）
- 售后录入提交按钮显示「提交中…」，成功/失败后恢复「提交记录」
- 健康度页恢复口径说明常驻文案；「标记已处理并重置」按钮不再被结果词替换
- 数据库状态标签点击后显示「检测中…」，测试结果写入 tooltip
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication, QLabel, QWidget

import database.backend as backend
import windows.aftersale.entry as entry_mod
import windows.management.health_page as hp
from windows.management.health_page import HealthPage

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


# ---------- 1. 录入提交按钮状态 ----------

class _Sig:
    def connect(self, *a, **k):
        pass


class _FakeWorker:
    def __init__(self, fn, *args, **kw):
        self.fn = fn
        self.args = args
        self.result_ready = _Sig()
        self.error = _Sig()

    def start(self):
        pass

    def isRunning(self):
        return False


class _Btn:
    def __init__(self, text="提交记录"):
        self._text = text
        self._enabled = True

    def text(self):
        return self._text

    def setText(self, t):
        self._text = t

    def setEnabled(self, v):
        self._enabled = bool(v)

    def isEnabled(self):
        return self._enabled


class _Form:
    first_error = None

    def __init__(self):
        self.cleared = 0

    def validate(self):
        return []

    def collect(self, remember_people=True):
        return {"occurred_at": None}

    def clear_form(self):
        self.cleared += 1


class _Timer:
    def isActive(self):
        return False

    def stop(self):
        pass


class _EntryHost:
    def __init__(self):
        self.form = _Form()
        self._btn_submit = _Btn()
        self._save_worker = None
        self._draft_timer = _Timer()
        self._draft_loading = False
        self._scroll = type("S", (), {
            "ensureWidgetVisible": lambda *a, **k: None})()

    def _update_required_progress(self):
        pass

    def window(self):
        return None

    # 复用真实回调：_on_submit 连接的就是这两个槽
    _on_saved = entry_mod.EntryPage._on_saved
    _on_save_error = entry_mod.EntryPage._on_save_error


def test_entry_submit_button_shows_progress_and_restores(monkeypatch):
    infos = []
    monkeypatch.setattr(entry_mod, "AftersaleDBWorker", _FakeWorker)
    monkeypatch.setattr(
        entry_mod, "show_info_bar",
        lambda *a, **k: infos.append(
            (a[0], a[1] if len(a) > 1 else k.get("message_type"))))
    # 不碰真实配置：草稿清理走空桩
    monkeypatch.setattr(entry_mod.aftersale_db, "clear_entry_draft",
                        lambda: None)
    host = _EntryHost()
    entry_mod.EntryPage._on_submit(host)
    assert host._btn_submit.isEnabled() is False
    assert host._btn_submit.text() == "提交中…"
    # 失败：恢复按钮文案与可用态，保留表单
    entry_mod.EntryPage._on_save_error(host, "写库失败")
    assert host._btn_submit.isEnabled() is True
    assert host._btn_submit.text() == "提交记录"
    assert host.form.cleared == 0
    assert infos[-1] == ("写库失败", "error")
    # 成功：恢复按钮并清表单
    entry_mod.EntryPage._on_saved(host, 7, None)
    assert host._btn_submit.isEnabled() is True
    assert host._btn_submit.text() == "提交记录"
    assert host.form.cleared == 1


# ---------- 2. 健康度页口径说明与按钮语义 ----------

class _HealthPageUI(HealthPage):
    """只搭界面、不启定时器与远端拉取的子类，供 offscreen 断言用"""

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


def test_health_page_has_threshold_legend_and_verb_button(qapp, monkeypatch):
    infos = []
    monkeypatch.setattr(
        hp, "show_info_bar",
        lambda *a, **k: infos.append(
            (a[0], a[1] if len(a) > 1 else k.get("message_type"))))
    page = _HealthPageUI()
    try:
        texts = [lb.text() for lb in page.findChildren(QLabel)]
        assert any("健康度基准 4000" in t for t in texts), "阈值口径说明必须可见"
        assert any("48 小时" in t for t in texts)
        assert page._btn_resolved.text() == "标记已处理并重置"
        # 处理中 → 失败：恢复动词文案，不把结果词留在按钮上
        page._btn_resolved.setText("处理中…")
        page._on_health_reset_fail("接口超时")
        assert page._btn_resolved.text() == "标记已处理并重置"
        assert infos[-1] == ("接口超时", "error")
        # 处理中 → 成功收尾：同样恢复动词文案并提示成功
        page._refresh_display = lambda: None
        page._btn_resolved.setText("处理中…")
        page._finish_health_reset(["A桌"], [], None)
        assert page._btn_resolved.text() == "标记已处理并重置"
        assert "已重置 1 台" in infos[-1][0]
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


# ---------- 3. 数据库状态标签「检测中」与 tooltip ----------

class _LabelSpy:
    def __init__(self):
        self.last_text = ""
        self.last_css = ""
        self.last_tip = ""

    def setText(self, t):
        self.last_text = t

    def setStyleSheet(self, c):
        self.last_css = c

    def setToolTip(self, t):
        self.last_tip = t


def test_db_status_click_shows_testing_and_tooltip(monkeypatch):
    import main_window.main_window as mw
    import workers.mysql_sync_worker as msw

    class _FakeTestWorker:
        def __init__(self, cfg, parent=None):
            self.finished = _Sig()

        def start(self):
            pass

        def isRunning(self):
            return False

    monkeypatch.setattr(msw, "MysqlTestWorker", _FakeTestWorker)

    class _Fake:
        _refresh_db_status_text = mw.MainWindow._refresh_db_status_text
        _on_db_test_done = mw.MainWindow._on_db_test_done

        def __init__(self):
            self.ui = type("UI", (), {"db_status_label": _LabelSpy()})()
            self._db_test_worker = None
            self._last_backend_state = backend.get_state()
            self.logs = []
            self.infos = []

        def _db_test_cfg(self):
            return {}

        def _append_log(self, msg):
            self.logs.append(msg)

        def _show_info_bar(self, *a, **k):
            self.infos.append(a)

    backend.mark_online()
    try:
        fake = _Fake()
        mw.MainWindow._on_db_status_clicked(fake)
        assert fake.ui.db_status_label.last_text == "数据库: 检测中…"
        fake._on_db_test_done(False, "连接超时")
        assert fake.ui.db_status_label.last_text == "数据库: MySQL 在线"
        tip = fake.ui.db_status_label.last_tip
        assert "最近测试" in tip and "连接失败" in tip and "连接超时" in tip
    finally:
        backend.mark_online()
