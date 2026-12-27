# -*- coding: utf-8 -*-
"""MySQL 连接测试后台 Worker：镜像推送 Worker 已随机制 B 下线：当前为 MySQL 主库 +SQLite 兜底双后端模式，读写直连 MySQL，无 SQLite → MySQL 镜像推送路径。"""

from PySide6.QtCore import QThread, Signal

from database import mysql_sync


class MysqlTestWorker(QThread):
    """异步测试 MySQL 连接。"""

    finished = Signal(bool, str)

    def __init__(self, cfg: dict, parent=None):
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        super().__init__(parent)
        self._cfg = cfg

    def run(self):
        # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
        ok, msg = mysql_sync.test_connection(self._cfg)
        self.finished.emit(ok, msg)
