# -*- coding: utf-8 -*-
"""ToDesk「打开」右键并发与回报着色冒烟（离屏，无网络、无真实库写入）

覆盖：菜单只保留打开 / sent_ok 不变绿 / 超时未回报不变色 / 运行中重复点击仍发打开 /
旧 worker late 信号隔离 / 变绿后再次点击仍下发打开 / 确认回写走异步 Worker。
"""
import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QThread, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([])

import windows.management.table_page as tp  # noqa: E402
from core.design_tokens import SEMANTIC  # noqa: E402
from windows.management.common import TABLE_COLUMNS  # noqa: E402

GREEN = QColor(SEMANTIC["success"])


class _PySignal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _FakeFrps:
    proxies_changed = _PySignal()

    def start(self):
        pass

    def online(self, snk):
        return None


class _FakeDBWorker:
    calls = []

    def __init__(self, func, *args):
        self.func = func
        self.args = args
        self.result_ready = _PySignal()
        self.error = _PySignal()
        self.started = False
        _FakeDBWorker.calls.append(self)

    def start(self):
        self.started = True

    def isRunning(self):
        return False


class FakeWorker(QThread):
    """真实 Qt 信号、不启动 QThread：模拟网络在途，由脚本手动发回执"""

    instances = []

    def __init__(self, device_code, table_id, turn_on):
        super().__init__()
        self.device_code = device_code
        self.table_id = table_id
        self.turn_on = turn_on
        self.sent_ok = _PySignal()
        self.confirmed = _PySignal()
        self.unconfirmed = _PySignal()
        self.error = _PySignal()
        self._todesk_seq = None
        self.started = False
        self.interrupted = False
        FakeWorker.instances.append(self)

    def start(self):
        self.started = True

    def isRunning(self):
        return not self.interrupted

    def requestInterruption(self):
        self.interrupted = True


class _Box:
    result = 1

    def __init__(self, *a, **kw):
        self.yesButton = type("B", (), {"setText": lambda s, t: None})()
        self.cancelButton = type("B", (), {"setText": lambda s, t: None})()

    def exec(self):
        return self.result


tp.get_frps_client = lambda: _FakeFrps()
tp.TablePage._load_local = lambda self: None
tp._DBQueryWorker = _FakeDBWorker
tp.MessageBox = _Box
tp.TodeskToggleWorker = FakeWorker
tp.show_info_bar = lambda *a, **kw: None

p = tp.TablePage()
p._populate([
    {"name": "49-04", "roomName": "大师", "todesk_id": "111",
     "todesk_status": "0", "code": "DEV_A"},
    {"name": "49-05", "roomName": "大师", "todesk_id": "222",
     "todesk_status": "1", "code": "DEV_B"},
])
col = [i for i, (k, _, _) in enumerate(TABLE_COLUMNS) if k == "todesk_id"][0]
it_a = p._table.item(0, col)
it_b = p._table.item(1, col)
initial_a = it_a.foreground().color()


def _is_green(item):
    return item.foreground().color() == GREEN


assert not _is_green(it_a)


def open_action(row):
    menu = p._build_row_menu(row, "todesk_id")
    texts = [a.text() for a in menu.actions()]
    assert "关闭 ToDesk" not in texts and "开启 ToDesk" not in texts, texts
    matches = [a for a in menu.actions() if a.text() == "打开 ToDesk"]
    assert len(matches) == 1, texts
    return matches[0]


# 1) 菜单对非绿和已绿行都只保留「打开 ToDesk」
assert open_action(0).isEnabled() and open_action(1).isEnabled()
print("1) 菜单只保留打开 PASS")

# 2) 下发与 sent_ok 受理都不变绿；超时未回报也不变绿
open_action(0).trigger()
wa1 = FakeWorker.instances[-1]
assert wa1.started and wa1.turn_on is True and not _is_green(it_a)
wa1.sent_ok.emit()
assert not _is_green(it_a), "sent_ok 不应乐观置绿"
wa1.unconfirmed.emit("0")
assert not _is_green(it_a) and it_a.foreground().color() == initial_a
print("2) 未收到回报不变绿 PASS")

# 3) 上一次 worker 仍在池内运行时再次点击：仍发打开并打断旧轮询，旧信号不串扰
open_action(0).trigger()
wa2 = FakeWorker.instances[-1]
assert wa2 is not wa1 and wa2.turn_on is True and wa2.started
assert wa1.interrupted is True, "重发应打断仍在运行的旧 worker"
wa1.confirmed.emit("1")
assert not _is_green(it_a), "旧 worker 迟到 confirmed 不应置绿"
wa2.confirmed.emit("1")
assert _is_green(it_a) and str(it_a.data(Qt.ItemDataRole.UserRole)) == "1"
print("3) 运行中重复点击仍发打开 + 回报确认后变绿 PASS")

# 4) 变绿后再次点击：仍是打开指令、保持绿色，回写从未在 GUI 直接执行
open_action(0).trigger()
wa4 = FakeWorker.instances[-1]
assert wa4.turn_on is True and wa4.started
wa4.sent_ok.emit()
assert it_a.foreground().color() == GREEN
# row B 初始绿色，点击打开后保持绿色
open_action(1).trigger()
wb1 = FakeWorker.instances[-1]
assert wb1.turn_on is True and wb1.started and it_b.foreground().color() == GREEN
assert _FakeDBWorker.calls, "confirmed 后应提交异步回写任务"
assert all(w.started for w in _FakeDBWorker.calls)
print("4) 变绿后重发仍为打开 + 异步回写 PASS")

p.close()
p.deleteLater()
app.processEvents()
print("TODESK OPEN SMOKE PASS")
