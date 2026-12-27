# -*- coding: utf-8 -*-
"""qfw SpinBox 宽度自适应：端口等多位数字不再被上下按钮遮挡。"""
from PySide6.QtCore import QEvent
from qfluentwidgets import DoubleSpinBox, SpinBox

# 右侧按钮区实测宽度：up 31 + down 31 + spacing 5 + 右边距 4
_BUTTON_ZONE = 71
# 文本左内边距+ 文本与按钮之间的安全间隙
_TEXT_INSET = 11
_TEXT_GAP = 10


def spin_width_for(spin, sample: str = "65535") -> int:
    """按 `spin` 当前字体算出「文本 + 间隙 + 按钮区」所需宽度。"""
    fm = spin.fontMetrics()
    return (fm.horizontalAdvance(str(sample)) + _TEXT_INSET + _TEXT_GAP
            + _BUTTON_ZONE)


class _FitWidthMixin:
    """宽度自适应的实现体：SpinBox / DoubleSpinBox 共用一份算法。"""

    _fit_sample: str = "65535"
    _fit_min: int = 0

    def set_fit_sample(self, sample: str):
        """更新用于计算宽度的样本文本并立即重算。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._fit_sample = str(sample)
        self.refit()

    def refit(self, min_width: int = None) -> int:
        """重算宽度并落定；`min_width` 作为设计稿定宽下限。"""
        if min_width is not None:
            self._fit_min = int(min_width)
        return self._apply_fit()

    def _apply_fit(self) -> int:
        # 把中间变量计算和布局和间距放在一起做，处理完的结果直接给后面用
        width = max(spin_width_for(self, self._fit_sample), self._fit_min)
        self.setFixedWidth(width)
        return width

    def changeEvent(self, event):
        # 字号可在运行时被统一设置页改→ 跟着重算，否则固定宽度会把数字重新压到按钮下面
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._apply_fit()


class FittedSpinBox(_FitWidthMixin, SpinBox):
    """宽度随字体自适应的整数 SpinBox。Args:sample: 该控件可能出现的最长文本。构造后若改了 range/suffix，可再调:meth:`refit` 重算。"""

    def __init__(self, parent=None, sample: str = "65535"):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self._fit_sample = str(sample)
        self._apply_fit()


class FittedDoubleSpinBox(_FitWidthMixin, DoubleSpinBox):
    """小数版自适应微调框：工时这类 0.5 步进的量。qfw `SpinBox` 没有 setDecimals，0.5 步进只能落在 DoubleSpinBox 上；宽度算法与整数版完全一致，所以共用 mixin。"""

    def __init__(self, parent=None, sample: str = "24.0"):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().__init__(parent)
        self._fit_sample = str(sample)
        self._apply_fit()
