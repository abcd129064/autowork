# -*- coding: utf-8 -*-
"""球房管理页离线回归测试。聚合去重、筛选排序分页、导出 round-trip、同步信号与双宿主注册契约。"""
import ast
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog

from windows.management.room_page import RoomPage, aggregate_rooms, filter_rooms
import windows.management.room_page as room_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_TABLE_ROWS = [
    {"id": 1, "roomId": 20, "roomCode": "20号", "roomName": "乙球房",
     "roomAddress": "成都市B街", "roomCity": "四川", "sales": "张三",
     "createTime": "2026-12-01 10:00:00"},
    {"id": 2, "roomId": 20, "roomCode": "20号", "roomName": "乙球房",
     "roomAddress": "成都市B街", "roomCity": "四川", "sales": "张三",
     "createTime": "2026-12-20 10:00:00"},
    {"id": 3, "roomId": 2, "roomCode": "2号", "roomName": "甲球房",
     "roomAddress": "北京市A路", "roomCity": "北京", "sales": "李四",
     "createTime": "2026-12-05 10:00:00"},
    {"id": 4, "roomId": 10, "roomCode": "10号", "roomName": "丙球房",
     "roomAddress": "上海市C弄", "roomCity": "上海", "sales": "张三",
     "createTime": "2026-12-03 10:00:00"},
    # roomId 缺失时用 roomCode 兜底分组；roomName 首行为空时取同组非空值
    {"id": 5, "roomId": None, "roomCode": "5号", "roomName": "",
     "roomAddress": "杭州市D巷", "roomCity": "浙江", "sales": "", "createTime": ""},
    {"id": 6, "roomId": None, "roomCode": "5号", "roomName": "戊球房",
     "roomAddress": "", "roomCity": "浙江", "sales": "王五", "createTime": ""},
]


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *args):
        for fn in list(self.slots):
            fn(*args)


class _FakeFetchWorker:
    instances = []

    def __init__(self):
        self.result_ready = _Sig()
        self.error = _Sig()
        self.started = False
        self._running = False
        self._interrupted = False
        _FakeFetchWorker.instances.append(self)

    def start(self):
        self.started = True
        self._running = True

    def isRunning(self):
        return self._running

    def isInterruptionRequested(self):
        return self._interrupted

    def requestInterruption(self):
        self._interrupted = True
        self._running = False

    def disconnect(self, *args):
        pass


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def _reset_cache(monkeypatch):
    monkeypatch.setitem(room_mod._ROOM_CACHE, "rooms", [])
    monkeypatch.setitem(room_mod._ROOM_CACHE, "raw_rows", [])
    monkeypatch.setitem(room_mod._ROOM_CACHE, "synced_at", "")
    _FakeFetchWorker.instances = []


@pytest.fixture
def page(qapp, monkeypatch, tmp_path):
    import core.app_paths
    import core.app_settings as fas
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(room_mod, "TableFetchWorker", _FakeFetchWorker)
    fas.invalidate_cache()
    p = RoomPage()
    yield p
    p._search_timer.stop()
    for w in _FakeFetchWorker.instances:
        w.requestInterruption()
    p.close()
    p.deleteLater()
    qapp.processEvents()
    fas.invalidate_cache()


def test_aggregate_rooms_groups_and_natural_order():
    rooms = aggregate_rooms(_TABLE_ROWS + [None, "bad"])
    codes = [r["roomCode"] for r in rooms]
    assert codes == ["2号", "5号", "10号", "20号"], codes
    five = [r for r in rooms if r["roomCode"] == "5号"][0]
    assert five["roomName"] == "戊球房" and five["sales"] == "王五"
    assert five["roomAddress"] == "杭州市D巷"
    assert aggregate_rooms([]) == []


def test_filter_rooms_criteria():
    rooms = aggregate_rooms(_TABLE_ROWS)
    assert len(filter_rooms(rooms)) == 4
    assert [r["roomCode"] for r in filter_rooms(rooms, keyword="20号")] == ["20号"]
    assert [r["roomCode"] for r in filter_rooms(rooms, keyword="c弄")] == ["10号"]
    assert [r["roomCode"] for r in filter_rooms(rooms, city="四川")] == ["20号"]
    assert [r["roomCode"] for r in filter_rooms(rooms, sales="张三")] == ["10号", "20号"]
    assert filter_rooms(rooms, city="四川", sales="李四") == []
    assert len(filter_rooms(rooms, city="全部城市", sales="全部销售")) == 4


def test_page_lazy_sync_and_signal_contract(page):
    assert _FakeFetchWorker.instances == [], "构造页不应发网络，首次 show 才触发"
    # show 后立即触发一次同步，且 result/error 两个信号都有槽接住
    page.show()
    assert len(_FakeFetchWorker.instances) == 1
    w = page._worker
    assert w.started is True
    assert w.result_ready.slots and w.error.slots
    # 拉取中重复点同步不并发叠 worker
    page._sync_from_api()
    assert len(_FakeFetchWorker.instances) == 1
    # 完成后表格填好五列，且没有创建时间列
    w._running = False
    w.result_ready.emit(_TABLE_ROWS)
    assert page._table.rowCount() == 4
    assert page._lbl_info.text() == "共 4 个球房"
    assert page._table.columnCount() == 5
    headers = [page._table.horizontalHeaderItem(i).text() for i in range(5)]
    assert headers == ["球房号", "球房名", "地址", "地区（城市）", "销售"]
    assert page._table.item(0, 0).text() == "2号"
    assert "创建时间" not in headers


def test_page_error_keeps_old_data_and_recovers(page, monkeypatch):
    import windows.management.room_page as rm
    warns = []
    monkeypatch.setattr(rm, "show_info_bar",
                        lambda msg, level="info", **kw: warns.append((msg, level)))
    page._sync_from_api()
    w = page._worker
    assert page._worker is not None and not w.result_ready.slots == []
    w.error.emit("接口1网络连接失败")
    assert page._refresh_btn.isEnabled()
    assert "重试" in page._lbl_info.text()

    # 已有数据时出错不清空表格，改为弹警告
    page._on_fetch_done(_TABLE_ROWS)
    page._sync_from_api()
    page._worker.error.emit("网络连接失败，请检查网络")
    assert page._table.rowCount() == 4
    assert any(lv == "warning" for _m, lv in warns)


def test_page_filter_sort_pagination_and_export(page, tmp_path, monkeypatch):
    page._on_fetch_done(_TABLE_ROWS)
    page._search_edit.setText("成都")
    page._apply_filter(True)
    assert page._table.rowCount() == 1 and page._table.item(0, 0).text() == "20号"
    assert "搜索: 成都" in page._lbl_info.text()

    # 清空关键词后按城市与销售下拉过滤
    page._search_edit.setText("")
    page._city_combo.setCurrentText("四川")
    assert page._total == 1
    page._city_combo.setCurrentText("全部城市")
    page._sales_combo.setCurrentText("张三")
    assert page._total == 2

    # 球房号自然序：2号 在 10号 前，点表头一次升序、二次降序、三次还原
    page._sales_combo.setCurrentText("全部销售")
    assert [page._table.item(r, 0).text() for r in range(page._table.rowCount())] == [
        "2号", "5号", "10号", "20号"]
    page._on_header_clicked(0)
    assert page._sort_key == "roomCode" and page._sort_desc is False
    page._on_header_clicked(0)
    assert page._sort_desc is True
    assert page._table.item(0, 0).text() == "20号"
    page._on_header_clicked(0)
    assert page._sort_key == "" and not page._table.horizontalHeader().isSortIndicatorShown()

    # 分页：每页 2 行时翻页正确；再验证每页下拉本身联动
    page._page_size = 2
    page._page_no = 1
    page._render_page()
    assert page._table.rowCount() == 2 and page._lbl_page.text() == "1/2"
    page._on_next_page()
    assert page._lbl_page.text() == "2/2" and page._table.item(0, 0).text() == "10号"
    page._on_prev_page()
    assert page._lbl_page.text() == "1/2"
    page._size_combo.setCurrentText("20")
    assert page._page_size == 20 and page._table.rowCount() == 4

    # 导出 Excel round-trip：只导筛选匹配行，球房号按文本存不带公式/日期漂移
    out = str(tmp_path / "rooms")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    page._export_xlsx()
    from openpyxl import load_workbook
    wb = load_workbook(out + ".xlsx")
    ws = wb["球房数据"]
    assert [c.value for c in ws[1]] == ["球房号", "球房名", "地址", "地区（城市）", "销售"]
    assert ws.max_row == 5
    codes = [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)]
    assert codes == ["2号", "5号", "10号", "20号"]
    assert ws.cell(2, 1).number_format == "@"


def test_shared_cache_populates_new_instance(qapp, monkeypatch, tmp_path):
    import core.app_paths
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(room_mod, "TableFetchWorker", _FakeFetchWorker)
    room_mod._ROOM_CACHE["rooms"] = aggregate_rooms(_TABLE_ROWS)
    room_mod._ROOM_CACHE["synced_at"] = "2026-12-28 03:00:00"
    p2 = RoomPage()
    assert p2._table.rowCount() == 4
    assert "2026-12-28 03:00:00" in p2._lbl_time.text()
    p2.close()
    p2.deleteLater()
    qapp.processEvents()


def test_filter_menu_test_and_tuidan_defaults_and_toggles(page):
    """「筛选」下拉与球桌管理一致：默认不勾公司测试/退单设备；勾选后内存重聚合不重发请求。"""
    rows = [
        {"id": 1, "roomId": 901, "roomCode": "1号", "roomName": "真实球房",
         "roomAddress": "成都市A街", "roomCity": "四川", "sales": "张三", "status": 0},
        {"id": 2, "roomId": 901, "roomCode": "1号", "roomName": "真实球房",
         "roomAddress": "成都市A街", "roomCity": "四川", "sales": "张三", "status": 2},
        {"id": 3, "roomId": 902, "roomCode": "2号", "roomName": "纯退单球房",
         "roomAddress": "成都市B街", "roomCity": "四川", "sales": "李四", "status": 2},
        {"id": 4, "roomId": 903, "roomCode": "3号", "roomName": "公司测试",
         "roomAddress": "内部", "roomCity": "北京", "sales": "内部", "status": 0},
        {"id": 5, "roomId": 904, "roomCode": "4号", "roomName": "公司球房测试",
         "roomAddress": "内部2", "roomCity": "北京", "sales": "内部", "status": "2"},
    ]
    assert page._show_test is False and page._show_tuidan is False
    assert page._test_cb.isChecked() is False and page._tuidan_cb.isChecked() is False
    assert page._filter_btn.text() == "筛选"

    # 默认：测试球房排除；纯退单球房因唯一球桌是退单也被排掉；混合球房保留并计入非退单台
    page._on_fetch_done(rows)
    names = [page._all_rooms[i]["roomName"] for i in range(len(page._all_rooms))]
    assert names == ["真实球房"], names
    assert page._lbl_info.text() == "共 1 个球房"

    # 勾「公司测试」：内部测试球房显示出来（但 status=2 的那台仍不计入）
    page._test_cb.setChecked(True)
    assert page._show_test is True
    names = sorted(r["roomName"] for r in page._all_rooms)
    assert names == ["公司测试", "真实球房"]  # 公司球房测试 唯一台是 status='2'，仍被退单开关挡着
    assert "含测试球房" in page._lbl_info.text()

    # 再勾「退单设备」：纯退单球房与 status=2 的测试台都计入
    page._tuidan_cb.setChecked(True)
    assert page._show_tuidan is True
    names = sorted(r["roomName"] for r in page._all_rooms)
    assert names == ["公司测试", "公司球房测试", "真实球房", "纯退单球房"]
    assert "含退单设备" in page._lbl_info.text()

    # 取消勾选立即还原默认，且整个过程零网络请求
    page._test_cb.setChecked(False)
    page._tuidan_cb.setChecked(False)
    assert [r["roomName"] for r in page._all_rooms] == ["真实球房"]
    assert page._lbl_info.text() == "共 1 个球房"
    assert _FakeFetchWorker.instances == []

    # 城市/销售下拉候选随重聚合同步收缩，不留已被筛掉的脏候选
    page._test_cb.setChecked(True)
    city_opts = [page._city_combo.itemText(i) for i in range(page._city_combo.count())]
    assert "北京" in city_opts
    page._test_cb.setChecked(False)
    city_opts = [page._city_combo.itemText(i) for i in range(page._city_combo.count())]
    assert "北京" not in city_opts and "四川" in city_opts


def test_aggregate_rooms_filter_flags():
    rows = [
        {"roomId": 1, "roomCode": "1", "roomName": "公司测试", "status": 0},
        {"roomId": 2, "roomCode": "2", "roomName": "正常球房", "status": 2},
    ]
    assert len(aggregate_rooms(rows)) == 2
    assert aggregate_rooms(rows, include_test=False, include_tuidan=False) == []
    assert [r["roomCode"] for r in aggregate_rooms(rows, include_test=False)] == ["2"]
    assert [r["roomCode"] for r in aggregate_rooms(rows, include_tuidan=False)] == ["1"]


def test_dual_host_registration_and_popout_nav_icons_ast():
    # 两个宿主都注册 roomPage / 「球房管理」，且弹出 nav_icons 键集与 ManagementHub 标签完全一致
    hub_src = open(os.path.join(ROOT, "main_window", "hub_pages.py"), encoding="utf-8").read()
    win_src = open(os.path.join(ROOT, "windows", "management", "window.py"), encoding="utf-8").read()
    mw_src = open(os.path.join(ROOT, "main_window", "main_window.py"), encoding="utf-8").read()
    assert 'self.addPage(self.room_page, "球房管理"' in hub_src
    assert 'self.addSubInterface(self.room_page, FluentIcon.HOME, "球房管理")' in win_src

    tree = ast.parse(mw_src)
    nav_dict = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value == "managementHub" and isinstance(v, ast.Dict):
                    nav_dict = {kk.value for kk in v.keys if isinstance(kk, ast.Constant)}
    assert nav_dict == {"球桌管理", "球房管理", "安装清单", "设备状态", "设备健康度", "小游戏"}
