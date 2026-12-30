# -*- coding: utf-8 -*-
"""球桌管理多选批量操作与底部计数联动测试。覆盖三态文案、选区同步、重查清空、复制、导出选中、批量 ToDesk 队列与右键选区规则。"""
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


def test_sync_keeps_latest_filtered_total(page, monkeypatch):
    monkeypatch.setattr(page, "_sync_xqzg_live", lambda: None)
    page._on_save_finished(1584)
    earlier = page._query_worker
    page._on_save_finished(1585)
    latest = page._query_worker
    interim = page._lbl_info.text()

    # 上一轮查询已结束，排队的结果在第二轮同步完成后才送达。
    latest.result_ready.emit((1525, [dict(_ROWS[0], name="288-12")], {}))
    earlier.result_ready.emit((1524, list(_ROWS), {}))
    assert page._total == 1525
    assert page._lbl_info.text() == "共 1525 条"
    assert page._table.rowCount() == 1
    assert "1585" not in interim


def _load_rows(p, rows, total=None, keyword=""):
    p._total = len(rows) if total is None else total
    p._populate(rows, {"by_table": {}, "by_device": {}})
    p._update_pager(keyword)


def _select_cells(p, coords):
    """模拟鼠标多选格子，注意别调 setCurrentCell，那玩意儿会清空选区"""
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
    # 只选 1 行时底部计数同步已选，但批量条不显示
    _select_cells(page, [(0, 0), (0, 1)])
    assert page._lbl_info.text() == "共 50 条（已选 1 条）"
    assert page._batch_bar.isHidden()
    assert page._batch_chk_all.checkState() == Qt.CheckState.PartiallyChecked
    assert page._batch_lbl.text() == "已选 1 条"
    # 增到第 2 行后批量条浮出，文字与底部计数同步
    _select_cells(page, [(0, 0), (0, 1), (1, 0)])
    assert page._lbl_info.text() == "共 50 条（已选 2 条）"
    assert not page._batch_bar.isHidden()
    assert page._batch_lbl.text() == "已选 2 条"
    page._table.selectAll()
    assert page._lbl_info.text() == "共 50 条（本页全选 4 条）"
    assert not page._batch_bar.isHidden()
    assert page._batch_chk_all.checkState() == Qt.CheckState.Checked
    page._table.clearSelection()
    assert page._lbl_info.text() == "共 50 条"
    assert page._batch_bar.isHidden()
    assert page._batch_chk_all.checkState() == Qt.CheckState.Unchecked


def test_batch_bar_pure_float_overlay(qapp, page):
    """批量条不进布局、纯浮在表格上方；出现/消失不改变表格几何与视口高度。"""
    page.resize(1200, 780)
    page.show()
    qapp.processEvents()
    assert page._batch_bar.parentWidget() is page
    assert page.layout().indexOf(page._batch_bar) == -1
    tbl_geo0 = page._table.geometry()
    vp_h0 = page._table.viewport().height()

    # 单选不弹，表格高度和视口高度纹丝不动
    _select_cells(page, [(0, 0)])
    assert page._batch_bar.isHidden()
    assert page._table.geometry() == tbl_geo0

    # 多选浮出，四周不挤占布局，卡片居中在表格内靠下位置
    _select_cells(page, [(0, 0), (1, 0), (2, 0)])
    assert page._batch_bar.isVisible()
    bar = page._batch_bar
    tbl = page._table
    assert tbl.geometry() == tbl_geo0
    assert tbl.viewport().height() == vp_h0
    assert bar.x() >= tbl.x() and bar.x() + bar.width() <= tbl.x() + tbl.width()
    assert bar.y() > tbl.y() and bar.y() + bar.height() <= tbl.y() + tbl.height()
    left_gap = bar.x() - tbl.x()
    right_gap = (tbl.x() + tbl.width()) - (bar.x() + bar.width())
    assert abs(left_gap - right_gap) <= 1

    page._clear_selection()
    qapp.processEvents()
    assert page._batch_bar.isHidden()
    assert tbl.geometry() == tbl_geo0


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
    # 选行 0、1、3，它们三个的 ToDesk 号有重复，第 3 行 SNK 为空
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


def _patch_todesk_fake(page, monkeypatch, confirm=True):
    """挂起真实线程与弹窗：记录启动顺序、确认框文案、InfoBar（同 key 覆盖语义）"""
    import windows.management.table_page as tp

    state = {"started": [], "boxes": [], "infos": [], "info_keys": {},
             "confirm": confirm}

    class _FakeTodeskWorker:
        def __init__(self, dev, name, turn_on):
            self.device_code = dev
            self.name = name
            self._running = False
            self.sent_ok, self.confirmed = _Sig(), _Sig()
            self.unconfirmed, self.error, self.finished = _Sig(), _Sig(), _Sig()

        def isRunning(self):
            return self._running

        def requestInterruption(self):
            pass

        def start(self):
            self._running = True
            state["started"].append(self)

        def finish(self):
            self._running = False
            self.finished.emit()

        def deleteLater(self):
            pass

    class _Btn:
        def __init__(self, box, attr):
            self._box, self._attr = box, attr

        def setText(self, t):
            setattr(self._box, self._attr, t)

    class _Box:
        def __init__(self, title, text, *a, **k):
            self.title, self.text = title, text
            self.yes_text, self.cancel_text = "", ""
            self.yesButton = _Btn(self, "yes_text")
            self.cancelButton = _Btn(self, "cancel_text")
            state["boxes"].append(self)

        def exec(self):
            return 1 if state["confirm"] else 0

    def _fake_info(msg, level="info", **kw):
        state["infos"].append((msg, level))
        if kw.get("key"):
            state["info_keys"][kw["key"]] = msg

    monkeypatch.setattr(tp, "TodeskToggleWorker", _FakeTodeskWorker)
    monkeypatch.setattr(tp, "MessageBox", _Box)
    monkeypatch.setattr(tp, "show_info_bar", _fake_info)
    return state


def _many_targets_rows(n):
    """造 n 行全部可下发的测试数据（有 todesk_id + code）"""
    return [dict(_ROWS[0], id=100 + i, name=f"桌{i}", code=f"D{i}",
                 todesk_id=f"9000{i}") for i in range(n)]


def test_batch_todesk_filter_and_quiet(page, monkeypatch):
    st = _patch_todesk_fake(page, monkeypatch)
    # 选中行 0、2（无 todesk_id）、3 → 只有 2 台可下发
    _select_cells(page, [(0, 0), (2, 0), (3, 0)])
    assert len(page._selected_todesk_targets()) == 2
    page._batch_open_todesk()
    assert [w.device_code for w in st["started"]] == ["DEV01", "DEV04"]
    assert len(st["infos"]) == 1 and "2 台" in st["infos"][0][0]
    # quiet=True：单台 sent_ok 不再额外刷提示
    st["started"][0].sent_ok.emit()
    assert len(st["infos"]) == 1
    page._todesk_ctx_map.clear()
    assert len(st["infos"]) == 1


def test_batch_todesk_queue_rate_limit_and_drain(page, monkeypatch):
    """并发上限 4：先启动 4 台其余排队；worker 完成依次补位；全部按序各跑一次"""
    st = _patch_todesk_fake(page, monkeypatch)
    _load_rows(page, _many_targets_rows(10), total=10)
    page._table.selectAll()
    page._batch_open_todesk()
    assert len(st["started"]) == 4  # 只并发 4 台，不再硬拒绝
    assert len(page._todesk_queue) == 6
    assert len(page._todesk_workers) == 4
    # 汇总提示报排队进度
    bkey = f"todesk-batch:{id(page)}"
    assert "10" in st["info_keys"][bkey] and "6" in st["info_keys"][bkey]

    # 队列期间翻页/重铺表格也不影响按 device_code 下发
    _load_rows(page, list(_many_targets_rows(10)), total=10)

    # 逐个完成释放槽位，直到队列清空；每次并发在途都不超过 4
    while page._todesk_queue:
        active = list(page._todesk_workers.values())
        assert len(active) <= 4
        active[0].finish()
        assert len(page._todesk_workers) <= 4
    # 队列清空后再等剩余 worker 收尾（不应再触发新启动）
    for w in list(page._todesk_workers.values()):
        w.finish()
    devs = [w.device_code for w in st["started"]]
    assert devs == [f"D{i}" for i in range(10)], f"应按 FIFO 顺序各启动一次: {devs}"
    assert page._todesk_queue == [] and page._todesk_workers == {}
    assert "10 台指令已全部启动下发" in st["info_keys"][bkey]


def test_batch_todesk_queue_dedup_and_multi_batch(page, monkeypatch):
    """重复确认不重复排已在队列的设备；两批叠加仍受并发上限约束"""
    st = _patch_todesk_fake(page, monkeypatch)
    _load_rows(page, _many_targets_rows(8), total=8)
    page._table.selectAll()
    page._batch_open_todesk()  # 8 台：4 启动 + 4 排队
    assert len(st["started"]) == 4 and len(page._todesk_queue) == 4

    # 再选 4 台（编号 4..7，均已在队列）重复确认：不应重复入队
    _select_cells(page, [(4, 0), (5, 0), (6, 0), (7, 0)])
    page._batch_open_todesk()  # 走完整右键/按钮入口同样去重
    assert len(page._todesk_queue) == 4  # 没重复追加
    assert len(page._todesk_workers) == 4


def test_batch_todesk_no_hard_cap_large_warning_and_cancel(page, monkeypatch):
    """超过原 10 台不再拒绝；>20 台给强提示列出前 5 桌号；取消则不下发"""
    st = _patch_todesk_fake(page, monkeypatch, confirm=False)
    # 15 台：旧上限下会被硬拒绝，现在直接确认即可，且属于普通提示
    _load_rows(page, _many_targets_rows(15), total=15)
    page._table.selectAll()
    page._batch_open_todesk()
    assert len(st["boxes"]) == 1 and st["boxes"][0].yes_text == "批量打开"
    assert "【请核对】" not in st["boxes"][0].text
    assert st["started"] == []  # 取消确认未下发

    # 25 台：强提示 + 前 5 桌号 + 按钮明确台数；确认后正常排队下发
    st["confirm"] = True
    _load_rows(page, _many_targets_rows(25), total=25)
    page._table.selectAll()
    page._batch_open_todesk()
    box = st["boxes"][-1]
    assert "【请核对】" in box.text and "25 台" in box.text
    assert "桌0" in box.text and "桌4" in box.text
    assert "误全选" in box.text
    assert box.yes_text == "确认下发 25 台"
    assert len(st["started"]) == 4 and len(page._todesk_queue) == 21

    # 无可下发设备时按钮禁用
    _load_rows(page, [dict(_ROWS[2])], total=1)
    _select_cells(page, [(0, 0)])
    assert not page._btn_batch_todesk.isEnabled()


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
