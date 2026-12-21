# -*- coding: utf-8 -*-
"""底部状态栏原语（无 UIMixin 依赖）。

从 main_window.ui_mixin 下沉；host 需提供 .ui（含 log_status_device /
log_status_count）以及由 init_statusbar 创建的 5 个属性。外部仍按原属性名
访问 _statusbar_widget / _status_message / status_device / status_state /
status_logs，main_window.py 的 addWidget 与 smoke 断言不变。
"""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget


def init_statusbar(host):
    """初始化底部状态栏并显示 3 秒「就绪」，超时由定时器自动清空。

    五个属性名沿用 ui_mixin 时代的命名，main_window 的 addWidget 与
    smoke 断言都按这些名字取控件，改名会连带炸掉外层布局。
    """
    host._statusbar_widget = QWidget()
    host._statusbar_widget.setObjectName(u"statusbar_widget")
    host._statusbar_widget.setFixedHeight(24)
    layout = QHBoxLayout(host._statusbar_widget)
    layout.setContentsMargins(8, 0, 8, 0)
    layout.setSpacing(0)
    host._status_message = QLabel("")
    layout.addWidget(host._status_message, 1)
    host.status_device = QLabel("设备: 未选择")
    host.status_state = QLabel("状态: 空闲")
    host.status_logs = QLabel("日志: 0 行")
    layout.addWidget(host.status_device)
    # 分隔符用独立 QLabel 写死「 | 」，不靠布局间距：三段文本刷新时不会漂移。
    layout.addWidget(QLabel(" | "))
    layout.addWidget(host.status_state)
    layout.addWidget(QLabel(" | "))
    layout.addWidget(host.status_logs)
    show_status_message(host, "就绪", 3000)


def show_status_message(host, msg, timeout=0):
    """显示一条临时消息，timeout 毫秒后清空；timeout 为 0 表示常驻。

    定时器只在文本仍等于自己写的 msg 时才清空：期间若来了新消息，
    无条件清空会把那条新消息一起抹掉。
    """
    host._status_message.setText(msg)
    if timeout > 0:
        QTimer.singleShot(timeout, lambda: (
            host._status_message.setText("")
            if host._status_message.text() == msg else None))


def update_status_device(host, device_code):
    """同步状态栏与日志面板头的当前设备。"""
    host.status_device.setText(f"设备: {device_code}")
    # 两处各写一次而不是共享控件：面板头在另一个容器里，漏写会一直显示旧设备。
    host.ui.log_status_device.setText(f"设备: {device_code}")


def update_status_running(host, exe_name):
    """状态栏置运行中（带程序名）。"""
    host.status_state.setText(f"状态: 运行中 - {exe_name}")


def update_status_preparing(host, detail=""):
    """状态栏置准备中（解码/复制配置），detail 说明当前阶段。

    启动识别端前要先等 detect.json 就绪，这段时间程序还没起来，
    不能沿用「运行中」；状态栏如实写准备中，按钮才不会被误当成可结束。
    """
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
    # 状态栏用「行」、面板头用「条」是既有文案，两处断言都按现状写死。
    host.status_logs.setText(f"日志: {count} 行")
    host.ui.log_status_count.setText(f"日志: {count} 条")


class StatusBarMixin:
    """UIMixin 的状态栏入口：方法体仍转交本模块的函数，入口名保持不变。

    2026-11-30 由 main_window/ui_mixin.py 下沉，直接调用本模块的同名函数，
    既有测试对模块函数的 monkeypatch 照常生效；跨职责调用仍走 self，
    子 mixin 之间不互相 import。
    """

    def _init_statusbar(self):
        """初始化底部状态栏（实现见 main_window.ui.status_bar）。"""
        return init_statusbar(self)

    def _show_status_message(self, msg, timeout=0):
        """在状态栏打一条消息，timeout 原样透传给实现。

        默认值不在这里另设一份：两处各写默认值，改一处就会让
        「常驻」和「几秒后消失」的语义对不上。
        """
        return show_status_message(self, msg, timeout)

    def _update_status_device(self, device_code):
        """同步当前设备（实现见 status_bar）。"""
        return update_status_device(self, device_code)

    def _update_status_running(self, exe_name):
        """状态栏置运行中（实现见 status_bar）。"""
        return update_status_running(self, exe_name)

    def _update_status_preparing(self, detail=""):
        """状态栏置准备中（实现见 status_bar）。"""
        return update_status_preparing(self, detail)

    def _update_status_idle(self):
        """状态栏置空闲（实现见 status_bar）。"""
        return update_status_idle(self)

    def _update_status_paused(self, exe_name):
        """状态栏置已暂停（实现见 status_bar）。"""
        return update_status_paused(self, exe_name)

    def _update_status_logs(self, count):
        """同步日志行数（实现见 status_bar）。"""
        return update_status_logs(self, count)
