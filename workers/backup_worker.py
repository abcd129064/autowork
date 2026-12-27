# -*- coding: utf-8 -*-
"""周备份后台 Worker：progress(str)：阶段进度。"""

from PySide6.QtCore import QThread, Signal

from database import fallback_backup


class BackupWorker(QThread):
    """异步周备份：到期才真正备份，未到期快速返回。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    progress = Signal(str)
    result = Signal(bool, str, int)

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
            ok, msg, n = fallback_backup.maybe_backup(
                progress_cb=self.progress.emit)
            self.result.emit(ok, msg, n)
        except Exception as e:
            self.result.emit(False, f"备份异常: {type(e).__name__}: {e}", 0)
