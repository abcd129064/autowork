# -*- coding: utf-8 -*-
"""兼容壳：统一设置页卡片组件已下沉到 windows/setting_cards.py。"""
from windows.setting_cards import (  # noqa: F401
    SubRow, SettingRow, SettingGroup,
    make_switch, make_combo, make_spinbox, make_button,
    make_line_edit, make_path_row, _IconLabel,
)

__all__ = [
    "SubRow", "SettingRow", "SettingGroup",
    "make_switch", "make_combo", "make_spinbox", "make_button",
    "make_line_edit", "make_path_row",
]
