"""验证本机 XTCP 调度、STUN 诊断和 frpc 打洞统计。"""
import threading
import time
from unittest.mock import MagicMock

import pytest

import core.visitor_probe as vp
from core.frp_p2p import PunchHistory, port_bound, stun_endpoint, stun_result


@pytest.mark.parametrize("raw,expected", [
    ("", ""), (" stun.example.org:3478 ", "stun.example.org:3478"),
    ("127.0.0.1:3478", "127.0.0.1:3478"), ("[::1]:9000", "[::1]:9000"),
])
def test_stun_endpoint(raw, expected):
    assert stun_endpoint(raw) == expected


@pytest.mark.parametrize("value", [
    "stun.example.org", ":80", "host:0", "host:65536", "udp://host:3478",
    "user@host:3478", "host:123\nbad:80", "--help:80", "999.0.0.1:80", "[xx]:1",
])
def test_stun_invalid(value):
    with pytest.raises(ValueError):
        stun_endpoint(value)


def test_stun_parses_exit_zero_errors_and_omits_addresses():
    output = ("Your NAT type is: EasyNAT\nBehavior is: BehaviorNoChange\n"
              "External address is: [192.0.2.1:2000]\nLocal address is: 127.0.0.1:33000\n")
    ok, detail = stun_result(output)
    assert ok and "EasyNAT" in detail and "BehaviorNoChange" in detail
    assert "192.0" not in detail and "127.0" not in detail
    for response in ("discover error: timeout", "can not get enough addresses", "", "unknown"):
        assert not stun_result(response)[0]


def test_passive_port_check_never_opens_a_connection(monkeypatch):
    sock = MagicMock()
    sock.__enter__.return_value = sock
    monkeypatch.setattr("core.frp_p2p.socket.socket", lambda: sock)
    assert not port_bound(40001)
    import errno
    sock.bind.side_effect = OSError(errno.EADDRINUSE, "already bound")
    assert port_bound(40001)
    sock.connect.assert_not_called()
    sock.connect_ex.assert_not_called()


def test_log_frames_and_punch_denominators(monkeypatch):
    now = 100
    monkeypatch.setattr(time, "monotonic", lambda: now)
    history = PunchHistory()
    names = {"a", "b"}

    def event(name, text):
        return f"[I] [visitor/xtcp.go:340] [client] [{name}] {text}\r\n".encode()

    ok = event("a", "establishing nat hole connection successful, sid [id]")
    fail = event("a", "make hole error: timeout")
    history.begin("a")
    history.finish("a")
    assert history.stats()["requests"] == 0
    history.begin("a")
    assert not history.feed("out", ok[:25], names)
    assert not history.feed("err", event("a", "open tunnel error: timeout"), names)
    now += .1
    assert history.feed("out", ok[25:], names)
    history.finish("a")
    history.begin("a")
    now += .3
    assert history.feed("out", fail + ok, names)
    history.finish("a")
    history.begin("a")
    history.feed("err", fail + fail, names)
    history.finish("a")
    history.feed("out", event("unknown", "make hole error: failed"), names)
    history.feed("out", event("b", "nathole prepare error: timeout"), names)
    assert history.stats("a") == dict(
        attempts=5, success=2, requests=3, connected=2, first=1,
        avg_ms=pytest.approx(200), p95_ms=pytest.approx(300))
    assert history.stats()["attempts"] == 6
    assert history.stats("b")["requests"] == 0


def test_restart_drops_partial_output_and_cancelled_requests():
    history = PunchHistory()
    history.begin("a")
    history.feed("out", b"[xtcp.go:10] [a] make hole ", {"a"})
    history.reset_process()
    history.feed("out", b"error: timeout\n", {"a"})
    assert history.stats()["attempts"] == 0
    history.begin("a")
    history.feed("out", b"[xtcp.go:10] [a] nathole precheck error: timeout\n", {"a"})
    history.cancel("a")
    history.finish("a")
    assert history.stats()["requests"] == 0


@pytest.fixture
def prober():
    p = vp.VisitorProber()
    p.set_targets({"a": (40001, object()), "b": (40002, object()), "c": (40003, object())})
    return p


def test_only_active_and_recent_keep_warm_manual_can_probe_idle(prober, monkeypatch):
    now = 10
    monkeypatch.setattr(time, "monotonic", lambda: now)
    calls = []
    monkeypatch.setattr(vp, "ssh_response_ms", lambda h, port, t: calls.append((port, t)) or 25)
    prober.set_activity({"a"}, {"b": now + 900})
    assert set(prober.warm_targets()) == {"a", "b"}
    stop = threading.Event()
    prober._run_round(stop)
    assert calls == [(40001, 8000), (40002, 8000)]
    now += 30
    prober._run_round(stop)
    assert calls[2:] == [(40001, 1500)]
    now += 30
    prober._run_round(stop)
    assert calls[3:] == [(40001, 1500), (40002, 1500)]
    now += 900
    assert set(prober.warm_targets()) == {"a"}
    prober.run_once()
    assert calls[-1] == (40003, 8000)


def test_failed_automatic_attempts_are_limited_and_manual_still_works(prober, monkeypatch):
    now = 1000
    monkeypatch.setattr(time, "monotonic", lambda: now)
    probe = MagicMock(return_value=None)
    monkeypatch.setattr(vp, "ssh_response_ms", probe)
    prober.set_activity({"a"}, {})
    stop = threading.Event()
    for _ in range(28):
        prober._run_round(stop)
        now += 30
    assert probe.call_count == 12
    prober.run_once()
    assert probe.call_count == 15
    now += 3600
    prober._run_round(stop)
    assert probe.call_count == 16


def test_manual_retry_policy_and_recovery(prober, monkeypatch):
    stop = MagicMock()
    stop.wait.return_value = stop.is_set.return_value = False
    probe = MagicMock(side_effect=[None, None, 21])
    monkeypatch.setattr(vp, "ssh_response_ms", probe)
    target = prober._targets["a"]
    assert prober.prepare_ssh("a", target, stop) == 21
    assert [c.args[0] for c in stop.wait.call_args_list] == [0, 2, 5]
    assert [c.args[2] for c in probe.call_args_list] == [8000, 8000, 8000]
    assert prober.stats("a")["verdict"] == "ok"
    assert prober.prepare_ssh("a", target, stop) == 21
    assert probe.call_count == 3


def test_concurrent_warmup_and_foreground_share_result(prober, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def respond(*args):
        started.set()
        release.wait(2)
        return 15

    probe = MagicMock(side_effect=respond)
    monkeypatch.setattr(vp, "ssh_response_ms", probe)
    target = prober._targets["a"]
    prober.set_activity({"a"}, {})
    warm = threading.Thread(target=prober.prewarm, args=("a", target))
    warm.start()
    assert started.wait(1)
    results = []
    user = threading.Thread(target=lambda: results.append(
        prober.prepare_ssh("a", target, threading.Event())))
    user.start()
    try:
        prober._run_round(threading.Event())
    finally:
        release.set()
        warm.join(2)
        user.join(2)
    assert results == [15]
    assert probe.call_count == 1
    assert prober.stats("a")["samples"] == 0
