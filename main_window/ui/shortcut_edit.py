# -*- coding: utf-8 -*-
"""Fluent 风格快捷键录入框。不用 QKeySequenceEdit 的原因：它的外观和 Fluent 输入框对不上，而且会把「Ctrl 按住还没松开」这类中间态记成有效组合。这里自己消费按键，只记录按下瞬间成立的完整序列。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from qfluentwidgets import LineEdit


class _ShortcutKeyEdit(LineEdit):
    """Fluent 风格快捷键录入框：点击聚焦后按下组合键记录，Backspace/Delete 清空，Esc 取消录入并移出焦点，Tab 正常跳下一行。"""

    def __init__(self, sequence="", parent=None):
        super().__init__(parent)
        # 只读防录入字符先进文本框；不挂清除按钮，清空统一走 Backspace/Delete
        self.setReadOnly(True)
        self.setClearButtonEnabled(False)
        self.setPlaceholderText("未设置")
        self._sequence = QKeySequence(sequence)
        self.setText(self._sequence.toString())

    def keySequence(self):
        """当前录入的快捷键序列。"""
        return self._sequence

    def setSequence(self, sequence):
        """外部重置键位（如恢复默认按钮）时同步内部序列与显示文本。"""
        self._sequence = QKeySequence(sequence)
        self.setText(self._sequence.toString())

    def keyPressEvent(self, e):
        """接管全部按键：不走父类，父类会把组合键当文本插入。"""
        key = e.key()
        mods = e.modifiers()
        # 单独按下修饰键或锁定键时不记录，等待实际按键
        if key in (Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt, Qt.Key_Meta,
                   Qt.Key_CapsLock, Qt.Key_NumLock, Qt.Key_ScrollLock):
            return
        if key in (Qt.Key_Backspace, Qt.Key_Delete):
            self.setSequence("")
            e.accept()
            return
        # Esc 只退出当前录入框焦点，不把 Esc 存成快捷键也不顺手关掉整个对话框
        if key == Qt.Key_Escape and not (mods & (Qt.ControlModifier | Qt.AltModifier)):
            self.clearFocus()
            e.accept()
            return
        # Tab 保留焦点导航，否则键盘用户会在第一行被锁住
        if key in (Qt.Key_Tab, Qt.Key_Backtab) and not (mods & (Qt.ControlModifier | Qt.AltModifier)):
            self.focusNextPrevChild(not bool(mods & Qt.ShiftModifier))
            e.accept()
            return
        # 媒体键、输入法合成键会落到 Key_unknown，硬构造只会得到空序列把已录入的组合冲掉
        if key == Qt.Key_unknown:
            return
        # 滤掉大小写锁定、小键盘标志，避免录出必须开着小键盘才按得出的组合
        clean_mods = mods & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier | Qt.MetaModifier)
        self._sequence = QKeySequence(clean_mods | Qt.Key(key))
        self.setText(self._sequence.toString())
        # 必须 accept：否则按键冒泡到窗口快捷键，录入的当下就把快捷键执行了一次
        e.accept()
