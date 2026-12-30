# -*- coding: utf-8 -*-
"""球桌管理排序回归：查询层 ORDER BY、派生列排序与表头交互。

覆盖：
- 直列排序 ASC/DESC、并列补 id DESC、跨页顺序一致、非法字段回退 id DESC；
- 派生列 todesk_id / sunflower_id 全局排序；
- 表头点击同列翻转/换列升序/回第一页/更新箭头，操作列不触发排序；
- frps 实时列按全量排序后本地分页；
- 页面查询与导出把排序参数透传。
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
from database import schema

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


_ROWS = (
    ("B02", "乙", "空闲", "向日葵：111 111 111", "SNK1", "C1", "200050"),
    ("A01", "甲", "运行中", "", "SNK2", "C2", "200070"),
    ("C03", "甲", "下线", "我的识别码:333333333", "SNK3", "C3", ""),
    ("D04", "丁", "空闲", "向日葵识别码:222 222 222", "SNK4", "C4", "200060"),
)


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(table_db, "_fts_available", False)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    conn = sqlite3.connect(path)
    conn.executescript(schema.to_sqlite_ddl("billiard_tables"))
    conn.executescript(schema.to_sqlite_ddl("xqzg_status"))
    conn.commit()
    for r in _ROWS:
        conn.execute(
            "INSERT INTO billiard_tables (name, roomName, onlineStatusName, "
            "remark, snk_code, code, deviceVersion, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, '0')", r)
    conn.commit()
    conn.close()
    yield path
    table_db.close()


def _names(rows):
    return [r["name"] for r in rows]


def test_count_and_page_share_snapshot(db):
    conn = table_db._get_conn()
    statements = []

    # 模拟同步在独立计数后更新球桌，首行和总数应属于同一批数据。
    def insert_before_page(sql):
        if sql.startswith("SELECT") and "FROM billiard_tables" in sql:
            statements.append(sql)
            if len(statements) == 2:
                conn.execute("INSERT INTO billiard_tables (name) VALUES ('288-12')")

    conn.set_trace_callback(insert_before_page)
    try:
        total, rows = table_db.query_page(1, 2)
    finally:
        conn.set_trace_callback(None)
    assert (total, rows[0]["name"]) in {(4, "D04"), (5, "288-12")}
    assert len(statements) == 1
    assert table_db.query_page(4, 2) == (4, [])


def test_query_page_sort_direct_columns_asc_desc_and_tiebreak(db):
    # 默认顺序保持既有 id DESC
    assert _names(table_db.query_page(1, 50)[1]) == ["D04", "C03", "A01", "B02"]
    assert _names(table_db.query_page(1, 50, desc=True)[1]) == [
        "D04", "C03", "A01", "B02"]
    assert _names(table_db.query_page(1, 50, order_by="name")[1]) == [
        "A01", "B02", "C03", "D04"]
    assert _names(table_db.query_page(
        1, 50, order_by="name", desc=True)[1]) == [
        "D04", "C03", "B02", "A01"]
    # 并列值恒补 id DESC：roomName=甲 的 C03(id3) 排在 A01(id2) 前
    room_order = _names(table_db.query_page(1, 50, order_by="roomName")[1])
    assert room_order.index("C03") < room_order.index("A01")
    # 版本号按字符串排序：空串最前
    ver_order = _names(table_db.query_page(1, 50, order_by="deviceVersion")[1])
    assert ver_order[0] == "C03"
    assert ver_order[1:] == ["B02", "D04", "A01"]
    # 跨页顺序全局连续
    p1 = _names(table_db.query_page(1, 2, order_by="name")[1])
    p2 = _names(table_db.query_page(2, 2, order_by="name")[1])
    assert p1 == ["A01", "B02"] and p2 == ["C03", "D04"]
    d1 = _names(table_db.query_page(1, 2, order_by="name", desc=True)[1])
    d2 = _names(table_db.query_page(2, 2, order_by="name", desc=True)[1])
    assert d1 == ["D04", "C03"] and d2 == ["B02", "A01"]


def test_query_page_sort_rejects_unknown_column(db):
    for bad in ("name; DROP TABLE billiard_tables", "frps_online", "不存在"):
        total, rows = table_db.query_page(1, 50, order_by=bad)
        assert total == 4
        assert _names(rows) == ["D04", "C03", "A01", "B02"]


def test_query_page_sort_todesk_and_sunflower_across_pages(db, monkeypatch):
    def _cache(_conn):
        return {
            "C1": {"todesk_id": "999000111", "todesk_status": "",
                   "todesk_action": ""},
            "C2": {"todesk_id": "111000111", "todesk_status": "",
                   "todesk_action": ""},
            "C3": {"todesk_id": "", "todesk_status": "",
                   "todesk_action": ""},
            "C4": {"todesk_id": "222000222", "todesk_status": "",
                   "todesk_action": ""},
        }

    monkeypatch.setattr(table_db, "_get_todesk_cache", _cache)
    # ToDesk 号升序：空值最前，其余按字符串升序
    total, rows = table_db.query_page(1, 2, order_by="todesk_id")
    assert total == 4 and _names(rows) == ["C03", "A01"]
    assert rows[0]["todesk_id"] == "" and rows[1]["todesk_id"] == "111000111"
    _, rows2 = table_db.query_page(2, 2, order_by="todesk_id")
    assert _names(rows2) == ["D04", "B02"]
    _, rows_desc = table_db.query_page(1, 50, order_by="todesk_id", desc=True)
    assert _names(rows_desc) == ["B02", "D04", "A01", "C03"]
    # unpaged 全量通道同样按派生键排序
    _, all_rows = table_db.query_page(
        1, 0, order_by="todesk_id", unpaged=True)
    assert _names(all_rows) == ["C03", "A01", "D04", "B02"]

    # 向日葵号解析 remark 后排序
    _, sun = table_db.query_page(1, 50, order_by="sunflower_id")
    assert _names(sun) == ["A01", "B02", "D04", "C03"]
    assert sun[0]["sunflower_id"] == "" and sun[1]["sunflower_id"] == "111111111"
    _, sun_desc = table_db.query_page(
        1, 50, order_by="sunflower_id", desc=True)
    assert _names(sun_desc) == ["C03", "D04", "B02", "A01"]


def test_query_tables_worker_frps_sort_paginates(monkeypatch):
    import core.frps_admin as fa
    import windows.management.common as mgmt

    rows = [
        {"name": "A", "snk_code": "s1"},
        {"name": "B", "snk_code": "s2"},
        {"name": "C", "snk_code": "s3"},
        {"name": "D", "snk_code": "s4"},
        {"name": "E", "snk_code": ""},
    ]
    seen = {}

    def fake_query(*args, **kwargs):
        seen.update(kwargs)
        return len(rows), list(rows)

    monkeypatch.setattr(mgmt.table_db, "query_page", fake_query)
    monkeypatch.setattr(
        mgmt.table_db, "get_submission_stats",
        lambda days=30: {"by_table": {}, "by_device": {}})

    class _Client:
        def online(self, snk):
            return {"s1": "offline", "s2": "online",
                    "s3": None, "s4": "unregistered"}.get(snk)

    monkeypatch.setattr(fa, "get_frps_client", lambda: _Client())

    def _run(page_no, desc=False):
        return mgmt._query_tables_page_with_stats(
            page_no, 2, "", 30, True, True, True,
            order_by="frps_online", desc=desc)

    total, p1, _hf = _run(1)
    assert total == 5 and _names(p1) == ["B", "A"]
    assert seen.get("unpaged") is True
    assert _names(_run(2)[1]) == ["D", "C"]
    assert _names(_run(3)[1]) == ["E"]
    # 降序：同 rank（C/E 均无感知）保持稳定原序
    assert _names(_run(1, desc=True)[1]) == ["C", "E"]
    assert _names(_run(2, desc=True)[1]) == ["D", "A"]
    assert _names(_run(3, desc=True)[1]) == ["B"]


def test_table_page_header_click_sort_ui_and_worker_kwargs(
        qapp, tmp_path, monkeypatch):
    import windows.management.common as mgmt
    import windows.management.table_page as tp

    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(app_dir))
    fas.invalidate_cache()

    class _Sig:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

    workers = []

    class _StubWorker:
        def __init__(self, func, *args, **kwargs):
            self.func = func
            self.args = args
            self.kwargs = kwargs
            self.result_ready = _Sig()
            self.error = _Sig()
            workers.append(self)

        def start(self):
            pass

        def isRunning(self):
            return False

        def requestInterruption(self):
            pass

        def disconnect(self, receiver):
            pass

    class _Frps:
        def __init__(self):
            self.proxies_changed = _Sig()

        def start(self):
            pass

        def online(self, snk):
            return None

    monkeypatch.setattr(tp, "_DBQueryWorker", _StubWorker)
    monkeypatch.setattr(tp, "get_frps_client", lambda: _Frps())
    monkeypatch.setattr(table_db, "get_meta", lambda: ("", ""))
    monkeypatch.setattr(
        table_db, "get_submission_stats",
        lambda days=30: {"by_table": {}, "by_device": {}})

    page = tp.TablePage()
    try:
        assert isinstance(page._table, mgmt._SortableTableWidget)
        assert page._sort_key == "" and page._sort_desc is False

        def _queries():
            return [w for w in workers
                    if getattr(w.func, "__name__", "")
                    == "_query_tables_page_with_stats"]

        q0 = _queries()[-1]
        assert q0.kwargs.get("order_by") == ""
        assert q0.kwargs.get("desc") is False

        keys = [k for k, _t, _w in tp.TABLE_COLUMNS]
        header = page._table.horizontalHeader()
        idx_room = keys.index("roomName")
        page._page_no = 4
        header.sectionClicked.emit(idx_room)
        assert page._sort_key == "roomName" and page._sort_desc is False
        assert page._page_no == 1
        assert header.isSortIndicatorShown()
        assert header.sortIndicatorSection() == idx_room
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        q = _queries()[-1]
        assert q.kwargs.get("order_by") == "roomName"
        assert q.kwargs.get("desc") is False and q.args[0] == 1

        page._page_no = 3
        header.sectionClicked.emit(idx_room)
        assert page._sort_key == "roomName" and page._sort_desc is True
        assert page._page_no == 1
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        assert _queries()[-1].kwargs.get("desc") is True

        # 第三次点同列：还原默认排序（清 key、藏箭头、回第一页、按默认序重查）
        page._page_no = 5
        header.sectionClicked.emit(idx_room)
        assert page._sort_key == "" and page._sort_desc is False
        assert page._page_no == 1
        assert not header.isSortIndicatorShown(), "还原后不应再显示排序箭头"
        q = _queries()[-1]
        assert q.kwargs.get("order_by") == "" and q.kwargs.get("desc") is False
        assert q.args[0] == 1
        # 还原后再点同列重新从升序开始（三态闭环，不是卡在还原态）
        header.sectionClicked.emit(idx_room)
        assert page._sort_key == "roomName" and page._sort_desc is False
        assert header.isSortIndicatorShown()
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder

        idx_name = keys.index("name")
        header.sectionClicked.emit(idx_name)
        assert page._sort_key == "name" and page._sort_desc is False
        assert header.sortIndicatorSection() == idx_name
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder

        header.sectionClicked.emit(keys.index("todesk_id"))
        assert page._sort_key == "todesk_id"
        assert _queries()[-1].kwargs.get("order_by") == "todesk_id"
        header.sectionClicked.emit(keys.index("frps_online"))
        assert page._sort_key == "frps_online"
        assert _queries()[-1].kwargs.get("order_by") == "frps_online"

        before = len(_queries())
        header.sectionClicked.emit(len(tp.TABLE_COLUMNS))
        assert len(_queries()) == before
        assert page._sort_key == "frps_online"
    finally:
        page._search_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
        fas.invalidate_cache()


def test_restore_returns_true_default_row_order(db, qapp):
    """还原不只是清标志位：球桌列表真实行序回到默认 id DESC"""
    # 默认序（未排序）= D04, C03, A01, B02（id DESC）
    _, default_rows = table_db.query_page(1, 50, order_by="", desc=False)
    assert _names(default_rows) == ["D04", "C03", "A01", "B02"]
    # 模拟三态：name 升序 → 降序 → 还原（空 key）
    _, asc_rows = table_db.query_page(1, 50, order_by="name", desc=False)
    assert _names(asc_rows) == ["A01", "B02", "C03", "D04"]
    _, desc_rows = table_db.query_page(1, 50, order_by="name", desc=True)
    assert _names(desc_rows) == ["D04", "C03", "B02", "A01"]
    _, restored = table_db.query_page(1, 50, order_by="", desc=False)
    assert _names(restored) == _names(default_rows)
    # 设备状态页默认序：_sort_key="" 且 _sort_desc=False → ORDER BY id ASC
    assert table_db._build_order_clause("", False) == " ORDER BY id ASC"


def test_device_page_header_three_state_cycle(qapp):
    """设备状态页表头三态：升 → 降 → 还原（藏箭头）→ 再点升序；换列从升序开始"""
    import windows.management.device_page as dp
    import windows.management.common as mgmt
    from windows.management.common import DEVICE_COLUMNS

    class _Stub:
        def __init__(self, table):
            self._table = table
            self._sort_key = ""
            self._sort_desc = False
            self._page_no = 1
            self.loads = 0

        def _load_local(self):
            self.loads += 1

    table = mgmt._SortableTableWidget()
    stub = _Stub(table)
    header = table.horizontalHeader()
    try:
        col = 0  # table_id（球桌号码）
        key = DEVICE_COLUMNS[col][0]
        assert key == "table_id"
        # 第 1 次：升序
        dp.DevicePage._on_header_clicked(stub, col)
        assert (stub._sort_key, stub._sort_desc) == (key, False)
        assert header.isSortIndicatorShown()
        assert header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        # 第 2 次：降序
        stub._page_no = 4
        dp.DevicePage._on_header_clicked(stub, col)
        assert (stub._sort_key, stub._sort_desc) == (key, True)
        assert header.sortIndicatorOrder() == Qt.SortOrder.DescendingOrder
        assert stub._page_no == 1
        # 第 3 次：还原
        stub._page_no = 3
        dp.DevicePage._on_header_clicked(stub, col)
        assert (stub._sort_key, stub._sort_desc) == ("", False)
        assert not header.isSortIndicatorShown()
        assert stub._page_no == 1 and stub.loads == 3
        # 第 4 次：重新升序
        dp.DevicePage._on_header_clicked(stub, col)
        assert (stub._sort_key, stub._sort_desc) == (key, False)
        assert header.isSortIndicatorShown()
        # 换列从升序开始（不继承降序）
        dp.DevicePage._on_header_clicked(stub, col)  # 降序
        other = 1
        dp.DevicePage._on_header_clicked(stub, other)
        assert (stub._sort_key, stub._sort_desc) == (DEVICE_COLUMNS[other][0], False)
        # 越界列安全返回（如操作列索引越界）
        before = stub.loads
        dp.DevicePage._on_header_clicked(stub, len(DEVICE_COLUMNS))
        assert stub.loads == before
    finally:
        table.close()
        table.deleteLater()
        qapp.processEvents()
