# -*- coding: utf-8 -*-
"""页面切换过渡补丁：从 core/perf.py 下沉：PopUpAniStackedWidget.setCurrentIndex 统一交给 core.nav_transition.PageStackTransition 处理。"""

# 挂实例属性而不放全局 WeakKeyDictionary：字典 value 若强引用 stack 会反向续命 key，关窗后留下一批指向已销毁 C++ 对象的死条目；实例属性随 QObject 析构自然回收
# 模块顶层不 import PySide6 / qfluentwidgets：未装 qfw 的解释器也要能 import core.perf
_CTRL_ATTR = "_page_stack_transition_ctrl"


def apply_switch_animation_patch(over_degrade, anim_enabled=None) -> None:
    """安装统一页面切换过渡补丁。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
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
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core import perf
            return perf._window_panel_key(stack)
        except Exception:
            return None

    def _setCurrentIndex(self, index, needPopOut=False, showNextWidgetDirectly=True,
                         duration=150, easingCurve=None):
        # index 越界交给引擎抛错；index == currentIndex 时引擎内部直接返回，不重复切页
        if index < 0 or index >= self.count():
            raise ValueError(f"The index `{index}` is illegal")
        controller = getattr(self, _CTRL_ATTR, None)
        if controller is None:
            # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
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

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    PopUpAniStackedWidget.setCurrentIndex = _setCurrentIndex
    PopUpAniStackedWidget._perf_switch_patched = True
