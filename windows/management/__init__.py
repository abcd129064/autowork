# -*- coding: utf-8 -*-
"""运维管理面板拆分包：common.py : 常量/设置读写/后台 Worker/通用表格组件/调色板工具。"""

from windows.management.common import *  # noqa: F401,F403
from windows.management.dialogs import (  # noqa: F401
    AddRecordDialog, EditSnkDialog, DeviceDirHealDialog,
    DeviceFilesDialog, UploadListDialog,
)
from windows.management.table_page import TablePage  # noqa: F401
from windows.management.device_page import FileListPanel, DevicePage  # noqa: F401
from windows.management.settings_page import AdminSettingsPage  # noqa: F401
from windows.management.health_page import TrendPage, HealthPage  # noqa: F401
from windows.management.moyu_page import GamePage  # noqa: F401
from windows.management.widget_page import TestPage  # noqa: F401
from windows.management.window import ManagementPanelWindow  # noqa: F401

__all__ = [
    # common
    "TABLE_COLUMNS", "DEVICE_COLUMNS", "FILE_FIELD_CATEGORIES",
    "CATEGORY_FILE_FIELDS", "MIGRATE_CATEGORIES", "FIELD_CATEGORY",
    "MIGRATE_DEST_OPTIONS",
    # dialogs
    "AddRecordDialog", "EditSnkDialog", "DeviceDirHealDialog",
    "DeviceFilesDialog", "UploadListDialog",
    # 页面
    "TablePage", "FileListPanel", "DevicePage", "AdminSettingsPage",
    "TrendPage", "HealthPage", "GamePage", "TestPage",
    # 主窗口
    "ManagementPanelWindow",
]
