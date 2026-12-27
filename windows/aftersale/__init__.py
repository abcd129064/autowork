# -*- coding: utf-8 -*-
"""售后面板包公开入口：common.py : 常量/QSS 模板/工具函数/通用小组件。"""
import importlib

_EXPORT_ORDER = [
    "TABLE_COLUMNS", "YesNoSegment", "AftersaleForm", "EntryPage",
    "EditRecordDialog", "ImportPreviewDialog", "AfterSaleStatsDialog",
    "RecordsPage", "RankPage", "CycleSettingsPage", "SettingsPage",
    "AftersalePanelWindow",
]

_LAZY_TARGETS = {
    "TABLE_COLUMNS": ("windows.aftersale.common", "TABLE_COLUMNS"),
    "YesNoSegment": ("windows.aftersale.common", "YesNoSegment"),
    "AftersaleForm": ("windows.aftersale.form", "AftersaleForm"),
    "EntryPage": ("windows.aftersale.entry", "EntryPage"),
    "EditRecordDialog": ("windows.aftersale.dialogs", "EditRecordDialog"),
    "ImportPreviewDialog": ("windows.aftersale.dialogs", "ImportPreviewDialog"),
    "AfterSaleStatsDialog": ("windows.aftersale.stats_dialog", "AfterSaleStatsDialog"),
    "RecordsPage": ("windows.aftersale.records", "RecordsPage"),
    "RankPage": ("windows.aftersale.rank", "RankPage"),
    "CycleSettingsPage": ("windows.aftersale.settings", "CycleSettingsPage"),
    "SettingsPage": ("windows.aftersale.settings", "SettingsPage"),
    "AftersalePanelWindow": ("windows.aftersale.window", "AftersalePanelWindow"),
}

__all__ = list(_EXPORT_ORDER)


def __getattr__(name: str):
    """按需导入并缓存目标符号。"""
    target = _LAZY_TARGETS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    value = getattr(importlib.import_module(mod_name), attr)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
