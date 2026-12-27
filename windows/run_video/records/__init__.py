# -*- coding: utf-8 -*-
"""跑视频记录与统计页拆分包：page.py : RecordsPage 视图与意图翻译。"""

from windows.run_video.common import TABLE_COLUMNS  # noqa: F401
from windows.run_video.records.dialogs import (  # noqa: F401
    EditLedgerDialog,
    SignerStatsDialog,
)
from windows.run_video.records.page import RecordsPage  # noqa: F401

__all__ = ["RecordsPage", "EditLedgerDialog", "SignerStatsDialog",
           "TABLE_COLUMNS"]
