# -*- coding: utf-8 -*-
"""设备状态页收集入口回归（P0-2）

锁定：文件面板有显式「收集到上传区」按钮且随选中态启停；上传清单/打包上传
的空态提示指向真实存在的入口（不再提示不存在的「精度/问题收集文件」按钮）；
显式收集复用 CollectFilesWorker 链路，且不冒领台账提交 id。
"""
import os
import shutil
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget

import windows.management.device_page as dp
from windows.management.device_page import DevicePage, FileListPanel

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
                     "autowork_collect_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _wait(cond, timeout_ms=4000):
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(20)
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


class _PanelHost(QWidget):
    """FileListPanel 的最小宿主：只记录 collect_entries 调用"""

    def __init__(self):
        super().__init__()
        self.collected = []

    def collect_entries(self, row, names):
        self.collected.append((dict(row), list(names)))


def test_file_panel_has_visible_collect_button(qapp):
    host = _PanelHost()
    panel = FileListPanel(host)
    try:
        assert panel._btn_collect.text() == "收集到上传区"
        assert panel._btn_collect.isEnabled() is False
        panel._row = {"device_code": "c1",
                      "accuracy_files": ["20260724_225031kd-1.jpg"]}
        panel._fields = ["accuracy_files"]
        panel._title = "精度"
        panel._reload_entries()
        panel._list.selectRow(0)
        assert panel._btn_collect.isEnabled() is True
        panel._on_collect_btn()
        assert host.collected == [
            ({"device_code": "c1",
              "accuracy_files": ["20260724_225031kd-1.jpg"]},
             ["20260724_225031kd-1.jpg"])]
    finally:
        panel.close()
        panel.deleteLater()
        host.deleteLater()
        qapp.processEvents()


def test_empty_upload_messages_point_to_real_entry(qapp, workdir, monkeypatch):
    """空态提示必须指向界面上真实存在的入口，不能再说「精度/问题收集文件」"""
    shown = []
    monkeypatch.setattr(dp, "show_info_bar",
                        lambda *a, **k: shown.append(a[0]))

    class _Stub:
        def _upload_root(self):
            return os.path.join(workdir, "upload")

        def _info_raise(self):
            return 0

    stub = _Stub()
    os.makedirs(os.path.join(workdir, "upload"), exist_ok=True)
    DevicePage._show_upload_list(stub)
    DevicePage._on_package_upload(stub)
    assert len(shown) == 2
    for msg in shown:
        assert "收集到上传区" in msg
        assert "精度/问题收集文件" not in msg


def test_explicit_collect_copies_selected_files(qapp, workdir, monkeypatch):
    videos_dir = os.path.join(workdir, "videos")
    dev_dir = os.path.join(videos_dir, "D1")
    os.makedirs(dev_dir)
    base = "20260724_225031"
    for ext in (".mp4", ".log"):
        with open(os.path.join(dev_dir, base + ext), "w") as fh:
            fh.write("x")
    bars = []
    monkeypatch.setattr(dp, "_load_settings",
                        lambda: {"videos_dir": videos_dir})
    monkeypatch.setattr(dp, "resolve_device_dir",
                        lambda vd, cands: ("D1", "", "exact"))
    monkeypatch.setattr(dp, "show_info_bar",
                        lambda *a, **k: bars.append(a[0]))

    class _Stub(DevicePage):
        def __init__(self):
            self._collect_workers = []
            self.done = []

        def _info_raise(self):
            return 0

        def _on_collect_done(self, dev, n, miss, worker, sub_id=None):
            self.done.append((dev, n, miss, sub_id))
            if worker in self._collect_workers:
                self._collect_workers.remove(worker)

    stub = _Stub()
    stub.collect_entries({"table_id": "T1", "device_code": "D1"},
                         [base + "kd-1.jpg"])
    assert _wait(lambda: bool(stub.done))
    dev, copied, missing, sub_id = stub.done[0]
    assert dev == "D1"
    assert copied == 2
    assert missing == []
    # 显式收集不关联台账提交，不能拿上一条提交 id 去回填
    assert sub_id is None
    upload = os.path.join(videos_dir, "upload", "D1")
    assert os.path.isfile(os.path.join(upload, base + ".mp4"))
    assert os.path.isfile(os.path.join(upload, base + ".log"))
    assert any("收集中" == a for a in bars) or bars


def test_auto_collect_still_passes_submission_id(qapp, monkeypatch):
    calls = []
    monkeypatch.setattr(
        DevicePage, "_collect_bases",
        lambda self, row, bases, sub_id=None:
        calls.append((sorted(b for b in bases if b), sub_id)))

    class _Stub(DevicePage):
        _last_submission_id = 42

    DevicePage._auto_collect(
        _Stub(), {"accuracy_files": ["20260724_225031kd-1.jpg"]},
        "accuracy_files")
    assert calls == [(["20260724_225031"], 42)]
