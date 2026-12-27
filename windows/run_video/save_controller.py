# -*- coding: utf-8 -*-
"""录入页与连续录入弹窗共用的异步新增记录编排器（统一防重、信号与销毁清理）。"""
from PySide6.QtCore import QObject, Signal

from database import ledger_db
from workers.db_worker import DBWorker


def _disconnect_result_signals(worker) -> None:
    """只摘结果信号；严禁无参 disconnect 以免断掉 finished→_release 保活回收。"""
    for sig in ("result_ready", "error"):
        try:
            getattr(worker, sig).disconnect()
        except (TypeError, RuntimeError, AttributeError):
            pass


class FormSaveController(QObject):
    """单通道异步 insert_record 执行器：在途时拒绝重复提交。"""

    started = Signal()
    succeeded = Signal(object, str)  # (new_id, occurred_at 快照)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._worker = None

    @property
    def worker(self):
        return self._worker

    def is_running(self) -> bool:
        try:
            return self._worker is not None and bool(self._worker.isRunning())
        except RuntimeError:
            return False

    def submit(self, record: dict) -> bool:
        """提交一份表单快照；已有写库任务在跑时返回 False 不发请求。"""
        if self._worker is not None:
            if self.is_running():
                return False
            _disconnect_result_signals(self._worker)
            self._worker = None
        snap = dict(record or {})
        occ = str(snap.get("occurred_at") or "")
        worker = DBWorker(ledger_db.insert_record, snap)
        worker.result_ready.connect(lambda rid, w=worker, o=occ: self._done(w, True, rid, o))
        worker.error.connect(lambda msg, w=worker: self._done(w, False, msg, ""))
        self._worker = worker
        self.started.emit()
        worker.start()
        return True

    def _done(self, worker, ok: bool, payload, occ: str):
        if worker is not self._worker:
            return
        _disconnect_result_signals(worker)
        self._worker = None
        self.finished.emit()
        if ok:
            self.succeeded.emit(payload, occ)
        else:
            self.failed.emit(str(payload or "未知错误"))

    def detach(self) -> None:
        """页面销毁前中断并摘信号，杜绝回调已销毁控件。"""
        w = self._worker
        if w is None:
            return
        _disconnect_result_signals(w)
        self._worker = None
        try:
            w.requestInterruption()
        except (RuntimeError, TypeError):
            pass


__all__ = ["FormSaveController"]
