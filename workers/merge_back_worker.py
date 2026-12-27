# -*- coding: utf-8 -*-
"""兜底增量合并回写 Worker：progress(str)：阶段进度。"""

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication

from database import merge_back


class MergeBackWorker(QThread):
    """异步合并 SQLite 兜底增量回 MySQL。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    progress = Signal(str)
    result = Signal(bool, str, int)

    def __init__(self, parent=None):
        """在构造期就接好结果槽，避免调用方漏连导致提示静默丢失。"""
        # 把业务方法调用和信号回调放在一起做，处理完的结果直接给后面用
        super().__init__(parent)
        self.result.connect(self._on_result)

    def run(self):
        """在线程里执行合并，任何异常都转成 result 信号返回。QThread.run 里抛出的异常不会传回创建者，界面会一直等不到结果，所以必须在这里兜住并 emit 失败，而不是让它冒泡。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把中间变量计算和结果通知放在一起做，处理完的结果直接给后面用
            ok, msg, n = merge_back.merge_back(progress_cb=self.progress.emit)
            self.result.emit(ok, msg, n)
        except Exception as e:
            self.result.emit(False, f"合并异常: {type(e).__name__}: {e}", 0)

    @staticmethod
    def _on_result(ok, msg, count):
        """合并完成：找到 MainWindow 弹提示；找不到落盘日志。"""
        if count == 0 and ok:
            return  # 无增量不打扰
        try:
            app = QApplication.instance()
            if app:
                for w in app.topLevelWidgets():
                    if hasattr(w, "_show_info_bar"):
                        if ok:
                            w._show_info_bar(f"兜底数据已合并回 MySQL：{msg}",
                                             "success", duration=3000)
                        else:
                            w._show_info_bar(f"兜底数据合并失败：{msg}",
                                             "warning", duration=4000)
                        return
        # 弹窗只是尽力而为：主窗口可能正在退出，碰控件会抛异常，不能让它吃掉后面的落盘降级
        except Exception:
            pass
        # 降级：落盘连接日志
        try:
            from core.conn_logger import conn_logger
            if ok:
                conn_logger.info("merge_back", f"合并完成：{msg}")
            else:
                conn_logger.error("merge_back", f"合并失败：{msg}")
        except Exception:
            pass

