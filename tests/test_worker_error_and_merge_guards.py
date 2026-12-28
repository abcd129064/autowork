# -*- coding: utf-8 -*-
"""Worker 错误信号接入、样式共享委托与合并回写单飞守卫回归。"""
import ast
import inspect
import sys
import textwrap
import threading
import types

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QListWidget

import database.table_db as table_db


@pytest.fixture(scope="module")
def qapp():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def _connected_signals(fn):
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    conns = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "connect":
            v = n.func.value
            if isinstance(v, ast.Attribute):
                conns.add(v.attr)
    return conns


def test_table_page_meta_workers_connect_error_signal():
    from windows.management.table_page import TablePage

    assert "error" in _connected_signals(TablePage.__init__)
    assert "error" in _connected_signals(TablePage._on_query_finished)


def test_error_handlers_update_labels_without_db(qapp):
    from types import SimpleNamespace
    from windows.management.table_page import TablePage
    from windows.management.install_page import InstallPage

    lbl = QLabel(text="旧时间")
    stub = SimpleNamespace(_lbl_time=lbl)
    TablePage._on_meta_error(stub, "db locked")
    assert lbl.text() == "库状态查询失败"
    TablePage._on_time_meta_error(stub, "db locked")
    assert lbl.text() == "数据时间获取失败"

    lbl2 = QLabel(text="旧时间")
    stub2 = SimpleNamespace(_lbl_time=lbl2)
    InstallPage._on_meta_time_error(stub2, "timeout")
    assert lbl2.text() == "数据时间获取失败"
    InstallPage._on_options_error(SimpleNamespace(), "timeout")


def test_shared_candidate_list_style_matches_aftersale_delegate(qapp):
    from windows.hub_widgets import style_candidate_list
    from windows.aftersale.common import _style_cand_list

    w1 = QListWidget()
    w2 = QListWidget()
    try:
        style_candidate_list(w1)
        _style_cand_list(w2)
        assert w1.styleSheet() and w1.styleSheet() == w2.styleSheet()
    finally:
        w1.deleteLater()
        w2.deleteLater()


def test_trigger_merge_back_single_flight(monkeypatch, tmp_path):
    import core.app_paths
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    running = []

    class _FakeWorker:
        def __init__(self):
            self._running = False
            self.finished = types.SimpleNamespace(connect=lambda fn: None)

        def isRunning(self):
            return self._running

        def start(self):
            self._running = True
            running.append(self)

    fake_mod = types.ModuleType("workers.merge_back_worker")
    fake_mod.MergeBackWorker = _FakeWorker
    monkeypatch.setitem(sys.modules, "workers.merge_back_worker", fake_mod)
    monkeypatch.setattr(table_db, "_merge_back_workers", set())
    monkeypatch.setattr(table_db, "_merge_back_lock", threading.Lock())
    monkeypatch.setattr(table_db, "_trigger_merge_back", table_db._trigger_merge_back)

    table_db._trigger_merge_back()
    table_db._trigger_merge_back()
    assert len(running) == 1, "已有合并 worker 在跑时不得重复拉起"

    running[0]._running = False
    table_db._trigger_merge_back()
    assert len(running) == 2, "上一轮结束后允许再次触发合并"
