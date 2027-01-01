# -*- coding: utf-8 -*-
"""工作留痕模块本地性能基线：大数据量下的查询、选项加载与页面刷新耗时。

用法：python tools/perf/perf_worklog_bench.py [记录数]
产物：stdout 指标行；固定使用临时 SQLite 与临时配置目录，不触碰仓库数据。
"""
import json
import os
import sqlite3
import statistics
import sys
import tempfile
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

TMP = tempfile.mkdtemp(prefix="wl_bench_")


def _percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * pct))
    return ordered[idx]


def _bench(label, fn, rounds=30):
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    out = {
        "metric": label,
        "p50_ms": round(statistics.median(samples), 3),
        "p95_ms": round(_percentile(samples, 0.95), 3),
        "max_ms": round(max(samples), 3),
        "rounds": rounds,
    }
    print(json.dumps(out, ensure_ascii=False))
    return out


def main():
    total = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
    import core.app_paths
    core.app_paths.get_app_dir = lambda: TMP
    import core.app_settings as fas
    fas.invalidate_cache()
    import database.backend as backend
    backend.is_mysql_test_mode = lambda: False
    import database.table_db as table_db
    from database import schema
    db_path = os.path.join(TMP, "bench.db")
    table_db.DB_PATH = db_path
    table_db._conn = None
    table_db._initialized = True
    sl = sqlite3.connect(db_path)
    for table in schema.WORKLOG_TABLES:
        sl.executescript(schema.to_sqlite_ddl(table))
    sl.commit()
    # 提前切 WAL，避免多个后台 worker 首次连接并发改 journal_mode 抢锁
    sl.execute("PRAGMA journal_mode=WAL")
    sl.close()

    from database import worklog_db as wdb
    mids = [wdb.insert_member("成员%d" % i, "m%d" % i, sort=i)
            for i in range(1, 6)]
    today = time.strftime("%Y-%m-%d")
    import datetime
    base = datetime.date.fromisoformat(today)
    titles = ("接口联调", "分页优化", "隧道巡检", "文档整理", "回归测试")
    for i in range(total):
        day = (base - datetime.timedelta(days=i % 30)).isoformat()
        wdb.insert_record({
            "work_date": day, "member_id": mids[i % 5],
            "title": "%s-%d" % (titles[i % 5], i),
            "project": "P%d" % (i % 7), "category": wdb.CATEGORIES[i % 7],
            "hours": round(0.5 + (i % 8) * 0.5, 1), "progress": (i * 17) % 101,
            "status": "已完成" if i % 3 == 0 else "进行中", "note": "",
        })
    for i in range(100):
        rid = wdb.insert_record({
            "work_date": today, "member_id": mids[0],
            "title": "回收站-%d" % i, "hours": 0.5, "progress": 0,
            "status": "进行中"})
        wdb.delete_record(rid)
    wdb.save_template({"name": "模板", "title": "日常任务",
                       "category": "开发", "hours": 1.0})
    wdb.set_week_goal(40)

    start, end = wdb.week_range(today)
    print("# records=%d week=%s~%s" % (total, start, end))
    _bench("query_records_week", lambda: wdb.query_records(start, end))
    _bench("daily_groups_week", lambda: wdb.daily_groups(start, end))
    _bench("totals_week", lambda: wdb.totals(start, end))
    _bench("stacked_daily_week", lambda: wdb.stacked_daily(start, end))
    _bench("category_hours_week", lambda: wdb.category_hours(start, end))
    _bench("member_summary_week", lambda: wdb.member_summary(start, end))
    _bench("list_deleted", lambda: wdb.list_deleted())
    _bench("load_options", lambda: {
        "members": wdb.list_members(),
        "categories": wdb.list_categories(),
        "projects": wdb.project_candidates(),
        "templates": wdb.list_templates(),
        "week_goal": wdb.get_week_goal(),
        "category_usage": wdb.category_usage_map(),
    })

    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from windows.worklog.hub import WorkLogHub
    t0 = time.perf_counter()
    hub = WorkLogHub()
    hub.resize(1400, 860)
    hub.show()
    app.processEvents()
    hub_construct = (time.perf_counter() - t0) * 1000.0
    print(json.dumps({"metric": "hub_construct_ms", "value_ms": round(hub_construct, 1)},
                     ensure_ascii=False))

    rp = hub.records_page
    hub.switchTo(rp)
    app.processEvents()
    refresh_times = []
    for _ in range(5):
        t0 = time.perf_counter()
        rp.refresh()
        deadline = time.perf_counter() + 5.0
        while rp._rows is None or rp._groups is None or rp._totals is None:
            loop = QEventLoop()
            QTimer.singleShot(5, loop.quit)
            loop.exec()
            if time.perf_counter() > deadline:
                break
        refresh_times.append((time.perf_counter() - t0) * 1000.0)
    print(json.dumps({
        "metric": "records_page_refresh_2000_rows_ms",
        "p50_ms": round(statistics.median(refresh_times), 1),
        "p95_ms": round(_percentile(refresh_times, 0.95), 1),
        "table_rows": rp._table.rowCount(),
    }, ensure_ascii=False))
    hub.detach_workers()
    hub.hide()
    hub.deleteLater()
    app.processEvents()
    print("BENCH_OK")


if __name__ == "__main__":
    main()
