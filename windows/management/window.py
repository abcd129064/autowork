# -*- coding: utf-8 -*-
"""window 模块。"""

import csv
import difflib
import json
import logging
import math
import os
import re
import shutil
import subprocess
from datetime import datetime

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLabel, QApplication, QSizePolicy,
    QTextEdit, QDialog, QPushButton, QCheckBox, QTextBrowser, QTreeWidgetItem,
    QFileDialog, QToolTip, QFrame, QListWidget, QListWidgetItem, QAbstractScrollArea,
    QTabWidget)
from PySide6.QtCore import (Qt, QItemSelectionModel, QDate, QPoint, QPropertyAnimation,
    QEasingCurve, QTimer, QEvent, QThread, Signal, QRectF, QSize, QDateTime)
from PySide6.QtGui import (QColor, QShortcut, QKeySequence, QPalette, QCursor,
    QPainter, QPen, QFont, QFontMetrics, QBrush)
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    PrimaryPushButton, ToolButton, FluentIcon, ComboBox, RoundMenu, CheckBox,
    Action, TransparentDropDownPushButton, LineEdit, PlainTextEdit,
    FluentWindow, NavigationItemPosition, ProgressBar, TitleLabel,
    BodyLabel, CaptionLabel, CalendarPicker, PasswordLineEdit, ScrollArea,
    CardWidget, setCustomStyleSheet, qconfig, isDarkTheme, MessageBox, TreeWidget,
    MessageBoxBase, MenuAnimationType, SwitchButton)
from qfluentwidgets.components.widgets.table_view import TableItemDelegate

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC, WINDOW_MIN_W, WINDOW_MIN_H
from core.frp_remote import get_session_manager
from core.perf import is_acrylic_enabled, is_animation_enabled
from core.secrets import decrypt_settings, encrypt_settings
from core.utils import launch_sibling_app, show_info_bar
from workers.table_worker import (TableFetchWorker, DevicesFetchWorker,
                                  SnookerOmFetchWorker, MigrateImageWorker,
                                  LoginTestWorker, get_active_api_source,
                                  CATEGORY_DIRS)
from workers.collect_worker import (CollectFilesWorker, ZipUploadWorker,
                                    clip_base_name, date_from_base,
                                    resolve_device_dir,
                                    fuzzy_match_device_dir, norm_device_suffix)
from database import table_db
from windows.mysql_sync_card import MysqlSyncCard
from windows.management.image_viewer import is_image_file

logger = logging.getLogger(__name__)

from windows.management.common import *  # noqa: F401,F403
from windows.management.table_page import TablePage
from windows.management.room_page import RoomPage
from windows.management.install_page import InstallPage
from windows.management.device_page import FileListPanel, DevicePage
from windows.management.settings_page import AdminSettingsPage
from windows.management.health_page import TrendPage, HealthPage
from windows.management.moyu_page import GamePage

# 主窗口

class ManagementPanelWindow(FluentWindow):
    """运维管理面板：FluentWindow + 左侧导航 + 多个功能页面。"""

    def __init__(self, parent=None):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self.setWindowTitle("运维管理面板")
        self.resize(1150, 680)
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.stackedWidget.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Ignored)

        # 创建子页面
        self.table_page = TablePage(self)
        self.table_page.setObjectName("tablePage")
        # 安装清单页：与球桌管理共用 billiard_tables 同步链路，零独立存储
        self.install_page = InstallPage(self)
        self.install_page.setObjectName("installPage")
        self.room_page = RoomPage(self)
        self.room_page.setObjectName("roomPage")
        self.device_page = DevicePage(self)
        self.device_page.setObjectName("devicePage")
        self.trend_page = TrendPage(self)
        self.trend_page.setObjectName("trendPage")
        self.health_page = HealthPage(self)
        self.health_page.setObjectName("healthPage")
        self.game_page = GamePage(self)
        self.game_page.setObjectName("gamePage")
        self.settings_page = AdminSettingsPage(self)
        self.settings_page.setObjectName("adminSettingsPage")

        # 注册导航
        self.addSubInterface(self.table_page, FluentIcon.LIBRARY, "球桌管理")
        self.addSubInterface(self.room_page, FluentIcon.HOME, "球房管理")
        self.addSubInterface(self.install_page, FluentIcon.CALENDAR, "安装清单")
        self.addSubInterface(self.device_page, FluentIcon.IOT, "设备状态")
        # 隐藏「健康趋势」页导航入口，恢复时取消下行注释即可 self.addSubInterface(self.trend_page, FluentIcon.CHECKBOX, "健康趋势")
        self.addSubInterface(self.health_page, FluentIcon.PIE_SINGLE, "设备健康度管理")
        self.addSubInterface(self.settings_page, FluentIcon.SETTING, "管理设置")
        self.addSubInterface(self.game_page, FluentIcon.GAME, "小游戏")

        # 导航亚克力与「性能选项」联动：关闭 perf_acrylic 后不再强制开启，避免关闭菜单亚克力后导航栏仍有额外核显消耗
        self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        self.navigationInterface.setCurrentItem(self.table_page.objectName())

        # 远程会话中心：设备状态页右键菜单按 snk 建立 frp xtcp 隧道并打开会话全局单例，与主窗口远程面板/球桌面板共享同一 frpc 进程
        self._remote_bridge = get_session_manager()

        # 设置页表格平滑滚动开关 → 刷新各子页表格
        self.settings_page.table_smooth_changed.connect(
            self._apply_table_smooth_all)
        # 远程会话表格开关 → 刷新已打开的隧道/连接诊断窗口
        self.settings_page.remote_smooth_changed.connect(
            self._apply_remote_table_smooth)

    def _apply_table_smooth_all(self):
        """刷新管理面板所有已构建子页的表格滚动模式。"""
        for page in (self.table_page, self.room_page, self.install_page,
                     self.device_page, self.health_page):
            fn = getattr(page, "_apply_smooth_mode", None)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    pass

    def _apply_remote_table_smooth(self):
        """刷新已打开的远程会话窗口表格。"""
        from PySide6.QtWidgets import QApplication
        for w in QApplication.topLevelWidgets():
            if type(w).__name__ in ("TunnelPanelWindow", "ConnDiagPanel"):
                fn = getattr(w, "_apply_smooth_mode", None)
                if fn is not None:
                    try:
                        fn()
                    except Exception:
                        pass

    def showEvent(self, event):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().showEvent(event)
        self._reset_titlebar_button_state()

    def _reset_titlebar_button_state(self):
        """重置标题栏按钮状态，修复关闭按钮卡在 PRESSED 导致窗口无法拖动。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from qframelesswindow.titlebar.title_bar_buttons import (
                TitleBarButton, TitleBarButtonState)
            for btn in self.titleBar.findChildren(TitleBarButton):
                if btn.isPressed():
                    btn.setState(TitleBarButtonState.NORMAL)
        except Exception:
            pass

    def closeEvent(self, event):
        """关闭窗口时快速清理所有 Worker：注意：远程会话中心为全局单例，frpc/隧道可能被其他入口使用中，面板关闭不 shutdown，统一由主窗口 closeEvent 关闭。"""
        # 停止补漏队列
        dev = self.device_page
        getattr(dev, "_backfill_queue", []).clear()
        dev._backfill_running = False

        def _detach(worker):
            """断开信号并请求中断；未运行的 worker 直接跳过不等待。"""
            if not (worker and worker.isRunning()):
                return
            try:
                # PySide6 不支持无参 QObject.disconnect()：指定接收者断开全部信号
                worker.disconnect(self)
            except (RuntimeError, TypeError):
                pass
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass

        for page in (self.table_page, self.room_page, self.install_page, dev,
                     self.trend_page, self.health_page, self.settings_page):
            for attr in ("_worker", "_migrate_worker", "_refresh_worker",
                         "_test_worker", "_upload_worker", "_query_worker",
                         "_save_worker", "_meta_worker", "_export_worker",
                         "_time_worker", "_backfill_worker", "_backfill_save_worker",
                         "_alerts_worker", "_cand_worker", "_trend_worker",
                         "_rank_worker", "_hourly_worker", "_fetch_worker",
                         "_health_worker", "_mark_worker", "_sync_worker",
                         "_options_worker"):
                _detach(getattr(page, attr, None))
        # 收集 Worker
        for worker in list(getattr(dev, "_collect_workers", [])):
            _detach(worker)
        # 一次性短等待：所有 worker 同时给 200ms 自行收尾；未退出的直接放弃，绝不在关闭路径上串行 wait
        QThread.msleep(200)
        super().closeEvent(event)
