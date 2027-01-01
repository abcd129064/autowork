# -*- coding: utf-8 -*-
"""窗口级 QSS 应用工具。"""

import os
import re

from PySide6.QtCore import QObject, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget
from qfluentwidgets import isDarkTheme, qconfig, setCustomStyleSheet
from qfluentwidgets.common.style_sheet import CustomStyleSheet, setStyleSheet, styleSheetManager

from core.app_paths import get_resource_dir
from core.design_tokens import ACCENT_FALLBACK, ROW_HIGHLIGHT, lighten, text_color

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


def set_theme_style(widget, light, dark):
    """原生控件先注册样式源，Fluent 控件保留已有的基础样式。"""
    if widget in styleSheetManager.widgets:
        setCustomStyleSheet(widget, light, dark)
    else:
        setStyleSheet(widget, CustomStyleSheet(widget).setCustomStyleSheet(light, dark))


def ink_pair(tone):
    """语义角色使用统一色板，自定义业务色保留浅色原值。"""
    if isinstance(tone, QColor):
        return tone.name(), lighten(tone.name(), .45)
    return text_color(tone, False), text_color(tone, True)


def set_label_tone(label, tone, extra=""):
    """状态改变时一起替换两套颜色，切换主题无需重新查询状态。"""
    light, dark = ink_pair(tone)
    if not extra and hasattr(label, "setTextColor"):
        label.setTextColor(light, dark)
    elif isinstance(label, QWidget):
        set_theme_style(label, f"QLabel {{ color: {light};{extra} }}",
                        f"QLabel {{ color: {dark};{extra} }}")
    else:
        label.setStyleSheet(f"color: {dark if isDarkTheme() else light};{extra}")


# 颜色跟随单元格移动，排序和筛选后无需维护行号映射。
_INK = Qt.ItemDataRole.UserRole + 101
_HIGHLIGHT = _INK + 1


def set_cell_tone(item, tone):
    """清空状态时交还默认画刷，避免下次切换又恢复旧色。"""
    if tone is None:
        item.setData(_INK, None)
        item.setData(Qt.ItemDataRole.ForegroundRole, None)
        return
    pair = ink_pair(tone)
    item.setData(_INK, pair)
    item.setForeground(QColor(pair[isDarkTheme()]))


def highlight_cell(item):
    item.setData(_HIGHLIGHT, True)
    item.setBackground(QColor(*ROW_HIGHLIGHT[isDarkTheme()]))


class _TableTheme(QObject):
    """只刷新有业务配色的单元格，保留选择、滚动位置和编辑状态。"""

    def refresh(self):
        table = self.parent()
        dark = isDarkTheme()
        bg = QColor(*ROW_HIGHLIGHT[dark])
        # 更新画刷会发出 itemChanged，不能让它触发勾选处理或回写。
        with QSignalBlocker(table):
            for row in range(table.rowCount()):
                for col in range(table.columnCount()):
                    item = table.item(row, col)
                    if item is None:
                        continue
                    pair = item.data(_INK)
                    if pair:
                        item.setForeground(QColor(pair[dark]))
                    if item.data(_HIGHLIGHT):
                        item.setBackground(bg)


def bind_table_theme(table):
    """随表格销毁自动断开信号。"""
    watcher = _TableTheme(table)
    qconfig.themeChanged.connect(watcher.refresh)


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
