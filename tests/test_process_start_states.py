# -*- coding: utf-8 -*-
"""识别端启动状态机回归（P0-1）

锁定：点击「播放」后到程序真正起来之前必须显示「准备中（可取消）」而不是
红色「结束」；解码失败/启动失败必须复位按钮与状态并弹错误提示；暂停按钮只在
运行中可用；取消后迟到的解码回调不能污染新一轮启动状态。
"""
import os
import sys
import tempfile
import uuid
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import ComboBox, PrimaryPushButton, PushButton

from main_window.process_mixin import ProcessMixin
from main_window.ui.status_bar import update_status_preparing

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
    """独立临时目录（不用 tmp_path：Windows 0o700 目录会被沙箱 ACL 拒绝）"""
    d = os.path.join(tempfile.gettempdir(),
                     "autowork_proc_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    yield d
    try:
        os.rmdir(d)
    except OSError:
        pass


class _Host(QWidget, ProcessMixin):
    """最小宿主：只提供 ProcessMixin 需要的控件与回调落点，不构造主窗口"""

    def __init__(self, exe_dir):
        super().__init__()
        self.exe_dir = exe_dir
        self.ui = SimpleNamespace(
            start=PrimaryPushButton("播放", self),
            pause_btn=PushButton("暂停", self),
            choose_exe=ComboBox(self),
        )
        self.running_process = None
        self._pending_exe_path = None
        self._pending_detect_json = None
        self._decode_process = None
        self._file_copy_worker = None
        self._process_suspended = False
        self.current_video = None
        self.current_frame = None
        self._next_need = "decode"
        self.logs = []
        self.bars = []
        self.status_calls = []
        self._fake_sender = None

    # 直接调用处理函数时 sender() 应为 None；测试旧回调时注入假 sender
    def sender(self):
        return self._fake_sender

    def _append_log(self, text):
        self.logs.append(str(text))

    def _show_info_bar(self, message, message_type="info", title=None,
                       duration=2500):
        self.bars.append((message_type, str(message)))

    def _update_status_idle(self):
        self.status_calls.append(("idle", ""))

    def _update_status_running(self, exe_name):
        self.status_calls.append(("running", exe_name))

    def _update_status_preparing(self, detail=""):
        self.status_calls.append(("preparing", detail))

    def _update_status_paused(self, exe_name):
        self.status_calls.append(("paused", exe_name))

    def _prepare_detect_json(self):
        return self._next_need


@pytest.fixture
def host(qapp, workdir):
    exe_name = "SnookerTracking.exe"
    open(os.path.join(workdir, exe_name), "w").close()
    h = _Host(workdir)
    h.ui.choose_exe.addItem(exe_name)
    h.ui.choose_exe.setCurrentText(exe_name)
    h._apply_play_phase()
    yield h
    h.close()
    h.deleteLater()
    qapp.processEvents()


def test_idle_state_disables_pause(host):
    assert host._play_phase() == "idle"
    assert host.ui.start.text() == "播放"
    assert host.ui.pause_btn.isEnabled() is False
    assert "仅在识别端运行时可用" in host.ui.pause_btn.toolTip()


def test_start_preparing_shows_cancel_not_red_end(host):
    host._next_need = "decode"
    host._start_program()
    assert host._play_phase() == "preparing"
    assert host.ui.start.text() == "取消启动"
    assert host.ui.pause_btn.isEnabled() is False
    assert host.status_calls[-1][0] == "preparing"
    assert any("解码" in d for _k, d in host.status_calls
               if _k == "preparing")
    assert any("等待 detect.json 解码" in line for line in host.logs)


def test_click_while_preparing_cancels_and_resets(host):
    host._next_need = "copy"
    host._start_program()
    assert host._play_phase() == "preparing"
    host.on_start_clicked()  # 准备中再点 = 取消启动
    assert host._play_phase() == "idle"
    assert host.running_process is None
    assert host._pending_exe_path is None
    assert host.ui.start.text() == "播放"
    assert host.ui.pause_btn.isEnabled() is False
    assert host.status_calls[-1][0] == "idle"
    assert host.bars[-1] == ("info", "已取消启动")


def test_decode_failure_resets_button_and_notifies(host):
    exe = os.path.join(host.exe_dir, "SnookerTracking.exe")
    host._pending_exe_path = exe
    host._pending_detect_json = os.path.join(host.exe_dir, "detect.json")
    host.running_process = QProcess()   # 点击「播放」时先建的占位进程
    host._apply_play_phase()
    host._on_decode_finished(1, 0)
    assert host._play_phase() == "idle"
    assert host.running_process is None
    assert host._pending_exe_path is None
    assert host._pending_detect_json is None
    assert host.ui.start.text() == "播放"
    assert host.ui.pause_btn.isEnabled() is False
    assert host.status_calls[-1][0] == "idle"
    assert host.bars[-1][0] == "error"
    assert "解码失败" in host.bars[-1][1]


def test_decode_success_but_json_missing_aborts(host):
    host._pending_exe_path = os.path.join(host.exe_dir, "SnookerTracking.exe")
    host._pending_detect_json = os.path.join(host.exe_dir, "not_there.json")
    host.running_process = QProcess()
    host._on_decode_finished(0, 0)
    assert host._play_phase() == "idle"
    assert host.running_process is None
    assert host.bars[-1][0] == "error"
    assert "未生成" in host.bars[-1][1]


def test_late_finished_from_canceled_decode_is_ignored(host):
    """取消后马上重开新一轮：上一轮解码进程迟到的 finished 不能动新状态"""
    host._pending_exe_path = os.path.join(host.exe_dir, "SnookerTracking.exe")
    host._pending_detect_json = os.path.join(host.exe_dir, "detect.json")
    new_proc = QProcess()
    host._decode_process = new_proc
    old_proc = QProcess()
    host._fake_sender = old_proc
    try:
        host._on_decode_finished(1, 0)
    finally:
        host._fake_sender = None
    assert host._pending_exe_path.endswith("SnookerTracking.exe")
    assert host._decode_process is new_proc
    assert host.bars == []


def test_pause_feedback_when_not_running(host):
    host._toggle_process_suspend()
    assert host.bars[-1][0] == "info"
    assert "没有正在运行" in host.bars[-1][1]
    # 有进程引用但尚未进入 Running（Starting/NotRunning）也要明确告知
    host.running_process = QProcess()
    host._toggle_process_suspend()
    assert host.bars[-1][0] == "info"
    assert "尚未就绪" in host.bars[-1][1]
    # 准备阶段同样不允许暂停
    host._pending_exe_path = "x.exe"
    host._toggle_process_suspend()
    assert host.bars[-1][0] == "info"
    assert "准备中" in host.bars[-1][1]


def test_running_then_finished_restores_idle(host):
    host.running_process = QProcess()
    host._process_suspended = True
    host.ui.pause_btn.setText("恢复")
    host._apply_play_phase()
    assert host.ui.start.text() == "结束"
    assert host.ui.pause_btn.isEnabled() is True
    host._on_program_finished(0, 0)
    assert host._play_phase() == "idle"
    assert host.running_process is None
    assert host.ui.start.text() == "播放"
    assert host.ui.pause_btn.text() == "暂停"
    assert host.ui.pause_btn.isEnabled() is False
    assert host._process_suspended is False
    assert host.status_calls[-1][0] == "idle"


def test_failed_to_start_resets_and_notifies(host):
    host.running_process = QProcess()
    host._apply_play_phase()
    host._on_program_error_occurred(QProcess.ProcessError.FailedToStart)
    assert host._play_phase() == "idle"
    assert host.running_process is None
    assert host.ui.start.text() == "播放"
    assert host.bars[-1][0] == "error"
    assert "启动失败" in host.bars[-1][1]


def test_other_process_errors_do_not_abort(host):
    """kill 触发的 Crashed 等错误由 finished 收尾，不能误报成启动失败"""
    proc = QProcess()
    host.running_process = proc
    host._apply_play_phase()
    host._on_program_error_occurred(QProcess.ProcessError.Crashed)
    assert host.running_process is proc
    assert host._play_phase() == "running"
    assert host.bars == []


def test_cancel_detaches_copy_worker(host):
    calls = []

    class _Worker:
        def disconnect(self, _recv):
            calls.append("disconnect")

        def requestInterruption(self):
            calls.append("interrupt")

    host._pending_exe_path = "x.exe"
    host._file_copy_worker = _Worker()
    host._cancel_pending_start()
    assert calls == ["disconnect", "interrupt"]
    assert host._file_copy_worker is None
    assert host._pending_exe_path is None


def test_status_bar_preparing_text():
    class _Lbl:
        def __init__(self):
            self.text = ""

        def setText(self, s):
            self.text = s

    host = SimpleNamespace(status_state=_Lbl())
    update_status_preparing(host, "正在解码配置…")
    assert host.status_state.text == "状态: 准备中 - 正在解码配置…"
    update_status_preparing(host)
    assert host.status_state.text == "状态: 准备中"


def test_start_button_fixed_width_in_flow_layout(qapp):
    """播放→取消启动→结束切换文案时按钮宽度恒定，同一 FlowLayout 里的暂停按钮不位移。"""
    from qfluentwidgets import FlowLayout
    start = PrimaryPushButton("播放")
    pause = PushButton("暂停", start)
    box = QWidget()
    flow = FlowLayout(box)
    start.setParent(box)
    pause.setParent(box)
    flow.addWidget(start)
    flow.addWidget(pause)
    start.show()
    pause.show()

    class _H(ProcessMixin):
        def __init__(self):
            self.ui = SimpleNamespace(start=start, pause_btn=pause)
            self._pending_exe_path = None
            self._pending_detect_json = None
            self.running_process = None
            self._process_suspended = False

    h = _H()
    box.resize(600, 100)
    box.show()
    try:
        qapp.processEvents()
        h._apply_play_phase()
        qapp.processEvents()
        pos0 = (start.width(), pause.x())
        h._pending_exe_path = "/tmp/fake.exe"
        h._apply_play_phase()
        qapp.processEvents()
        assert start.text() == "取消启动" and (start.width(), pause.x()) == pos0
        h._pending_exe_path = None
        h.running_process = object()
        h._apply_play_phase()
        qapp.processEvents()
        assert start.text() == "结束" and (start.width(), pause.x()) == pos0
    finally:
        box.close()
        box.deleteLater()
        qapp.processEvents()
