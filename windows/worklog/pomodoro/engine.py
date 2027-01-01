# -*- coding: utf-8 -*-
"""番茄钟状态机与配置清洗，不依赖 Qt，便于单测直接驱动时钟。"""
from __future__ import annotations

import time

PHASE_FOCUS = "focus"
PHASE_SHORT = "short_break"
PHASE_LONG = "long_break"

PHASE_LABELS = {
    PHASE_FOCUS: "专注",
    PHASE_SHORT: "短休息",
    PHASE_LONG: "长休息",
}

DEFAULT_SETTINGS = {
    "focus_min": 25,
    "short_min": 5,
    "long_min": 15,
    "rounds": 4,
    "auto_log": True,
    "auto_next": False,
    "notify": True,
}

_SETTING_BOUNDS = {
    "focus_min": (1, 180),
    "short_min": (1, 60),
    "long_min": (1, 120),
    "rounds": (2, 12),
}


def normalize_settings(raw) -> dict:
    """合并缺省设置并把分钟数和轮数钳在可用范围，布尔开关强制成 bool。"""
    src = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_SETTINGS)
    for key, (low, high) in _SETTING_BOUNDS.items():
        try:
            value = int(src.get(key, out[key]))
        except (TypeError, ValueError):
            value = out[key]
        out[key] = min(max(value, low), high)
    for key in ("auto_log", "auto_next", "notify"):
        if key in src:
            out[key] = bool(src[key])
    return out


def load_day_stats(raw, today: str) -> dict:
    """读取当日专注统计，日期不是今天或格式损坏时归零。"""
    empty = {"date": today, "sessions": 0, "minutes": 0}
    if not isinstance(raw, dict) or raw.get("date") != today:
        return empty
    try:
        sessions = max(0, int(raw.get("sessions", 0)))
        minutes = max(0, int(raw.get("minutes", 0)))
    except (TypeError, ValueError):
        return empty
    return {"date": today, "sessions": sessions, "minutes": minutes}


def format_clock(seconds) -> str:
    """剩余秒数转 mm:ss，不足一秒按一秒向上取整，避免界面提前跳到 00:00。"""
    total = max(0, int(seconds + 0.999))
    return "%02d:%02d" % (total // 60, total % 60)


class PomodoroEngine:
    """专注与休息循环的计时状态机，时钟可注入用于测试。"""

    def __init__(self, settings=None, clock=None):
        self._clock = clock or time.monotonic
        self.settings = normalize_settings(settings)
        self.phase = PHASE_FOCUS
        self.running = False
        self.cycle_done = 0
        self._total = float(self.duration(PHASE_FOCUS))
        self._remaining = self._total
        self._deadline = None

    def duration(self, phase=None) -> int:
        key = {PHASE_FOCUS: "focus_min", PHASE_SHORT: "short_min",
               PHASE_LONG: "long_min"}[phase or self.phase]
        return int(self.settings[key]) * 60

    def remaining(self) -> float:
        """当前阶段剩余秒数，运行中按截止时刻实时回算。"""
        if self.running and self._deadline is not None:
            return max(0.0, self._deadline - self._clock())
        return max(0.0, float(self._remaining))

    def elapsed(self) -> float:
        return max(0.0, self._total - self.remaining())

    def progress(self) -> float:
        return min(1.0, max(0.0, self.elapsed() / (self._total or 1)))

    def start(self):
        if self.running:
            return
        if self._remaining <= 0:
            self._total = float(self.duration())
            self._remaining = self._total
        self._deadline = self._clock() + self._remaining
        self.running = True

    def pause(self):
        if not self.running:
            return
        self._remaining = self.remaining()
        self.running = False
        self._deadline = None

    def toggle(self) -> bool:
        if self.running:
            self.pause()
        else:
            self.start()
        return self.running

    def reset(self):
        """重置当前阶段计时，不改动阶段与已完成轮数。"""
        self.running = False
        self._deadline = None
        self._total = float(self.duration())
        self._remaining = self._total

    def reset_cycle(self):
        """回到专注阶段并清空本轮计数。"""
        self.running = False
        self._deadline = None
        self.phase = PHASE_FOCUS
        self.cycle_done = 0
        self._total = float(self.duration())
        self._remaining = self._total

    def skip(self) -> str:
        """跳过当前阶段且不计入完成数，返回跳转后的阶段。"""
        self.running = False
        self._deadline = None
        if self.phase == PHASE_LONG:
            self.cycle_done = 0
            self.phase = PHASE_FOCUS
        elif self.phase == PHASE_SHORT:
            self.phase = PHASE_FOCUS
        else:
            self.phase = PHASE_SHORT
        self._total = float(self.duration())
        self._remaining = self._total
        return self.phase

    def update_settings(self, settings) -> dict:
        """写入新设置；空闲时按新时长重排当前阶段，运行中只影响后续阶段。"""
        self.settings = normalize_settings(settings)
        if not self.running:
            self._total = float(self.duration())
            self._remaining = self._total
        return dict(self.settings)

    def _next_after(self, finished: str) -> str:
        if finished == PHASE_FOCUS:
            return (PHASE_LONG if self.cycle_done >= self.settings["rounds"]
                    else PHASE_SHORT)
        return PHASE_FOCUS

    def tick(self, now=None):
        """推进时钟；当前阶段到点时切到下一阶段并返回事件，否则返回 None。"""
        if not self.running:
            return None
        current = self._clock() if now is None else now
        if self._deadline is not None and current < self._deadline:
            return None
        finished = self.phase
        finished_total = self._total
        focus_done = finished == PHASE_FOCUS
        if focus_done:
            self.cycle_done += 1
        elif finished == PHASE_LONG:
            self.cycle_done = 0
        next_phase = self._next_after(finished)
        self.phase = next_phase
        self.running = False
        self._deadline = None
        self._total = float(self.duration())
        self._remaining = self._total
        return {
            "finished": finished,
            "next_phase": next_phase,
            "focus_done": focus_done,
            "minutes": (int(round(finished_total / 60.0))
                        if focus_done else 0),
            "cycle_done": self.cycle_done,
        }


__all__ = ["PHASE_FOCUS", "PHASE_SHORT", "PHASE_LONG", "PHASE_LABELS",
           "DEFAULT_SETTINGS", "normalize_settings", "load_day_stats",
           "format_clock", "PomodoroEngine"]
