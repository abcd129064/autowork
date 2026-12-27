# -*- coding: utf-8 -*-
"""批量操作条 offscreen 回归测试：表格几何、窄宽降级、纯悬浮不遮底部、全选三态与确认框默认取消。"""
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
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets.common.style_sheet import CustomStyleSheet

from windows.aftersale.common import _COL_CHECK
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
    # 同其他售后测试：不用 tmp_path 避免沙箱 0o700 ACL 拒绝访问
    d = os.path.join(tempfile.gettempdir(),
                     "autowork_batchbar_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    try:
        yield d
    finally:
        gc.collect()
        shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def db(monkeypatch, workdir):
    """临时 SQLite + 临时配置目录，并屏蔽列显隐/页大小真实配置写入。"""
    path = os.path.join(workdir, "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    monkeypatch.setattr(adb, "save_hidden_table_columns", lambda keys: None)
    monkeypatch.setattr(adb, "save_page_size", lambda size: None)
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


def _seed(n=4):
    today = datetime.now().strftime("%Y-%m-%d")
    ids = []
    for i in range(n):
        ids.append(adb.insert_record({
            "occurred_at": today, "room_name": "甲球房",
            "table_no": "01", "problem": "p%d" % i, "resolved": "否"}))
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


def _stop_workers(page):
    holders = [page, getattr(page, "_controller", None)]
    for holder in holders:
        if holder is None:
            continue
        for attr in dir(holder):
            if not attr.endswith("_worker"):
                continue
            worker = getattr(holder, attr, None)
            if worker is None or not hasattr(worker, "requestInterruption"):
                continue
            try:
                worker.requestInterruption()
                worker.wait(3000)
            except RuntimeError:
                pass


def _close_page(page):
    page.hide()
    _stop_workers(page)
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
    page.deleteLater()
    if app is not None:
        app.processEvents()


def _open_page(qapp, n_rows=4, width=1200, height=720):
    _seed(n_rows)
    page = RecordsPage()
    page.resize(width, height)
    page.show()
    qapp.processEvents()
    assert _wait(page, lambda: (
        not page._loading and page._table.rowCount() == n_rows))
    qapp.processEvents()
    return page


def _check_row(page, row, checked=True):
    page._table.item(row, _COL_CHECK).setCheckState(
        Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)


def test_batch_bar_geometry_stable_and_in_bounds(qapp, db):
    """勾选不改动表格几何，批量条高度和位置都在表格区内。"""
    page = _open_page(qapp, n_rows=3, width=1000, height=700)
    try:
        stack = page._table_stack
        geo_before = page._table.geometry()
        _check_row(page, 0)
        assert page._batch_bar.isVisible() is True
        assert page._table.geometry() == geo_before
        bar_geo = page._batch_bar.geometry()
        assert bar_geo.height() >= 40
        assert bar_geo.bottom() <= stack.height()
        assert bar_geo.right() <= stack.width()
        assert bar_geo.left() >= 0

        _check_row(page, 0, checked=False)
        assert page._batch_bar.isVisible() is False
        assert page._table.geometry() == geo_before
    finally:
        _close_page(page)


def test_batch_bar_compact_centered_solid_style(qapp, db):
    """宽屏下批量条自适应居中不拉满，背景用不透明实色。"""
    page = _open_page(qapp, n_rows=3)
    try:
        _check_row(page, 0)
        stack = page._table_stack
        stack.resize(1000, 500)
        page._position_batch_bar()
        bar = page._batch_bar
        assert bar.width() < stack.width()
        left_gap = bar.geometry().x()
        right_gap = stack.width() - (bar.geometry().x() + bar.width())
        assert abs(left_gap - right_gap) <= 1
        qss = bar.styleSheet()
        assert "QWidget#batchBar" in qss
        assert "background-color: #" in qss
        assert "rgba" not in qss.lower()
    finally:
        _close_page(page)


@pytest.mark.parametrize("stack_w", [640, 480, 400])
def test_batch_bar_narrow_no_child_overlap(qapp, db, stack_w):
    """窄宽降级后不越界、子控件不重叠，按钮保持 32 高。"""
    page = _open_page(qapp, n_rows=4)
    try:
        for r in (0, 1):
            _check_row(page, r)
        stack = page._table_stack
        stack.resize(stack_w, 480)
        page._position_batch_bar()
        bar = page._batch_bar
        assert bar.geometry().left() >= 0
        assert bar.geometry().right() <= stack.width()

        kids = [w for w in bar.children()
                if isinstance(w, QWidget) and w.parentWidget() is bar
                and w.isVisibleTo(bar)]
        for i, a in enumerate(kids):
            for b in kids[i + 1:]:
                assert not a.geometry().intersects(b.geometry()), (
                    "子控件重叠: %r %r" % (a, b))
        for btn in (page._btn_batch_resolve, page._btn_batch_delete,
                    page._btn_batch_clear):
            assert btn.height() == 32
    finally:
        _close_page(page)


def test_batch_float_overlay_no_viewport_padding(qapp, db):
    """批量条纯悬浮：勾选不注入底部 padding、不压低视口、不改表格样式"""
    page = _open_page(qapp, n_rows=6)
    try:
        table = page._table
        orig_ss = table.styleSheet()
        cs0 = CustomStyleSheet(table)
        orig_light, orig_dark = cs0.lightStyleSheet(), cs0.darkStyleSheet()
        vp_h0 = table.viewport().height()
        geo0 = table.geometry()

        _check_row(page, 0)
        assert page._batch_bar.isVisible() is True
        cs = CustomStyleSheet(table)
        # 不能再注入底部 padding，否则 Qt 会画出一整条透明白底挡住下方
        assert "padding-bottom" not in (cs.lightStyleSheet() or "")
        assert "padding-bottom" not in (cs.darkStyleSheet() or "")
        # 视口高度保持不变，只有批量条自身那一块矩形浮在上面
        assert table.viewport().height() == vp_h0
        assert table.geometry() == geo0
        # 批量条在表格栈内且被抬到最上层
        assert page._batch_bar.parentWidget() is page._table_stack

        # 多勾几行也不改变视口高度
        _check_row(page, 1)
        assert table.viewport().height() == vp_h0

        page._on_clear_selection()
        assert page._batch_bar.isVisible() is False
        assert table.viewport().height() == vp_h0
        assert (CustomStyleSheet(table).lightStyleSheet() or "") == orig_light
        assert (CustomStyleSheet(table).darkStyleSheet() or "") == orig_dark
        assert table.styleSheet().strip() == orig_ss.strip()
        assert table.geometry() == geo0
    finally:
        _close_page(page)


def test_batch_tristate_checkbox_states(qapp, db):
    """部分选中显示半选，点击半选框直进全选，三态切换正常。"""
    page = _open_page(qapp, n_rows=4)
    try:
        _check_row(page, 0)
        _check_row(page, 1)
        assert page._chk_all.checkState().value == (
            Qt.CheckState.PartiallyChecked.value)
        assert page._batch_bar.isVisible() is True

        # 非三态框处于半选时点击应直接全选本页
        page._chk_all.click()
        assert len(page._checked_ids()) == 4
        assert page._chk_all.checkState().value == Qt.CheckState.Checked.value

        page._on_toggle_all(Qt.CheckState.Unchecked.value)
        assert len(page._checked_ids()) == 0
        assert page._batch_bar.isVisible() is False

        page._on_toggle_all(Qt.CheckState.Checked.value)
        assert len(page._checked_ids()) == 4
        assert page._batch_bar.isVisible() is True
        page._on_toggle_all(Qt.CheckState.Unchecked.value)
        assert len(page._checked_ids()) == 0
        assert page._batch_bar.isVisible() is False
    finally:
        _close_page(page)


class _FakeBtn(object):
    """记录 setDefault / setFocus 调用的按钮桩。"""

    def __init__(self):
        self.defaults = []
        self.focused = 0

    def setDefault(self, val):
        self.defaults.append(val)

    def setFocus(self):
        self.focused += 1


def test_batch_delete_and_resolve_confirm_default_cancel(qapp, db, monkeypatch):
    """确认框默认停在取消且不写库，空壳桩 MessageBox 也不报错。"""
    page = _open_page(qapp, n_rows=4)
    mod = sys.modules[type(page).__module__]
    created = []

    class _Box(object):
        def __init__(self, title, text, parent=None):
            self.title = title
            self.text = text
            self.yesButton = _FakeBtn()
            self.cancelButton = _FakeBtn()
            created.append(self)

        def exec(self):
            return False

    calls = []
    monkeypatch.setattr(mod, "MessageBox", _Box)
    monkeypatch.setattr(page._controller, "batch_mutate",
                        lambda *a, **k: calls.append((a, k)))
    try:
        _check_row(page, 0)
        _check_row(page, 1)

        page._on_batch_delete()
        assert len(calls) == 0
        box = created[-1]
        assert box.cancelButton.defaults == [True]
        assert box.cancelButton.focused == 1
        assert box.yesButton.defaults == [False]

        page._on_batch_resolve()
        assert len(calls) == 0
        rbox = created[-1]
        assert rbox.cancelButton.defaults == [True]
        assert "从本列表移除" in rbox.text

        # 只有 exec 方法的极简桩也要兼容
        class _BareBox(object):
            def __init__(self, *a, **k):
                pass

            def exec(self):
                return False

        monkeypatch.setattr(mod, "MessageBox", _BareBox)
        page._on_batch_delete()
        page._on_batch_resolve()
        assert len(calls) == 0
    finally:
        _close_page(page)
