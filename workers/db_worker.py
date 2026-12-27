# -*- coding: utf-8 -*-
"""通用后台 DB Worker，把同步 DB 函数放到工作线程执行，旧名 AftersaleDBWorker 保留兼容别名。"""

from PySide6.QtCore import QThread, Signal

__all__ = ["DBWorker"]

# 保活集合：线程结束前持住引用，防止被 GC 提前回收导致崩溃
_running = set()


class DBWorker(QThread):
    """通用后台数据库查询/保存 Worker。"""

    result_ready = Signal(object)  # 查询/保存结果；不能命名为 finished，以免遮蔽 Qt 原生信号
    error = Signal(str)
    progress = Signal(int, int)
    cancelled = Signal()

    def __init__(self, func, *args, _cooperative=False, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self._cooperative = bool(_cooperative)
        _running.add(self)  # 保活：线程退出前不被 GC
        # 用原生 finished 在线程退出后释放保活引用
        self.finished.connect(self._release)

    def _release(self):
        """线程退出后释放保活引用。"""
        _running.discard(self)

    def _report_progress(self, done, total):
        """回传进度，已请求取消时不再发。"""
        if not self.isInterruptionRequested():
            self.progress.emit(int(done), int(total))

    def run(self):
        try:
            # 已被中断取消的任务不再执行
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return
            if self._cooperative:
                # 协作任务额外注入进度与取消回调
                result = self.func(*self.args, progress=self._report_progress,
                                   is_cancelled=self.isInterruptionRequested,
                                   **self.kwargs)
            else:
                result = self.func(*self.args, **self.kwargs)
            if self._cooperative:
                # None 代表未提交即取消，非 None 说明已提交，迟到中断不改判
                if result is None:
                    self.cancelled.emit()
                else:
                    self.result_ready.emit(result)
                return
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return  # 已被新查询取代，丢弃结果
            self.result_ready.emit(result)
        except Exception as e:
            if self.isInterruptionRequested():
                # 取消中的异常按取消静默收尾
                self.cancelled.emit()
                return
            self.error.emit(f"{type(e).__name__}: {e}")
