# -*- coding: utf-8 -*-
"""历史独立跑视频窗口：FluentWindow + 左侧三页导航（主链路使用 LedgerHub）。"""
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QSizePolicy

from qfluentwidgets import FluentWindow, FluentIcon

from core.design_tokens import WINDOW_MIN_W, WINDOW_MIN_H
from core.perf import is_acrylic_enabled

from windows.run_video.entry import EntryPage
from windows.run_video.records import RecordsPage
from windows.run_video.settings import SettingsPage


class LedgerPanelWindow(FluentWindow):
    """跑视频独立窗口宿主：填写录入、记录与统计、设置三个子界面（兼容导出保留）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("跑视频面板")
        self.resize(1680, 900)
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.stackedWidget.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Ignored)

        self.entry_page = EntryPage(self)
        self.entry_page.setObjectName("ledgerEntryPage")
        self.records_page = RecordsPage(self)
        self.records_page.setObjectName("ledgerRecordsPage")
        self.addSubInterface(self.entry_page, FluentIcon.EDIT, "填写录入")
        self.addSubInterface(self.records_page, FluentIcon.LIBRARY, "记录与统计")
        # 本窗口持有独立的 EntryPage 实例，与 LedgerHub 内的连线互不重复
        self.entry_page.saved.connect(self.records_page.refresh_async)

        self.settings_page = SettingsPage(self)
        self.settings_page.setObjectName("ledgerSettingsPage")
        self.addSubInterface(self.settings_page, FluentIcon.SETTING, "设置")
        self.settings_page.table_smooth_changed.connect(
            lambda _v: self.records_page._apply_smooth_mode())
        self.settings_page.auto_refresh_changed.connect(
            self.records_page._sync_auto_timer)

        self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        self.navigationInterface.setCurrentItem(self.entry_page.objectName())

    def open_entry_with_context(self, ctx: dict):
        """切到填写录入页并预填会话上下文（非空字段覆盖，空值不清手输）。"""
        self.switchTo(self.entry_page)
        self.entry_page.prefill(ctx or {})

    def showEvent(self, event):
        super().showEvent(event)
        self._reset_titlebar_button_state()

    def _reset_titlebar_button_state(self):
        """qframelesswindow 按钮释放事件丢失后卡在 PRESSED 会导致窗口拖不动，显示时兜底复位。"""
        try:
            from qframelesswindow.titlebar.title_bar_buttons import (
                TitleBarButton, TitleBarButtonState)
            for btn in self.titleBar.findChildren(TitleBarButton):
                if btn.isPressed():
                    btn.setState(TitleBarButtonState.NORMAL)
        except Exception:
            pass

    def closeEvent(self, event):
        """关闭前走页面 detach_workers 钩子并中断残留 _worker 后缀线程，给队列 200ms 收尾。"""
        for page in (self.entry_page, self.records_page):
            try:
                detach = getattr(page, "detach_workers", None)
                if callable(detach):
                    detach()
                for attr in dir(page):
                    if attr.endswith("_worker"):
                        w = getattr(page, attr, None)
                        if w is not None and hasattr(w, "requestInterruption"):
                            w.requestInterruption()
            except Exception:
                pass
        QThread.msleep(200)
        super().closeEvent(event)
