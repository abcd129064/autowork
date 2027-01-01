# -*- coding: utf-8 -*-
"""工作留痕异步编排层：各页签的 QThread 都挂在这里。"""

from PySide6.QtCore import QObject, Signal

from database import worklog_db
from workers.worklog_worker import spawn


def _load_options() -> dict:
    """一次取齐下拉候选、模板与周目标；这些数据量都小且相互独立，拆多个 worker 只会多出线程开销和错误落点。"""
    return {
        "members": worklog_db.list_members(),
        "categories": worklog_db.list_categories(),
        "projects": worklog_db.project_candidates(),
        "templates": worklog_db.list_templates(),
        "week_goal": worklog_db.get_week_goal(),
        "category_usage": worklog_db.category_usage_map(),
    }


class WorklogController(QObject):
    """工作留痕面板的后台任务编排器。每个页签各持一个实例，收尾时按页面粒度停线程。"""

    rows_ready = Signal(object, object)
    groups_ready = Signal(object, object)
    totals_ready = Signal(object, object)
    stacked_ready = Signal(object, object)
    cats_ready = Signal(object, object)
    summary_ready = Signal(object, object)
    deleted_ready = Signal(object, object)
    goal_ready = Signal(object, object)
    load_failed = Signal(str, object)
    options_ready = Signal(object)
    options_failed = Signal(str)
    mutation_done = Signal(str, object)
    mutation_failed = Signal(str, str)
    export_done = Signal(object)
    export_failed = Signal(str)
    report_ready = Signal(str)
    report_failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        # 属性名统一以 _worker 结尾，stop_all 靠 dir() 扫描后缀收线程
        self._rows_worker = None
        self._groups_worker = None
        self._totals_worker = None
        self._stacked_worker = None
        self._cats_worker = None
        self._summary_worker = None
        self._deleted_worker = None
        self._goal_worker = None
        self._options_worker = None
        self._mutate_worker = None
        self._export_worker = None
        self._report_worker = None

    # 运行状态

    @staticmethod
    def _running(worker) -> bool:
        """worker 是否还在跑；底层对象已销毁时按未运行处理。"""
        if worker is None:
            return False
        try:
            return bool(worker.isRunning())
        except RuntimeError:
            return False

    def is_running(self, *attrs) -> bool:
        """给定属性名里是否有正在运行的线程，名字可带或不带前后缀。"""
        for attr in attrs:
            name = attr if attr.startswith("_") else "_" + attr
            if not name.endswith("_worker"):
                name += "_worker"
            if self._running(getattr(self, name, None)):
                return True
        return False

    def stop_all(self):
        """请求中断全部后台线程，只 interrupt 不 wait，与主窗口口径一致。"""
        for attr in dir(self):
            if not attr.endswith("_worker"):
                continue
            worker = getattr(self, attr, None)
            if worker is None:
                continue
            try:
                worker.requestInterruption()
            except (RuntimeError, TypeError):
                pass

    # 查询

    def _start_query(self, attr, signal, seq, func, *args, **kwargs):
        """起一类查询：先中断同族上一条，结果与错误都带 seq 回传。"""
        cur = getattr(self, attr, None)
        if self._running(cur):
            cur.requestInterruption()
        worker = spawn(func,
                       lambda result, _s=seq: signal.emit(result, _s),
                       lambda msg, _s=seq: self.load_failed.emit(msg, _s),
                       *args, **kwargs)
        setattr(self, attr, worker)

    def query_records(self, seq, **filters):
        self._start_query("_rows_worker", self.rows_ready, seq,
                          worklog_db.query_records, **filters)

    def query_groups(self, seq, **filters):
        self._start_query("_groups_worker", self.groups_ready, seq,
                          worklog_db.daily_groups, **filters)

    def query_totals(self, seq, **filters):
        self._start_query("_totals_worker", self.totals_ready, seq,
                          worklog_db.totals, **filters)

    def query_stacked(self, seq, date_from, date_to, member_id=0):
        self._start_query("_stacked_worker", self.stacked_ready, seq,
                          worklog_db.stacked_daily, date_from, date_to,
                          member_id)

    def query_categories(self, seq, date_from, date_to, member_id=0):
        self._start_query("_cats_worker", self.cats_ready, seq,
                          worklog_db.category_hours, date_from, date_to,
                          member_id)

    def query_member_summary(self, seq, date_from, date_to):
        self._start_query("_summary_worker", self.summary_ready, seq,
                          worklog_db.member_summary, date_from, date_to)

    def query_deleted(self, seq, keyword=""):
        self._start_query("_deleted_worker", self.deleted_ready, seq,
                          worklog_db.list_deleted, keyword=keyword)

    def query_goal_totals(self, seq, date_from, date_to):
        """统计页的周目标进度只算总工时，不带成员筛选，与目标口径一致。"""
        self._start_query("_goal_worker", self.goal_ready, seq,
                          worklog_db.totals, date_from=date_from,
                          date_to=date_to)

    def fetch_options(self) -> bool:
        """拉下拉候选；已有在跑则跳过。"""
        if self._running(self._options_worker):
            return False
        worker = spawn(_load_options,
                       lambda data: self.options_ready.emit(data),
                       lambda msg: self.options_failed.emit(msg))
        self._options_worker = worker
        return True

    # 写操作

    def mutate(self, tag: str, func, *args) -> bool:
        """单条写操作，tag 标识操作类型；不拦截连续提交，否则连续录入会吞输入。"""
        worker = spawn(func,
                       lambda payload, _t=tag:
                       self.mutation_done.emit(_t, payload),
                       lambda msg, _t=tag:
                       self.mutation_failed.emit(_t, msg),
                       *args)
        self._mutate_worker = worker
        return True

    def export_xlsx(self, path: str, date_from="", date_to="",
                    member_id=0) -> bool:
        """导出整表；已有导出在跑则忽略本次触发。"""
        if self._running(self._export_worker):
            return False
        worker = spawn(worklog_db.export_xlsx,
                       lambda count: self.export_done.emit(count),
                       lambda msg: self.export_failed.emit(msg),
                       path, date_from, date_to, member_id)
        self._export_worker = worker
        return True

    def build_report(self, date_from="", date_to="", member_id=0,
                     title="") -> bool:
        """后台拼报告纯文本，剪贴板与提示由页面在槽里处理。"""
        if self._running(self._report_worker):
            return False
        worker = spawn(worklog_db.build_report_text,
                       lambda text: self.report_ready.emit(text),
                       lambda msg: self.report_failed.emit(msg),
                       date_from, date_to, member_id, title)
        self._report_worker = worker
        return True


__all__ = ["WorklogController"]
