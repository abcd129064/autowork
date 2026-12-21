# -*- coding: utf-8 -*-
"""统一流式工具栏回归（P2：运维管理三页工具栏改用 FlowLayout 范式）

锁定：
- `core.flow_widgets.make_flow_toolbar` 产出滚动容器 + 内容控件 + FlowLayout，
  窄宽度自动换行变高、隐藏控件不占行、高度受上限钳制；
- 球桌管理 / 安装清单 / 设备状态三页工具栏都接入该范式（不再用 QHBoxLayout
  横排把右侧按钮挤出视口），售后记录/排行页走同一入口。
"""
import os
import sqlite3
import sys
import tempfile
import uuid
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from qfluentwidgets import FlowLayout, PushButton

import core.app_paths
import core.app_settings as fas
import database.backend as backend
import database.table_db as table_db
from core.flow_widgets import FlowToolbarScrollArea, make_flow_toolbar
from database import schema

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
                     "autowork_flow_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _sig():
    class _S:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

    return _S()


def _isolate_db(monkeypatch, workdir):
    path = os.path.join(workdir, "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: workdir)
    fas.invalidate_cache()
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("billiard_tables"))
    sl.executescript(schema.to_sqlite_ddl("sync_meta"))
    sl.commit()
    sl.close()
    return path


# ==================== 1. 共享装配函数 ====================

def test_make_flow_toolbar_wraps_clamps_and_skips_hidden(qapp):
    host = QWidget()
    host.resize(1000, 400)
    root = QVBoxLayout(host)
    scroll, content, flow = make_flow_toolbar(host)
    root.addWidget(scroll)
    assert isinstance(scroll, FlowToolbarScrollArea)
    assert scroll.maximumHeight() == 132
    assert content.layout() is flow
    assert isinstance(flow, FlowLayout)
    assert flow.isTight is True

    btns = []
    for i in range(8):
        b = PushButton("按钮%d" % i, content)
        b.setFixedSize(100, 32)
        flow.addWidget(b)
        btns.append(b)
    host.show()
    qapp.processEvents()

    wide = content.heightForWidth(1000)
    narrow = content.heightForWidth(220)
    # 宽：一行 32 + 上下边距 8 = 40；窄：220-4=216 → 每行 2 个 → 4 行
    assert wide == 40
    assert narrow > wide
    # 上限 132 钳制（4 行实际 4*32+3*4+8=148）
    assert narrow >= 132
    assert scroll.heightForWidth(220) == 132

    # 隐藏控件不占行：只留 2 个可见时窄宽度回到单行
    for b in btns[2:]:
        b.hide()
    qapp.processEvents()
    assert content.heightForWidth(220) == 40

    host.close()
    host.deleteLater()
    qapp.processEvents()


# ==================== 2. 运维管理三页接入统一范式 ====================

def test_table_page_uses_flow_toolbar(qapp, workdir, monkeypatch):
    import windows.management.table_page as tp

    _isolate_db(monkeypatch, workdir)
    monkeypatch.setattr(tp.TablePage, "_load_local", lambda self: None)

    class _StubWorker:
        def __init__(self, *a, **k):
            self.result_ready = _sig()
            self.error = _sig()

        def start(self):
            pass

        def isRunning(self):
            return False

    class _Frps:
        def __init__(self):
            self.proxies_changed = _sig()

        def start(self):
            pass

        def online(self, snk):
            return None

    monkeypatch.setattr(tp, "_DBQueryWorker", _StubWorker)
    monkeypatch.setattr(tp, "get_frps_client", lambda: _Frps())
    page = tp.TablePage()
    try:
        scroll = page.findChild(FlowToolbarScrollArea)
        assert scroll is not None
        assert isinstance(scroll.widget().layout(), FlowLayout)
        assert scroll.isAncestorOf(page._search_edit)
        assert scroll.isAncestorOf(page._refresh_btn)
        assert scroll.maximumHeight() == 132
    finally:
        page._search_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
        table_db.close()


def test_install_page_uses_flow_toolbar(qapp, workdir, monkeypatch):
    import windows.management.install_page as ip

    _isolate_db(monkeypatch, workdir)
    monkeypatch.setattr(ip.InstallPage, "_load_local", lambda self: None)
    monkeypatch.setattr(ip.InstallPage, "_refresh_options_async",
                        lambda self: None)
    page = ip.InstallPage()
    try:
        scroll = page.findChild(FlowToolbarScrollArea)
        assert scroll is not None
        assert isinstance(scroll.widget().layout(), FlowLayout)
        assert scroll.isAncestorOf(page._search_edit)
        assert scroll.isAncestorOf(page._btn_export)
        assert scroll.maximumHeight() == 132
    finally:
        page._search_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
        table_db.close()


def test_device_page_uses_flow_toolbar(qapp, workdir, monkeypatch):
    import windows.management.device_page as dp

    _isolate_db(monkeypatch, workdir)
    monkeypatch.setattr(dp.DevicePage, "_load_local", lambda self: None)
    monkeypatch.setattr(dp.DevicePage, "_active_source", lambda self: "xqzg")
    monkeypatch.setattr(dp.DevicePage, "_backfill_missing_dates",
                        lambda self: None)
    page = dp.DevicePage()
    page._lazy_init()
    try:
        scroll = page.findChild(FlowToolbarScrollArea)
        assert scroll is not None
        assert isinstance(scroll.widget().layout(), FlowLayout)
        # 日期选择器与步进按钮装在同一容器里，容器整体在流式布局内
        assert scroll.isAncestorOf(page._date_picker)
        assert scroll.isAncestorOf(page._btn_date_prev)
        assert scroll.isAncestorOf(page._search_edit)
        assert scroll.isAncestorOf(page._sync_btn)
        assert page._date_picker.parent() is page._btn_date_prev.parent()
        assert scroll.maximumHeight() == 132
    finally:
        page._search_timer.stop()
        page._hourly_timer.stop()
        page.close()
        page.deleteLater()
        qapp.processEvents()
        table_db.close()
