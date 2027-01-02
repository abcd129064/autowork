# -*- coding: utf-8 -*-
"""记录页三态回归（P0-3）：加载中 / 空结果 / 查询失败

锁定：
- 首次加载即进入表格 + 骨架屏待显态（延迟 150ms 灰行占位），不展示一张无解释的空表；
- 0 条且无筛选 → 「暂无售后记录」+ 新增/刷新；有筛选 → 给出「清除筛选」并真的恢复列表；
- 失败且无旧数据 → 占位显示失败原因与重试；失败且有旧数据 → 保留表格、
  表格上方挂常驻错误条并标注旧数据时间；
- 加载/失败期间有旧数据时不把表格藏掉。
"""
import gc
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
from database import schema
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication

from windows.aftersale.records import RecordsPage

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
                     "autowork_recstate_%s" % uuid.uuid4().hex[:8])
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


def _seed(n=2, **overrides):
    today = datetime.now().strftime("%Y-%m-%d")
    ids = []
    for i in range(n):
        rec = {"occurred_at": today, "room_name": "甲球房",
               "table_no": "01", "problem": "p%d" % i, "resolved": "否"}
        rec.update(overrides)
        ids.append(adb.insert_record(rec))
    return ids


def _wait(page, cond, timeout_ms=6000):
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(30)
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


def _open_page(qapp):
    page = RecordsPage()
    page.show()
    return page


def _close_page(page):
    page.hide()
    ctrl = getattr(page, "_controller", None)
    if ctrl is not None:
        ctrl.stop_all()
        for attr in dir(ctrl):
            if attr.endswith("_worker"):
                worker = getattr(ctrl, attr, None)
                if worker is not None and hasattr(worker, "wait"):
                    try:
                        worker.wait(3000)
                    except RuntimeError:
                        pass
    qapp = QApplication.instance()
    if qapp is not None:
        qapp.processEvents()
    page.deleteLater()
    if qapp is not None:
        qapp.processEvents()


def test_initial_state_is_skeleton_loading(qapp, db):
    """构造即加载态：表格承接 + 骨架待显，页脚文案承担延迟空窗的解释"""
    page = RecordsPage()
    try:
        assert page._table_stack.currentWidget() is page._table
        assert page._lbl_stats.text() == "正在查询…"
        assert page._skeleton._pending is True
        assert page._skeleton._timer.isActive()
    finally:
        _close_page(page)


def test_empty_database_shows_empty_state_with_actions(qapp, db):
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._cycles_loaded
            and page._lbl_stats.text() == "共 0 条"))
        assert page._table.rowCount() == 0
        assert page._table_stack.currentWidget() is page._state_panel
        assert page._state_panel.title.text() == "暂无售后记录"
        assert page._state_panel.desc.isHidden()
        assert page._state_panel.btn_primary.text() == "新增记录"
        assert page._state_panel.btn_primary.isVisible() is True
        assert page._state_panel.btn_secondary.text() == "刷新"
        assert page._state_panel.btn_secondary.isVisible() is True
        assert page._error_banner.isVisible() is False
    finally:
        _close_page(page)


def test_empty_result_with_filter_offers_clear_filters(qapp, db):
    _seed(2)
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 2))
        assert page._table_stack.currentWidget() is page._table
        page._search_edit.setText("不存在xyz")
        page._on_filter_changed()
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 0
            and page._lbl_stats.text() == "共 0 条"))
        assert page._table_stack.currentWidget() is page._state_panel
        assert page._state_panel.title.text() == "没有符合当前筛选条件的记录"
        assert page._state_panel.desc.isHidden()
        assert page._state_panel.btn_primary.text() == "清除筛选"
        assert page._state_panel.btn_primary.isVisible() is True
        assert page._has_active_filters() is True
        # 点「清除筛选」：关键词清空、列表恢复、占位切回表格
        page._state_panel.btn_primary.click()
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 2
            and page._table_stack.currentWidget() is page._table))
        assert page._search_edit.text() == ""
        assert page._has_active_filters() is False
        assert page._error_banner.isVisible() is False
    finally:
        _close_page(page)


def test_error_without_rows_shows_error_panel_and_retry(qapp, db):
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._cycles_loaded))
        calls = []
        real_load = page._load
        page._load = lambda: (calls.append(1), real_load())
        page._on_load_error("数据库连接超时")
        assert page._load_failed is True
        assert page._table_stack.currentWidget() is page._state_panel
        assert page._state_panel.title.text() == "查询失败，暂时没有可显示的记录"
        assert "数据库连接超时" in page._state_panel.desc.text()
        assert page._state_panel.btn_primary.text() == "重试"
        assert page._state_panel.btn_primary.isVisible() is True
        assert page._error_banner.isVisible() is False
        assert "当前没有可显示的数据" in page._lbl_error.text()
        # 点重试 → 真的重新发起查询
        page._state_panel.btn_primary.click()
        assert calls == [1]
    finally:
        _close_page(page)


def test_error_with_rows_keeps_table_and_shows_banner(qapp, db):
    _seed(1)
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 1))
        ts = page._last_success_ts
        assert len(ts) == 8
        page._on_load_error("MySQL 连接被重置")
        assert page._load_failed is True
        assert page._table.rowCount() == 1
        assert page._table_stack.currentWidget() is page._table
        assert page._error_banner.isVisible() is True
        text = page._lbl_error.text()
        assert "MySQL 连接被重置" in text
        assert ts in text and "可能已过期" in text
        assert page._lbl_stats.text().startswith("查询失败")
        # 重试成功 → 错误条收起，表格仍是当前数据
        page._on_retry_clicked()
        assert _wait(page, lambda: (
            not page._loading and page._load_failed is False))
        assert page._error_banner.isVisible() is False
        assert page._table_stack.currentWidget() is page._table
        assert page._lbl_stats.text() == "共 1 条"
    finally:
        _close_page(page)


def test_loading_with_rows_keeps_table_visible(qapp, db):
    _seed(1)
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 1))
        # 卡住查询：不发结果，验证加载中仍有旧数据时表格不被藏掉
        page._controller.query = lambda *a, **k: None
        page._load()
        assert page._loading is True
        assert page._table_stack.currentWidget() is page._table
        assert page._table.rowCount() == 1
        assert page._lbl_stats.text() == "正在查询…"
        assert page._error_banner.isVisible() is False
    finally:
        _close_page(page)


def test_stale_error_seq_is_ignored(qapp, db):
    _seed(1)
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 1))
        page._on_load_error("过期失败", seq=page._query_seq - 1)
        assert page._load_failed is False
        assert page._error_banner.isVisible() is False
        assert page._table_stack.currentWidget() is page._table
        assert page._lbl_stats.text() == "共 1 条"
    finally:
        _close_page(page)


def test_set_keyword_resets_other_filters(qapp, db):
    """跨模块跳转只保留关键词：残留的类型/判定筛选会把结果拦成 0 条"""
    _seed(2, issue_type="类型A", resolved="是")
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 2))
        page._type_combo.setText("类型B")
        page._resolved_seg.setValue("否")
        page._on_filter_changed()
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 0
            and page._lbl_stats.text() == "共 0 条"))
        assert page._table_stack.currentWidget() is page._state_panel
        page.set_keyword("p0")
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 1
            and page._rows[0]["problem"] == "p0"))
        assert page._type_combo.currentText() == "全部类型"
        assert page._resolved_seg.value() == ""
        assert page._cycle_combo.currentData() == ""
        assert page._table_stack.currentWidget() is page._table
        assert page._has_active_filters() is True  # 仅关键词生效
    finally:
        _close_page(page)


def test_filter_panel_collapsed_with_badge_and_clear(qapp, db):
    """高级筛选默认折叠；生效时页脚显示项数，清除筛选按钮随生效条件显隐且工具栏按钮零位移"""
    _seed(2)
    page = _open_page(qapp)
    try:
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 2))
        # 真实宿主由 Hub 栈分配固定页宽；测试里顶层窗口会因高级筛选面板展开被 sizeHint 撑宽，先锁宽再比按钮位置
        pw0 = page.width()
        page.setFixedWidth(pw0)
        qapp.processEvents()
        toolbar_btns = (page._btn_filter, page._btn_add, page._btn_export, page._btn_refresh)
        pos0 = [(b.x(), b.y(), b.width()) for b in toolbar_btns]
        assert page._filter_panel.isVisible() is False
        assert page._btn_filter.text() == "筛选"
        assert page._lbl_filter_count.text() == ""
        assert page._btn_clear_filter.isVisible() is False
        page._btn_filter.click()
        assert page._filter_panel.isVisible() is True
        page._resolved_seg.setValue("否")
        assert _wait(page, lambda: (
            not page._loading and page._lbl_filter_count.text() == "高级筛选 1 项"))
        assert page._btn_filter.text() == "筛选"
        assert "1 项" in page._btn_filter.toolTip()
        assert page._btn_clear_filter.isVisible() is True
        qapp.processEvents()
        assert [(b.x(), b.y(), b.width()) for b in toolbar_btns] == pos0, "加筛选条件后工具栏按钮发生位移"
        page._btn_clear_filter.click()
        assert _wait(page, lambda: (
            not page._loading and page._lbl_filter_count.text() == ""
            and page._resolved_seg.value() == ""
            and page._table.rowCount() == 2))
        assert page._btn_filter.text() == "筛选"
        assert page._btn_clear_filter.isVisible() is False
    finally:
        _close_page(page)


def test_batch_bar_floats_over_table_without_layout_jump(qapp, db):
    """批量条是表格区底部的悬浮层：勾选不改变表格几何，避免整表跳动"""
    _seed(3)
    page = _open_page(qapp)
    try:
        page.resize(1000, 700)
        qapp.processEvents()
        assert _wait(page, lambda: (
            not page._loading and page._table.rowCount() == 3))
        assert page._batch_bar.parent() is page._table_stack
        assert page._batch_bar.isVisible() is False
        geo_before = page._table.geometry()
        page._table.item(0, 0).setCheckState(Qt.CheckState.Checked)
        assert page._batch_bar.isVisible() is True
        assert page._table.geometry() == geo_before
        stack = page._table_stack
        bar_geo = page._batch_bar.geometry()
        assert bar_geo.height() >= 40
        assert bar_geo.right() <= stack.width()
        assert bar_geo.bottom() <= stack.height()
        page._on_clear_selection()
        assert page._batch_bar.isVisible() is False
    finally:
        _close_page(page)
