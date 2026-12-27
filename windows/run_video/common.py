# -*- coding: utf-8 -*-
"""跑视频面板包内共享符号、常量与弱引用安全的 UI 工厂。"""
import weakref

from PySide6.QtWidgets import QLabel, QVBoxLayout, QHBoxLayout

from qfluentwidgets import BodyLabel, CardWidget, qconfig, isDarkTheme

from windows.aftersale.common import (  # noqa: F401
    _default_creator, _hex_rgba, YesNoSegment, _inline_error,
)
from core.design_tokens import SEMANTIC, UI_V2, ui_color, ui_qss
from core.theme_qss import current_accent_hex
from windows.run_video.motion import menu_ani_type

__all__ = [
    "TABLE_COLUMNS", "_COL_OPS", "_OPS_LINKS",
    "CATEGORY_ACCENTS", "_category_color",
    "_popup_ani_type", "_default_creator", "_hex_rgba",
    "_SectionCard", "YesNoSegment", "_field_label", "_inline_error",
]


def _safe_qconfig_signal(sig, widget, apply_fn):
    """把样式刷新 lambda 以 weakref 弱引用挂到 qconfig 全局信号上，销毁即自断。

    售后 common.py 的 _field_label / _SectionCard 用强引用 lambda 连 qconfig：
    qconfig 永不释放控件，父表单 deleteLater 后再切主题就会对死 QLabel 抛 RuntimeError。
    本助手闭包只持弱引用，C++ 已删或 Python 包装回收时自动 disconnect，既防崩也防内存泄漏。
    """
    ref = weakref.ref(widget)

    def _slot(*_args):
        w = ref()
        if w is None:
            try:
                sig.disconnect(_slot)
            except (TypeError, RuntimeError):
                pass
            return
        try:
            apply_fn(w)
        except RuntimeError:
            try:
                sig.disconnect(_slot)
            except (TypeError, RuntimeError):
                pass

    sig.connect(_slot)
    return _slot


class _SectionCard(CardWidget):
    """表单分组卡：外观/接口与售后 _SectionCard 一致，主题色竖条刷新用弱引用自清理。"""

    def __init__(self, title, parent=None):
        super().__init__(parent)
        s, r = UI_V2["space"], UI_V2["radius"]
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(s["md"], s["md"], s["md"], s["md"])
        self.content_layout.setSpacing(s["sm"])
        head = QHBoxLayout()
        head.setSpacing(s["xs"])
        bar = QLabel(self)
        bar.setFixedSize(UI_V2["base"], s["md"])  # 4x16

        def _paint_accent(w):
            w.setStyleSheet("background: %s; border-radius: 2px;" % current_accent_hex())

        _paint_accent(bar)
        _safe_qconfig_signal(qconfig.themeColorChanged, bar, _paint_accent)
        self.setStyleSheet("CardWidget { border-radius: %dpx; }" % r["card"])
        head.addWidget(bar)
        ttl = BodyLabel(title, self)
        ttl.setStyleSheet(ui_qss("title"))
        head.addWidget(ttl)
        head.addStretch(1)
        self.content_layout.addLayout(head)


def _field_label(text, required=False, parent=None) -> QLabel:
    """字段标签：caption 12/16/400，必填加语义红 *；主题切换弱引用刷新不泄漏不炸死控件。"""
    lb = QLabel(parent)
    lb.setText(text + ' <span style="color:%s;">*</span>' % SEMANTIC["danger"] if required else text)

    def _apply(w):
        w.setStyleSheet("%s color: %s; background: transparent;" % (
            ui_qss("caption"), ui_color("secondary", isDarkTheme())))

    _apply(lb)
    _safe_qconfig_signal(qconfig.themeChanged, lb, _apply)
    return lb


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
