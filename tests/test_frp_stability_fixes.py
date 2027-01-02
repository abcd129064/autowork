# -*- coding: utf-8 -*-
"""frp 打洞成功率与可靠性审查修复回归测试

全部离线隔离：tmp_path 写盘、monkeypatch 配置与 HTTP、假 QProcess / 假定时器，
不起真实 frpc、不发真实网络请求、不碰真实 config。
"""
import os
import threading
import time

import pytest
from PySide6.QtCore import QObject, QProcess as _RealQProcess, Signal, Qt
from PySide6.QtWidgets import QApplication
from unittest.mock import MagicMock

import core.frp_remote as fr
import core.frps_admin as fa
import core.visitor_probe as vp

SETTINGS = {
    "frpc_server": {"serverAddr": "10.0.0.1", "serverPort": 7000,
                    "auth_method": "token", "auth_token": "tok"},
    "xtcp_secret_key": "sk-default",
}


@pytest.fixture
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def mgr(qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(fr, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(fr, "_load_settings", lambda: dict(SETTINGS))
    (tmp_path / "frpc.exe").write_text("", encoding="utf-8")
    m = fr.RemoteSessionManager()
    m._logs = []
    m.log_message.connect(m._logs.append)
    m._admin_port = 18888
    return m


class FakeTimer:
    """收集 singleShot 回调不自动排期，供测试手动精确触发"""

    def __init__(self):
        self.scheduled = []

    def singleShot(self, ms, fn):
        self.scheduled.append((ms, fn))


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(fa, "_load_config",
                        lambda: {"base_url": "http://h:7500", "user": "u", "password": "p"})
    monkeypatch.setattr(fa, "_load_quality",
                        lambda: {"enabled": True, "interval_sec": 45})
    c = fa.FrpsAdminClient()
    yield c
    c.stop()


def _add_visitor(m, name="snk_1", port=40001, disabled=False):
    m._visitors[name] = {
        "serverName": name, "bindPort": port, "secretKey": "sk",
        "tableId": "", "source": fr.SOURCE_SNK, "lastUsed": "",
        "disabled": disabled,
    }


# ==================== 1. TOML 配置生成转义与解析回读 ====================

def test_toml_escapes_special_chars_and_roundtrips(mgr, tmp_path, monkeypatch):
    """密钥含双引号与反斜杠时 TOML 仍合法，重启回读值一字不差。"""
    tricky_key = 'ab"c\\def\nnext'
    tricky_token = 'tok"en\\x'
    monkeypatch.setattr(fr, "_load_settings", lambda: {
        "frpc_server": {"serverAddr": "10.0.0.1", "serverPort": 7000,
                        "auth_method": "token", "auth_token": tricky_token},
        "xtcp_secret_key": tricky_key,
    })
    mgr.register_visitor('snk_"q', bind_port=40010, secret_key=tricky_key,
                         table_id='12-01')
    mgr.persist()
    p = tmp_path / fr._PANEL_TOML_NAME
    raw = p.read_text(encoding="utf-8")
    import tomllib
    data = tomllib.loads(raw)
    assert data["auth"]["token"] == tricky_token
    assert data["visitors"][0]["secretKey"] == tricky_key
    assert data["visitors"][0]["serverName"] == 'snk_"q'

    restored = fr._parse_visitors_toml(str(p))
    assert len(restored) == 1
    assert restored[0]["secretKey"] == tricky_key
    assert restored[0]["serverName"] == 'snk_"q'
    assert restored[0]["tableId"] == "12-01"


def test_parse_missing_secret_uses_config_default_key(mgr, monkeypatch, tmp_path):
    """TOML 缺 secretKey 行时按 settings xtcp_secret_key 恢复，不写死 abc123。"""
    monkeypatch.setattr(fr, "_load_settings",
                        lambda: {"xtcp_secret_key": "cfg-custom-key"})
    p = tmp_path / "custom.toml"
    p.write_text(
        '[[visitors]]\nname = "s1"\nserverName = "s1"\nbindPort = 40123\n',
        encoding="utf-8")
    vs = fr._parse_visitors_toml(str(p))
    assert vs[0]["secretKey"] == "cfg-custom-key"


def test_atomic_persist_leaves_no_tmp_files(mgr, tmp_path):
    """持久化原子落盘，目录里不留半截 .tmp 文件。"""
    _add_visitor(mgr, "snk_a", 40001)
    _add_visitor(mgr, "snk_b", 40002, disabled=True)
    mgr.persist()
    names = os.listdir(tmp_path)
    assert not any(n.endswith(".tmp") for n in names)
    assert fr._PANEL_TOML_NAME in names
    assert fr._DISABLED_NAME in names
    raw = (tmp_path / fr._PANEL_TOML_NAME).read_text(encoding="utf-8")
    assert 'serverName = "snk_a"' in raw and 'secretKey = "sk"' in raw


# ==================== 2. 端口分配与冲突校验 ====================

def test_new_register_explicit_port_conflict_rejected(mgr):
    """新注册显式指定端口时也必须查重，不能两条隧道写同一 bindPort。"""
    _add_visitor(mgr, "snk_a", 20111)
    with pytest.raises(RuntimeError) as ei:
        mgr.register_visitor("snk_b", bind_port=20111)
    assert "snk_a" in str(ei.value)
    assert "snk_b" not in mgr._visitors


def test_new_register_out_of_range_port_rejected(mgr):
    with pytest.raises(ValueError):
        mgr.register_visitor("snk_bad", bind_port=70000)


def test_auto_alloc_avoids_os_occupied_ports(mgr, monkeypatch):
    """自动挑端口时若撞上本机其它程序占用的端口，应重挑而不是直接写进 TOML。"""
    seq = iter([31111, 31112])
    monkeypatch.setattr(fr, "generate_random_port",
                        lambda exclude_ports=None: next(seq))
    monkeypatch.setattr("p2p.is_port_in_use", lambda p, host="127.0.0.1": p == 31111)
    mgr.register_visitor("snk_new")
    assert mgr._visitors["snk_new"]["bindPort"] == 31112


# ==================== 3. 后台队列不阻塞 GUI 且串行 ====================

def test_run_bg_never_executes_jobs_on_gui_thread(mgr, qapp):
    """连续提交两个后台任务，第二个也不能在主线程同步执行。"""
    main_thread = threading.current_thread()
    ran_on_main = []
    done_order = []
    ev1_done = threading.Event()

    def job1():
        assert threading.current_thread() is not main_thread
        time.sleep(0.08)
        ev1_done.set()
        return "r1"

    def job2():
        if threading.current_thread() is main_thread:
            ran_on_main.append("job2")
        return "r2"

    mgr._run_bg(job1, on_done=lambda r: done_order.append(r))
    # job1 尚在后台 sleep，此时提交第二个任务；旧实现会在主线程直接调 job2
    mgr._run_bg(job2, on_done=lambda r: done_order.append(r))
    assert ran_on_main == []

    deadline = time.time() + 3.0
    while len(done_order) < 2 and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert done_order == ["r1", "r2"]
    assert ran_on_main == []


# ==================== 4. 重启等旧进程退出再起新进程 ====================

class _FakeProc:
    """记录事件顺序的假 QProcess，模拟旧进程延迟退出"""

    instances = []

    def __init__(self, parent=None):
        self.events = []
        self._state = _RealQProcess.ProcessState.NotRunning
        self._wait_results = []
        self.readyReadStandardOutput = MagicMock()
        self.readyReadStandardError = MagicMock()
        self.finished = MagicMock()
        self.errorOccurred = MagicMock()
        self.killed = False
        _FakeProc.instances.append(self)

    def setWorkingDirectory(self, d):
        pass

    def start(self, exe, args):
        self._state = _RealQProcess.ProcessState.Running

    def state(self):
        return self._state

    def waitForFinished(self, ms):
        self.events.append(("wait", ms))
        ok = self._wait_results.pop(0) if self._wait_results else True
        if ok:
            self._state = _RealQProcess.ProcessState.NotRunning
        return ok

    def kill(self):
        self.killed = True
        self._state = _RealQProcess.ProcessState.NotRunning

    def terminate(self):
        pass

    def deleteLater(self):
        pass

    def errorString(self):
        return "simulated"


def test_restart_waits_old_process_exit_before_start(mgr, monkeypatch):
    """新 frpc start 之前旧进程必须已经退出（NotRunning），否则旧端口未释放打洞必失败。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    old = _FakeProc()
    old._state = _RealQProcess.ProcessState.Running
    mgr._frpc_process = old
    # admin 可达时 _stop_frpc 走 terminate 分支不直接 kill，留给我们验证 _restart 的等待强杀逻辑
    monkeypatch.setattr(mgr, "_request_admin_api", lambda p, method="GET": (200, ""))
    monkeypatch.setattr("p2p.is_port_in_use", lambda p, host="127.0.0.1": False)
    _FakeProc.instances.clear()
    monkeypatch.setattr(fr, "QProcess", _FakeProc)

    # 旧进程第一次 2s 等待超时未退，触发强杀后二次等待成功
    old._wait_results = [False, True]
    mgr._restart_frpc("sig")

    assert old.killed is True
    assert old._state == _RealQProcess.ProcessState.NotRunning
    assert mgr._frpc_process is not None and mgr._frpc_process is not old


def test_stale_finished_signal_does_not_clear_new_process(mgr, monkeypatch):
    """旧 QProcess 排队的 finished 迟到时不能把新进程引用清成 None 或触发误自愈。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    _add_visitor(mgr)
    old_proc, new_proc = MagicMock(), MagicMock()
    mgr._frpc_process = new_proc
    mgr._applied_signature = "sig-new"
    states = []
    mgr.frpc_state_changed.connect(states.append)

    monkeypatch.setattr(mgr, "sender", lambda: old_proc)
    mgr._on_frpc_finished(1, 0)
    assert mgr._frpc_process is new_proc
    assert mgr._applied_signature == "sig-new"
    assert states == []
    assert timer.scheduled == []
    assert any("迟到退出信号" in s for s in mgr._logs)


def test_failed_to_start_clears_fake_running_and_recovers(mgr, monkeypatch):
    """frpc.exe 启动失败 FailedToStart 不发 finished：必须清掉假运行并按退避自愈。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    _add_visitor(mgr)
    fake_proc = MagicMock()
    fake_proc.errorString.return_value = "Access is denied"
    mgr._frpc_process = fake_proc
    mgr._applied_signature = "sig"
    states = []
    mgr.frpc_state_changed.connect(states.append)

    mgr._on_frpc_error_occurred(fr.QProcess.ProcessError.FailedToStart)
    assert mgr.is_running() is False
    assert states == [False]
    assert timer.scheduled and timer.scheduled[0][0] == fr._RECOVER_DELAYS_MS[0]
    assert any("FailedToStart" in s and "Access is denied" in s for s in mgr._logs)

    # 非 FailedToStart 的错误（例如运行中 ReadError）交给 finished 路径管，这里不重复清
    mgr._frpc_process = MagicMock()
    timer.scheduled.clear()
    mgr._on_frpc_error_occurred(fr.QProcess.ProcessError.ReadError)
    assert mgr.is_running() is True
    assert timer.scheduled == []


def test_restart_connects_error_occurred_signal(mgr, monkeypatch):
    """确认 _restart_frpc 在 start 之前接好了 errorOccurred 信号。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    monkeypatch.setattr("p2p.is_port_in_use", lambda p, host="127.0.0.1": False)
    monkeypatch.setattr(fr, "QProcess", _FakeProc)
    _FakeProc.instances.clear()
    mgr._restart_frpc("sig")
    new_proc = mgr._frpc_process
    new_proc.errorOccurred.connect.assert_called_once()


# ==================== 5. 手动停止作废延迟自愈/预连重试 ====================

def test_manual_stop_cancels_pending_self_heal(mgr, monkeypatch):
    """排了 5s 自愈后用户手动停止 frp，到点不得再把 frpc 拉起来。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    _add_visitor(mgr)
    mgr._frpc_process = MagicMock()
    calls = []
    mgr.apply = lambda: calls.append(1)

    mgr._on_frpc_finished(1, 0)
    recover_items = [(ms, fn) for ms, fn in timer.scheduled
                     if ms in fr._RECOVER_DELAYS_MS]
    assert len(recover_items) == 1

    mgr.stop_frpc()   # 用户主动停止：递增代次作废挂起任务
    recover_items[0][1]()   # 模拟 5s 到点
    assert calls == []
    assert any("作废" in s for s in mgr._logs)


def test_manual_stop_cancels_autostart_retry(mgr, monkeypatch):
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    _add_visitor(mgr)
    calls = []

    def failing_apply():
        calls.append(1)
        raise OSError("net down")
    mgr.apply = failing_apply

    assert mgr.autostart() == "failed"
    retry_items = [(ms, fn) for ms, fn in timer.scheduled
                   if ms == fr._AUTOSTART_RETRY_DELAYS_MS[0]]
    assert len(retry_items) == 1

    mgr.stop_frpc()
    retry_items[0][1]()   # 60s 预连重试到点
    assert len(calls) == 1   # 没有再触发第二次 apply


def test_backoff_advances_under_crash_loop_until_gives_up(mgr, monkeypatch):
    """进程每次拉起 3s 就崩：退避必须按 5s → 30s → 120s 升档并在用尽后停止，不死循环。"""
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    _add_visitor(mgr)
    mgr._frpc_started_at = time.monotonic() - 3.0   # 每次按 3s uptime 模拟秒崩
    applies = []
    mgr.apply = lambda: (applies.append(1), "started")[1]
    mgr.prewarm_async = lambda: None

    mgr._frpc_process = MagicMock()
    mgr._on_frpc_finished(1, 0)   # 崩 1
    expected_delays = [5000, 30000, 120000]
    for step in range(3):
        rec = [(ms, fn) for ms, fn in timer.scheduled if ms == expected_delays[step]]
        assert rec, f"第 {step} 轮未排到预期退避 {expected_delays[step]}ms"
        ms, fn = rec[-1]
        # 触发自愈拉起（内部会再排一个 60s 健康观察定时器）
        fn()
        assert len(applies) == step + 1
        assert mgr._recover_fails == step + 1
        # 模拟拉起来 3s 又崩（用 uptime 不足 60s 触发下一档）
        mgr._frpc_process = MagicMock()
        mgr._frpc_started_at = time.monotonic() - 3.0
        mgr._on_frpc_finished(1, 0)

    # 退避档已用尽，最后一次崩溃不再排新的 5s/30s/120s 自愈项
    assert any("用尽" in s for s in mgr._logs)


# ==================== 6. 连接预检并发与回执过滤 ====================

class PreflightFrps(QObject):
    """可模拟在线名单与 completed_round 的感知桩"""

    refresh_finished = Signal(str)

    def __init__(self, online_map=None, configured=True):
        super().__init__()
        self.online_map = online_map or {}
        self._configured = configured
        self._state = "ok"
        self._bg_busy = False
        self.completed_round = 5
        self.refresh_calls = 0

    def online(self, snk):
        return self.online_map.get(snk)

    def configured(self):
        return self._configured

    def request_refresh(self):
        self.refresh_calls += 1
        # 模拟真实 _bg_busy 行为：后台正忙时立即发一次旧状态空回执
        if self._bg_busy:
            self.refresh_finished.emit(self._state)


@pytest.fixture
def preflight_mgr(mgr, monkeypatch):
    monkeypatch.setattr(fr, "PARAMIKO_AVAILABLE", True)
    ensured = []
    mgr.ensure_visitor_async = lambda snk, **kw: ensured.append(snk)
    mgr._do_open = MagicMock()   # 防止端口轮询开面板
    monkeypatch.setattr(fr, "port_bound", lambda port: False)
    monkeypatch.setattr(fr, "_PORT_READY_DEADLINE_MS", 8000)
    return mgr, ensured


def test_preflight_multiple_pending_not_overwritten(preflight_mgr, monkeypatch):
    """同时连点两台设备 A 和 B：B 不能覆盖掉 A 的请求，回执到了两台都要处理。"""
    mgr, ensured = preflight_mgr
    # 初始缓存过期返回 None 触发两条都挂起，回执前刷新出最新在线名单
    fake = PreflightFrps({"snk_A": None, "snk_B": None})
    monkeypatch.setattr(fa, "get_frps_client", lambda: fake)
    monkeypatch.setattr(fr.QTimer, "singleShot",
                        staticmethod(lambda ms, fn: None))

    mgr.open_session("ssh", "snk_A", "T-A")
    mgr.open_session("ssh", "snk_B", "T-B")
    assert len(mgr._pending_items) == 2

    fake.online_map.update({"snk_A": "online", "snk_B": "online"})
    fake.refresh_finished.emit("ok")
    assert sorted(ensured) == ["snk_A", "snk_B"]
    assert mgr._pending_items == {}


def test_preflight_batch_per_device_online_judgement(preflight_mgr, monkeypatch):
    """同一批里一台 offline 拦截、另一台 online 放行，不互相连坐。"""
    mgr, ensured = preflight_mgr
    fake = PreflightFrps({"snk_off": None, "snk_on": None})
    monkeypatch.setattr(fa, "get_frps_client", lambda: fake)
    monkeypatch.setattr(fr.QTimer, "singleShot",
                        staticmethod(lambda ms, fn: None))

    mgr.open_session("ssh", "snk_off", "")
    mgr.open_session("ssh", "snk_on", "")
    assert len(mgr._pending_items) == 2
    fake.online_map.update({"snk_off": "offline", "snk_on": "online"})
    fake.refresh_finished.emit("ok")
    assert ensured == ["snk_on"]
    assert any("预检拦截: snk_off" in s for s in mgr._logs)


def test_preflight_ignores_bg_busy_empty_receipt(preflight_mgr, monkeypatch):
    """后台已有刷新在跑时 request_refresh 立即回旧状态，预检要等真实轮次结果。"""
    mgr, ensured = preflight_mgr
    # 预检第一次 online 为 None（缓存过期），等真正刷新回来 online 变 online
    fake = PreflightFrps({"snk_x": None})
    fake._bg_busy = True   # 已有后台刷新在跑
    fake._state = "ok"     # 旧状态是 ok，空回执会误带 ok
    monkeypatch.setattr(fa, "get_frps_client", lambda: fake)
    monkeypatch.setattr(fr.QTimer, "singleShot",
                        staticmethod(lambda ms, fn: None))

    mgr.open_session("ssh", "snk_x", "")
    # request_refresh 同步触发了空回执，预检应忽略它继续挂起
    assert len(mgr._pending_items) == 1
    assert ensured == []

    # 模拟后台在跑的那轮真实完成：轮次递增、名单刷新为 online
    fake.completed_round += 1
    fake._bg_busy = False
    fake.online_map["snk_x"] = "online"
    fake.refresh_finished.emit("ok")
    assert ensured == ["snk_x"]


def test_preflight_single_timeout_only_resumes_itself(preflight_mgr, monkeypatch):
    """挂起 A、B 后只有 A 超时兜底触发时，只放行 A，B 继续等自己的回执。"""
    mgr, ensured = preflight_mgr
    fake = PreflightFrps({"snk_A": None, "snk_B": None})
    monkeypatch.setattr(fa, "get_frps_client", lambda: fake)
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)

    mgr.open_session("ssh", "snk_A", "")
    mgr.open_session("ssh", "snk_B", "")
    timeout_fns = [(fn.__defaults__[0], fn) for ms, fn in timer.scheduled
                   if ms == fr._PREFLIGHT_TIMEOUT_MS]
    # lambda s=seq 的默认值就是该请求的 seq
    seq_map = {fn.__defaults__[0]: fn for ms, fn in timer.scheduled
               if ms == fr._PREFLIGHT_TIMEOUT_MS}
    seqs = sorted(seq_map)
    assert len(seqs) == 2
    seq_map[seqs[0]]()   # 只触发先挂起那条的超时兜底
    assert ensured == ["snk_A"]
    assert len(mgr._pending_items) == 1   # B 仍挂起等待


# ==================== 7. frps 感知回执时序与解析健壮性 ====================

def test_bg_refresh_emits_receipt_before_extras(client, monkeypatch):
    """后台 request_refresh 应在权威名单就绪后立即发回执，再拉 extras，不被 extras 拖慢。"""
    events = []

    def fake_get(url, *a, **k):
        if "/api/proxy/xtcp" in url:
            events.append("xtcp_req")
            return (200, '{"proxies":[{"name":"a","status":"online"}]}')
        events.append("extra_req")
        time.sleep(0.05)   # 模拟 extras 端点慢响应
        return (200, '{"proxies":[]}')

    monkeypatch.setattr(fa, "_http_get", fake_get)
    client.refresh_finished.connect(
        lambda st: events.append("receipt"), Qt.ConnectionType.DirectConnection)
    client.request_refresh()

    deadline = time.time() + 4.0
    while (not events or events[-1] != "extra_req" or len(events) < 11) and time.time() < deadline:
        if "receipt" in events and events.count("extra_req") >= 9:
            break
        time.sleep(0.01)
    assert "receipt" in events
    receipt_idx = events.index("receipt")
    first_extra_idx = events.index("extra_req")
    assert receipt_idx < first_extra_idx, f"回执晚于 extras: {events}"
    assert client.online("a") == "online"
    client.stop()


def test_dirty_numeric_fields_and_unknown_status_safe(client, monkeypatch):
    body = ('{"proxies":[{"name":"n1","status":"online","curConns":"bad",'
            '"todayTrafficIn":{"x":1}},'
            '{"name":"n2","status":"waiting"},'
            '{"name":"n3","status":"offline"}]}')
    monkeypatch.setattr(fa, "_http_get", lambda *a, **k: (200, body))
    assert client.refresh() == "ok"
    assert client.info("n1")["curConns"] == 0
    assert client.online("n1") == "online"
    # 未识别中间态返回 None 按未知放行，不误判 offline 拦截
    assert client.online("n2") is None
    assert client.online("n3") == "offline"


# ==================== 8. 探测器整轮互斥 ====================

def test_prober_run_once_no_reentrant_concurrent_rounds(monkeypatch):
    calls = []
    prober = None

    def fake_probe(host, port, timeout_ms):
        calls.append(port)
        if len(calls) == 1 and prober is not None:
            # 外层跑到第一条时尝试重入一轮：内层必须直接跳过，不再追加样本
            prober.run_once()
        return 25.0

    prober = vp.VisitorProber(targets_provider=lambda: {"snk_1": 40001, "snk_2": 40002})
    monkeypatch.setattr(vp, "ssh_response_ms", fake_probe)
    prober.run_once()
    # 只跑了外层一轮两条隧道，没有因重入多跑一轮
    assert calls == [40001, 40002]


# ==================== 9. 端口未就绪超时自动重试与诊断 ====================

def test_port_timeout_retries_once_then_reports_diagnosis(mgr, monkeypatch):
    """8s 端口未监听不再盲目开死 SSH 面板：先自动重试一次，仍不通给出诊断提示。"""
    opened = []
    ensured_calls = []
    bars = []
    monkeypatch.setattr(mgr, "ensure_visitor_async",
                        lambda snk, **kw: (ensured_calls.append(snk), kw["on_ready"](40001, False)))
    mgr._do_open = lambda *a, **kw: opened.append(a)
    mgr._notify = lambda title, msg, error=False, notifier=None, key=None: bars.append((title, msg, error))
    monkeypatch.setattr("core.frp_remote.port_bound", lambda p, host="127.0.0.1": False)
    monkeypatch.setattr(fr, "_PORT_READY_DEADLINE_MS", 0)
    monkeypatch.setattr(fr, "QTimer", type("_T", (), {
        "singleShot": staticmethod(lambda ms, fn: fn())}))
    # 诊断后台任务同步返回：frpc 在跑但端口没绑上
    mgr._frpc_process = MagicMock()
    monkeypatch.setattr(mgr, "_request_admin_api", lambda path, method="GET": (200, "ok"))
    mgr._run_bg = lambda job, on_done=None, on_error=None: on_done(job())

    mgr._open_after_preflight("ssh", "snk_z", "12-01", fr.SOURCE_SNK)

    assert opened == [], "端口未监听却打开了会话面板"
    assert len(ensured_calls) == 2, "应当先自动重试一次隧道应用"
    assert bars and bars[-1][0] == "隧道未就绪" and bars[-1][2] is True
    assert "未监听本地端口" in bars[-1][1]


@pytest.fixture
def quality(mgr, client, monkeypatch):
    """真实信号串起 frps、管理器和探测器，所有 I/O 使用替身。"""
    monkeypatch.setattr(fr, "conn_logger", MagicMock())
    mgr._frpc_process = MagicMock()
    mgr._request_admin_api = MagicMock(return_value=(0, ""))
    _add_visitor(mgr)
    prober = vp.VisitorProber()
    mgr._bind_quality(client, prober)
    return prober


def test_disappearance_drops_quality_and_unknown_does_not_recover(
        mgr, client, quality, monkeypatch):
    events = []
    mgr.tunnel_issue_changed.connect(lambda name, state: events.append(state))
    ssh = MagicMock(return_value=5)
    monkeypatch.setattr(vp, "ssh_response_ms", ssh)

    def refresh(status):
        body = '{"proxies":[{"name":"snk_1","status":"' + status + '"}]}'
        reply = (200, body) if status else (0, "")
        monkeypatch.setattr(fa, "_http_get", lambda *args: reply)
        client.refresh()

    refresh("online")
    quality.run_once()
    assert quality.stats("snk_1")["avg_ms"] == 5
    mgr._mark_prewarmed(["snk_1"])
    refresh("offline")
    assert "prewarmedAt" not in mgr.records()[0]
    assert quality.stats("snk_1")["samples"] == 0
    quality.run_once()
    assert ssh.call_count == 1
    refresh("")
    assert events == ["lost"]
    ssh.return_value = None
    quality.run_once()
    assert events == ["lost"]
    ssh.return_value = 17
    quality.run_once()
    assert events == ["lost", "ok"]
    assert quality.stats("snk_1")["avg_ms"] == 17


def test_unregistered_visitor_skips_probe_and_prewarm(mgr, client, quality, monkeypatch):
    monkeypatch.setattr(fa, "_http_get", lambda *args: (200, '{"proxies":[]}'))
    client.refresh()
    ssh = MagicMock(return_value=1)
    monkeypatch.setattr(vp, "ssh_response_ms", ssh)
    mgr.prewarm_async()
    quality.run_once()
    ssh.assert_not_called()
    assert "prewarmedAt" not in mgr.records()[0]
    assert quality.stats("snk_1")["samples"] == 0


def test_quality_invalidated_by_rebind_and_same_port_restart(mgr, quality, monkeypatch):
    monkeypatch.setattr(vp, "ssh_response_ms", lambda *args: 3)
    quality.run_once()
    old = mgr._quality_targets["snk_1"]
    mgr.register_visitor("snk_1", 40555)
    mgr._accept_prewarm([("snk_1", old)])
    assert "prewarmedAt" not in mgr.records()[0]
    assert quality.stats("snk_1")["samples"] == 0
    quality.run_once()
    target = mgr._quality_targets["snk_1"]
    mgr._accept_prewarm([("snk_1", target)])
    assert mgr.records()[0]["prewarmedAt"]
    assert quality.stats("snk_1")["samples"] == 1

    mgr.stop_frpc()
    mgr._frpc_process = MagicMock()
    mgr.frpc_state_changed.emit(True)
    mgr._accept_prewarm([("snk_1", target)])
    assert "prewarmedAt" not in mgr.records()[0]
    assert quality.stats("snk_1")["samples"] == 0


def test_probe_marks_bad_without_overview_and_requires_new_success(mgr, quality, monkeypatch):
    responses = iter([20, None, None, None, 9])
    monkeypatch.setattr(vp, "ssh_response_ms", lambda *args: next(responses))
    for _ in range(4):
        quality.run_once()
    assert mgr._tunnel_issues == {"snk_1"}
    assert quality.stats("snk_1")["grade"] == "bad"
    mgr._accept_prewarm([("snk_1", mgr._quality_targets["snk_1"])])
    assert "prewarmedAt" not in mgr.records()[0]
    assert mgr._tunnel_issues == {"snk_1"}
    quality.run_once()
    assert not mgr._tunnel_issues


@pytest.mark.parametrize("status", [0, 200, 500])
def test_late_reload_cannot_undo_manual_stop(mgr, monkeypatch, status):
    _add_visitor(mgr)
    mgr._frpc_process = MagicMock()
    mgr._applied_signature = "".join(mgr._common_config_lines(warn=False))
    callbacks = []
    mgr._run_bg = lambda job, on_done, on_error: callbacks.append(on_done)
    mgr._request_admin_api = MagicMock(return_value=(0, ""))
    mgr._restart_frpc = MagicMock()
    done = MagicMock()
    mgr.apply_async(done)
    mgr.stop_frpc()
    callbacks[0]((status, ""))
    mgr._restart_frpc.assert_not_called()
    done.assert_not_called()
    assert not mgr.is_running()


def test_manual_stop_cancels_preflight_and_port_wait(preflight_mgr, monkeypatch):
    mgr, ensured = preflight_mgr
    fake = PreflightFrps({"snk_A": None})
    monkeypatch.setattr(fa, "get_frps_client", lambda: fake)
    timer = FakeTimer()
    monkeypatch.setattr(fr, "QTimer", timer)
    mgr.open_session("ssh", "snk_A", "")
    ready = MagicMock()
    mgr.wait_ports_ready([40001], ready)
    mgr.stop_frpc()
    monkeypatch.setattr("core.frp_remote.port_bound", lambda port: True)
    fake.refresh_finished.emit("ok")
    for _, callback in timer.scheduled:
        callback()
    assert not ensured and not mgr._pending_items
    ready.assert_not_called()


def test_direct_session_with_same_port_survives_tunnel_close(mgr):
    from types import SimpleNamespace
    _add_visitor(mgr)
    tunnel = SimpleNamespace(_host="127.0.0.1", _port=40001)
    other = SimpleNamespace(_host="host.invalid", _port=40001, busy_state=lambda: (True, ""))
    direct = SimpleNamespace(_host="127.0.0.1", _port=40001, _frp_direct=True)
    panels = [tunnel, other, direct]
    mgr._session_window = SimpleNamespace(_panels=panels, isVisible=lambda: True,
                                          remove_session=panels.remove)
    assert mgr.sessions_on_port(40001) == [tunnel]
    assert not mgr.is_busy_on_port(40001)
    assert mgr.close_tunnel_sessions() == 1
    assert panels == [other, direct]


def test_disconnect_all_failure_rolls_back_and_never_reports_success(mgr, monkeypatch):
    from windows.remote_session import window

    _add_visitor(mgr)
    _add_visitor(mgr, name="off", port=40002, disabled=True)
    mgr._frpc_process = MagicMock()
    mgr.apply = MagicMock(side_effect=OSError("write failed"))
    mgr.close_tunnel_sessions = MagicMock()
    notices = MagicMock()
    monkeypatch.setattr(window, "get_session_manager", lambda: mgr)
    monkeypatch.setattr(window, "show_info_bar", notices)
    window.TunnelPanelWindow._on_stop_all(MagicMock())
    assert not mgr._visitors["snk_1"]["disabled"]
    assert mgr._visitors["off"]["disabled"]
    notices.assert_called_once()
    assert notices.call_args.args[1] == "error"


def _pump_until(app, condition):
    deadline = time.monotonic() + 2
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert condition()


def test_one_tunnel_for_both_protocols_and_no_duplicate_opens(mgr, quality, qapp, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def slow(*args):
        started.set()
        release.wait(2)
        return 18

    response = MagicMock(side_effect=slow)
    monkeypatch.setattr(vp, "ssh_response_ms", response)
    opened = []
    mgr.prepare_tunnel("snk_1", 40001, "ssh", lambda: opened.append("ssh"))
    assert started.wait(1)
    try:
        mgr.prepare_tunnel("snk_1", 40001, "sftp", lambda: opened.append("sftp"))
        mgr.prepare_tunnel("snk_1", 40001, "ssh", lambda: opened.append("duplicate"))
        quality.run_once()
        mgr._punch.feed("out", b"[visitor/xtcp.go:340] [snk_1] establishing nat hole connection successful\n",
                        mgr._visitors)
        assert not opened
    finally:
        release.set()
    _pump_until(qapp, lambda: not mgr._opening)
    assert opened == ["ssh", "sftp"]
    assert response.call_count == 1
    assert mgr.punch_stats()["first"] == 1
    assert quality.stats("snk_1")["samples"] == 1


@pytest.mark.parametrize("action", ["stop", "disable", "offline", "unregistered", "change", "delete"])
def test_pending_preparation_cancelled(mgr, client, quality, qapp, monkeypatch, action):
    started = threading.Event()
    finished = threading.Event()
    ready = MagicMock()

    def wait(snk, target, cancel):
        started.set()
        cancel.wait(2)
        finished.set()
        return 12

    monkeypatch.setattr(quality, "prepare_ssh", wait)
    mgr.prepare_tunnel("snk_1", 40001, "ssh", ready)
    assert started.wait(1)
    if action == "stop":
        mgr.stop_frpc()
    elif action == "disable":
        mgr._visitors["snk_1"]["disabled"] = True
        mgr.visitors_changed.emit()
    elif action == "offline":
        body = '{"proxies":[{"name":"snk_1","status":"offline"}]}'
        monkeypatch.setattr(fa, "_http_get", lambda *args: (200, body))
        client.refresh()
    elif action == "unregistered":
        monkeypatch.setattr(fa, "_http_get", lambda *args: (200, '{"proxies":[]}'))
        client.refresh()
    elif action == "change":
        mgr.register_visitor("snk_1", bind_port=40002)
    else:
        mgr.remove_visitor("snk_1")
    assert finished.wait(1)
    qapp.processEvents()
    assert not mgr._opening and not quality._foreground
    ready.assert_not_called()


def test_retries_exhausted_never_attempts_authentication(mgr, quality, qapp, monkeypatch):
    monkeypatch.setattr(vp, "_OPEN_DELAYS", (0, 0, 0))
    response = MagicMock(return_value=None)
    monkeypatch.setattr(vp, "ssh_response_ms", response)
    mgr._notify = MagicMock()
    ready = MagicMock()
    mgr.prepare_tunnel("snk_1", 40001, "ssh", ready)
    _pump_until(qapp, lambda: not mgr._opening)
    assert response.call_count == 3
    ready.assert_not_called()
    assert mgr._notify.call_args.kwargs["error"]
    assert mgr.punch_stats()["attempts"] == 0


def test_activity_follows_session_lifetime(mgr, quality, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now)
    assert not quality.warm_targets()
    monkeypatch.setattr(mgr, "sessions_on_port", lambda port: [object()])
    mgr._sync_quality()
    now += 3600
    assert "snk_1" in quality.warm_targets()
    monkeypatch.setattr(mgr, "sessions_on_port", lambda port: [])
    mgr._sync_quality()
    now += 899
    assert "snk_1" in quality.warm_targets()
    now += 2
    assert not quality.warm_targets()


def test_stun_applies_only_to_client_and_changes_restart_signature(mgr, monkeypatch):
    import tomllib

    cfg = {"frpc_server": dict(SETTINGS["frpc_server"])}
    monkeypatch.setattr(fr, "_load_settings", lambda: cfg)
    original = "".join(mgr._common_config_lines())
    assert "natHoleStunServer" not in original
    cfg["frpc_server"]["natHoleStunServer"] = "stun.example.org:3478"
    current = "".join(mgr._common_config_lines())
    assert original != current
    assert tomllib.loads(current)["natHoleStunServer"] == "stun.example.org:3478"
    assert "fallbackTo" not in mgr._visitor_blocks_text()
