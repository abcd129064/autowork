# -*- coding: utf-8 -*-
"""旧路径兼容入口，转发 workers.db_worker 的 DBWorker 与共享 _running 集合。"""

from workers.db_worker import DBWorker, DBWorker as AftersaleDBWorker, _running

__all__ = ["DBWorker", "AftersaleDBWorker"]
