# -*- coding: utf-8 -*-
"""球房管理 / 安装清单 / 跑视频记录 / 售后记录的批量多选与已选计数回归测试。"""

import gc
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")
pytest.importorskip("openpyxl")

from openpyxl import load_workbook
from PySide6.QtCore import QItemSelectionModel, QPoint, Qt
from PySide6.QtWidgets import QApplication, QFileDialog
from qfluentwidgets import RoundMenu

import core.app_paths
import core.app_settings as fas
import database.aftersale_db as adb
import database.backend as backend
import database.table_db as table_db
from database import schema
from windows.batch_select import selection_summary_tip, write_dicts_xlsx
from windows.run_video.common import TABLE_COLUMNS as RV_COLUMNS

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
                     "autowork_multibatch_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    try:
        yield d
    finally:
        gc.collect()
        shutil.rmtree(d, ignore_errors=True)


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *args):
        for fn in list(self.slots):
            fn(*args)


class _StubWorker:
    def __init__(self, *args, **kwargs):
        self.result_ready = _Sig()
        self.error = _Sig()

    def start(self):
        pass

    def isRunning(self):
        return False

    def isInterruptionRequested(self):
        return False

    def requestInterruption(self):
        pass

    def disconnect(self, *args):
        pass


class _FakeFetchWorker(_StubWorker):
    def __init__(self, *args, **kwargs):
        super().__init__()
        self._interrupted = False


def _select_rows(page, indices):
    sm = page._table.selectionModel()
    for i, r in enumerate(indices):
        flag = QItemSelectionModel.SelectionFlag.Select
        if i == 0:
            flag = (QItemSelectionModel.SelectionFlag.ClearAndSelect
                    | QItemSelectionModel.SelectionFlag.Rows)
        sm.select(page._table.model().index(r, 0), flag)


def _row_menu_texts(page, pos):
    got = []
    orig_exec = RoundMenu.exec_
    orig_exec2 = RoundMenu.exec

    def _cap(self, *a, **k):
        got.append(self)

    RoundMenu.exec_ = _cap
    RoundMenu.exec = _cap
    try:
        page._show_copy_menu(pos) if hasattr(page, "_show_copy_menu") \
            else page._show_context_menu(pos)
    finally:
        RoundMenu.exec_ = orig_exec
        RoundMenu.exec = orig_exec2
    assert got, "右键应弹出菜单"
    return [a.text() for a in got[-1].actions()]


# ==================== 公共函数 ====================

def test_selection_summary_tip_states():
    assert selection_summary_tip(0, 10) == ""
    assert selection_summary_tip(1, 0) == ""
    assert selection_summary_tip(1, 10) == "已选 1 条"
    assert selection_summary_tip(10, 10) == "本页全选 10 条"


def test_write_dicts_xlsx_keeps_text_and_formula_safe(workdir):
    out = os.path.join(workdir, "sub", "t.xlsx")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    n = write_dicts_xlsx(out, ["编号", "名称"], ["code", "name"],
                         [{"code": "05-3", "name": "=1+1"}], "测试")
    assert n == 1
    ws = load_workbook(out).worksheets[0]
    assert ws["A2"].value == "05-3" and ws["A2"].number_format == "@"
    assert ws["B2"].data_type == "s" and ws["B2"].value == "=1+1"


# ==================== 球房管理 ====================

_ROOM_TABLE_ROWS = [
    {"roomId": 1, "roomCode": "2号", "roomName": "甲球房", "roomAddress": "北京A路",
     "roomCity": "北京", "sales": "张三", "status": 0},
    {"roomId": 2, "roomCode": "10号", "roomName": "乙球房", "roomAddress": "上海B路",
     "roomCity": "上海", "sales": "李四", "status": 0},
    {"roomId": 3, "roomCode": "5号", "roomName": "同名球房", "roomAddress": "成都C街",
     "roomCity": "四川", "sales": "王五", "status": 0},
    {"roomId": 4, "roomCode": "7号", "roomName": "同名球房", "roomAddress": "成都D街",
     "roomCity": "四川", "sales": "王五", "status": 0},
]


@pytest.fixture
def room_page(qapp, workdir, monkeypatch):
    import windows.management.room_page as rp

    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    monkeypatch.setattr(rp, "TableFetchWorker", _FakeFetchWorker)
    for k in ("rooms", "raw_rows"):
        monkeypatch.setitem(rp._ROOM_CACHE, k, [])
    monkeypatch.setitem(rp._ROOM_CACHE, "synced_at", "")
    fas.invalidate_cache()
    p = rp.RoomPage()
    p._on_fetch_done(list(_ROOM_TABLE_ROWS))
    yield p
    p._search_timer.stop()
    p.close()
    p.deleteLater()
    qapp.processEvents()
    fas.invalidate_cache()


def test_room_page_count_bar_and_float(room_page, qapp):
    p = room_page
    assert p._lbl_info.text() == "共 4 个球房"
    p.resize(1200, 760)
    p.show()
    qapp.processEvents()
    tbl_geo0 = p._table.geometry()
    vp_h0 = p._table.viewport().height()

    # 单选只改底部计数，批量条仍藏
    _select_rows(p, [0])
    assert p._lbl_info.text() == "共 4 个球房（已选 1 条）"
    assert p._batch_bar.isHidden()
    assert p._batch_chk_all.checkState() == Qt.CheckState.PartiallyChecked

    # 两行浮出，纯悬浮不挤表格
    _select_rows(p, [0, 2])
    assert p._lbl_info.text() == "共 4 个球房（已选 2 条）"
    assert p._batch_bar.isVisible()
    assert p._batch_bar.parentWidget() is p
    assert p.layout().indexOf(p._batch_bar) == -1
    assert p._table.geometry() == tbl_geo0
    assert p._table.viewport().height() == vp_h0
    tbl = p._table
    bar = p._batch_bar
    assert bar.x() >= tbl.x() and bar.x() + bar.width() <= tbl.x() + tbl.width()
    assert bar.y() > tbl.y() and bar.y() + bar.height() <= tbl.y() + tbl.height()

    p._table.selectAll()
    assert p._lbl_info.text() == "共 4 个球房（本页全选 4 条）"
    assert p._batch_chk_all.checkState() == Qt.CheckState.Checked

    p._clear_selection()
    assert p._lbl_info.text() == "共 4 个球房"
    assert p._batch_bar.isHidden()


def test_room_page_filter_tip_copy_export_and_right_click(room_page, qapp,
                                                          workdir, monkeypatch):
    p = room_page
    p._search_edit.setText("成都")
    p._apply_filter(True)
    assert p._lbl_info.text().startswith("共 2 个球房（搜索: 成都")
    _select_rows(p, [0])
    assert p._lbl_info.text() == "共 2 个球房（搜索: 成都　已选 1 条）"
    p._search_edit.setText("")
    p._apply_filter(True)

    # 默认自然序 2号/5号/7号/10号：索引 1、2 是两家同名球房
    _select_rows(p, [1, 2])
    p._copy_selected_text("room_name")
    assert qapp.clipboard().text() == "同名球房"
    p._copy_selected_text("room_code")
    assert qapp.clipboard().text() == "5号\n7号"
    p._copy_selected_text("rows")
    lines = qapp.clipboard().text().split("\n")
    assert len(lines) == 2 and len(lines[0].split("\t")) == 5

    # 导出选中只含选中行且为文本格式
    out = os.path.join(workdir, "picked_rooms")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    p._export_selected()
    ws = load_workbook(out + ".xlsx").worksheets[0]
    assert ws.max_row == 3 and ws.cell(2, 1).value == "5号"
    assert ws.cell(2, 1).number_format == "@"

    # 重铺同行数也清选区，不留旧计数
    p._render_page()
    assert p._selected_row_indices() == []
    assert "已选" not in p._lbl_info.text()
    assert p._batch_bar.isHidden()

    # 右键选区内不塌缩、弹批量菜单；选区外切单行菜单
    _select_rows(p, [0, 1])
    p._table.resize(900, 400)
    pos = p._table.visualRect(p._table.model().index(1, 0)).center()
    texts = _row_menu_texts(p, pos)
    assert p._selected_row_indices() == [0, 1]
    assert any("已选 2 条记录" in t for t in texts)
    assert "导出选中为 Excel（2 条）" in texts and "全选本页" in texts

    pos_out = p._table.visualRect(p._table.model().index(3, 0)).center()
    texts_single = _row_menu_texts(p, pos_out)
    assert p._selected_row_indices() == [3]
    assert "复制" in texts_single and "复制球房号" in texts_single


# ==================== 安装清单 ====================

_INSTALL_ROWS = [
    {"id": 11, "roomName": "胖胖台球", "roomAddress": "上海A路", "room_count": 2,
     "name": "05-3", "createTime": "2026-09-30 21:34:08", "sales": "刘绪德",
     "sales_transfer": ""},
    {"id": 12, "roomName": "胖胖台球", "roomAddress": "上海A路", "room_count": 2,
     "name": "05-4", "createTime": "2026-09-29 10:00:00", "sales": "刘绪德",
     "sales_transfer": "张三 → 李四"},
    {"id": 13, "roomName": "APZ台球", "roomAddress": "新疆B路", "room_count": 1,
     "name": "290-00", "createTime": "2026-09-28 09:00:00", "sales": "新疆代理",
     "sales_transfer": ""},
]


@pytest.fixture
def install_page(qapp, workdir, monkeypatch):
    import windows.management.install_page as im

    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    monkeypatch.setattr(im, "_DBQueryWorker", _StubWorker)
    monkeypatch.setattr(im, "TableFetchWorker", _FakeFetchWorker)
    monkeypatch.setattr(im, "SnookerOmFetchWorker", _FakeFetchWorker)
    fas.invalidate_cache()
    p = im.InstallPage()
    p._on_query_finished((3, list(_INSTALL_ROWS)))
    yield p
    p._search_timer.stop()
    p.close()
    p.deleteLater()
    qapp.processEvents()
    fas.invalidate_cache()


def test_install_page_batch_selection_flow(install_page, qapp, workdir,
                                           monkeypatch):
    p = install_page
    p.resize(1200, 760)
    p.show()
    qapp.processEvents()
    assert p._lbl_info.text() == "共 3 台"
    assert p._batch_bar.isHidden()

    _select_rows(p, [0])
    assert p._lbl_info.text() == "共 3 台（已选 1 条）"
    assert p._batch_bar.isHidden()

    _select_rows(p, [0, 2])
    assert p._lbl_info.text() == "共 3 台（已选 2 条）"
    assert p._batch_bar.isVisible()
    assert p.layout().indexOf(p._batch_bar) == -1

    p._table.selectAll()
    assert p._lbl_info.text() == "共 3 台（本页全选 3 条）"
    p._clear_selection()
    assert p._lbl_info.text() == "共 3 台"
    assert p._batch_bar.isHidden()

    # 复制桌号与去重球房名、导出选中含全部 INSTALL_COLUMNS 字段
    _select_rows(p, [0, 1])
    p._copy_selected_text("names")
    assert qapp.clipboard().text() == "05-3\n05-4"
    p._copy_selected_text("room_name")
    assert qapp.clipboard().text() == "胖胖台球"

    out = os.path.join(workdir, "install_picked")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    p._export_selected()
    ws = load_workbook(out + ".xlsx").worksheets[0]
    assert [c.value for c in ws[1]] == [
        "球房名字", "球房地址", "本月安装数量", "球桌编号", "安装时间", "销售", "销售转移"]
    assert ws.max_row == 3
    assert ws.cell(2, 4).value == "05-3" and ws.cell(2, 4).number_format == "@"

    # 重查后选区清空；同步临时提示不被点行覆盖
    p._populate(list(_INSTALL_ROWS))
    assert p._selected_row_indices() == []
    p._lbl_info.setText("正在从服务器同步...")
    _select_rows(p, [0])
    assert p._lbl_info.text() == "正在从服务器同步..."
    p._clear_selection()

    # 右键原先没接菜单，现在多选给批量、单行给复制项
    _select_rows(p, [0, 1])
    p._table.resize(900, 400)
    pos = p._table.visualRect(p._table.model().index(1, 0)).center()
    texts = _row_menu_texts(p, pos)
    assert any("已选 2 条记录" in t for t in texts)
    pos_out = p._table.visualRect(p._table.model().index(2, 0)).center()
    texts_single = _row_menu_texts(p, pos_out)
    assert p._selected_row_indices() == [2]
    assert "复制" in texts_single and "复制桌号" in texts_single


# ==================== 跑视频记录 ====================

_RV_ROWS = [
    {"id": 1, "created_at": "2026-12-28 10:00:00", "category": "问题",
     "kind": "黑球识别", "room_name": "甲球房", "video_name": "v1.mp4",
     "frame": 120, "description": "黑球漏检", "occurred_at": "2026-12-28",
     "repro": "是", "new_program": "否", "remark": "r1", "signer": "沈喆"},
    {"id": 2, "created_at": "2026-12-28 11:00:00", "category": "精度",
     "kind": "点位偏移", "room_name": "甲球房", "video_name": "v2.mp4",
     "frame": 80, "description": "点位偏 3px", "occurred_at": "2026-12-28",
     "repro": "否", "new_program": "是", "remark": "r2", "signer": "张峻涛"},
    {"id": 3, "created_at": "2026-12-28 12:00:00", "category": "使用",
     "kind": "开局卡顿", "room_name": "乙球房", "video_name": "v3.mp4",
     "frame": 60, "description": "开局掉帧", "occurred_at": "2026-12-28",
     "repro": "是", "new_program": "是", "remark": "r3", "signer": "沈喆"},
]


@pytest.fixture
def rv_page(qapp, workdir, monkeypatch):
    from windows.run_video.records import RecordsPage

    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr("database.ledger_db.auto_refresh_enabled",
                        lambda: False, raising=False)
    fas.invalidate_cache()
    p = RecordsPage()
    p.detach_workers()
    monkeypatch.setattr(p._controller, "query", lambda *a, **k: None)
    monkeypatch.setattr(p._controller, "load_signers", lambda *a, **k: None)
    monkeypatch.setattr(p._controller, "count_by_category", lambda *a, **k: None)
    monkeypatch.setattr(p._controller, "check_fingerprint", lambda *a, **k: False)
    p._rows = [dict(r) for r in _RV_ROWS]
    p._total = len(_RV_ROWS)
    p._loaded_once_done = True
    p._populate()
    p._batch_ctl.refresh_count_label(force=True)
    p.resize(1200, 780)
    yield p
    p.detach_workers()
    p.close()
    p.deleteLater()
    qapp.processEvents()
    fas.invalidate_cache()


def test_run_video_multi_select_count_copy_export(rv_page, qapp, workdir,
                                                  monkeypatch):
    from PySide6.QtWidgets import QAbstractItemView

    p = rv_page
    assert p._table.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection
    assert p._lbl_stats.text() == "共 3 条"

    # 选中两行浮出，卡片落在表格在页面坐标系内的下沿区域
    p.show()
    qapp.processEvents()
    tbl = p._table
    geo0 = tbl.geometry()
    vp_h0 = tbl.viewport().height()
    _select_rows(p, [0])
    assert p._lbl_stats.text() == "共 3 条（已选 1 条）"
    assert p._batch_bar.isHidden()

    _select_rows(p, [0, 2])
    assert p._lbl_stats.text() == "共 3 条（已选 2 条）"
    assert p._batch_bar.isVisible()
    assert p.layout().indexOf(p._batch_bar) == -1
    assert tbl.geometry() == geo0 and tbl.viewport().height() == vp_h0
    top_left = tbl.mapTo(p, QPoint(0, 0))
    bar = p._batch_bar
    assert bar.x() >= top_left.x() and bar.x() + bar.width() <= top_left.x() + tbl.width()
    assert bar.y() > top_left.y() and bar.y() + bar.height() <= top_left.y() + tbl.height()

    # 整行复制不含操作列（12 列），复制球房去重
    p._copy_selected_text("rows")
    lines = qapp.clipboard().text().split("\n")
    data_cols = [k for k, _h, _w in RV_COLUMNS if k != "ops"]
    assert len(lines) == 2 and all(len(s.split("\t")) == len(data_cols) for s in lines)
    _select_rows(p, [0, 1])
    p._copy_selected_text("room_name")
    assert qapp.clipboard().text() == "甲球房"

    out = os.path.join(workdir, "rv_picked")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    p._export_selected()
    ws = load_workbook(out + ".xlsx").worksheets[0]
    headers = [c.value for c in ws[1]]
    assert "操作" not in headers and ws.max_row == 3

    # 批量删除确认后调 controller.delete_records 并清选区
    calls, infos = [], []
    monkeypatch.setattr(p._controller, "is_running", lambda *a: False)
    monkeypatch.setattr(p._controller, "delete_records", lambda ids: calls.append(ids))
    monkeypatch.setattr(p, "show_info_bar", lambda *a, **k: infos.append(a),
                        raising=False)
    import windows.run_video.records.page as rvp

    class _Btn:
        def setText(self, _t):
            pass

    class _Box:
        def __init__(self, *_a, **_k):
            self.yesButton, self.cancelButton = _Btn(), _Btn()

        def exec(self):
            return True

    monkeypatch.setattr(rvp, "MessageBox", _Box)
    _select_rows(p, [2, 0])
    p._on_batch_delete_selected()
    assert calls == [[1, 3]], calls
    assert p._selected_row_indices() == [] and p._lbl_stats.text() == "共 3 条"

    # 右键多选给批量菜单（含批量删除），点选区外回到单行编辑菜单
    _select_rows(p, [0, 1])
    p._table.resize(1000, 500)
    pos = tbl.visualRect(tbl.model().index(1, 1)).center()
    texts = []
    monkeypatch.setattr(RoundMenu, "exec_", lambda self, *a, **k: texts.extend(a.text() for a in self.actions()))
    p._show_context_menu(pos)
    assert p._selected_row_indices() == [0, 1]
    assert any("批量删除（2 条）" in t for t in texts)


# ==================== 售后记录（勾选列体系） ====================

def _wait(page, cond, timeout_ms=6000):
    from PySide6.QtCore import QEventLoop, QTimer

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


@pytest.fixture
def as_page(qapp, workdir, monkeypatch):
    from windows.aftersale.records import RecordsPage
    from windows.aftersale.common import _COL_CHECK

    db_path = os.path.join(workdir, "as.db")
    monkeypatch.setattr(table_db, "DB_PATH", db_path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    monkeypatch.setattr(adb, "save_hidden_table_columns", lambda keys: None)
    monkeypatch.setattr(adb, "save_page_size", lambda size: None)
    fas.invalidate_cache()
    sl = sqlite3.connect(db_path)
    sl.executescript(schema.to_sqlite_ddl("aftersale_records"))
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.commit()
    sl.close()
    today = "2026-12-28"
    for i, no in enumerate(("01", "02", "03")):
        adb.insert_record({
            "occurred_at": today, "room_name": f"球房{i}", "table_no": no,
            "problem": f"问题{i}", "resolved": "否"})
    page = RecordsPage()
    page.resize(1200, 760)
    page.show()
    qapp.processEvents()
    assert _wait(page, lambda: (not page._loading and page._table.rowCount() == 3))
    yield page, _COL_CHECK
    page.hide()
    for holder in (page, getattr(page, "_controller", None)):
        if holder is None:
            continue
        for attr in dir(holder):
            if attr.endswith("_worker"):
                w = getattr(holder, attr, None)
                if w is not None and hasattr(w, "requestInterruption"):
                    try:
                        w.requestInterruption()
                        w.wait(2000)
                    except RuntimeError:
                        pass
    qapp.processEvents()
    page.deleteLater()
    qapp.processEvents()
    table_db.close()
    fas.invalidate_cache()


def test_aftersale_checked_bottom_count_and_context_menu(as_page, qapp,
                                                         workdir, monkeypatch):
    p, col_check = as_page
    assert p._lbl_stats.text() == "共 3 条"

    p._table.item(0, col_check).setCheckState(Qt.CheckState.Checked)
    assert p._lbl_stats.text() == "共 3 条（已选 1 条）"
    assert p._batch_bar.isVisible()

    p._table.item(1, col_check).setCheckState(Qt.CheckState.Checked)
    assert p._lbl_stats.text() == "共 3 条（已选 2 条）"

    p._on_toggle_all(Qt.CheckState.Checked.value)
    assert p._lbl_stats.text() == "共 3 条（本页全选 3 条）"
    p._on_clear_selection()
    assert p._lbl_stats.text() == "共 3 条"
    assert p._batch_bar.isHidden()

    # 加载中文案不被勾选回写覆盖
    p._lbl_stats.setText("正在查询…")
    p._table.item(0, col_check).setCheckState(Qt.CheckState.Checked)
    assert p._lbl_stats.text() == "正在查询…"
    p._lbl_stats.setText("共 3 条")

    # 勾 2 行右键其中一行：不丢勾选、弹勾选批量菜单
    p._table.item(1, col_check).setCheckState(Qt.CheckState.Checked)
    p._table.resize(1100, 500)
    captured = []
    monkeypatch.setattr(RoundMenu, "exec_",
                        lambda self, *a, **k: captured.append(self))
    pos = p._table.visualRect(p._table.model().index(1, 1)).center()
    p._show_context_menu(pos)
    assert len(p._checked_ids()) == 2
    texts = [a.text() for a in captured[-1].actions()]
    assert any("已选 2 条记录" in t for t in texts)
    assert any("批量删除（2 条）" in t for t in texts)
    assert "编辑" not in texts

    # 复制勾选行不含操作列文字；导出选中 round-trip
    p._copy_checked_rows_text()
    clip = qapp.clipboard().text()
    assert len(clip.split("\n")) == 2 and "编辑" not in clip

    out = os.path.join(workdir, "as_picked")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    p._export_checked_rows()
    ws = load_workbook(out + ".xlsx").worksheets[0]
    assert ws.max_row == 3
    # 售后默认 id DESC：表格第 0、1 行对应 03、02 号，导出按表格行序
    assert [ws.cell(r, 3).value for r in (2, 3)] == ["03", "02"]
    assert ws.cell(2, 3).number_format == "@"
