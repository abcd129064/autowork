# -*- coding: utf-8 -*-
"""表格通用键盘快捷键辅助：作用域限定在表格子树内，不与同窗口其他表格的 Ctrl+C 抢键或互判歧义。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication


def selected_table_text(table) -> str:
    """按行拼选中单元格文本为 TSV（行间换行、同行制表符分隔），无选中返回空串。"""
    items = table.selectedItems()
    if not items:
        return ""
    cells = sorted((it.row(), it.column(), it.text()) for it in items)
    lines, cur_row, parts = [], None, []
    for row, _col, text in cells:
        if row != cur_row:
            if parts:
                lines.append("\t".join(parts))
            cur_row, parts = row, []
        parts.append(text)
    if parts:
        lines.append("\t".join(parts))
    return "\n".join(lines)


def copy_table_selection(table) -> None:
    text = selected_table_text(table)
    if text:
        QApplication.clipboard().setText(text)


def bind_table_copy_shortcut(table, parent=None, *, slot=None):
    """在 table 上绑定 WidgetWithChildrenShortcut 范围的 Ctrl+C 复制并返回 QShortcut。"""
    sc = QShortcut(QKeySequence.StandardKey.Copy, parent if parent is not None else table)
    sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    sc.activated.connect(slot if slot is not None else lambda: copy_table_selection(table))
    return sc


def bind_refresh_shortcut(widget, slot):
    """在页面 widget 上绑定子树内 F5 刷新快捷键，替代把工作台 F5 误当成全局刷新。"""
    sc = QShortcut(QKeySequence.StandardKey.Refresh, widget)
    sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
    sc.activated.connect(slot)
    return sc
