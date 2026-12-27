# -*- coding: utf-8 -*-
"""售后记录页工具栏的异步任务反馈：状态文字、确定进度与取消入口。按钮置灰只说明不能重复点击，用户仍不知道任务在做什么、进行到哪一步。"""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QHBoxLayout
from qfluentwidgets import CaptionLabel, ProgressBar, PushButton

from core.design_tokens import SEMANTIC, UI_V2


class TaskFeedback(QWidget):
    """可嵌入工具栏的任务状态条。"""

    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    cancel_requested = Signal()
    layout_changed = Signal()

    def __init__(self, parent=None):
        # 这一段连着处理布局和间距和实例字段赋值，前后顺序接起来看更清楚
        super().__init__(parent)
        self.state = "idle"
        self._busy_text = ""
        self._pct = None
        self._progress_visible = False
        self.setFixedHeight(UI_V2["size"]["control"])
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(UI_V2["space"]["xs"])
        self.label = CaptionLabel("", self)
        lay.addWidget(self.label)
        # 确定进度用静态 ProgressBar；IndeterminateProgressBar 的循环动画违反动效约束
        self.progress = ProgressBar(self, useAni=False)
        self.progress.setFixedWidth(UI_V2["size"]["progress"])
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setValue(0)
        self.progress.hide()
        lay.addWidget(self.progress)
        self.cancel_button = PushButton("取消", self)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        lay.addWidget(self.cancel_button)
        self._set_cancel_visible(False)
        self.hide()

    @property
    def busy(self) -> bool:
        return self.state in ("running", "cancelling")

    def _set_cancel_visible(self, visible: bool):
        # 把这几个控件的状态一起调整好，保证交互跟当前逻辑同步
        self.cancel_button.setVisible(bool(visible))
        self.cancel_button.setEnabled(bool(visible))

    def _set_progress_visible(self, visible: bool, value=None):
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._progress_visible = bool(visible)
        self.progress.setVisible(bool(visible))
        if value is not None:
            self.progress.setValue(int(value))

    def _apply_kind_style(self, kind: str):
        """按语义给状态文字着色；只改文字颜色，不增删控件，也不改文案。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        colors = {
            "success": SEMANTIC["success"],
            "warning": SEMANTIC["warning"],
            "danger": SEMANTIC["danger"],
            "info": SEMANTIC["info"],
            "neutral": SEMANTIC["neutral"],
        }
        color = colors.get(kind, SEMANTIC["neutral"])
        self.label.setStyleSheet("color: %s;" % color)

    def begin(self, text: str):
        """启动新任务：显示任务名和可用的取消按钮，清掉上一条任务的进度。"""
        # 构造时把状态标记和运行字段存到 self 上，整个对象生命周期都能用
        self.state = "running"
        self._busy_text = str(text)
        self._pct = None
        self.label.setText(self._busy_text)
        self._apply_kind_style("info")
        self._set_progress_visible(False, 0)
        self.cancel_button.setText("取消")
        self._set_cancel_visible(True)
        self.show()
        self.layout_changed.emit()

    def update_progress(self, done: int, total: int):
        """更新确定进度；总数未知或为零时只保留任务名，不显示无意义的 0%。"""
        if self.state != "running":
            return
        try:
            done_i, total_i = int(done), int(total)
        except (TypeError, ValueError):
            return
        if total_i <= 0:
            # 先把中间变量计算准备好，再接着处理实例字段赋值，几步连着做完
            changed = self._progress_visible or self._pct is not None
            self._pct = None
            if self._progress_visible:
                self._set_progress_visible(False)
            if self.label.text() != self._busy_text:
                # 把显示文案和中间变量计算放在一起做，处理完的结果直接给后面用
                self.label.setText(self._busy_text)
                changed = True
            if changed:
                self.layout_changed.emit()
            return
        pct = max(0, min(100, int(done_i * 100 / total_i)))
        if pct == self._pct:
            return
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._pct = pct
        self._set_progress_visible(True, pct)
        self.label.setText(f"{self._busy_text} {pct}%")
        self.layout_changed.emit()

    def set_phase(self, text: str):
        """切换到没有确定百分比的阶段，例如从“统计中…”进入图表生成。"""
        if self.state != "running":
            return
        # 先把状态标记和运行字段收进实例字段，后面的方法直接读这些成员
        new_text = str(text)
        self._busy_text = new_text
        self._pct = None
        self.label.setText(new_text)
        if self._progress_visible:
            self._set_progress_visible(False)
        self.layout_changed.emit()

    def mark_cancelling(self):
        """取消请求已被接受：锁住取消按钮，等后台在检查点确认终态。"""
        if self.state != "running":
            return
        # 把传入的状态标记保存到成员属性里，后续方法不用再问外面要
        self.state = "cancelling"
        self.label.setText("取消中…")
        self._apply_kind_style("warning")
        self.cancel_button.setEnabled(False)
        self.layout_changed.emit()

    def finish(self, text: str, kind: str = "neutral"):
        """任务进入终态：保留结果或取消文案，收起进度条与取消按钮。kind 取 neutral/success/warning/danger/info，按语义给终态文字着色；不传时与旧行为一致，既有导入/统计调用无需改动。"""
        # 把传入的状态标记和运行字段保存到成员属性里，后续方法不用再问外面要
        self.state = "terminal"
        self._pct = None
        self.label.setText(str(text))
        self._apply_kind_style(kind)
        if self._progress_visible:
            self._set_progress_visible(False)
        # 集中同步这批控件的可用性和显示状态，省得界面各走各的
        self.cancel_button.hide()
        self.cancel_button.setEnabled(False)
        self.show()
        self.layout_changed.emit()

    def reset(self):
        """复位到空闲：用于启动失败或页面收起任务反馈。"""
        # 先把状态标记和运行字段收进实例字段，后面的方法直接读这些成员
        self.state = "idle"
        self._busy_text = ""
        self._pct = None
        self.label.clear()
        self.label.setStyleSheet("")
        if self._progress_visible:
            self._set_progress_visible(False)
        # 统一刷新这组控件的状态，避免有的能用有的还停在旧状态
        self.cancel_button.hide()
        self.cancel_button.setEnabled(False)
        self.hide()
        self.layout_changed.emit()

    def _on_cancel_clicked(self, _checked=False):
        if self.state == "running":
            self.cancel_requested.emit()
