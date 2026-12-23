# -*- coding: utf-8 -*-
"""售后面板包公开入口（PEP 562 懒导出）。

模块划分（与原 monolith 对应关系保持不变）：
- common.py   : 常量/QSS 模板/工具函数/通用小组件
- form.py     : AftersaleForm 共享表单（录入页与编辑弹窗复用）
- entry.py    : EntryPage 填写录入页
- dialogs.py  : EditRecordDialog / ImportPreviewDialog
- records/    : RecordsPage 记录与统计页拆分包
- rank.py     : RankPage 售后排行页（球房/球桌两级排行 + 下钻）
- settings.py : CycleSettingsPage 周期设置 + SettingsPage 设置面板
- window.py   : AftersalePanelWindow 独立 FluentWindow 窗口

`__all__` 与既有 `from windows.aftersale import X` / `windows/aftersale_panel.py`
的 re-export shim 完全向后兼容；区别在于子模块只在首次真正访问该类时才导入，
避免 `import windows.aftersale.entry` 连带加载 SettingsPage / MysqlSyncCard /
AftersalePanelWindow，让 Hub 的子页懒加载真正生效。
"""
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
    """按需导入并缓存目标符号（PEP 562）"""
    target = _LAZY_TARGETS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    value = getattr(importlib.import_module(mod_name), attr)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(__all__))
