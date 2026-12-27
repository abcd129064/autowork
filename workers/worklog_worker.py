# -*- coding: utf-8 -*-
"""工作留痕后台 Worker。"""

from workers.aftersale_worker import AftersaleDBWorker as WorklogDBWorker


def spawn(func, on_result, on_error, *args, **kwargs) -> WorklogDBWorker:
    """起一个后台 DB 任务并已连接 result/error 双信号，返回 worker 本体。代数守卫由调用方在闭包里带 seq 完成，本函数不掺和：worker 只负责把结果原样送出，谁该被丢弃是页面状态机的事。"""
    worker = WorklogDBWorker(func, *args, **kwargs)
    worker.result_ready.connect(on_result)
    worker.error.connect(on_error)
    worker.start()
    return worker


__all__ = ["WorklogDBWorker", "spawn"]
