# -*- coding: utf-8 -*-
"""跑视频记录页异步编排层：统一持有并中断后台 DB 线程，信号签名保持兼容。"""

from PySide6.QtCore import QObject, Signal

from database import ledger_db, table_db
from workers.db_worker import DBWorker

_DATE_EXPR = "substr(COALESCE(NULLIF(occurred_at, ''), created_at), 1, 10)"


def _count_by_category(date_from: str = "", date_to: str = "") -> dict:
    """分类计数：按视频日期过滤且隔离软删墓碑（与 query_page 同口径）。"""
    where, params = ["deleted = 0"], []
    if date_from:
        where.append(f"{_DATE_EXPR} >= ?")
        params.append(str(date_from).strip())
    if date_to:
        where.append(f"{_DATE_EXPR} <= ?")
        params.append(str(date_to).strip())
    sql = "SELECT category, COUNT(*) FROM ledger_records WHERE " + " AND ".join(where) + " GROUP BY category"
    counts = {"total": 0, **{c: 0 for c in ledger_db.CATEGORIES}}
    for cat, n in table_db.get_conn().execute(sql, params).fetchall():
        counts[str(cat or "")] = counts.get(str(cat or ""), 0) + int(n or 0)
        counts["total"] += int(n or 0)
    return counts


def _fetch_signers() -> list:
    """未删记录里已有的署名候选（与列表口径一致，排除软删墓碑）。"""
    return [str(r[0] or "").strip() for r in table_db.get_conn().execute(
        "SELECT DISTINCT signer FROM ledger_records WHERE signer != '' AND deleted = 0 ORDER BY signer").fetchall()]


def _delete_records(rec_ids) -> int:
    """后台线程里按序调单条删除，复用软删墓碑与同步 outbox 逻辑。"""
    n = 0
    for rid in rec_ids or ():
        if ledger_db.delete_record(int(rid)):
            n += 1
    return n


class RecordsController(QObject):
    """后台任务编排器：每个任务通道独立 worker 属性，互不顶掉非同类任务。"""

    rows_ready = Signal(object, object)
    load_failed = Signal(str, object)
    stats_ready = Signal(object, object)
    signers_ready = Signal(object)
    candidates_ready = Signal(object, object)
    fingerprint_ready = Signal(object)
    mutation_done = Signal(str, object)
    mutation_failed = Signal(str, str)
    export_done = Signal(object)
    export_failed = Signal(str)
    signer_stats_ready = Signal(object)
    signer_stats_failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        for name in ("_query_worker", "_count_worker", "_signers_worker",
                     "_candidates_worker", "_auto_worker", "_mutate_worker",
                     "_del_worker", "_export_worker", "_signer_stats_worker"):
            setattr(self, name, None)
        self._cand_seq = 0

    @staticmethod
    def _running(worker) -> bool:
        try:
            return worker is not None and bool(worker.isRunning())
        except RuntimeError:
            return False

    @classmethod
    def _supersede(cls, worker) -> None:
        if cls._running(worker):
            try:
                worker.requestInterruption()
            except (RuntimeError, TypeError):
                pass

    def _launch(self, attr: str, fn, args=(), ok_fn=None, err_fn=None,
                supersede=True, once=False) -> bool:
        """统一建线程、连信号、挂属性并启动。once=True 时在途即拒绝（防导出/统计并发）。"""
        old = getattr(self, attr, None)
        if once and self._running(old):
            return False
        if supersede:
            self._supersede(old)
        w = DBWorker(fn, *args)
        w.result_ready.connect(lambda res: ok_fn(res) if ok_fn else None)
        w.error.connect(lambda msg: err_fn(msg) if err_fn else None)
        setattr(self, attr, w)
        w.start()
        return True

    def stop_all(self):
        """中断全部后台任务；不 wait（沿用主窗口口径，避免关窗卡 UI）。"""
        for attr in dir(self):
            if attr.endswith("_worker"):
                w = getattr(self, attr, None)
                try:
                    if w is not None:
                        w.requestInterruption()
                except (RuntimeError, TypeError):
                    pass

    def is_running(self, *attrs) -> bool:
        return any(self._running(getattr(self, a if str(a).startswith("_") else "_" + str(a), None))
                   for a in attrs)

    def query(self, filters: dict, page_no: int, page_size: int, seq):
        f = filters or {}
        args = (page_no, page_size, f.get("keyword", ""), f.get("category", ""),
                f.get("kind", ""), f.get("signer", ""), f.get("date_from", ""),
                f.get("date_to", ""), f.get("repro", ""))
        self._launch("_query_worker", ledger_db.query_page, args,
                     lambda r, s=seq: self.rows_ready.emit(r, s),
                     lambda m, s=seq: self.load_failed.emit(m, s))

    def count_by_category(self, date_from: str = "", date_to: str = "", seq=None):
        # 计数失败静默保留上次值，下轮刷新再试，不弹窗骚扰
        self._launch("_count_worker", _count_by_category, (date_from, date_to),
                     lambda c, s=seq: self.stats_ready.emit(c, s))

    def load_signers(self):
        self._launch("_signers_worker", _fetch_signers,
                     ok_fn=lambda s: self.signers_ready.emit(s))

    def load_kind_options(self, category: str):
        cat = (category or "").strip()
        self._cand_seq += 1
        gen = self._cand_seq
        self._supersede(self._candidates_worker)
        if not cat:
            self.candidates_ready.emit(self._flat_kind_candidates(), "")
            return
        self._launch("_candidates_worker", ledger_db.get_kind_candidates, (cat,),
                     lambda c, k=cat, g=gen: self._emit_candidates(c, k, g),
                     lambda _m, k=cat, g=gen: self._emit_candidates(
                         ledger_db.KIND_CANDIDATES.get(k, ()), k, g))

    @staticmethod
    def _flat_kind_candidates() -> list:
        out, seen = [], set()
        for values in ledger_db.KIND_CANDIDATES.values():
            for k in values:
                if k not in seen:
                    seen.add(k)
                    out.append(k)
        return out

    def _emit_candidates(self, cands, category: str, gen: int):
        if gen == self._cand_seq:
            self.candidates_ready.emit(list(cands or ()), category)

    def check_fingerprint(self) -> bool:
        return self._launch("_auto_worker", ledger_db.change_fingerprint,
                            ok_fn=lambda fp: self.fingerprint_ready.emit(fp), once=True)

    def _start_mutation(self, attr: str, tag: str, func, *args):
        self._launch(attr, func, args,
                     lambda p, t=tag: self.mutation_done.emit(t, p),
                     lambda m, t=tag: self.mutation_failed.emit(t, m))

    def update_record(self, rec_id: int, collected: dict):
        self._start_mutation("_mutate_worker", "edit", ledger_db.update_record, rec_id, collected)

    def delete_record(self, rec_id: int):
        self._start_mutation("_del_worker", "delete", ledger_db.delete_record, rec_id)

    def delete_records(self, rec_ids):
        """批量删除选中记录，沿用 delete 标签复用完成后的重查与提示。"""
        self._start_mutation("_del_worker", "delete", _delete_records, list(rec_ids or ()))

    def export_xlsx(self, path: str):
        return self._launch("_export_worker", ledger_db.export_xlsx, (path,),
                            lambda c: self.export_done.emit(c),
                            lambda m: self.export_failed.emit(m), once=True)

    def signer_stats(self):
        return self._launch("_signer_stats_worker", ledger_db.stats_by_signer,
                            ok_fn=lambda s: self.signer_stats_ready.emit(s),
                            err_fn=lambda m: self.signer_stats_failed.emit(m), once=True)


__all__ = ["RecordsController"]
