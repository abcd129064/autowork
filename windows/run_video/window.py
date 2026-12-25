# -*- coding: utf-8 -*-
"""跑视频面板主窗口：FluentWindow + 左侧导航 + 三个功能页面

结构参照售后面板（windows/aftersale/window.py）：
- 填写录入（EntryPage）：表单 + 必填进度 + 提交，支持主界面会话预填
- 记录与统计（RecordsPage）：指标卡 + 筛选/分页 + 编辑/删除/署名统计/导出
- 设置（SettingsPage）：默认署名 + 数据库设置（MysqlSyncCard，run_video scope）

主界面「跑视频面板」按钮经 open_entry_with_context(ctx) 打开本窗口并
预填当前球桌会话上下文（未选设备时球房为空，面板内手填）。
"""
from PySide6.QtCore import QThread

from PySide6.QtWidgets import QSizePolicy
from qfluentwidgets import FluentWindow, FluentIcon

from core.design_tokens import WINDOW_MIN_W, WINDOW_MIN_H
from core.perf import is_acrylic_enabled

from windows.run_video.entry import EntryPage
from windows.run_video.records import RecordsPage
from windows.run_video.settings import SettingsPage


class LedgerPanelWindow(FluentWindow):
    """跑视频面板：填写录入、记录与统计、设置三个子界面。

    页面本体在 windows/run_video/ 的 EntryPage/RecordsPage/SettingsPage，
    本窗口只负责导航、跨页信号连线与关闭时的 Worker 清理。
    """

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
        self.addSubInterface(self.records_page, FluentIcon.LIBRARY,
                             "记录与统计")

        # 提交成功后记录页静默刷新而非弹 infobar：用户视线还在录入页，
        # 连续录入时提示会叠成一串，反而挡住下一次提交。
        self.entry_page.saved.connect(self.records_page.refresh_async)

        self.settings_page = SettingsPage(self)
        self.settings_page.setObjectName("ledgerSettingsPage")
        self.addSubInterface(self.settings_page, FluentIcon.SETTING, "设置")
        # 表格平滑滚动开关变更：实时刷新记录页表格滚动模式（仅本面板）
        self.settings_page.table_smooth_changed.connect(
            lambda _v: self.records_page._apply_smooth_mode())
        # 自动刷新开关/间隔变更：记录页即时启停定时器（需求4）
        self.settings_page.auto_refresh_changed.connect(
            self.records_page._sync_auto_timer)

        self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        self.navigationInterface.setCurrentItem(self.entry_page.objectName())

    def open_entry_with_context(self, ctx: dict):
        """主界面「跑视频面板」入口：切到填写录入页并预填会话上下文

        ctx 由主界面 _current_ledger_context 提供：
        {category, room_name, video_name, frame, signer}（均可为空）。
        """
        self.switchTo(self.entry_page)
        self.entry_page.prefill(ctx or {})

    def showEvent(self, event):
        super().showEvent(event)
        # 每次显示都复位：窗口可能在拖动中被关闭，release 丢失后按钮卡在 PRESSED。
        self._reset_titlebar_button_state()

    def _reset_titlebar_button_state(self):
        """把卡在 PRESSED 的标题栏按钮复位，否则窗口失去拖动能力。

        qframelesswindow 的按钮释放事件丢失后不会自愈，只能在这里兜底；
        导入或遍历失败只影响拖动体验，不能让显示流程抛异常。
        """
        try:
            from qframelesswindow.titlebar.title_bar_buttons import (
                TitleBarButton, TitleBarButtonState)
            for btn in self.titleBar.findChildren(TitleBarButton):
                if btn.isPressed():
                    btn.setState(TitleBarButtonState.NORMAL)
        except Exception:
            pass

    def closeEvent(self, event):
        """关闭前断开并中断各页 Worker，再等 200ms 让信号队列排空。

        页面对象随窗口一起销毁，但 QThread 里可能还有信号在途；不在
        销毁前 detach，槽函数会摸到已删除的 C++ 对象。
        """
        def _detach(w):
            if w is None:
                return
            try:
                w.disconnect(self)
            except Exception:
                pass
            try:
                w.requestInterruption()
            except Exception:
                pass
        for page in (self.entry_page, self.records_page):
            # 新的分层页面把 worker 收进 controller，必须显式转调；
            # 目录扫描仍保留给尚未拆层的旧页面。
            detach = getattr(page, "detach_workers", None)
            if callable(detach):
                try:
                    detach()
                except Exception:
                    pass
            for attr in dir(page):
                if attr.endswith("_worker"):
                    _detach(getattr(page, attr, None))
        QThread.msleep(200)
        super().closeEvent(event)
