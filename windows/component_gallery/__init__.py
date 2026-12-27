# -*- coding: utf-8 -*-
"""组件画廊：集中展示设计令牌、FluentIcon、qfw 组件库与项目自定义控件。"""

__all__ = ["ComponentGalleryHub"]


def __getattr__(name):
    if name == "ComponentGalleryHub":
        from windows.component_gallery.hub import ComponentGalleryHub
        return ComponentGalleryHub
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
