# -*- coding: utf-8 -*-
"""窗口级 QSS 应用工具。"""

import os
import re

from qfluentwidgets import isDarkTheme, qconfig

from core.app_paths import get_resource_dir
from core.design_tokens import ACCENT_FALLBACK

try:
    from shiboken6 import isValid as _is_valid
except Exception:
    def _is_valid(w):  # 兜底：无法判活时假定存活，靠异常止损
        return True

# QSS 中的固定强调色锚点，加载时替换为用户当前主题色
_ACCENT_PLACEHOLDER = "#00BCD4"

# 透明底规则用属性选择器限定作用域：命中容器自身与其后代控件，但不匹配顶层的 QTipLabel
_TRANSPARENT_BG_QSS = ('QWidget[awTransparentBg="true"], '
                       'QWidget[awTransparentBg="true"] QWidget '
                       '{ background: transparent; }')


def set_transparent_bg(widget) -> None:
    """把控件及其后代设成透明底，同时不污染 QToolTip 样式。"""
    # 先把业务方法调用准备好，再接着处理样式外观，几步连着做完
    widget.setProperty("awTransparentBg", True)
    widget.setStyleSheet(_TRANSPARENT_BG_QSS)


def current_accent_hex() -> str:
    """读取当前 Fluent 主题强调色。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtGui import QColor
        tc = qconfig.themeColor
        if hasattr(tc, "value"):
            tc = tc.value
        if isinstance(tc, QColor) and tc.isValid():
            return tc.name()
    except Exception:
        pass
    return ACCENT_FALLBACK


def substitute_accent(qss_text: str) -> str:
    """把 QSS 中的固定青色锚点替换为当前主题强调色。"""
    accent = current_accent_hex()
    if accent.lower() == _ACCENT_PLACEHOLDER.lower():
        return qss_text
    return re.sub(re.escape(_ACCENT_PLACEHOLDER), accent, qss_text,
                  flags=re.IGNORECASE)


def load_window_qss() -> str:
    """按当前主题加载窗口 QSS 文本，找不到文件时返回空串。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    name = 'dark' if isDarkTheme() else 'light'
    path = os.path.join(get_resource_dir(), 'styles', f'{name}.qss')
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
    except Exception:
        return ''
    return substitute_accent(text)


def apply_window_qss(widget) -> None:
    """给独立窗口应用全局 QSS 并跟随主题切换重应用。注意：只对「需要原生控件主题化」的顶层窗口调用一次；Fluent 子控件自带主题样式，本 QSS 按 objectName/类型选择，不会覆盖 Fluent 控件外观。"""
    def _apply():
        if not _is_valid(widget):
            return  # 窗口已销毁，跳过
        try:
            widget.setStyleSheet(load_window_qss())
        except Exception:
            pass

    _apply()
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # themeChanged：深/浅模式切换；themeColorChanged：强调色更换
        qconfig.themeChanged.connect(_apply)
        qconfig.themeColorChanged.connect(_apply)
    except Exception:
        pass
