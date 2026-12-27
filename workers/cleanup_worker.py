# -*- coding: utf-8 -*-
"""数据保留清理后台 Worker：progress(str)：阶段进度。"""

from PySide6.QtCore import QThread, Signal

from database import data_retention


class CleanupWorker(QThread):
    """异步数据保留清理：过期分区删除 + 按大小清理。"""

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    progress = Signal(str)
    result = Signal(bool, str, int)

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 连续完成中间变量计算以及结果通知，每一步都在为下一句做铺垫
            ok, msg, n = data_retention.run_cleanup(
                progress_cb=self.progress.emit)
            self.result.emit(ok, msg, n)
        except Exception as e:
            self.result.emit(False,
                             f"数据清理异常: {type(e).__name__}: {e}", 0)
