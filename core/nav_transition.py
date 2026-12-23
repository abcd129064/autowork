# -*- coding: utf-8 -*-
"""统一页面栈切换过渡引擎（一级侧边导航栈 + Pivot 二级子页栈共用）

为什么不用 qfw 原生 PopUpAniStackedWidget.setCurrentIndex：
1. 库给每个页面各建一个 pos 动画，切换时 stop 旧动画后直接切索引，被中断页面
   残留在偏移位置（实测 pos.y 残留 50~101px），下次进入再从「偏移+76」起跳；
2. 每次切换对 ani.finished 追加 connect，完成回调里无参 disconnect() 会把外部
   监听一并拔掉，且旧动画迟到回调会误改新一次切换的 _nextIndex；
3. 起始值取 nextWidget.pos() + QPoint(0, 76) 且未在 start 前预置位置，首帧先在
   终点渲染再跳回起点，300ms / 76px 长位移还会整页重绘导致掉帧；
4. 快速连点时每一跳都重起 300ms 动画，中间页根本来不及看清就互相打断。

本引擎的统一口径：
- 单次单击：150ms / 18px / OutCubic 短距滑入；逻辑 currentIndex 立即生效
  （导航高亮、路由历史、目标页 showEvent 同步完成，不等动画播完）。
- 连续快切（上一段动画未播完，或距上次切换不足 COALESCE_WINDOW_MS）：直接直切
  中间跳并落稳最终页，不叠动画、不留残余偏移。
- 全栈只持有一个持久 QPropertyAnimation，finish 槽只连一次；外部 finished
  监听永不被断开；直切/降级/关动画开关时不启动动画且清掉 stack._ani。
- 目标控件带 `_skip_switch_transition=True` 时直切（懒 Hub 未构建骨架用），
  避免滑入动画中段触发重型构建并触发布局把动画页拉回终点。
"""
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
    """默认大屏/超高 DPI 降级判定（读 core.perf，异常时不误降级）"""
    try:
        from core import perf
        return bool(perf._over_dpi_degrade(widget))
    except Exception:
        return False


def default_anim_enabled(panel: str | None = None) -> bool:
    """默认读取性能设置里的动画总开关（异常时保持动画开启）"""
    try:
        from core import perf
        return bool(perf.get_animation(panel))
    except Exception:
        return True


def _widget_alive(widget: QWidget | None) -> bool:
    """判断 Python 包装对应的 C++ QWidget 是否仍存在"""
    if widget is None:
        return False
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


class PageStackTransition:
    """单个 QStackedWidget / PopUpAniStackedWidget 实例的切换过渡控制器

    Thread Safety:
        只在 GUI 线程使用（QStackedWidget 与 QPropertyAnimation 均非线程安全），
        调用方需为 Qt 主线程或对应 widget 的亲和线程。
    """

    def __init__(
        self,
        stack: QStackedWidget,
        over_degrade: Callable[[QWidget], bool] | None = None,
        anim_enabled: Callable[[str | None], bool] | None = None,
        panel_getter: Callable[[], str | None] | None = None,
    ) -> None:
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
        """当前是否有一段未播完的切换动画"""
        return (self._ani is not None
                and self._ani.state() == QAbstractAnimation.State.Running)

    def stop_and_reset(self) -> None:
        """停止在途动画并把被动画页位置恢复到布局终点（幂等）"""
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
        """切换到 index 对应的页面；need_pop_out 保留参数兼容但统一按滑入处理

        Args:
            index: 目标页在 QStackedWidget 中的索引。
            duration: 外部请求时长；大于 0 时按统一上限夹取，<=0 表示直切。
            easing_curve: 自定义缓动曲线，缺省 OutCubic。
            need_pop_out: 兼容 qfw 参数（原生弹出走旧页滑出、完成才显示新页，
                连点时极易留下未显示页；统一改成目标页立即显示后滑入）。
            invalid_raise: 非法索引时 True 抛 ValueError（对齐 qfw 语义），
                False 静默忽略（对齐 Qt 原生 QStackedWidget 语义）。
        """
        stack = self._stack
        if index < 0 or index >= stack.count():
            if invalid_raise:
                raise ValueError(f"非法的页面索引: {index}（count={stack.count()}）")
            return

        # 重复点击当前页：无操作，正在进行的滑入继续播完，不重启也不打断
        if index == stack.currentIndex():
            return

        now = time.monotonic()
        rapid = (self.is_running()
                 or (now - self._last_switch_ts) * 1000 < COALESCE_WINDOW_MS)

        self.stop_and_reset()
        if hasattr(stack, "_ani"):
            stack._ani = None

        # 先同步切到目标页：currentIndex、导航选中态、qrouter 历史与目标页
        # showEvent 在这一步一次性完成，后续任何时刻再被打断状态也正确
        QStackedWidget.setCurrentIndex(stack, index)

        # 嵌套重定向保护：若目标页 showEvent 内又触发了新的切换，本次不再补动画
        if stack.currentIndex() != index:
            return

        target = stack.widget(index)
        if target is None:
            return

        # 强制布局同步一次几何，拿到布局给定的精确落点，避免沿用残留偏移
        layout = stack.layout()
        if layout is not None:
            layout.activate()
        end_pos = QPoint(target.pos())

        self._last_switch_ts = now

        # rapid（上一段未播完或间隔小于合并窗口）必须直切：若连切仍重起动画，
        # 最终页会停在 start_pos 偏移处且动画永远追不上点击速度
        if (rapid
                or not self._animation_allowed(stack)
                or (duration is not None and duration <= 0)
                or bool(getattr(target, "_skip_switch_transition", False))):
            if target.pos() != end_pos:
                target.move(end_pos)
            return

        dur = (TRANSITION_DURATION_MS if duration is None
               else min(int(duration), TRANSITION_DURATION_MS))

        if self._ani is None:
            self._ani = QPropertyAnimation(self._stack)
            self._ani.setPropertyName(b"pos")
            # 只在创建时连接一次，中断/复用都无需 disconnect，外部监听不受影响
            self._ani.finished.connect(self._on_finished)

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
        """综合 widget 动画开关、全局/面板动画开关与大屏降级判定"""
        flag = getattr(stack, "isAnimationEnabled", True)
        flag_on = bool(flag() if callable(flag) else flag)
        if not flag_on:
            return False
        try:
            if self._over_degrade(stack):
                return False
        except Exception:
            pass
        try:
            return bool(self._anim_enabled(self._panel_getter()))
        except Exception:
            return True

    def _on_finished(self) -> None:
        """自然播完时兜底落到精确终点并清掉在途目标引用"""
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
