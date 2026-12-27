# -*- coding: utf-8 -*-
"""后台反查 kd 记录分类。"""

from PySide6.QtCore import QThread, Signal


class _KdStatusQueryWorker(QThread):
    """后台反查 kd 记录分类。"""
    done = Signal(object)  # info dict；查询失败/未命中传 None

    def __init__(self, device_code, date_str, clip_base, parent=None):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self._device_code = device_code
        self._date_str = date_str
        self._clip_base = clip_base

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from database import table_db
            info = table_db.find_kd_file_status(
                self._device_code, self._date_str, self._clip_base)
        except Exception:
            info = None
        self.done.emit(info)
