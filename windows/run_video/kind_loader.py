# -*- coding: utf-8 -*-
"""类别候选异步加载器：中断旧任务、代际守卫与弱引用销毁保护，供表单复用。"""
import weakref

from PySide6.QtCore import QObject, Signal

from database import ledger_db
from workers.db_worker import DBWorker
from windows.run_video.save_controller import _disconnect_result_signals


class KindCandidateLoader(QObject):
    """同一时刻只投递最新一次分类候选；查库失败回退该分类预置候选。"""

    candidates_ready = Signal(str, object)  # (category, 候选列表)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        self._gen = 0

    def load(self, category: str) -> None:
        cat = str(category or "").strip()
        if not cat:
            return
        self.stop()
        self._gen += 1
        gen = self._gen
        worker = DBWorker(ledger_db.get_kind_candidates, cat)
        ref = weakref.ref(self)
        worker.result_ready.connect(
            lambda cands, r=ref, k=cat, g=gen: self._emit(r, k, g, cands))
        worker.error.connect(
            lambda _m, r=ref, k=cat, g=gen: self._emit(r, k, g, ()))
        self.worker = worker
        worker.start()

    @staticmethod
    def _emit(ref, category: str, gen: int, cands) -> None:
        self = ref()
        if self is None:
            return
        try:
            if gen != self._gen:
                return
            data = list(cands or ()) or list(ledger_db.KIND_CANDIDATES.get(category, ()))
            self.candidates_ready.emit(category, data)
        except RuntimeError:
            pass

    def stop(self) -> None:
        self._gen += 1
        w = self.worker
        self.worker = None
        if w is not None:
            _disconnect_result_signals(w)
            try:
                if w.isRunning():
                    w.requestInterruption()
            except (RuntimeError, TypeError):
                pass


__all__ = ["KindCandidateLoader"]
