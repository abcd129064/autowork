# -*- coding: utf-8 -*-
"""球桌管理多选批量操作与底部计数联动回归（2026-12-27）。

需求：选中后提供可执行的批量操作；底部「共 N 条」按选中状态准确变化。
覆盖：未选中/部分选中/全选三态文案与控件状态；进入/退出/增减选中的同步；
重查（行数不变）后选区清空且无脏计数；复制/导出选中/批量 ToDesk；右键选区规则。
"""
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import core.app_paths
import core.app_settings as fas
import database.table_db as table_db
from windows.management.common import TABLE_COLUMNS

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for s in list(self.slots):
            s(*args)


class _StubWorker:
    def __init__(self, func, *args, **kwargs):
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self.result_ready = _Sig()
        self.error = _Sig()

    def start(self):
        pass

    def isRunning(self):
        return False

    def requestInterruption(self):
        pass

    def disconnect(self, receiver):
        pass


_ROWS = [
    {"id": 11, "name": "05-3", "roomName": "甲球房", "onlineStatusName": "空闲",
     "remark": "todesk：111 111 111", "todesk_id": "111111111",
     "code": "DEV01", "todesk_status": "0", "snk_code": "snk_001",
     "sunflower_id": "", "deviceVersion": "200070-1"},
    {"id": 12, "name": "12-29", "roomName": "乙球房", "onlineStatusName": "运行中",
     "remark": "todesk 222222222", "todesk_id": "222222222",
     "code": "DEV02", "todesk_status": "0", "snk_code": "",
     "sunflower_id": "555555", "deviceVersion": "200076-1"},
    {"id": 13, "name": "99", "roomName": "丙球房", "onlineStatusName": "下线",
     "remark": "", "todesk_id": "", "code": "DEV03", "todesk_status": "",
     "snk_code": "snk_003", "sunflower_id": "", "deviceVersion": ""},
    # 与第 1 行同 ToDesk 号：验证复制 ToDesk 去重；无 deviceVersion
    {"id": 14, "name": "2-v4", "roomName": "丁球房", "onlineStatusName": "空闲",
     "remark": "", "todesk_id": "111111111", "code": "DEV04",
     "todesk_status": "1", "snk_code": "snk_004",
     "sunflower_id": "", "deviceVersion": ""},
]


@pytest.fixture
def page(qapp, tmp_path, monkeypatch):
    import windows.management.table_page as tp

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(app_dir))
    fas.invalidate_cache()
    monkeypatch.setattr(tp, "_DBQueryWorker", _StubWorker)
    monkeypatch.setattr(tp, "get_frps_client", lambda: MagicMock())
    monkeypatch.setattr(table_db, "get_meta", lambda: (4, "2026-12-27 22:00:00"))
    monkeypatch.setattr(
        table_db, "get_submission_stats",
        lambda days=30: {"by_table": {}, "by_device": {}})

    p = tp.TablePage()
    # 初始异步桩无回执，直接铺测试数据（与真实 _on_query_finished 同路径）
    _load_rows(p, list(_ROWS), total=50, keyword="")
    yield p
    p._search_timer.stop()
    p.close()
    p.deleteLater()
    qapp.processEvents()
    fas.invalidate_cache()


def _load_rows(p, rows, total=None, keyword=""):
    p._total = len(rows) if total is None else total
    p._populate(rows, {"by_table": {}, "by_device": {}})
    p._update_pager(keyword)


def _select_cells(p, coords):
    """以多选标志模拟选中若干 (row, col) 整行（注意不能调 setCurrentCell：它会清空选区）"""
    from PySide6.QtCore import QItemSelectionModel
    sm = p._table.selectionModel()
    for i, (r, c) in enumerate(coords):
        flag = QItemSelectionModel.SelectionFlag.Select
        if i == 0:
            flag = QItemSelectionModel.SelectionFlag.ClearAndSelect
        sm.select(p._table.model().index(r, c), flag)


def test_summary_states_and_bottom_text(page):
    assert page._lbl_info.text() == "共 50 条"
    assert page._batch_bar.isHidden()
    # 部分选中（按行去重：同一行选两格只算 1 条）
    _select_cells(page, [(0, 0), (0, 1)])
    assert page._lbl_info.text() == "共 50 条（已选 1 条）"
    assert not page._batch_bar.isHidden()
    assert page._batch_chk_all.checkState() == Qt.CheckState.PartiallyChecked
    assert page._batch_lbl.text() == "已选 1 条"
    # 增减选中项实时同步
    _select_cells(page, [(0, 0), (0, 1), (1, 0)])
    assert page._lbl_info.text() == "共 50 条（已选 2 条）"
    assert page._batch_lbl.text() == "已选 2 条"
    # 全选本页（Ctrl+A / selectAll 等效）
    page._table.selectAll()
    assert page._lbl_info.text() == "共 50 条（本页全选 4 条）"
    assert page._batch_chk_all.checkState() == Qt.CheckState.Checked
    # 退出多选恢复原文案
    page._table.clearSelection()
    assert page._lbl_info.text() == "共 50 条"
    assert page._batch_bar.isHidden()
    assert page._batch_chk_all.checkState() == Qt.CheckState.Unchecked


def test_bottom_text_keeps_filter_tips(page):
    _load_rows(page, list(_ROWS), total=50, keyword="星爵")
    assert page._lbl_info.text() == "共 50 条（搜索: 星爵）"
    _select_cells(page, [(0, 0)])
    assert page._lbl_info.text() == "共 50 条（搜索: 星爵　已选 1 条）"
    page._table.selectAll()
    assert page._lbl_info.text() == "共 50 条（搜索: 星爵　本页全选 4 条）"


def test_repopulate_clears_selection_without_stale_count(page):
    """重查/翻页后行数不变也要清掉旧选区，且底部/批量条不残留「已选」"""
    _select_cells(page, [(0, 0), (1, 0), (2, 0)])
    assert page._lbl_info.text() == "共 50 条（已选 3 条）"
    # 行数不变的刷新：最容易因 setRowCount 保留选区而出脏状态
    _load_rows(page, list(_ROWS), total=50, keyword="")
    assert page._selected_row_indices() == []
    assert page._lbl_info.text() == "共 50 条"
    assert page._batch_bar.isHidden()
    # 翻页到另一批数据同样干净
    _select_cells(page, [(0, 0)])
    _load_rows(page, list(reversed(_ROWS)), total=50, keyword="")
    assert page._lbl_info.text() == "共 50 条"
    assert page._batch_bar.isHidden()


def test_select_all_checkbox_cycle(page):
    # 未选 → 全选
    page._batch_chk_all.setCheckState(Qt.CheckState.Checked)
    assert page._selected_row_indices() == [0, 1, 2, 3]
    assert page._batch_chk_all.checkState() == Qt.CheckState.Checked
    # 全选 → 清空
    page._batch_chk_all.setCheckState(Qt.CheckState.Unchecked)
    assert page._selected_row_indices() == []
    assert page._lbl_info.text() == "共 50 条"
    # 部分选 → 点全选框（半选）→ 全选
    _select_cells(page, [(1, 0)])
    assert page._batch_chk_all.checkState() == Qt.CheckState.PartiallyChecked
    page._batch_chk_all.click()
    assert page._selected_row_indices() == [0, 1, 2, 3]
    assert page._batch_chk_all.checkState() == Qt.CheckState.Checked
    page._batch_chk_all.click()
    assert page._selected_row_indices() == []


def test_batch_copy_variants(page, qapp):
    col_of = {k: i for i, (k, _t, _w) in enumerate(TABLE_COLUMNS)}
    # 选中行 0、1、3（todesk: 111111111, 222222222, 111111111；snk: snk_001, 空, snk_004）
    _select_cells(page, [(0, 0), (1, 0), (3, 0)])
    page._copy_selected_text("names")
    assert qapp.clipboard().text() == "05-3\n12-29\n2-v4"

    page._copy_selected_text("todesk")
    assert qapp.clipboard().text() == "111111111\n222222222"  # 去空去重

    page._copy_selected_text("snk")
    assert qapp.clipboard().text() == "snk_001\nsnk_004"  # 去空

    page._copy_selected_text("rows")
    lines = qapp.clipboard().text().split("\n")
    assert len(lines) == 3
    assert lines[0].split("\t")[0] == "05-3"
    assert len(lines[0].split("\t")) == len(TABLE_COLUMNS)

    # 无 ToDesk 行：不写空串覆盖已有剪贴板
    _select_cells(page, [(2, 0)])
    qapp.clipboard().setText("KEEP_ME")
    page._copy_selected_text("todesk")
    assert qapp.clipboard().text() == "KEEP_ME"

    # cells 口径与既有 Ctrl+C 一致
    page._copy_selected_text("cells")
    assert qapp.clipboard().text() != "KEEP_ME"
    assert col_of["name"] == 0


def test_export_selected_xlsx(page, tmp_path, monkeypatch):
    from openpyxl import load_workbook
    from PySide6.QtWidgets import QFileDialog

    _select_cells(page, [(2, 0), (0, 0)])  # 行 0 和行 2（选中顺序按行号）
    out = tmp_path / "picked"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "")))
    page._export_selected()
    path = str(out) + ".xlsx"  # 自动补扩展名
    assert os.path.isfile(path)
    ws = load_workbook(path).worksheets[0]
    names = [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)]
    assert names == ["05-3", "99"]  # 只含选中行，按页面顺序，不是全量 4 行
    assert ws.cell(2, 1).data_type == "s"
    assert ws.cell(2, 1).number_format == "@"


def test_batch_todesk_filter_limit_and_dispatch(page, monkeypatch):
    import windows.management.table_page as tp

    started = []

    class _FakeTodeskWorker:
        def __init__(self, dev, name, turn_on):
            self.device_code = dev
            self.name = name
            self.sent_ok = _Sig()
            self.confirmed = _Sig()
            self.unconfirmed = _Sig()
            self.error = _Sig()
            self.finished = _Sig()

        def isRunning(self):
            return False

        def requestInterruption(self):
            pass

        def start(self):
            started.append(self)

    infos = []
    monkeypatch.setattr(tp, "TodeskToggleWorker", _FakeTodeskWorker)
    monkeypatch.setattr(tp, "show_info_bar",
                        lambda msg, level="info", **kw: infos.append((msg, level)))

    class _YesBox:
        def __init__(self, *a, **k):
            self.yesButton = type("B", (), {"setText": lambda s, t: None})()
            self.cancelButton = type("B", (), {"setText": lambda s, t: None})()

        def exec(self):
            return 1

    monkeypatch.setattr(tp, "MessageBox", _YesBox)

    # 只有 1、2、3、4 行里第 3 行（index 2）缺 todesk_id → 选中 3 行仅 2 台可下发
    _select_cells(page, [(0, 0), (2, 0), (3, 0)])
    assert len(page._selected_todesk_targets()) == 2  # DEV01、DEV04（去重/过滤）
    page._batch_open_todesk()
    assert sorted(w.device_code for w in started) == ["DEV01", "DEV04"]
    # 单台 quiet=True 不刷 10 条提示，只有 1 条批量汇总提示
    infos.clear()
    started[0].sent_ok.emit()
    assert infos == []  # quiet 单台受理提示被抑制
    page._todesk_ctx_map.clear()
    assert infos == []

    # 超上限拒绝（造 12 行可下发数据）
    started.clear()
    big = [dict(_ROWS[0], id=100 + i, code=f"D{i}", todesk_id=f"900{i}")
           for i in range(12)]
    _load_rows(page, big, total=12)
    page._table.selectAll()
    assert not page._btn_batch_todesk.isHidden()
    page._batch_open_todesk()
    assert started == []  # 超上限未下发
    assert any("分批" in m for m, _lv in infos)

    # 无可下发设备时按钮禁用
    _load_rows(page, [dict(_ROWS[2])], total=1)  # 只有 id 13 无 todesk
    _select_cells(page, [(0, 0)])
    assert not page._btn_batch_todesk.isEnabled()


def test_batch_todesk_summary_bar_single_info(page, monkeypatch):
    import windows.management.table_page as tp

    infos = []

    class _FakeTodeskWorker:
        def __init__(self, dev, name, turn_on):
            self.device_code = dev
            self.sent_ok, self.confirmed = _Sig(), _Sig()
            self.unconfirmed, self.error, self.finished = _Sig(), _Sig(), _Sig()

        def isRunning(self):
            return False

        def requestInterruption(self):
            pass

        def start(self):
            pass

    class _YesBox:
        def __init__(self, *a, **k):
            self.yesButton = type("B", (), {"setText": lambda s, t: None})()
            self.cancelButton = type("B", (), {"setText": lambda s, t: None})()

        def exec(self):
            return 1

    monkeypatch.setattr(tp, "TodeskToggleWorker", _FakeTodeskWorker)
    monkeypatch.setattr(tp, "MessageBox", _YesBox)
    monkeypatch.setattr(tp, "show_info_bar",
                        lambda msg, level="info", **kw: infos.append(msg))
    _select_cells(page, [(0, 0), (1, 0), (2, 0)])
    page._batch_open_todesk()
    assert len(infos) == 1 and "2 台" in infos[0]


def test_right_click_selection_rules(page, monkeypatch):
    from PySide6.QtCore import QPoint

    batch_sizes, row_menus = [], []
    orig_build_batch = page._build_batch_menu
    orig_build_row = page._build_row_menu
    monkeypatch.setattr(page, "_build_batch_menu",
                        lambda n: (batch_sizes.append(n), orig_build_batch(n))[1])
    monkeypatch.setattr(page, "_build_row_menu",
                        lambda r, c=None: (row_menus.append((r, c)), orig_build_row(r, c))[1])

    # 替换 exec_ 为非阻塞（真实 RoundMenu 本身非阻塞，避免测试留下弹层）
    from qfluentwidgets import RoundMenu
    monkeypatch.setattr(RoundMenu, "exec_", lambda self, *a, **k: None)
    monkeypatch.setattr(RoundMenu, "exec", lambda self, *a, **k: None)

    _select_cells(page, [(0, 0), (1, 0)])
    page._table.resize(900, 400)
    pos = page._table.visualRect(page._table.model().index(1, 0)).center()
    page._show_copy_menu(QPoint(pos))
    assert page._selected_row_indices() == [0, 1], "右键在选区内不得塌缩多选"
    assert batch_sizes == [2] and row_menus == []

    pos2 = page._table.visualRect(page._table.model().index(3, 0)).center()
    page._show_copy_menu(QPoint(pos2))
    assert page._selected_row_indices() == [3]
    assert row_menus == [(3, "name")]  # 右键命中第 0 列 name，按原「点哪列出哪项」规则传 name

    # 批量菜单动作文本（真实 RoundMenu）
    texts = [a.text() for a in orig_build_batch(2).actions()]
    assert any("已选 2 条记录" in t for t in texts)
    assert any("导出选中为 Excel（2 条）" in t for t in texts)
    assert "复制球桌号" in texts and "全选本页" in texts
    assert "取消选择" in texts and "修改 SNK 标识" not in texts, (
        "多选批量菜单不得混入只对单行生效的修改入口")
