# -*- coding: utf-8 -*-
"""售后数据后台 Worker

通用封装：将 aftersale_db / table_db 的同步 DB 操作移到工作线程，
避免阻塞 GUI。result_ready 信号返回结果，error 信号返回异常信息。
"""

from PySide6.QtCore import QThread, Signal

# 运行中的 worker 保活集合：QThread 对象在 run() 结束前保持强引用，
# 防止频繁刷新时旧 worker 被 GC 销毁导致 `QThread: Destroyed while thread is still running` 崩溃
_running = set()


class AftersaleDBWorker(QThread):
    """后台数据库查询/保存 Worker（通用 fn(*args, **kwargs) 封装）。

    默认保持旧的“中断即丢弃”语义；_cooperative=True 时额外向长任务注入
    progress 与 is_cancelled，任务返回 None 表示取消，返回非 None 表示结果已提交。
    """

    result_ready = Signal(object)  # 查询/保存结果（不能命名为 finished，会遮蔽 Qt 原生 finished）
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
        # 用 Qt 原生 finished 做清理：它由 Qt 在 run() 返回后（线程已标记结束）发射，
        # Queued 到主线程执行 _release 时销毁是安全的。
        # 注意：PySide6 中 super().finished 会被子类同名信号遮蔽，不能用于此目的
        self.finished.connect(self._release)

    def _release(self):
        """线程已退出，可安全释放保活引用（Queued 到主线程执行）"""
        _running.discard(self)

    def _report_progress(self, done, total):
        """协作任务回传进度；已经请求取消便不再发进度，避免界面回到进行中。"""
        if not self.isInterruptionRequested():
            self.progress.emit(int(done), int(total))

    def run(self):
        try:
            # 开跑前检查点（与 management _DBQueryWorker 同口径）：已被取代
            # 但尚未开跑的任务直接放弃，否则快速切换筛选时陈旧查询照样打库，
            # MySQL 降级窗口里每个都挂到读超时，堆积成连接风暴
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return
            if self._cooperative:
                # 只有显式开启协作的任务才接收注入参数，旧查询/写入签名保持不变
                result = self.func(*self.args, progress=self._report_progress,
                                   is_cancelled=self.isInterruptionRequested,
                                   **self.kwargs)
            else:
                result = self.func(*self.args, **self.kwargs)
            if self._cooperative:
                # None 专指未提交即取消；非 None 说明文件或事务已提交，
                # 此后才到的中断不能把成功改判成取消
                if result is None:
                    self.cancelled.emit()
                else:
                    self.result_ready.emit(result)
                return
            if self.isInterruptionRequested():
                self.cancelled.emit()
                return  # 已被新的查询取代，丢弃过期结果
            self.result_ready.emit(result)
        except Exception as e:
            if self.isInterruptionRequested():
                # 取消引起的异常按取消收尾；非协作调用无人监听 cancelled，同样保持静默
                self.cancelled.emit()
                return
            self.error.emit(f"{type(e).__name__}: {e}")
