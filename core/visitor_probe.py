# -*- coding: utf-8 -*-
"""XTCP visitor 连接质量探测——本地 bindPort TCP connect RTT。"""
from __future__ import annotations

import socket
import threading
import time
from collections import deque

from PySide6.QtCore import QObject, Signal

# 评级阈值与探测参数默认值；frp_quality 配置可覆盖 timeout/interval/fail_bad
_GOOD_MS = 60        # ≤60ms 且丢失<5% → 优
_NICE_MS = 150       # ≤150ms → 良
_FAIR_MS = 300       # ≤300ms → 一般
_RING_POINTS = 120
_DEFAULT_TIMEOUT_MS = 800
_DEFAULT_INTERVAL_SEC = 30
_DEFAULT_FAIL_BAD = 3
_MAX_INTERVAL_SEC = 600
# 冷洞首拍长超时：从未连过的隧道首个 connect 要承担 1~3s XTCP 打洞，套 800ms 口径必然判超时；给足 3s 顺带把洞打穿，结果不进质量样本
_COLD_FIRST_TIMEOUT_MS = 3000


def _load_quality() -> dict:
    """读取 frp_quality 配置并夹逼到安全区间，坏配置一律回落默认值。探测是旁路功能，任何一项配错都不该影响被观测的隧道本身，因此这里吞掉异常、逐项夹逼，而不是校验失败就抛给调用方。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        q = app_settings.get("frp_quality") or {}
    except Exception:
        q = {}
    if not isinstance(q, dict):
        q = {}
    # 夹逼而非只做类型转换：手改配置可能写出 0 或 99999，前者让探测空转，后者会把每一轮都拖成分钟级
    def _int(key, default, lo, hi):
        try:
            v = int(q.get(key) or default)
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))
    return {
        "enabled": bool(q.get("enabled", True)),
        "interval_sec": _int("interval_sec", _DEFAULT_INTERVAL_SEC, 5,
                             _MAX_INTERVAL_SEC),
        "timeout_ms": _int("timeout_ms", _DEFAULT_TIMEOUT_MS, 100, 5000),
        "fail_bad": _int("fail_bad", _DEFAULT_FAIL_BAD, 2, 10),
    }


def tcp_connect_rtt_ms(host: str, port: int, timeout_ms: int) -> float | None:
    """测一次到目标端口的 TCP connect 耗时，失败或超时返回 None。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    deadline = timeout_ms / 1000.0
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # 关掉 Nagle：握手只有一两个往返，等凑包只会虚增 RTT 读数
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(deadline)
    start = time.perf_counter()
    # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
    try:
        sock.connect((host, int(port)))
        return (time.perf_counter() - start) * 1000.0
    except OSError:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


class VisitorProber(QObject):
    """visitor RTT 探测调度器，进程级唯一实例，由 get_prober() 持有。"""

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    sample = Signal(str, object)   # (snk, rtt_ms 或 None=超时)
    changed = Signal()             # 一轮探测完成
    verdict_changed = Signal(str)  # snk 判定翻转时告警刷新

    def __init__(self, targets_provider=None, parent=None):
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        super().__init__(parent)
        self._targets_provider = targets_provider or self._default_targets
        # 探测线程写、UI 线程读，deque 本身不保证跨线程安全，必须配锁
        self._lock = threading.Lock()
        # 整轮互斥锁：防止手动「立即探测一轮」和 30s 周期轮并发打同一批 bindPort 互相抢洞
        self._run_lock = threading.Lock()
        # snk -> {"rtts": deque[float|None], "bad_streak": int, "verdict": str}
        self._data: dict = {}
        self._stop = threading.Event()
        self._stop.set()
        self._thread: threading.Thread | None = None
        self._timeout_ms = _DEFAULT_TIMEOUT_MS
        self._fail_bad = _DEFAULT_FAIL_BAD

    # 生命周期

    def start(self):
        q = _load_quality()
        # 未启用或已在运行就直接返回：重复 start 不能起出第二个线程
        if not q["enabled"] or self._thread is not None:
            return
        # 构造时把超时与重试和运行字段存到 self 上，整个对象生命周期都能用
        self._timeout_ms = q["timeout_ms"]
        self._fail_bad = q["fail_bad"]
        # 先清停止标志再起线程，否则新线程第一轮 wait 立刻返回就直接退出
        self._stop.clear()
        self._interval = q["interval_sec"]
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="visitor-probe")
        self._thread.start()

    def stop(self):
        self._stop.set()
        # join 必须带超时：探测可能正卡在一次 connect 上，无限等待会拖住退出流程
        th, self._thread = self._thread, None
        if th is not None and th.is_alive():
            th.join(timeout=2.0)

    @property
    def running(self) -> bool:
        return self._thread is not None

    def _run(self):
        # 启动只短等 2s 就探首轮：等满 interval 会让刚打开的页面空转半分钟，frpc 通常已在运行，秒级就能出样本；targets 为空时 run_once 自然 no-op
        if self._stop.wait(2.0):
            return
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                pass  # 调度线程永不因单轮异常而死
            if self._stop.wait(self._interval):
                break

    # 探测

    def _default_targets(self) -> dict:
        """返回 {snk: bindPort}，只含 frpc 运行中且已注册的 visitor。任一环取不到都返回空字典，让 run_once 退化成 no-op；探测失败不该反过来影响会话管理。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core.frp_remote import get_session_manager
            m = get_session_manager()
            if not m.is_running():
                return {}
            # 跳过 disabled：隧道已摘除、端口未监听，探测只会制造无意义的超时样本
            return {r["serverName"]: int(r.get("bindPort") or 0)
                    for r in m.records()
                    if r.get("bindPort") and not r.get("disabled")}
        except Exception:
            return {}

    def run_once(self):
        """串行探完一轮。connect 走注入的 tcp_connect_rtt_ms。语义 = 完整一轮，与调度线程启停无关。"""
        # 上一轮还在跑就直接跳过本轮，不对同一端口并发 connect 干扰打洞
        if not self._run_lock.acquire(blocking=False):
            return
        try:
            self._run_once_locked()
        finally:
            self._run_lock.release()

    def _run_once_locked(self):
        # 先拷一份：provider 可能返回共享字典，探测期间被改会在迭代时抛异常
        targets = dict(self._targets_provider() or {})
        # 模块级名延迟解析：单测 monkeypatch visitor_probe.tcp_connect_rtt_ms 注入假结果
        probe = globals()["tcp_connect_rtt_ms"]
        seen_stale = False
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            stale = [k for k in self._data if k not in targets]
            for k in stale:
                # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
                self._data.pop(k, None)  # 隧道消失：样本随之清理
                seen_stale = True
        # 本轮没有可探隧道：只有清理过样本时才通知 UI，否则会刷出大量空刷新
        if not targets:
            if seen_stale:
                self.changed.emit()
            return
        for snk, port in targets.items():
            # 冷洞首拍判定：该 snk 从未探测过 → 用长超时 connect，给首次 XTCP 打洞留足时间
            with self._lock:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                ent = self._data.get(snk)
                cold = ent is None or not ent.get("warmed")
            timeout_ms = (max(self._timeout_ms, _COLD_FIRST_TIMEOUT_MS)
                          if cold else self._timeout_ms)
            try:
                # 固定连本地回环：visitor 的 bindPort 只监听 127.0.0.1，连远端地址测到的是链路质量而不是打洞质量
                rtt = probe("127.0.0.1", port, timeout_ms)
            except Exception:
                rtt = None
            # 这一段连着处理业务方法调用和结果通知，前后顺序接起来看更清楚
            self._record(snk, rtt, cold=cold)
            self.sample.emit(snk, rtt)
        self.changed.emit()

    def _record(self, snk: str, rtt, cold: bool = False):
        """把一次探测结果并入样本，并在判定翻转时通知界面。判定是有状态的：连续 fail_bad 次超时才置 bad，任意一次成功立刻回 ok；中间的超时样本保留为 None 用来算丢失率，因此不能直接丢弃。"""
        flip = None
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            ent = self._data.setdefault(snk, {
                "rtts": deque(maxlen=_RING_POINTS),
                "bad_streak": 0, "verdict": "unknown"})
            if cold:
                # 无论成败，本轮起视为「已暖」：冷首拍只此一次，后续轮次回归正常 800ms 口径
                ent["warmed"] = True
                if rtt is None:
                    # 冷洞首拍超时：打洞未完成≠隧道异常，不进样本、不计连续失败；记个标志供界面悬浮诊断
                    ent["cold_timeout"] = True
                    return
            ent["cold_timeout"] = False
            ent["rtts"].append(rtt)
            if rtt is None:
                ent["bad_streak"] += 1
            else:
                ent["bad_streak"] = 0
            bad = ent["bad_streak"] >= self._fail_bad
            # 未达阈值时的超时不改写判定：一次抖动不该把「良」直接打成「异常」
            new_v = "bad" if bad else ("ok" if rtt is not None
                                       else ent["verdict"])
            if new_v != ent["verdict"]:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                ent["verdict"] = new_v
                flip = snk
        if flip:
            self.verdict_changed.emit(flip)

    # 查询主线程 UI 侧

    def stats(self, snk: str) -> dict:
        """返回单隧道质量快照，grade 由平均 RTT 与丢失率共同决定。p95 取排序后的近似秩位，样本少于 20 条时只是参考值；verdict 为 bad 时直接压过 RTT 分级，不再用平均值粉饰成「良」。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            ent = self._data.get(snk)
            rtts = list(ent["rtts"]) if ent else []
            verdict = ent["verdict"] if ent else "unknown"
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        good = [r for r in rtts if r is not None]
        n = len(rtts)
        avg = sum(good) / len(good) if good else None
        p95 = None
        if good:
            # 近似秩位而不是插值：样本量小时插值会显得比实测更平滑
            srt = sorted(good)
            p95 = srt[min(len(srt) - 1, int(round(0.95 * (len(srt) - 1))))]
        grade = "unknown"
        # 判过异常就直接压到最差档：连不上不该因为历史均值漂亮而显示为良
        if verdict == "bad":
            grade = "bad"
        elif avg is not None and n:
            loss = (n - len(good)) / n
            if grade != "bad" and avg <= _GOOD_MS and loss < 0.05:
                grade = "good"
            elif avg <= _NICE_MS:
                grade = "nice"
            elif avg <= _FAIR_MS:
                grade = "fair"
            else:
                grade = "poor"
        cold_timeout = bool(ent.get("cold_timeout")) if ent else False
        return {"verdict": verdict, "grade": grade, "avg_ms": avg,
                "p95_ms": p95, "samples": n, "ok": len(good),
                "recent": rtts[-20:], "cold_timeout": cold_timeout}

    def verdict(self, snk: str) -> str:
        """读当前判定，从未探测过的隧道返回 unknown。调用方据此显示「未测」，与「已测且正常」区分开，否则新建隧道会被误报成绿色。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            ent = self._data.get(snk)
            return ent["verdict"] if ent else "unknown"


_prober: VisitorProber | None = None


def get_prober() -> VisitorProber:
    """取进程级探测单例，首次调用时创建。单例是刻意的：探测线程会向所有窗口发信号，多实例会重复打洞并互相覆盖样本，还会让每个页面各自维护一条停不掉的线程。"""
    global _prober
    if _prober is None:
        _prober = VisitorProber()
    return _prober
