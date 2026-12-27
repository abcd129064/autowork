# -*- coding: utf-8 -*-
"""通用 DBWorker 正名与旧路径兼容契约（离线、不碰真实 DB）。"""
import inspect
import sys
import time

import pytest
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

_qapp_ref = None


@pytest.fixture(scope="module")
def qapp():
    # 建 QApplication 保证后续 GUI 用例可实例化
    global _qapp_ref
    _qapp_ref = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp_ref


def test_canonical_legacy_and_worklog_aliases_are_same_class_and_set():
    from workers.db_worker import DBWorker, _running as canonical_running
    from workers.aftersale_worker import AftersaleDBWorker, _running as legacy_running
    from workers.worklog_worker import WorklogDBWorker

    assert AftersaleDBWorker is DBWorker
    assert WorklogDBWorker is DBWorker
    assert legacy_running is canonical_running


def test_legacy_alias_keeps_run_source_checkpoint_contract():
    # 旧测试用 getsource 检查源码，别名需指向同一函数
    from workers.aftersale_worker import AftersaleDBWorker

    src = inspect.getsource(AftersaleDBWorker.run)
    pre, sep, rest = src.partition("self.func(")
    assert sep, "run() 结构变化：找不到 func 调用点"
    assert "isInterruptionRequested" in pre
    assert "isInterruptionRequested" in rest


def test_canonical_worker_releases_from_shared_running_set(qapp):
    from workers.db_worker import DBWorker, _running

    results = []
    worker = DBWorker(lambda: "ok")
    assert worker in _running, "实例化后必须进入保活集合"
    worker.result_ready.connect(results.append)
    worker.start()
    try:
        assert worker.wait(5000), "worker 未在 5s 内退出"
        # 队列回主线程回收，处理事件直到释放完成
        deadline = time.monotonic() + 2.0
        while worker in _running and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)
        QCoreApplication.processEvents()
        assert worker not in _running, "线程结束后未从共享 _running 集合释放"
        assert results == ["ok"]
    finally:
        _running.discard(worker)
