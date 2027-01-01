# -*- coding: utf-8 -*-
"""球桌管理 ToDesk 号右键「只保留打开 + 收到回报才变绿 + 异步不卡界面」回归

隔离边界：TablePage 构造期的本地查询/元数据 Worker、frps 感知与 InfoBar 全部打桩；
DB 写回用记录型 _FakeDBWorker 截获，绝不触真实 tables.db / 生产 MySQL / 真实 HTTP。
"""
import os
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

import database.backend as backend
import database.table_db as table_db
from qfluentwidgets import isDarkTheme
from core.design_tokens import SEMANTIC
from core.theme_qss import ink_pair
import workers.table_worker as tw
import windows.management.table_page as tp
from windows.management.common import TABLE_COLUMNS

GREEN = ink_pair(QColor(SEMANTIC["success"]))
OPEN_LABEL = "打开 ToDesk"


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


class _PySignal:
    """非 QObject 测试桩用的轻量信号"""

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _FakeFrps:
    def __init__(self):
        self.proxies_changed = _PySignal()

    def start(self):
        pass

    def online(self, snk):
        return None


class _FakeDBWorker:
    """截获 _DBQueryWorker：记录异步任务参数，但不真正起线程或写库"""

    instances = []

    def __init__(self, func, *args, **kwargs):
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self.result_ready = _PySignal()
        self.error = _PySignal()
        self.started = False
        _FakeDBWorker.instances.append(self)

    def start(self):
        self.started = True

    def isRunning(self):
        return False


class _FakeBox:
    """替代模态 MessageBox，避免离屏测试等人点按钮"""

    next_result = 1
    instances = []

    def __init__(self, title, text, parent=None):
        self.title = title
        self.text = text
        self.yes_text = ""
        self.cancel_text = ""
        self.yesButton = SimpleNamespace(setText=lambda v: setattr(self, "yes_text", v))
        self.cancelButton = SimpleNamespace(
            setText=lambda v: setattr(self, "cancel_text", v))
        _FakeBox.instances.append(self)

    def exec(self):
        return type(self).next_result


class _FakeToggleWorker:
    """手动驱动的假 Worker：start() 只记账，不跑网络；信号由用例显式 emit"""

    instances = []

    def __init__(self, device_code, table_id, turn_on, parent=None):
        self.device_code = device_code
        self.table_id = table_id
        self.turn_on = turn_on
        self.sent_ok = _PySignal()
        self.confirmed = _PySignal()
        self.unconfirmed = _PySignal()
        self.error = _PySignal()
        self.finished = _PySignal()
        self.running = False
        self.interrupted = False
        self.deleted = False
        self._todesk_seq = None
        _FakeToggleWorker.instances.append(self)

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def requestInterruption(self):
        self.interrupted = True
        self.running = False

    def deleteLater(self):
        self.deleted = True


@pytest.fixture
def env(qapp, monkeypatch, tmp_path):
    _FakeDBWorker.instances = []
    _FakeBox.instances = []
    _FakeBox.next_result = 1
    _FakeToggleWorker.instances = []

    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "isolated.db"))
    monkeypatch.setattr(tp, "get_frps_client", lambda: _FakeFrps())
    monkeypatch.setattr(tp.TablePage, "_load_local", lambda self: None)
    monkeypatch.setattr(tp, "_DBQueryWorker", _FakeDBWorker)
    monkeypatch.setattr(tp, "MessageBox", _FakeBox)
    monkeypatch.setattr(tp, "TodeskToggleWorker", _FakeToggleWorker)

    info_bars = []
    direct_db_calls = []
    monkeypatch.setattr(tp, "show_info_bar",
                        lambda msg, level="info", **kw: info_bars.append(
                            {"msg": str(msg), "level": level, "kw": kw}))
    monkeypatch.setattr(table_db, "update_todesk_status",
                        lambda *a, **kw: direct_db_calls.append((a, kw)) or 1)

    page = tp.TablePage()
    page._populate([
        {"name": "49-04", "todesk_id": "111", "code": "DEV_A",
         "todesk_status": "0"},
        {"name": "49-05", "todesk_id": "222", "code": "DEV_B",
         "todesk_status": ""},
        {"name": "49-06", "todesk_id": "333", "code": "DEV_C",
         "todesk_status": "1"},
    ])
    yield SimpleNamespace(page=page, info_bars=info_bars,
                          direct_db_calls=direct_db_calls)

    for w in list(_FakeToggleWorker.instances):
        if w.running:
            w.requestInterruption()
    page._search_timer.stop()
    page.close()
    page.deleteLater()
    qapp.processEvents()


def _open_action(page, row, col_key="todesk_id"):
    menu = page._build_row_menu(row, col_key)
    for act in menu.actions():
        if act.text() == OPEN_LABEL:
            return act
    raise AssertionError(f"未找到 {OPEN_LABEL}: {[a.text() for a in menu.actions()]}")


def _cell(page, row):
    col = page._todesk_col()
    return page._table.item(row, col)


def _is_green(item):
    return item.foreground().color() == QColor(GREEN[isDarkTheme()])


def _pump_ms(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _wait_until(cond, timeout_ms=3500):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if cond():
            return True
        _pump_ms(20)
    return cond()


# ==================== 菜单只保留打开（存在性锁 + 反向断言） ====================

@pytest.mark.parametrize("status", ["0", "1", ""])
def test_menu_only_keeps_open_regardless_of_status(qapp, env, status):
    page = env.page
    col = page._todesk_col()
    item = _cell(page, 0)
    item.setData(Qt.ItemDataRole.UserRole, status)
    page._set_todesk_cell(0, status=status)

    for col_key in ("todesk_id", None):
        menu = page._build_row_menu(0, col_key)
        texts = [a.text() for a in menu.actions()]
        assert OPEN_LABEL in texts
        assert "关闭 ToDesk" not in texts
        assert "开启 ToDesk" not in texts
        assert not any("关闭" in t for t in texts), texts
        assert _open_action(page, 0, col_key).isEnabled()

    # 行尾操作列入口同样不再有「关闭 ToDesk」，初始着色不受菜单构建影响
    assert _is_green(item) is (status == "1")
    assert col >= 0


def test_menu_open_disabled_without_device_code(env):
    page = env.page
    page._populate([{"name": "X-1", "todesk_id": "999", "code": "",
                     "todesk_status": "0"}])
    act = _open_action(page, 0)
    assert not act.isEnabled()


# ==================== 每次点击都发打开（含已绿 / 上一次仍在运行） ====================

def test_trigger_menu_action_always_sends_open_even_if_green_or_running(env):
    page = env.page
    # row 2 初始就是绿色（todesk_status='1'），点击菜单入口仍必须下发打开
    assert _is_green(_cell(page, 2))
    _open_action(page, 2).trigger()

    assert len(_FakeToggleWorker.instances) == 1
    w1 = _FakeToggleWorker.instances[0]
    assert w1.device_code == "DEV_C"
    assert w1.turn_on is True
    assert w1.running is True
    assert _FakeBox.instances[-1].title == "确认打开 ToDesk"
    assert _FakeBox.instances[-1].yes_text == "打开"

    # w1 还在运行（用户连点第二次）：不得拒绝，打断旧轮询并启动新的打开 Worker
    _open_action(page, 2).trigger()
    assert len(_FakeToggleWorker.instances) == 2
    w2 = _FakeToggleWorker.instances[1]
    assert w1.interrupted is True
    assert w2.turn_on is True
    assert w2.running is True
    assert page._todesk_workers["DEV_C"] is w2

    # 旧 worker 的迟到回报/错误不得串到新任务上
    w1.error.emit("旧任务超时")
    assert not any(i["level"] == "error" for i in env.info_bars)
    w1.confirmed.emit("1")
    assert _is_green(_cell(page, 2))

    # 取消确认框：不新建任务，也不打断当前正在跑的 w2
    _FakeBox.next_result = 0
    _open_action(page, 2).trigger()
    assert len(_FakeToggleWorker.instances) == 2
    assert w2.interrupted is False and w2.running is True


# ==================== 字体颜色：收到回报才变绿，没收到不变 ====================

def test_color_stays_unchanged_until_report_confirmed(env):
    page = env.page
    item = _cell(page, 0)
    initial_color = item.foreground().color()
    assert initial_color != QColor(GREEN[isDarkTheme()])

    _open_action(page, 0).trigger()
    w1 = _FakeToggleWorker.instances[-1]
    # 下发中（含 busy）：颜色与状态位都不变
    assert item.foreground().color() == initial_color
    assert item.data(Qt.ItemDataRole.UserRole) == "0"

    # 服务端受理（value/ errorcode=0）：仍不能变绿
    w1.sent_ok.emit()
    assert item.foreground().color() == initial_color
    assert item.data(Qt.ItemDataRole.UserRole) == "0"
    assert "等待设备回报" in item.toolTip()

    # 轮询超时没收到设备回报：仍保持原色，不乐观置绿
    w1.unconfirmed.emit("0")
    assert item.foreground().color() == initial_color
    assert item.data(Qt.ItemDataRole.UserRole) == "0"
    assert any("暂未收到" in i["msg"] for i in env.info_bars)

    # 再次点击打开 → 这次收到开启回报：此时才变绿，回写走后台 _DBQueryWorker
    _open_action(page, 0).trigger()
    w2 = _FakeToggleWorker.instances[-1]
    assert w2.turn_on is True
    w2.sent_ok.emit()
    assert item.foreground().color() == initial_color

    w2.confirmed.emit("1")
    assert _is_green(item)
    assert item.data(Qt.ItemDataRole.UserRole) == "1"
    assert "已收到回报" in item.toolTip()
    assert env.direct_db_calls == [], "GUI 线程不得直接写库"
    writes = [w for w in _FakeDBWorker.instances
              if w.func is table_db.update_todesk_status]
    assert len(writes) == 1 and writes[0].started is True
    assert writes[0].args == ("DEV_A", "1")


def test_error_or_non_on_report_never_changes_color(env):
    page = env.page
    item0 = _cell(page, 0)
    initial0 = item0.foreground().color()
    _open_action(page, 0).trigger()
    _FakeToggleWorker.instances[-1].error.emit("网络连接失败")
    assert item0.foreground().color() == initial0

    # 已经变绿的行再次打开但没收到新回报/出错：也保持绿不变
    item2 = _cell(page, 2)
    _open_action(page, 2).trigger()
    w = _FakeToggleWorker.instances[-1]
    w.sent_ok.emit()
    assert _is_green(item2)
    w.error.emit("请求超时")
    assert _is_green(item2)

    # 非 '1' 的回调参数不具备置绿资格
    page._on_todesk_confirmed("0", w)
    assert _is_green(item2)


# ==================== 真 QThread + 真 Worker 流程：非阻塞与 form 20 实测 ====================

class _HttpResp:
    status_code = 200
    text = "{}"

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        pass


class _FakeSession:
    """替代 requests.Session：只记录调用线程与表单，按脚本返回可控状态"""

    def __init__(self, net):
        self.cookies = {"csrftoken": "csrf-token"}
        self.net = net

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.net["threads"].append(threading.get_ident())
        if url == tw.API1_VALUE_URL:
            self.net["posts"].append(dict(data or {}))
            time.sleep(self.net["post_delay"])
            return _HttpResp({"code": 200, "msg": "提交成功",
                              "data": {"errorcode": 0, "pushStatus": "SENT"}})
        return _HttpResp({})

    def get(self, url, params=None, timeout=None):
        self.net["threads"].append(threading.get_ident())
        rows = [{
            "table_id": self.net["table_id"],
            "device_code": self.net["device_code"],
            "todesk_status": self.net["live_status"],
        }]
        return _HttpResp({"results": rows})


def test_real_qthread_open_flow_is_nonblocking_and_repeats_after_green(
        qapp, env, monkeypatch):
    page = env.page
    gui_tid = threading.get_ident()
    net = {
        "threads": [], "posts": [], "post_delay": 0.2,
        "live_status": False, "table_id": "49-04", "device_code": "DEV_A",
        "cfg": {"poll_interval": 0.5, "max_polls": 1},
    }
    monkeypatch.setattr(tw, "_load_api_credentials",
                        lambda: {"api1": {"username": "u", "password": "p"},
                                 "todesk_toggle": dict(net["cfg"])})
    monkeypatch.setattr(tw, "_load_toggle_config", lambda: dict(net["cfg"]))
    monkeypatch.setattr(tw.requests, "Session", lambda: _FakeSession(net))

    real_cls = tw.TodeskToggleWorker
    created = []

    def _factory(*args, **kwargs):
        w = real_cls(*args, **kwargs)
        created.append(w)
        return w

    monkeypatch.setattr(tp, "TodeskToggleWorker", _factory)
    item = _cell(page, 0)
    initial_color = item.foreground().color()

    ticks = []
    heartbeat = QTimer()
    heartbeat.setInterval(30)
    heartbeat.timeout.connect(lambda: ticks.append(time.monotonic()))
    heartbeat.start()
    try:
        # 1) 菜单触发 → 立即返回（远小于后台 POST 0.2s + 轮询 0.4s），不发关闭
        t0 = time.perf_counter()
        _open_action(page, 0).trigger()
        click_cost = time.perf_counter() - t0
        assert click_cost < 0.15, f"GUI 点击被同步阻塞 {click_cost:.3f}s"
        assert not _is_green(item), "刚点击尚未收到回报，不能变绿"

        # 后台 sleep + HTTP 期间 Qt 事件循环持续跳动（页面不卡死）
        _pump_ms(900)
        assert len(ticks) >= 8, f"GUI 心跳过少（疑似卡住）: {len(ticks)}"
        assert len(net["posts"]) == 1
        assert net["posts"][0] == {
            "datacode": "DEV_A", "datatype": "action", "datavalue": "20"}
        # net['live_status'] 一直 False → 未收到开启回报 → 最终仍是原色
        assert item.foreground().color() == initial_color
        assert _wait_until(lambda: "DEV_A" not in page._todesk_workers)

        # 2) 第二次点击：这次模拟设备稍后上报开启，回报到达前不变绿，回报后变绿
        net["cfg"] = {"poll_interval": 0.5, "max_polls": 5}
        net["threads"].clear()
        _open_action(page, 0).trigger()
        # 先等 POST 受理（sent_ok 已发出）与首轮轮询窗口
        _pump_ms(500)
        assert len(net["posts"]) == 2 and not _is_green(item)
        net["live_status"] = True  # 模拟设备 to_desk/status/ 上报开启
        assert _wait_until(lambda: _is_green(item)), "收到开启回报后未变绿"
        assert item.data(Qt.ItemDataRole.UserRole) == "1"
        assert net["threads"], "轮询未发起"
        assert all(tid != gui_tid for tid in net["threads"]), \
            "HTTP 登录/下发/轮询必须在非 GUI 线程执行"

        # 3) 字体已变绿后第三次点击：仍然正常下发打开指令（20），且未回报前保持绿不变
        net["live_status"] = False
        _open_action(page, 0).trigger()
        assert _is_green(item), "再次等待回报时不应把绿色改灰"
        assert _wait_until(lambda: len(net["posts"]) >= 3), "变绿后未重新下发指令"
        assert all(p["datavalue"] == "20" for p in net["posts"])
        _pump_ms(650)
        assert _is_green(item), "重发后未收到新回报，已变绿字体也应保持不变"
        assert all(p["datavalue"] != "80" for p in net["posts"])
    finally:
        heartbeat.stop()
        for w in created:
            try:
                if w.isRunning():
                    w.requestInterruption()
                    w.wait(3000)
            except RuntimeError:
                pass
        qapp.processEvents()
