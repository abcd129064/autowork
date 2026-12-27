# -*- coding: utf-8 -*-
"""后台反查 kd 记录分类。"""

from PySide6.QtCore import QThread, Signal


class _KdStatusQueryWorker(QThread):
    """后台反查 kd 记录分类。"""
    done = Signal(object)  # info dict；查询失败/未命中传 None

    def __init__(self, device_code, date_str, clip_base, parent=None):
        super().__init__(parent)
        self._device_code = device_code
        self._date_str = date_str
        self._clip_base = clip_base

    def run(self):
        try:
            from database import table_db
            info = table_db.find_kd_file_status(
                self._device_code, self._date_str, self._clip_base)
        except Exception:
            info = None
        self.done.emit(info)
