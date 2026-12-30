# -*- coding: utf-8 -*-
"""统一设置页复用公共组件，视频目录下保留工作台的日志日期选项。"""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon

from core.design_tokens import UI_V2
from windows.setting_cards import (  # noqa: F401
    SubRow, SettingRow, SettingGroup,
    make_switch, make_combo, make_spinbox, make_button,
    make_line_edit, make_path_row as _make_path_row, _IconLabel,
)

__all__ = [
    "SubRow", "SettingRow", "SettingGroup",
    "make_switch", "make_combo", "make_spinbox", "make_button",
    "make_line_edit", "make_path_row",
]


def make_path_row(key, title, value, mode, win, desc=""):
    """视频目录与日志日期开关相邻，其他路径沿用通用设置行。"""
    row = _make_path_row(key, title, value, mode, win, desc)
    if key != "videos_dir":
        return row

    from .ui.log_calendar import SKIP_EMPTY_DATES
    stepper = win.ui.log_date_stepper

    def save(checked):
        # 写入失败时回显上次生效的值，避免开关和实际箭头行为不一致。
        if win._save_settings({SKIP_EMPTY_DATES: bool(checked)}):
            stepper.set_enabled(checked)
        else:
            with QSignalBlocker(switch):
                switch.setChecked(stepper.enabled)

    switch = make_switch(stepper.enabled, save)
    switch.setAccessibleName("跳过无日志日期")
    # 设置行右侧只放开关，说明可以完整排成一行，避免自动换行时被相邻路径行挤掉。
    option = SettingRow(
        FluentIcon.CALENDAR, "跳过无日志日期",
        "左右箭头按日志日期切换。换设备后，当前日期无日志时就近选择", switch)
    option.desc_label.setWordWrap(False)
    group = QWidget()
    layout = QVBoxLayout(group)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(UI_V2["space"]["xs"])
    layout.addWidget(row)
    layout.addWidget(option)
    return group
