"""测量 XTCP 访客收到远端 SSH 版本行的耗时。"""
from __future__ import annotations

import math
import re
import socket
import threading
import time
from collections import deque

from PySide6.QtCore import QObject, Signal

_RING_POINTS = 120
_DEFAULT_TIMEOUT_MS = 800
_DEFAULT_INTERVAL_SEC = 30
_DEFAULT_FAIL_BAD = 3
_COLD_FIRST_TIMEOUT_MS = 3000
_SSH_VERSION = re.compile(rb"SSH-(?:2\.0|1\.99)-[!-~]+(?: [^\x00\r\n]*)?\r?\n")


def _load_quality() -> dict:
    """限制探测频率和超时，忽略损坏的配置项。"""
    try:
        from core import app_settings
        q = app_settings.get("frp_quality") or {}
    except Exception:
        q = {}
    if not isinstance(q, dict):
        q = {}

    def bounded(key, default, lo, hi):
        try:
            value = int(q.get(key) or default)
        except (TypeError, ValueError):
            value = default
        return max(lo, min(hi, value))

    return {
        "enabled": bool(q.get("enabled", True)),
        "interval_sec": bounded("interval_sec", _DEFAULT_INTERVAL_SEC, 5, 600),
        "timeout_ms": bounded("timeout_ms", _DEFAULT_TIMEOUT_MS, 100, 5000),
        "fail_bad": bounded("fail_bad", _DEFAULT_FAIL_BAD, 2, 10),
    }


def tcp_connect_rtt_ms(host: str, port: int, timeout_ms: int) -> float | None:
    """仅测 TCP 建连，保留给本地监听诊断。"""
    try:
        with socket.socket() as sock:
            sock.settimeout(timeout_ms / 1000)
            start = time.perf_counter()
            sock.connect((host, int(port)))
            return (time.perf_counter() - start) * 1000
    except (OSError, ValueError, OverflowError):
        return None


def ssh_response_ms(host: str, port: int, timeout_ms: int) -> float | None:
    """从连接访客端口计时到收到完整 SSH 版本行，不发送凭据。"""
    try:
        with socket.socket() as sock:
            # frpc 接受本地连接后才开始打洞，读版本行和建连共用截止时间。
            sock.settimeout(timeout_ms / 1000)
            start = time.perf_counter()
            deadline = start + timeout_ms / 1000
            sock.connect((host, int(port)))

            # SSH 允许版本行之前有提示文字，限制总读取量，兼容分包和粘包。
            pending = b""
            budget = 4096
            while budget:
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return None
                sock.settimeout(remaining)
                chunk = sock.recv(min(512, budget))
                if not chunk:
                    return None
                budget -= len(chunk)
                pending += chunk
                while b"\n" in pending:
                    line, _, pending = pending.partition(b"\n")
                    if line.startswith(b"SSH-"):
                        end = time.perf_counter()
                        if (end <= deadline and len(line) < 255
                                and _SSH_VERSION.fullmatch(line + b"\n")):
                            return (end - start) * 1000
                        return None
    except (OSError, ValueError, OverflowError):
        return None
    return None


class VisitorProber(QObject):
    """按访客和端口保存最近 120 次 SSH 响应结果。"""

    sample = Signal(str, object)
    changed = Signal()
    verdict_changed = Signal(str)

    def __init__(self, targets_provider=None, parent=None):
        super().__init__(parent)
        self._targets_provider = targets_provider
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._data = {}
        self._targets = {}
        self._thread = None
        self._stop = threading.Event()
        self._interval = _DEFAULT_INTERVAL_SEC
        self._timeout_ms = _DEFAULT_TIMEOUT_MS
        self._fail_bad = _DEFAULT_FAIL_BAD

    def start(self):
        q = _load_quality()
        if not q["enabled"] or self.running:
            return
        self._timeout_ms = q["timeout_ms"]
        self._fail_bad = q["fail_bad"]
        self._interval = q["interval_sec"]

        # 每次启动独享停止标记，快速暂停再启动时旧线程不能继续下一轮。
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,),
                                        daemon=True, name="visitor-probe")
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None

    @property
    def interval_sec(self) -> int:
        return self._interval

    def _run(self, stop):
        delay = 2.0
        while not stop.wait(delay):
            try:
                self._run_round(stop)
            except Exception:
                # 目标提供方临时不可用时保留下一轮调度。
                pass
            delay = self._interval

    def set_targets(self, targets: dict):
        """管理器在主线程发布可探目标，变更时立即丢弃旧样本。"""
        with self._lock:
            self._targets = dict(targets)
            for snk in list(self._data):
                if self._data[snk]["target"] != targets.get(snk):
                    del self._data[snk]

    def _sync_provider(self):
        if self._targets_provider is not None:
            self.set_targets({snk: (port, None) for snk, port in
                              (self._targets_provider() or {}).items()})

    def run_once(self):
        """手动探测一轮，和周期探测互斥。"""
        self._run_round(None)

    def _recent_entry(self, snk):
        """持锁清理过期窗口，避免恢复探测后把旧样本算回来。"""
        ent = self._data.get(snk)
        if not ent:
            return None

        # 大量目标都超时时，串行一轮可能超过 90 秒，不能把每轮都当成首次探测。
        budget = len(self._targets) * max(_COLD_FIRST_TIMEOUT_MS, self._timeout_ms) / 1000
        ttl = max(90, 3 * self._interval, budget + 2 * self._interval)
        if time.monotonic() - ent["updated"] > ttl:
            del self._data[snk]
            return None
        return ent

    def _run_round(self, stop):
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            self._sync_provider()
            with self._lock:
                targets = self._targets
            for snk, target in targets.items():
                if stop and stop.is_set():
                    return
                with self._lock:
                    if self._targets.get(snk) != target:
                        continue
                    cold = self._recent_entry(snk) is None
                timeout = max(self._timeout_ms, _COLD_FIRST_TIMEOUT_MS) if cold else self._timeout_ms
                ms = ssh_response_ms("127.0.0.1", target[0], timeout)
                if stop and stop.is_set():
                    return
                self._sync_provider()
                self._record(snk, target, ms, cold)
            self.changed.emit()
        finally:
            self._run_lock.release()

    def _record(self, snk, target, ms, cold):
        # 探测期间可能已经停机、换端口或删除后重建了同名访客。
        with self._lock:
            if self._targets.get(snk) != target:
                return
            ent = self._data.setdefault(snk, {
                "target": target, "rtts": deque(maxlen=_RING_POINTS),
                "bad_streak": 0, "verdict": "unknown"})
            ent["updated"] = time.monotonic()
            ent["cold_timeout"] = cold and ms is None
            old = ent["verdict"]
            # 首轮打洞失败留给下轮复核，之后每次失败都计入成功率。
            if not ent["cold_timeout"]:
                ent["rtts"].append(ms)
                ent["bad_streak"] = ent["bad_streak"] + 1 if ms is None else 0
                if ent["bad_streak"] >= self._fail_bad:
                    ent["verdict"] = "bad"
                elif ms is not None:
                    ent["verdict"] = "ok"
            flipped = old != ent["verdict"]
        if flipped:
            self.verdict_changed.emit(snk)
        self.sample.emit(snk, ms)

    def stats(self, snk: str) -> dict:
        """均值与 P95 只计成功响应，成功率使用整个窗口。"""
        with self._lock:
            ent = self._recent_entry(snk)
            values = list(ent["rtts"]) if ent else []
            verdict = ent["verdict"] if ent else "unknown"
            cold_timeout = bool(ent and ent["cold_timeout"])

        good = sorted(v for v in values if v is not None)
        n = len(values)
        avg = p95 = None
        grade = "unknown"
        if verdict == "bad":
            grade = "bad"
        elif good:
            avg = sum(good) / len(good)
            p95 = good[math.ceil(len(good) * 0.95) - 1]
            # 两项都达标才进入该档，频繁失败的快速响应不能评为良好。
            rate = len(good) / n
            if avg <= 60 and rate > 0.95:
                grade = "good"
            elif avg <= 150 and rate >= 0.90:
                grade = "nice"
            elif avg <= 300 and rate >= 0.80:
                grade = "fair"
            else:
                grade = "poor"
        return {"verdict": verdict, "grade": grade, "avg_ms": avg,
                "p95_ms": p95, "samples": n, "ok": len(good),
                "recent": values[-20:], "cold_timeout": cold_timeout}

    def verdict(self, snk: str) -> str:
        return self.stats(snk)["verdict"]


_prober: VisitorProber | None = None


def get_prober() -> VisitorProber:
    """主窗口与弹出面板共用一份探测结果。"""
    global _prober
    if _prober is None:
        _prober = VisitorProber()
    return _prober
