# -*- coding: utf-8 -*-
"""跑视频面板统一动效参数与守卫。

只服务白名单动效（下拉/浮层菜单、选中态、局部展开收起、既有页面切换），
禁止弹窗 opacity 淡入、循环动画、弹性回弹与表格滚动动画。
关闭条件：面板动画开关关闭、大屏降级命中，或 Windows 系统关闭动画效果。
"""

import sys
import time

from PySide6.QtCore import QEasingCurve
from qfluentwidgets import MenuAnimationType

from core.design_tokens import UI_V2

DURATION_MS = int(UI_V2["motion"]["duration_ms"])
EASING_CURVE = UI_V2["motion"]["easing"]
OUT_CUBIC = QEasingCurve.Type.OutCubic

# SPI_GETCLIENTAREAANIMATION：Windows「视觉效果 / 动画效果」开关
_SPI_GETCLIENTAREAANIMATION, _SYS_CACHE_TTL = 0x1042, 2.0
_sys_cache = (0.0, True)


def _query_system_animation() -> bool:
    """读 Windows 系统动画偏好；非 Windows 或调用失败按允许处理，不阻断功能。"""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        enabled = wintypes.BOOL(True)
        ok = ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0)
        if not ok:
            return True
        return bool(enabled.value)
    except Exception:
        return True


def is_system_animation_enabled() -> bool:
    """带 2s 短缓存的系统动画偏好（高频 hover/菜单路径不必每次进 Win32）。"""
    global _sys_cache
    now = time.monotonic()
    if now - _sys_cache[0] < _SYS_CACHE_TTL:
        return _sys_cache[1]
    val = _query_system_animation()
    _sys_cache = (now, val)
    return val


def reset_system_cache() -> None:
    """测试改桩后清缓存。"""
    global _sys_cache
    _sys_cache = (0.0, True)


def motion_enabled(panel: str = "video", widget=None) -> bool:
    """当前是否允许播放跑视频过渡动画。任何开关异常按关闭处理（宁缺毋滥防卡顿）。"""
    try:
        from core import perf
        if not perf.get_animation(panel):
            return False
        if perf.is_bigscreen_mode():
            return False
        if widget is not None:
            try:
                if perf._over_dpi_degrade(widget):
                    return False
            except Exception:
                pass
    except Exception:
        return False
    return is_system_animation_enabled()


def menu_ani_type(panel: str = "video", widget=None) -> MenuAnimationType:
    """菜单动画类型：禁用时返回 NONE 跳过整个动画管线（qfw exec 忽略 ani 只看 aniType）。"""
    return (MenuAnimationType.DROP_DOWN if motion_enabled(panel, widget)
            else MenuAnimationType.NONE)


__all__ = [
    "DURATION_MS", "EASING_CURVE", "OUT_CUBIC",
    "is_system_animation_enabled", "reset_system_cache",
    "motion_enabled", "menu_ani_type",
]
