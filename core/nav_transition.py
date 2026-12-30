# -*- coding: utf-8 -*-
"""统一页面栈切换过渡引擎：快速连点时每一跳都重起 300ms 动画，中间页根本来不及看清就互相打断。"""
from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPoint, QPropertyAnimation
from PySide6.QtWidgets import QStackedWidget, QWidget

# 一级与二级页面共用同一组过渡参数，保证跨模块与模块内切换观感一致
TRANSITION_DURATION_MS = 150
TRANSITION_OFFSET_Y = 18
COALESCE_WINDOW_MS = 140


def default_over_degrade(widget: QWidget) -> bool:
    """默认大屏/超高 DPI 降级判定。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import perf
        return bool(perf._over_dpi_degrade(widget))
    except Exception:
        return False


def default_anim_enabled(panel: str | None = None) -> bool:
    """默认读取性能设置里的动画总开关。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import perf
        return bool(perf.get_animation(panel))
    except Exception:
        return True


def _widget_alive(widget: QWidget | None) -> bool:
    """判断 Python 包装对应的 C++ QWidget 是否仍存在。"""
    if widget is None:
        return False
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


class PageStackTransition:
    """单个 QStackedWidget / PopUpAniStackedWidget 实例的切换过渡控制器。Thread Safety:只在 GUI 线程使用，调用方需为 Qt 主线程或对应 widget 的亲和线程。"""

    def __init__(
        self,
        stack: QStackedWidget,
        over_degrade: Callable[[QWidget], bool] | None = None,
        anim_enabled: Callable[[str | None], bool] | None = None,
        panel_getter: Callable[[], str | None] | None = None,
    ) -> None:
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._stack = stack
        self._over_degrade = over_degrade or default_over_degrade
        self._anim_enabled = anim_enabled or default_anim_enabled
        self._panel_getter = panel_getter or (lambda: None)
        self._ani: QPropertyAnimation | None = None
        self._target: QWidget | None = None
        self._end_pos: QPoint | None = None
        # 初值拉到极小，保证栈首次切换不被误判为「连续快切」
        self._last_switch_ts = -1e9

    def is_running(self) -> bool:
        """当前是否有一段未播完的切换动画。"""
        return (self._ani is not None
                and self._ani.state() == QAbstractAnimation.State.Running)

    def stop_and_reset(self) -> None:
        """停止在途动画并把被动画页位置恢复到布局终点。"""
        ani = self._ani
        if ani is not None and ani.state() != QAbstractAnimation.State.Stopped:
            # stop() 不触发 finished 信号，因此手动复位一次目标位置即可
            ani.stop()
        if self._end_pos is not None and _widget_alive(self._target):
            try:
                self._target.move(self._end_pos)
            except RuntimeError:
                pass
        self._target = None
        self._end_pos = None

    def switch(
        self,
        index: int,
        duration: int | None = None,
        easing_curve: QEasingCurve | None = None,
        need_pop_out: bool = False,
        invalid_raise: bool = True,
    ) -> None:
        """切换到 index 对应的页面；need_pop_out 保留参数兼容但统一按滑入处理。"""
        stack = self._stack
        if index < 0 or index >= stack.count():
            if invalid_raise:
                raise ValueError(f"非法的页面索引: {index}（count={stack.count()}）")
            return

        # 重复点击当前页：无操作，正在进行的滑入继续播完，不重启也不打断
        if index == stack.currentIndex():
            return

        # 用点击时间判定连切，避免中间页的 showEvent 耗时干扰判定。
        now = time.monotonic()
        rapid = (self.is_running()
                 or (now - self._last_switch_ts) * 1000 < COALESCE_WINDOW_MS)

        self.stop_and_reset()
        if hasattr(stack, "_ani"):
            stack._ani = None

        # Qt 同步处理焦点和显示事件。回调可能重定向或替换同一索引的页面，
        # 只有原目标仍是当前页时，才继续处理这次切换。
        target = stack.widget(index)
        QStackedWidget.setCurrentIndex(stack, index)
        if target is None or stack.currentWidget() is not target:
            return

        # 直切交给 Qt 的正常布局周期，连切和骨架页无需同步计算动画落点。
        self._last_switch_ts = now
        if (rapid
                or (duration is not None and duration <= 0)
                or getattr(target, "_skip_switch_transition", False)
                or not self._animation_allowed(stack)):
            return

        # 滑入前同步几何，保留布局边距给出的实际终点。
        layout = stack.layout()
        if layout is not None:
            layout.activate()
        end_pos = target.pos()
        dur = (TRANSITION_DURATION_MS if duration is None
               else min(int(duration), TRANSITION_DURATION_MS))

        if self._ani is None:
            self._ani = QPropertyAnimation(self._stack)
            self._ani.setPropertyName(b"pos")
            # 只在创建时连接一次，中断/复用都无需 disconnect，外部监听不受影响
            self._ani.finished.connect(self._on_finished)

        # 控制器复用同一个动画，打断时按本次记录的目标和终点复位。
        ani = self._ani
        self._target = target
        self._end_pos = end_pos
        start_pos = end_pos + QPoint(0, TRANSITION_OFFSET_Y)
        ani.stop()
        ani.setTargetObject(target)
        ani.setEasingCurve(easing_curve or QEasingCurve.OutCubic)
        ani.setStartValue(start_pos)
        ani.setEndValue(end_pos)
        ani.setDuration(dur)
        # start 前先把控件放到起点：避免第 0 帧先画终点再瞬移回起点的闪跳
        target.move(start_pos)
        if hasattr(stack, "_ani"):
            stack._ani = ani
        ani.start()

        ani_start = getattr(stack, "aniStart", None)
        if ani_start is not None and hasattr(ani_start, "emit"):
            ani_start.emit()

    def _animation_allowed(self, stack: QStackedWidget) -> bool:
        """综合 widget 动画开关、全局/面板动画开关与大屏降级判定。"""
        # 自适应阈值首次查询可能触发光栅标定，禁用动画时跳过这笔开销。
        flag = getattr(stack, "isAnimationEnabled", True)
        flag_on = bool(flag() if callable(flag) else flag)
        if not flag_on:
            return False
        try:
            if not self._anim_enabled(self._panel_getter()):
                return False
        except Exception:
            pass
        try:
            return not self._over_degrade(stack)
        except Exception:
            return True

    def _on_finished(self) -> None:
        """自然播完时兜底落到精确终点并清掉在途目标引用。"""
        if self._end_pos is not None and _widget_alive(self._target):
            try:
                self._target.move(self._end_pos)
            except RuntimeError:
                pass
        self._target = None
        self._end_pos = None

        ani_finished = getattr(self._stack, "aniFinished", None)
        if ani_finished is not None and hasattr(ani_finished, "emit"):
            ani_finished.emit()
