# -*- coding: utf-8 -*-
"""售后审查第三批（代码设计与可维护性 C1–C5）回归测试

全部 offscreen 运行；配置与 DB 写入均打桩或隔离，不写真实 config/ 与 tables.db。
"""
import os
import subprocess
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Signal, QObject, Qt
from PySide6.QtWidgets import QApplication
from qfluentwidgets import SmoothMode

import core.perf as perf
import core.app_settings as app_settings
from database import aftersale_db as adb
from windows.aftersale.dialogs import EditRecordDialog
from windows.aftersale.form import AftersaleForm
from windows.aftersale.records.page import RecordsPage
from windows.aftersale.stats_dialog import AfterSaleStatsDialog, _StackedBarDelegate


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


def _make_records_page(monkeypatch):
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_auto_refresh_tick", lambda self: None)
    monkeypatch.setattr(adb, "auto_refresh_enabled", lambda: False)
    page = RecordsPage()
    page._auto_timer.stop()
    return page


def test_c1_dialog_done_unbinds_signal_and_page_cleans_up(qapp, monkeypatch):
    # 1) 不销毁对话框、只测 done 解绑：关闭后 emit 信号不再回调隐藏表单
    lc_calls = []
    orig_lc = AftersaleForm.load_candidates
    monkeypatch.setattr(AftersaleForm, "load_candidates",
                        lambda self, c: lc_calls.append(id(self)))

    class _Hub(QObject):
        cand = Signal(object)
    h = _Hub()

    from PySide6.QtWidgets import QWidget
    host = QWidget()
    host.resize(800, 600)
    d_open = EditRecordDialog({}, host)
    d_close = EditRecordDialog({}, host)
    d_open.bind_candidates(h.cand)
    d_close.bind_candidates(h.cand)
    d_close.done(0)  # 模拟关闭（reject/accept 最终走 done）
    h.cand.emit({})
    # 只有未关闭的 d_open 收到候选
    assert lc_calls.count(id(d_open.form)) == 1
    assert lc_calls.count(id(d_close.form)) == 0
    d_open.setParent(None)
    d_close.setParent(None)
    d_open.deleteLater()
    d_close.deleteLater()
    host.setParent(None)
    host.deleteLater()
    qapp.processEvents()

    # 2) 走 page 的 _on_add / _on_edit_rec 真实方法：开 N 次后子对话框不残留
    monkeypatch.setattr(AftersaleForm, "load_candidates", orig_lc)
    page = _make_records_page(monkeypatch)
    try:
        monkeypatch.setattr(page._controller, "fetch_candidates", lambda: None)
        updates = []
        monkeypatch.setattr(page, "_run_update", lambda rec: updates.append(rec))

        def fake_exec_cancel(self):
            self._unbind_candidates()
            return 0

        monkeypatch.setattr(EditRecordDialog, "exec", fake_exec_cancel)
        for _ in range(8):
            page._on_add()
        for _ in range(5):
            page._on_edit_rec({"id": 42, "created_at": "2026-12-01 10:00:00",
                               "room_name": "甲球房"})
        assert page.findChildren(EditRecordDialog) == []

        # 编辑确认保存路径：collected 在弹窗销毁前已拷出，字段完整
        def fake_exec_save(self):
            self.collected = {"room_name": "乙球房", "issue_type": "硬件问题"}
            self._unbind_candidates()
            return 1

        monkeypatch.setattr(EditRecordDialog, "exec", fake_exec_save)
        page._on_edit_rec({"id": 77, "created_at": "2026-12-02 11:00:00"})
        assert len(updates) == 1
        assert updates[0]["id"] == 77 and updates[0]["room_name"] == "乙球房"
        assert updates[0]["created_at"] == "2026-12-02 11:00:00"
        assert page.findChildren(EditRecordDialog) == []
    finally:
        page.setParent(None)
        page.deleteLater()


def test_c2_smooth_switch_covers_records_rank_and_stats_table(qapp, monkeypatch):
    monkeypatch.setattr(perf, "get_table_smooth", lambda panel=None: False)
    monkeypatch.setattr(RankPageCls := __import__("windows.aftersale.rank", fromlist=["RankPage"]).RankPage,
                        "_load", lambda self: None)
    monkeypatch.setattr(RankPageCls, "_load_options", lambda self: None)
    monkeypatch.setattr(AfterSaleStatsDialog, "_reload", lambda self: None)
    monkeypatch.setattr(AfterSaleStatsDialog, "_init_ui", AfterSaleStatsDialog._init_ui)

    page = _make_records_page(monkeypatch)
    rp = RankPageCls()
    sd = AfterSaleStatsDialog({})
    try:
        # 先把三张表人为拨到 LINEAR，再按开关 False 刷新
        for t in (page._table, rp._table, sd._type_table):
            t.scrollDelagate.verticalSmoothScroll.setSmoothMode(SmoothMode.LINEAR)

        # AftersaleHub.refresh_smooth 同时覆盖两张表（借 light hub 模拟）
        class _Hub:
            records_page = page
            rank_page = rp
            refresh_smooth = __import__("main_window.hub_pages", fromlist=["AftersaleHub"]).AftersaleHub.refresh_smooth
            _apply_table_smooth_all = __import__("main_window.hub_pages", fromlist=["AftersaleHub"]).AftersaleHub._apply_table_smooth_all

        h = _Hub()
        h._apply_table_smooth_all()
        assert page._table.scrollDelagate.verticalSmoothScroll.smoothMode == SmoothMode.NO_SMOOTH
        assert rp._table.scrollDelagate.verticalSmoothScroll.smoothMode == SmoothMode.NO_SMOOTH

        sd._apply_table_smooth_all()
        assert sd._type_table.scrollDelagate.verticalSmoothScroll.smoothMode == SmoothMode.NO_SMOOTH
    finally:
        sd.setParent(None)
        sd.deleteLater()
        rp.setParent(None)
        rp.deleteLater()
        page.setParent(None)
        page.deleteLater()


def test_c2_scope_filter_skips_unrelated_toplevel(monkeypatch):
    from main_window.main_window import MainWindow

    w_cls = type("AftersalePanelWindow", (), {
        "_apply_table_smooth_all": lambda self: setattr(self, "n", getattr(self, "n", 0) + 1)
    })
    w_mgmt = type("ManagementPanelWindow", (), {
        "_apply_table_smooth_all": lambda self: setattr(self, "m", getattr(self, "m", 0) + 1)
    })()
    w_after = w_cls()
    fake_self = types.SimpleNamespace(_hub_built={})
    monkeypatch.setattr(QApplication, "topLevelWidgets",
                        staticmethod(lambda: [w_after, w_mgmt]))
    MainWindow._apply_all_table_smooth(fake_self, "aftersale")
    assert getattr(w_after, "n", 0) == 1
    assert getattr(w_mgmt, "m", 0) == 0

    # scope='all' 时全部已打开的顶层窗口都会被刷新
    MainWindow._apply_all_table_smooth(fake_self, "all")
    assert getattr(w_after, "n", 0) == 2
    assert getattr(w_mgmt, "m", 0) == 1


def test_c3_stats_type_delegate_single_instance(qapp, monkeypatch):
    monkeypatch.setattr(AfterSaleStatsDialog, "_reload", lambda self: None)
    sd = AfterSaleStatsDialog({})
    try:
        types_data = [{"issue_type": "硬件", "count": 30, "resolved": 20, "unresolved": 10},
                      {"issue_type": "软件", "count": 10, "resolved": 5, "unresolved": 5}]
        for i in range(15):
            sd._update_types(types_data)
        kids = sd._type_table.findChildren(_StackedBarDelegate)
        assert len(kids) == 1, f"刷新 15 次后 delegate 数量应为 1，实际 {len(kids)}"
        assert sd._type_delegate.scale_max == 30
        assert sd._type_delegate is kids[0]
    finally:
        sd.setParent(None)
        sd.deleteLater()


def test_c4_lazy_package_exports_and_shim_compatible():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys, os\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        "import windows.aftersale.entry as e\n"
        "assert 'windows.aftersale.settings' not in sys.modules, 'entry 不应连带 import settings'\n"
        "assert 'windows.aftersale.window' not in sys.modules, 'entry 不应连带 import window'\n"
        "from windows.aftersale import RecordsPage, RankPage, TABLE_COLUMNS, SettingsPage\n"
        "from windows.aftersale.records import RecordsPage as RP2\n"
        "assert RecordsPage is RP2\n"
        "import windows.aftersale.settings as st\n"
        "assert SettingsPage is st.SettingsPage\n"
        "import windows.aftersale_panel as shim\n"
        "for name in shim.__all__:\n"
        "    assert hasattr(shim, name), name\n"
        "assert shim.RecordsPage is RP2\n"
        "print('LAZY_OK')\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
               CODEBUDDY_SAFE_DELETE_ENABLED="0")
    r = subprocess.run([sys.executable, "-c", code], cwd=root, env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"subprocess failed:\n{r.stderr}"
    assert "LAZY_OK" in r.stdout


def test_c5_perf_keys_domain_persist_and_read_consistency(monkeypatch):
    for k in ("perf_lean_delegate", "perf_table_scroll_blit_v2", "perf_bigscreen_mode",
              "perf_dpi_degrade_pixels", "perf_dpi_degrade_adaptive"):
        assert app_settings.domain_of(k) == "perf", f"{k} 应归 perf 域"

    # 读取只认 perf 域，不读 misc 中的历史误写键（保持权威域单一事实源）
    monkeypatch.setattr(
        perf.app_settings, "get_domain",
        lambda d: ({} if d == "perf" else
                   {"perf_table_scroll_blit_v2": False} if d == "misc" else {}))
    monkeypatch.setattr(perf, "_table_blit_enabled", None)
    # 位块搬移默认关闭（仅读 perf 域，misc 里的误写不生效；显式写 True 才开启）
    assert perf.is_table_blit_enabled() is False

    # _persist 写入路由到 perf 域（修复后与读取域一致，开关重启不丢）
    written = []
    monkeypatch.setattr(app_settings, "update_domain",
                        lambda domain, data: written.append((domain, dict(data))) or True)
    perf._persist("perf_table_scroll_blit_v2", False)
    perf._persist("perf_lean_delegate", False)
    perf._persist("perf_bigscreen_mode", True)
    assert [d for d, _ in written] == ["perf", "perf", "perf"]
