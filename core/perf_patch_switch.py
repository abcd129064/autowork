# -*- coding: utf-8 -*-
"""页面切换过渡补丁（B1 patch 层第四片，2026-12-24 升级为统一过渡引擎）。

从 core/perf.py 下沉：PopUpAniStackedWidget.setCurrentIndex 统一交给
core.nav_transition.PageStackTransition 处理。单实例平滑滑入 / 快切合并直切，
同时保留大屏超阈值降级直切与动画开关语义。控制器挂 stack 实例属性，随栈销毁释放。
"""

# 挂实例属性而不放全局 WeakKeyDictionary：字典 value 若强引用 stack 会反向续命 key，
# 关窗后留下一批指向已销毁 C++ 对象的死条目；实例属性随 QObject 析构自然回收。
# 模块顶层不 import PySide6 / qfluentwidgets：未装 qfw 的解释器也要能 import core.perf
_CTRL_ATTR = "_page_stack_transition_ctrl"


def apply_switch_animation_patch(over_degrade, anim_enabled=None) -> None:
    """安装统一页面切换过渡补丁（幂等）。

    Args:
        over_degrade: 判定回调 over_degrade(widget) -> bool，True 时强制直切；
            保留 core.perf._over_dpi_degrade 的 monkeypatch 点（传入模块内 lambda）。
        anim_enabled: 动画总开关回调 anim_enabled(panel) -> bool，缺省在
            core.perf.patch_switch_animation 中传入 get_animation。
    """
    try:
        from qfluentwidgets.components.widgets.stacked_widget import (
            PopUpAniStackedWidget,
        )
        from core.nav_transition import PageStackTransition
    except Exception:
        return

    if getattr(PopUpAniStackedWidget, "_perf_switch_patched", False):
        return

    def _panel_of(stack):
        try:
            from core import perf
            return perf._window_panel_key(stack)
        except Exception:
            return None

    def _setCurrentIndex(self, index, needPopOut=False, showNextWidgetDirectly=True,
                         duration=150, easingCurve=None):
        # index 越界交给引擎抛错（与 qfw 原生非法索引抛异常一致）；
        # index == currentIndex 时引擎内部直接返回，不重复切页。
        if index < 0 or index >= self.count():
            raise ValueError(f"The index `{index}` is illegal")
        controller = getattr(self, _CTRL_ATTR, None)
        if controller is None:
            controller = PageStackTransition(
                self,
                over_degrade=lambda w: over_degrade(w),
                anim_enabled=(anim_enabled if anim_enabled is not None else None),
                panel_getter=lambda s=self: _panel_of(s),
            )
            setattr(self, _CTRL_ATTR, controller)
        controller.switch(
            index,
            duration=duration,
            easing_curve=easingCurve,
            need_pop_out=needPopOut,
            invalid_raise=True,
        )

    PopUpAniStackedWidget.setCurrentIndex = _setCurrentIndex
    PopUpAniStackedWidget._perf_switch_patched = True
