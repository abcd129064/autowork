# -*- coding: utf-8 -*-
"""跑视频面板共用的表单控件和记录列定义。"""
from qfluentwidgets import isDarkTheme

from windows.hub_widgets import FormFieldLabel as _field_label, FormSectionCard as _SectionCard
from windows.aftersale.common import (  # noqa: F401
    _default_creator, _hex_rgba, YesNoSegment, _inline_error,
)
from core.design_tokens import SEMANTIC, ui_color
from windows.run_video.motion import menu_ani_type

__all__ = [
    "TABLE_COLUMNS", "_COL_OPS", "_OPS_LINKS",
    "CATEGORY_ACCENTS", "_category_color",
    "_popup_ani_type", "_default_creator", "_hex_rgba",
    "_SectionCard", "YesNoSegment", "_field_label", "_inline_error",
]


def _popup_ani_type():
    """弹出菜单动画类型：读 video 面板开关并受大屏降级与系统减少动态效果约束。"""
    return menu_ani_type("video")


# 表格展示列（2026-12-28 设计定稿）：加「日期」与「备注」，默认 13 列全显；列宽均为 4 的倍数
TABLE_COLUMNS = (
    ("created_at", "填写时间", 112),
    ("category", "分类", 68),
    ("kind", "类别", 120),
    ("room_name", "球房", 104),
    ("video_name", "视频名", 112),
    ("frame", "帧数", 52),
    ("description", "描述", 140),
    ("occurred_at", "日期", 104),
    ("repro", "复现", 52),
    ("new_program", "新程序", 64),
    ("remark", "备注", 140),
    ("signer", "署名", 64),
    ("ops", "操作", 100),
)
_COL_OPS = len(TABLE_COLUMNS) - 1
_OPS_LINKS = (("编辑", "primary", "edit"),
              ("删除", "danger", "delete"))

# 分类纯字色色板（沿用现网色值）
CATEGORY_ACCENTS = {
    "问题": "#cf4452",
    "未复现": "#d97f2f",
    "精度": "#2f7fd9",
    "使用": "#2fae63",
}


def _category_color(text: str):
    from PySide6.QtGui import QColor
    fallback = SEMANTIC["neutral"] if isDarkTheme() else ui_color("secondary", False)
    return QColor(CATEGORY_ACCENTS.get(text, fallback))
