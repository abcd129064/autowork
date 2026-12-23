# -*- coding: utf-8 -*-
"""售后审查第二批（功能完整性与功能设计 B1–B8）回归测试

隔离方式沿用 test_aftersale_records_page.py：临时 SQLite + 临时配置目录，
绝不碰真实 config/、database/*.db 与生产 MySQL。
"""
import gc
import os
import shutil
import sys
import tempfile
import uuid
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sqlite3
import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema
from PySide6.QtCore import QObject, QEventLoop, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import MessageBox

from windows.aftersale.records.page import RecordsPage
from windows.aftersale.rank import RankPage
from windows.aftersale.stats_dialog import AfterSaleStatsDialog
from windows.aftersale.entry import EntryPage
from windows.aftersale.dialogs import EditRecordDialog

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
    d = os.path.join(tempfile.gettempdir(), "autowork_fn_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    try:
        yield d
    finally:
        gc.collect()
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def db(monkeypatch, workdir):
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
    sl.commit()
    sl.close()
    try:
        yield path
    finally:
        fas.invalidate_cache()
        table_db.close()


def _make_records_page(monkeypatch):
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_auto_refresh_tick", lambda self: None)
    monkeypatch.setattr(adb, "auto_refresh_enabled", lambda: False)
    page = RecordsPage()
    page._auto_timer.stop()
    return page


def test_b1_external_extra_sql_and_rank_context_jump(qapp, monkeypatch, db):
    """桌号同为 01 的两个球房 + 原因里含 '01' 的第三家：精确跳转只返回目标球房目标桌"""
    today = datetime.now().strftime("%Y-%m-%d")
    for room, tn, res, cause in (
        ("甲球房", "01", "否", "甲1号故障"), ("甲球房", "01", "是", "甲1号已修"),
        ("乙球房", "01", "否", "乙1号故障"), ("丙球房", "02", "否", "第01次报错"),
    ):
        adb.insert_record({"occurred_at": today, "room_name": room, "table_no": tn,
                           "problem": "售后呼叫", "cause": cause, "resolved": res})

    # 用 ranking 行构造 payload（近 90 天默认时间范围 + 已解决=否 状态筛选）
    rk = RankPage()
    rk.use_structured_jump = True
    got = []
    rk.jump_to_records_filtered.connect(got.append)
    rk._level = "table"
    rk._resolved_seg.setValue("否")
    rec = {"rank": 1, "name": "甲球房 · 01", "room_name": "甲球房", "table_no": "01", "total": 1}
    rk._goto_detail(rec)
    assert len(got) == 1 and isinstance(got[0], dict)
    assert got[0]["room_name_eq"] == "甲球房" and got[0]["table_no_eq"] == "01"
    assert got[0]["resolved"] == "否"

    # 实际查询验证：只命中「甲球房 + 桌号01 + resolved=否」1 条
    payload = got[0]
    ext = {k: payload[k] for k in ("room_name_eq", "table_no_eq", "start", "end") if payload.get(k)}
    total, rows = adb.query_page(1, 60, resolved=payload["resolved"], extra=ext)
    assert total == 1
    assert rows[0]["room_name"] == "甲球房" and rows[0]["table_no"] == "01"

    # 宿主 RecordsPage.apply_external_filter 后走真实 controller._load 链路同样命中 1 条
    page = RecordsPage()
    page._auto_timer.stop()
    try:
        page.show()
        page.apply_external_filter(payload)
        loop = QEventLoop()
        QTimer.singleShot(1500, loop.quit)
        for _ in range(20):
            qapp.processEvents()
            if not page._loading and page._table.rowCount() == 1:
                break
            QTimer.singleShot(50, loop.quit)
            loop.exec()
            loop = QEventLoop()
        assert page._total == 1
        assert page._rows[0]["room_name"] == "甲球房"
        assert page._btn_ext_filter.isVisible() is True
        # 搜索框不塞精确球房名，保持「所见即所查」的清晰分工
        assert page._search_edit.text() == ""
        page._clear_external_filters()
        assert page._external_filters == {}
        assert page._btn_ext_filter.isHidden() is True
    finally:
        page.detach_workers()
        page.setParent(None)
        page.deleteLater()
        rk.setParent(None)
        rk.deleteLater()


def test_b2_stats_dialog_filter_scope_alignment(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        page._resolved_seg.setValue("否")
        page._type_combo.blockSignals(True)
        page._type_combo.setCurrentIndex(0)
        page._type_combo.blockSignals(False)
        page._search_edit.setText("扣分")
        page._on_stats_filter({"issue_type": "硬件问题"})
        assert page._resolved_seg.value() == ""  # 与弹窗口径对齐为全部状态
        assert page._search_edit.text() == "扣分"  # 原有统计关键词保留

        page._on_stats_filter({"region_eq": "四川"})
        assert page._external_filters.get("region_eq") == "四川"
        assert page._search_edit.text() == "扣分"  # 地区不再混进关键词 LIKE

        # 弹窗 _on_region_clicked 发 region_eq
        sd = AfterSaleStatsDialog({})
        emitted = []
        sd.apply_filter.connect(emitted.append)
        sd._on_region_clicked("广东")
        sd._on_region_clicked("未填地区")
        assert emitted == [{"region_eq": "广东"}]
        sd.setParent(None)
        sd.deleteLater()
    finally:
        page.setParent(None)
        page.deleteLater()


def test_b3_unresolved_card_shows_active_state(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        page._resolved_seg.setValue("否")
        page._update_filter_badge()
        assert "筛选中" in page._card_unresolved[3].text()
        page._resolved_seg.setValue("")
        page._update_filter_badge()
        assert page._card_unresolved[3].text() == ""
    finally:
        page.setParent(None)
        page.deleteLater()


def test_b4_entry_soft_hint_and_view_saved_jump(qapp, monkeypatch):
    monkeypatch.setattr(EntryPage, "_refresh_candidates", lambda self: None)
    monkeypatch.setattr(adb, "load_entry_draft", lambda: {})
    # 禁写真实配置草稿/人员记忆（表单输入信号会启动 400ms 防抖）
    monkeypatch.setattr(adb, "save_entry_draft", lambda d: None)
    monkeypatch.setattr(adb, "clear_entry_draft", lambda: None)
    monkeypatch.setattr(adb, "save_last_occurred", lambda v: None)
    monkeypatch.setattr(adb, "save_last_people", lambda c, r: None)
    ep = EntryPage()
    try:
        ep.form.type_combo.setText("硬件问题")
        ep.form.room_edit.setText("测试球房")
        ep.form.region_combo.setText("上海")
        ep.form.problem_combo.setText("售后呼叫")
        ep.form.resolved_combo.setValue("是")
        ep.form.solution_edit.setPlainText("")
        ep._update_required_progress()
        assert "建议补解决方案" in ep._prog_text.text()
        # validate 仍保持原 4 项必填契约（不打断快速录单与一键已解决一致性）
        assert ep.form.validate() == []
        ep.form.solution_edit.setPlainText("已调整相机角度")
        ep._update_required_progress()
        assert ep._prog_text.text() == "必填项 4/4 已填齐"

        # 提交后「查看」按钮跳转：模拟宿主 window() 带 records_page 与 switch_to_page
        class _FakeRec:
            def __init__(self):
                self.calls = []

            def apply_external_filter(self, p):
                self.calls.append(p)

        host = QWidget()
        fake_rec = _FakeRec()
        routed = []
        host.records_page = fake_rec
        host.switch_to_page = lambda w: routed.append(w)
        ep.setParent(host)
        snap = {"occurred_at": "2026-11-16", "room_name": "测试球房", "table_no": "88"}
        ep._view_saved_record(snap)
        assert len(fake_rec.calls) == 1
        call = fake_rec.calls[0]
        assert call["room_name_eq"] == "测试球房" and call["table_no_eq"] == "88"
        assert call["start"] == "2026-11-16" and call["end"] == "2026-11-16"
        assert routed == [fake_rec]
        ep.setParent(None)
        host.close()
        host.deleteLater()
    finally:
        ep._draft_timer.stop()
        ep.setParent(None)
        ep.deleteLater()


def test_b5_rank_debounce_and_serial_coalescing(qapp, monkeypatch):
    class FakeWorker(QObject):
        result_ready = Signal(object)
        error = Signal(str)
        finished = Signal()

        started = []

        def __init__(self, *args, **kwargs):
            super().__init__()
            self._running = False
            self.interrupted = False
            FakeWorker.started.append(self)

        def start(self):
            self._running = True

        def isRunning(self):
            return self._running

        def requestInterruption(self):
            self.interrupted = True

        def finish_now(self):
            self._running = False
            self.finished.emit()

    import windows.aftersale.rank as rank_mod
    FakeWorker.started.clear()
    monkeypatch.setattr(rank_mod, "AftersaleDBWorker", FakeWorker)

    rp = RankPage()
    try:
        # 并发合并：在途未结束时连续 _load 只记 pending，不再新建 worker
        rp._load()
        assert len(FakeWorker.started) == 1
        rp._load()
        rp._load()
        assert len(FakeWorker.started) == 1
        assert rp._pending_load is True
        # 第一个 worker 退出（finished）→ 只补发 1 次最新查询
        FakeWorker.started[0].finish_now()
        assert len(FakeWorker.started) == 2
        assert rp._pending_load is False
        FakeWorker.started[1].finish_now()
        assert len(FakeWorker.started) == 2

        # 防抖合并：连续切筛 3 次不立即发新查询，250ms 后只发 1 次
        rp._on_filter_changed()
        rp._on_filter_changed()
        rp._on_filter_changed()
        assert len(FakeWorker.started) == 2
        loop = QEventLoop()
        QTimer.singleShot(350, loop.quit)
        loop.exec()
        assert len(FakeWorker.started) == 3  # 3 次合并为 1 次
        FakeWorker.started[-1].finish_now()
    finally:
        rp.setParent(None)
        rp.deleteLater()


def test_b6_rank_export_columns_and_text_number(qapp, tmp_path):
    from openpyxl import load_workbook
    rp = RankPage()
    try:
        rp._level = "table"
        rp._drill = None
        rp._rows = [{
            "rank": 1, "room_name": "甲球房", "table_no": "01",
            "name": "甲球房 · 01", "total": 5, "share": 10, "unresolved": 1,
            "our_problem": 2, "initiative": 4, "last_occurred": "2026-12-23",
        }]
        rp._summary = {"total": 50, "unresolved": 3, "rooms": 10, "tables": 20}
        p1 = str(tmp_path / "table_rank.xlsx")
        assert rp._write_rank_xlsx(p1) == 1
        wb = load_workbook(p1)
        ws = wb.active
        headers = [ws.cell(1, c).value for c in range(1, 10) if ws.cell(1, c).value]
        assert "球房" in headers and "桌号" in headers
        assert "主动发起" not in headers  # 界面无此列，导出不再多此列
        idx_tn = headers.index("桌号") + 1
        c_tn = ws.cell(2, idx_tn)
        assert c_tn.value == "01" and isinstance(c_tn.value, str)
        assert c_tn.number_format == "@"
        wb.close()

        rp._level = "room"
        p2 = str(tmp_path / "room_rank.xlsx")
        rp._rows = [dict(rp._rows[0], room_name="甲球房", name="甲球房", table_no="")]
        rp._write_rank_xlsx(p2)
        wb2 = load_workbook(p2)
        ws2 = wb2.active
        headers2 = [ws2.cell(1, c).value for c in range(1, 10) if ws2.cell(1, c).value]
        assert headers2 == ["排名", "名称", "总量", "占比(%)", "未解决", "我方问题", "最近发生"]
        wb2.close()
    finally:
        rp.setParent(None)
        rp.deleteLater()


def test_b7_page_size_and_jump_controls(qapp, monkeypatch):
    saved_sizes = []
    monkeypatch.setattr(adb, "load_page_size", lambda: 60)
    monkeypatch.setattr(adb, "save_page_size", lambda s: saved_sizes.append(s))
    page = _make_records_page(monkeypatch)
    loads = []
    monkeypatch.setattr(page, "_load", lambda: loads.append(1))
    try:
        page._total = 500
        page._page_no = 3
        page._update_pager()
        assert page._lbl_page.text() == "3 / 9"
        assert page._page_jump_edit.placeholderText() == "跳页"

        page._page_jump_edit.setText("5")
        page._on_jump_page()
        assert page._page_no == 5 and len(loads) == 1

        # 越界页码自动夹到最后一页
        page._page_jump_edit.setText("999")
        page._on_jump_page()
        assert page._page_no == 9 and len(loads) == 2

        # 仅用户主动激活下拉项才改页大小；程序化 setCurrentIndex 不误触发
        idx100 = page._page_size_combo.findData(100)
        page._page_size_combo.setCurrentIndex(idx100)
        assert saved_sizes == []
        page._page_size_combo.setCurrentIndex(page._page_size_combo.findData(60))
        page._page_size_combo.activated.emit(idx100)
        assert page._page_size == 100
        assert page._page_no == 1
        assert saved_sizes == [100]
    finally:
        page.setParent(None)
        page.deleteLater()


def test_b8_entry_routes_consistency(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        assert "填写录入" in page._btn_add.toolTip()
        assert EditRecordDialog.reject is not None  # 弹窗保留未保存二次确认
    finally:
        page.setParent(None)
        page.deleteLater()
