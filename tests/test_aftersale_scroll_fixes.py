# -*- coding: utf-8 -*-
"""售后审查第四批（表格专项 6.3 针对性优化方案）回归测试

覆盖 6.4 目标：首帧响应、150ms 级短动画、触控板与滚轮统一、外部改值自停不回弹、
反向立即接管、排行页单一外层滚动容器与左右行对齐、翻页免 SUM 聚合、滚动中刷新避让。
"""
import gc
import os
import shutil
import sys
import tempfile
import time
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sqlite3

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema
import core.perf as perf
from PySide6.QtCore import Qt, QPoint, QPointF, QEventLoop, QTimer, QRect
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem
from qfluentwidgets import SmoothMode

from windows.aftersale.records.page import RecordsPage
from windows.aftersale.rank import RankPage
from core.ops_link_delegate import OpsLeanDelegate, LINKS_ROLE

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
    d = os.path.join(tempfile.gettempdir(), "autowork_sc_%s" % uuid.uuid4().hex[:8])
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


def _make_rows(n):
    return [{
        "id": i + 1, "created_at": "2026-12-23 20:49:00", "creator": "贺勤",
        "occurred_at": "2026-12-23", "issue_type": "操作问题",
        "room_name": "甲球房", "region": "四川", "table_no": "01",
        "problem": "售后呼叫", "cause": "乱扣分", "solution": "调相机",
        "resolved": "是", "is_our_problem": "否", "is_initiative": "否",
        "is_important": 0, "resolver": "张峻涛", "response_time": "10分钟",
    } for i in range(n)]


def _make_table_page(qapp, monkeypatch, smooth=True, height=420):
    monkeypatch.setattr(perf, "get_table_smooth", lambda panel=None: smooth)
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_auto_refresh_tick", lambda self: None)
    monkeypatch.setattr(adb, "auto_refresh_enabled", lambda: False)
    page = RecordsPage()
    page._auto_timer.stop()
    page.resize(1180, 760)
    page.show()
    page._populate(_make_rows(60))
    page._apply_smooth_mode()
    # 限制表格可视高度让 60 行有充足内部滚动空间
    page._table.setFixedHeight(height)
    for _ in range(5):
        qapp.processEvents()
    page._table.verticalScrollBar().setValue(0)
    return page


def _send_wheel(table, dy):
    vp = table.viewport()
    pos = QPointF(vp.width() / 2, vp.height() / 2)
    gp = vp.mapToGlobal(pos.toPoint())
    e = QWheelEvent(pos, gp, QPoint(0, dy), QPoint(0, dy),
                    Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(vp, e)


def _sample_until(qapp, duration_ms, step_ms=20):
    samples = []
    t0 = time.perf_counter()
    while True:
        app_ms = (time.perf_counter() - t0) * 1000
        samples.append((round(app_ms, 1), None))
        loop = QEventLoop()
        QTimer.singleShot(step_ms, loop.quit)
        loop.exec()
        qapp.processEvents()
        if (time.perf_counter() - t0) * 1000 >= duration_ms:
            break
    return samples


def test_p1a_wheel_first_frame_immediate_and_short_duration(qapp, monkeypatch):
    page = _make_table_page(qapp, monkeypatch, smooth=True)
    try:
        t = page._table
        sb = t.verticalScrollBar()
        assert t.scrollDelagate.verticalSmoothScroll.smoothMode == SmoothMode.LINEAR
        v0 = sb.value()
        _send_wheel(t, -120)
        # 首帧立即响应：不需要等待 50ms，滚轮发送完的同一时刻位置已变化
        first_frame_val = sb.value()
        assert first_frame_val > v0 + 10, (v0, first_frame_val)

        series = [(0, first_frame_val)]
        t0 = time.perf_counter()
        for _ in range(14):
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
            qapp.processEvents()
            series.append((round((time.perf_counter() - t0) * 1000), sb.value()))
        vals = [v for _t, v in series]
        # 全程单调递增不回退
        assert all(vals[i] >= vals[i - 1] for i in range(1, len(vals))), vals
        # 160ms 之后已基本到位（末两帧值一致），总位移贴近原生 108px 量级
        assert vals[-1] == vals[-2]
        assert 95 <= (vals[-1] - v0) <= 122, vals[-1] - v0
        assert vals[-1] - v0 < 172  # 远小于旧引擎的 172px 过冲
    finally:
        page.hide()
        page.setParent(None)
        page.deleteLater()


def test_p1a_trackpad_reverse_and_external_override(qapp, monkeypatch):
    page = _make_table_page(qapp, monkeypatch, smooth=True)
    try:
        t = page._table
        sb = t.verticalScrollBar()

        # 1) 触控板非 120 整数倍 delta=-40 也走平滑引擎而非 3ms 硬跳
        sb.setValue(0)
        _send_wheel(t, -40)
        loop = QEventLoop()
        QTimer.singleShot(25, loop.quit)
        loop.exec()
        qapp.processEvents()
        v25 = sb.value()
        loop = QEventLoop()
        QTimer.singleShot(120, loop.quit)
        loop.exec()
        qapp.processEvents()
        v_end = sb.value()
        assert 0 < v25 < v_end, (v25, v_end)  # 中间有平滑过渡而非一步跳完
        assert 30 <= v_end <= 42, v_end

        # 2) 正反滚动立即接管抵消：向下滚 + 向上滚 → 回到起点附近而非向前冲
        sb.setValue(200)
        _send_wheel(t, -120)
        loop = QEventLoop()
        QTimer.singleShot(40, loop.quit)
        loop.exec()
        qapp.processEvents()
        mid_val = sb.value()
        _send_wheel(t, 120)   # 反向滚轮
        loop = QEventLoop()
        QTimer.singleShot(200, loop.quit)
        loop.exec()
        qapp.processEvents()
        end_val = sb.value()
        assert mid_val > 200          # 先向下走过
        assert abs(end_val - 200) <= 8, (mid_val, end_val)  # 反向后最终回到 200 附近

        # 3) 外部改值（自动刷新还原/手动拖动滚动条）立即接管自停，绝不拽回
        sb.setValue(100)
        _send_wheel(t, -120)
        loop = QEventLoop()
        QTimer.singleShot(30, loop.quit)
        loop.exec()
        qapp.processEvents()
        sb.setValue(600)   # 外部直接设值
        loop = QEventLoop()
        QTimer.singleShot(80, loop.quit)
        loop.exec()
        qapp.processEvents()
        assert sb.value() == 600, "外部设置滚动条后动画不得把位置拽走"
        assert perf.is_table_smooth_animating(t) is False
    finally:
        page.hide()
        page.setParent(None)
        page.deleteLater()


def test_p1b_rank_single_outer_scroll_container(qapp, monkeypatch):
    monkeypatch.setattr(perf, "get_table_smooth", lambda panel=None: False)
    monkeypatch.setattr(RankPage, "_load", lambda self: None)
    monkeypatch.setattr(RankPage, "_load_options", lambda self: None)
    rp = RankPage()
    try:
        rp.resize(1080, 620)
        rp.show()
        rows = [{
            "rank": i + 1, "name": "球房%d" % i, "room_name": "球房%d" % i,
            "table_no": "", "total": 60 - i, "share": 1, "unresolved": 0,
            "our_problem": 0, "initiative": 0, "last_occurred": "2026-12-23",
        } for i in range(50)]
        rp._on_loaded({"rows": rows, "summary": {"total": 500}}, seq=None)
        for _ in range(8):
            qapp.processEvents()

        # 高度完整展开（不 1600 封顶）且左右等高、逐行对齐
        assert rp._table.height() > 1600
        assert abs(rp._table.height() - rp._chart_scroll.height()) <= 2
        ch_y = rp._chart.mapTo(rp, QPoint(0, int(rp._chart.top_offset) + 5 * 32 + 16)).y()
        tb_y = rp._table.viewport().mapTo(rp, QPoint(0, rp._table.rowViewportPosition(5) + 16)).y()
        assert abs(ch_y - tb_y) <= 2

        # 鼠标在右侧表格上滚轮：滚的是外层页面，表格内部滚动值保持 0
        before_outer = rp._page_scroll.verticalScrollBar().value()
        _send_wheel(rp._table, -120)
        after_outer = rp._page_scroll.verticalScrollBar().value()
        assert after_outer > before_outer
        assert rp._table.verticalScrollBar().value() == 0
        assert rp._chart_scroll.verticalScrollBar().value() == 0
    finally:
        rp.hide()
        rp.setParent(None)
        rp.deleteLater()


def test_p1c_ops_delegate_geometry_and_pen_cache(qapp):
    from qfluentwidgets import TableWidget
    t = TableWidget()
    t.setColumnCount(2)
    t.setRowCount(1)
    d = OpsLeanDelegate(t)
    t.setItemDelegate(d)
    t.setColumnWidth(0, 168)
    item = __import__("PySide6.QtWidgets", fromlist=["QTableWidgetItem"]).QTableWidgetItem("")
    t.setItem(0, 0, item)
    idx = t.model().index(0, 0)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, 168, 32)
    opt.font = t.font()
    links = (("已解决", "primary", "resolve"), ("编辑", "primary", "edit"), ("删除", "danger", "delete"))
    g1 = d._link_geom(opt, links)
    g2 = d._link_geom(opt, links)
    assert g1 is g2  # 命中几何缓存
    p1 = d._pen_for("primary", True)
    p2 = d._pen_for("primary", True)
    assert p1 is p2  # 命中画笔缓存
    d._ops_invalidate()
    g3 = d._link_geom(opt, links)
    assert g3 == g1  # 失效后重建的几何结果完全等价
    t.deleteLater()


def test_p1d_fingerprint_deferred_while_scrolling(qapp, monkeypatch):
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(adb, "auto_refresh_enabled", lambda: False)
    page = RecordsPage()
    page._auto_timer.stop()
    loads = []
    # page 是 QWidget：patch 类方法并按实例过滤，避免 monkeypatch 实例 delattr 损坏 shiboken 字典
    def _fake_load(self_):
        if self_ is page:
            loads.append(1)
    monkeypatch.setattr(RecordsPage, "_load", _fake_load)
    try:
        page._last_fingerprint = (1,)
        page._last_wheel_ts = time.monotonic()  # 模拟刚滚轮操作
        page._on_fingerprint((2,))
        assert loads == []  # 滚动中不立即重查
        assert page._refresh_defer_timer.isActive() is True

        # 停止滚动后触发延后回调 → 执行重查并设置视图还原上下文
        page._last_wheel_ts = time.monotonic() - 2.0
        perf.stop_table_smooth_animation(page._table)
        page._run_deferred_fingerprint_load()
        assert loads == [1]
        assert page._preserve_view is not None
    finally:
        page._refresh_defer_timer.stop()
        page.setParent(None)
        page.deleteLater()


def test_p1d_light_load_skips_stats_aggregation_on_paging(qapp, monkeypatch, db):
    for i in range(70):
        adb.insert_record({
            "occurred_at": "2026-12-23", "room_name": "甲球房", "table_no": "01",
            "problem": "问题%d" % i, "resolved": "否" if i % 2 else "是",
        })
    calls = {"qp": 0, "qws": 0}
    orig_qp, orig_qws = adb.query_page, adb.query_with_stats

    def wrap_qp(*a, **k):
        calls["qp"] += 1
        return orig_qp(*a, **k)

    def wrap_qws(*a, **k):
        calls["qws"] += 1
        return orig_qws(*a, **k)

    monkeypatch.setattr(adb, "query_page", wrap_qp)
    monkeypatch.setattr(adb, "query_with_stats", wrap_qws)

    page = RecordsPage()
    page._auto_timer.stop()
    # 直接以「全部周期」加载（避免首载 recalc 链影响计数，手动触发一次完整查询）
    page._cycles_loaded = True
    page._on_cycles_loaded([]) if False else None
    # 清空周期下拉并添加「全部周期」，直接发起带统计的 _load
    page._cycle_combo.blockSignals(True)
    page._cycle_combo.clear()
    page._cycle_combo.addItem("全部周期", userData="")
    page._cycle_combo.blockSignals(False)
    page._load()
    _wait_not_loading(qapp, page)
    assert calls["qws"] == 1
    assert page._total == 70
    assert page._card_total[2].text() == "70"

    # 翻到第 2 页：走 query_page 而非 query_with_stats，概览总数缓存复用
    page._step_page(1)
    _wait_not_loading(qapp, page)
    assert calls["qws"] == 1, "纯翻页不应重跑带 SUM 聚合的 query_with_stats"
    assert page._table.rowCount() == 10
    assert page._lbl_page.text() == "2 / 2"
    assert page._lbl_stats.text() == "共 70 条"
    assert page._card_total[2].text() == "70"

    # 改筛选条件后重查：需要重新计算概览统计
    page._search_edit.setText("问题1")
    page._on_filter_changed()
    _wait_not_loading(qapp, page)
    assert calls["qws"] >= 2

    page.detach_workers()
    page.setParent(None)
    page.deleteLater()


def _wait_not_loading(qapp, page, timeout_ms=8000):
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(30)
    t0 = time.time()

    def check():
        if not page._loading and not page._controller.is_running("_query_worker"):
            loop.quit()
        elif (time.time() - t0) * 1000 > timeout_ms:
            loop.quit()

    timer.timeout.connect(check)
    timer.start()
    loop.exec()
    timer.stop()
