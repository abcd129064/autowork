# -*- coding: utf-8 -*-
"""记录与统计页拆分包：P1 试点：先包化，再按职责分层。"""

from windows.aftersale.common import TABLE_COLUMNS  # noqa: F401
from windows.aftersale.records.page import (  # noqa: F401
    RecordsPage,
    _web_entry_url,
    _web_link_html,
)

__all__ = ["RecordsPage", "_web_entry_url", "_web_link_html", "TABLE_COLUMNS"]
