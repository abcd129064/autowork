# -*- coding: utf-8 -*-
"""菜单弹出动画降级补丁。"""


def apply_menu_animation_patch(animation_enabled, over_degrade) -> None:
    """安装菜单动画补丁。animation_enabled(menu) -> bool：该菜单生效的动画开关；over_degrade(menu, use_screen=True) -> bool：像素阈值判定。"""
    try:
        from qfluentwidgets.components.widgets.menu import (
            MenuAnimationManager, MenuAnimationType)
    except Exception:
        return
    if getattr(MenuAnimationManager, "_perf_patched", False):
        return
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    orig_make = MenuAnimationManager.make.__func__
    fade_map = {
        MenuAnimationType.DROP_DOWN: MenuAnimationType.FADE_IN_DROP_DOWN,
        MenuAnimationType.PULL_UP: MenuAnimationType.FADE_IN_PULL_UP,
    }

    @classmethod
    def _make(cls, menu, aniType):
        try:
            if aniType != MenuAnimationType.NONE:
                if not animation_enabled(menu) or                         over_degrade(menu, use_screen=True):
                    aniType = MenuAnimationType.NONE
                elif aniType in fade_map:
                    aniType = fade_map[aniType]
        except Exception:
            pass
        return orig_make(cls, menu, aniType)

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    MenuAnimationManager.make = _make
    MenuAnimationManager._perf_patched = True
