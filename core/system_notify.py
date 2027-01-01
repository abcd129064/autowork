# -*- coding: utf-8 -*-
"""系统级提醒：Windows 走系统托盘气泡通知，其余平台或托盘不可用时返回 False 由调用方降级。"""
from __future__ import annotations

import os
import sys
import weakref

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from core.app_paths import get_resource_dir

DEFAULT_MSECS = 6000


def notifications_supported() -> bool:
    """当前会话是否可用系统通知：仅 Windows 桌面且系统托盘可用。"""
    if sys.platform != "win32":
        return False
    if QApplication.instance() is None:
        return False
    try:
        return bool(QSystemTrayIcon.isSystemTrayAvailable())
    except Exception:
        return False


def _app_icon() -> QIcon:
    app = QApplication.instance()
    icon = app.windowIcon() if app is not None else QIcon()
    if not icon.isNull():
        return icon
    path = os.path.join(get_resource_dir(), "app_icon.ico")
    return QIcon(path) if os.path.isfile(path) else QIcon()


class _TrayNotifier(QObject):
    """惰性创建托盘图标发气泡：通知展示期间保留图标以接收点击，过期后隐藏。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._tray: QSystemTrayIcon | None = None
        self._on_click = None
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide)

    def _ensure_tray(self) -> QSystemTrayIcon:
        if self._tray is None:
            tray = QSystemTrayIcon(_app_icon(), self)
            tray.setToolTip("AutoWork")
            tray.messageClicked.connect(self._handle_click)
            self._tray = tray
        return self._tray

    def send(self, title, body, msecs, on_click):
        tray = self._ensure_tray()
        self._on_click = _weak_callback(on_click)
        if not tray.isVisible():
            tray.show()
        tray.showMessage(str(title), str(body),
                         QSystemTrayIcon.MessageIcon.Information, int(msecs))
        self._hide_timer.start(int(msecs) + 1500)

    def _hide(self):
        self._on_click = None
        if self._tray is not None:
            self._tray.hide()

    def _handle_click(self):
        cb = self._on_click
        try:
            if cb is not None:
                cb()
        except RuntimeError:
            pass
        self._hide_timer.stop()
        self._hide()


def _weak_callback(on_click):
    """绑定方法用弱引用，避免通知器长期持有已销毁窗口。"""
    if on_click is None:
        return None
    if hasattr(on_click, "__self__") and on_click.__self__ is not None:
        ref = weakref.WeakMethod(on_click)

        def call():
            fn = ref()
            if fn is not None:
                fn()
        return call
    return on_click


_notifier: _TrayNotifier | None = None


def notify_system(title, body, msecs=DEFAULT_MSECS, on_click=None) -> bool:
    """发送系统通知；成功交给系统展示返回 True，不支持或失败返回 False。"""
    global _notifier
    if not notifications_supported():
        return False
    try:
        if _notifier is None:
            _notifier = _TrayNotifier(QApplication.instance())
        _notifier.send(title, body, msecs, on_click)
        return True
    except Exception:
        return False


__all__ = ["DEFAULT_MSECS", "notifications_supported", "notify_system"]
