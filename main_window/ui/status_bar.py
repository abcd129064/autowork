# -*- coding: utf-8 -*-
"""底部状态栏原语。"""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from core.design_tokens import UI_V2


def init_statusbar(host):
    """初始化底部状态栏并显示 3 秒「就绪」，超时由定时器自动清空。五个属性名沿用 ui_mixin 时代的命名，main_window 的 addWidget 与 smoke 断言都按这些名字取控件，改名会连带炸掉外层布局。"""
    # 状态字段靠左，临时消息使用中间的可伸缩区域。
    host._statusbar_widget = QWidget()
    host._statusbar_widget.setObjectName(u"statusbar_widget")
    host._statusbar_widget.setFixedHeight(UI_V2["size"]["chip"])
    layout = QHBoxLayout(host._statusbar_widget)
    pad = UI_V2["space"]["md"]
    layout.setContentsMargins(pad, 0, pad, 0)
    layout.setSpacing(pad)
    host._status_message = QLabel("")
    host.status_device = QLabel("设备: 未选择")
    host.status_state = QLabel("状态: 空闲")
    host.status_logs = QLabel("日志: 0 行")
    layout.addWidget(host.status_device)
    layout.addWidget(host.status_state)
    layout.addWidget(host.status_logs)
    layout.addWidget(host._status_message, 1)
    show_status_message(host, "就绪", 3000)


def show_status_message(host, msg, timeout=0):
    """显示一条临时消息，timeout 毫秒后清空；timeout 为 0 表示常驻。定时器只在文本仍等于自己写的 msg 时才清空：期间若来了新消息，无条件清空会把那条新消息一起抹掉。"""
    host._status_message.setText(msg)
    if timeout > 0:
        # 窗口关闭后由 Qt 取消回调，避免定时器访问已销毁的标签。
        label = host._status_message
        QTimer.singleShot(timeout, label, lambda: label.clear() if label.text() == msg else None)


def update_status_device(host, device_code):
    """同步状态栏与日志面板头的当前设备。"""
    host.status_device.setText(f"设备: {device_code}")
    # 两处各写一次而不是共享控件：面板头在另一个容器里，漏写会一直显示旧设备
    host.ui.log_status_device.setText(f"设备: {device_code}")


def update_status_running(host, exe_name):
    """状态栏置运行中。"""
    host.status_state.setText(f"状态: 运行中 - {exe_name}")


def update_status_preparing(host, detail=""):
    """状态栏置准备中，detail 说明当前阶段。启动识别端前要先等 detect.json 就绪，这段时间程序还没起来，不能沿用「运行中」；状态栏如实写准备中，按钮才不会被误当成可结束。"""
    # 连续完成中间变量计算以及显示文案，每一步都在为下一句做铺垫
    suffix = f" - {detail}" if detail else ""
    host.status_state.setText(f"状态: 准备中{suffix}")


def update_status_idle(host):
    """状态栏置空闲。"""
    host.status_state.setText("状态: 空闲")


def update_status_paused(host, exe_name):
    """状态栏置已暂停。"""
    host.status_state.setText(f"状态: 已暂停 - {exe_name}")


def update_status_logs(host, count):
    """同步日志行数到状态栏与日志面板头。"""
    # 状态栏用「行」、面板头用「条」是既有文案，两处断言都按现状写死
    host.status_logs.setText(f"日志: {count} 行")
    host.ui.log_status_count.setText(f"日志: {count} 条")


class StatusBarMixin:
    """UIMixin 的状态栏入口：方法体仍转交本模块的函数，入口名保持不变。"""

    def _init_statusbar(self):
        """初始化底部状态栏。"""
        return init_statusbar(self)

    def _show_status_message(self, msg, timeout=0):
        """在状态栏打一条消息，timeout 原样透传给实现。默认值不在这里另设一份：两处各写默认值，改一处就会让「常驻」和「几秒后消失」的语义对不上。"""
        return show_status_message(self, msg, timeout)

    def _update_status_device(self, device_code):
        """同步当前设备。"""
        return update_status_device(self, device_code)

    def _update_status_running(self, exe_name):
        """状态栏置运行中。"""
        return update_status_running(self, exe_name)

    def _update_status_preparing(self, detail=""):
        """状态栏置准备中。"""
        return update_status_preparing(self, detail)

    def _update_status_idle(self):
        """状态栏置空闲。"""
        return update_status_idle(self)

    def _update_status_paused(self, exe_name):
        """状态栏置已暂停。"""
        return update_status_paused(self, exe_name)

    def _update_status_logs(self, count):
        """同步日志行数。"""
        return update_status_logs(self, count)
