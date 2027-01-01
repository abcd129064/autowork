# -*- coding: utf-8 -*-
"""思维导图画布性能基线：场景重建、重绘、缩放、平移、搜索与交互耗时。

用法：python tools/perf/perf_worklog_mindmap.py
产物：stdout 每指标一行 JSON；使用临时 SQLite 与临时配置目录，不触碰真实数据。
"""
import gc
import json
import os
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def p95(values):
    ordered = sorted(values)
    idx = int(round((len(ordered) - 1) * 0.95))
    return ordered[idx] if ordered else 0.0


def report(metric, samples):
    print(json.dumps({
        "metric": metric,
        "n": len(samples),
        "p50_ms": round(statistics.median(samples), 2) if samples else 0,
        "p95_ms": round(p95(samples), 2) if samples else 0,
        "max_ms": round(max(samples), 2) if samples else 0,
    }, ensure_ascii=False))


def timed(fn, ms=0):
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


def wait(ms):
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def main():
    tmp = tempfile.mkdtemp(prefix="wl_mm_bench_")
    import core.app_paths
    core.app_paths.get_app_dir = lambda: tmp
    import core.app_settings as fas
    fas.invalidate_cache()
    import database.backend as backend
    backend.is_mysql_test_mode = lambda: False
    import database.table_db as table_db
    from database import schema
    db_path = os.path.join(tmp, "bench.db")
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

    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv)
    from database import worklog_db as wdb
    today = QDate.currentDate()
    mids = [wdb.insert_member("成员%d" % i, "m%d" % i, sort=i)
            for i in range(1, 6)]
    # 490 条 = 5 组 + 490 叶 + 1 根，刚好低于 500 节点上限；留出 501 边界组测试
    total_records = 490
    for i in range(total_records):
        day = today.addDays(-(i % 7)).toString("yyyy-MM-dd")
        wdb.insert_record({
            "work_date": day, "member_id": mids[i % 5],
            "title": "性能任务-%03d" % i,
            "project": "P%d" % (i % 8), "category": wdb.CATEGORIES[i % 7],
            "hours": round(0.5 + (i % 6) * 0.5, 1),
            "progress": (i * 13) % 101,
            "status": "已完成" if i % 3 == 0 else "进行中", "note": "",
        })

    from windows.worklog.hub import WorkLogHub
    hub = WorkLogHub()
    hub.resize(1500, 900)
    hub.show()
    wait(200)
    mp = hub.mindmap_page
    hub.switchTo(mp)
    wait(200)
    mp._ctl.fetch_options()
    wait(300)
    mp.cbo_period.setCurrentIndex(5)   # 近 30 天，把 7 天的 490 条全纳入
    wait(1600)
    view = mp.canvas.view
    scene = view._scene
    n_leaves = len(mp._leaf_nodes)
    n_groups = len(mp._group_nodes)
    n_items = len(scene.items())
    report("scene_items_490", [float(n_items)])
    print(json.dumps({"metric": "scene_item_formula",
                      "leaves": n_leaves, "groups": n_groups,
                      "items": n_items,
                      "expected": 1 + n_groups + n_leaves + n_groups + n_leaves},
                     ensure_ascii=False))

    # 场景重建：纯 _populate，不含查询与 grab
    samples = [timed(mp._populate) for _ in range(12)]
    report("populate_rebuild_490", samples)

    # 全量重绘：视口 grab 不同缩放档
    for zoom in (1.0, 0.5, 0.3):
        view.set_zoom(zoom)
        view.centerOn(0, 0)
        app.processEvents()
        grab_samples = []
        for _ in range(15):
            grab_samples.append(timed(view.viewport().grab))
        report("viewport_grab_zoom_%s" % zoom, grab_samples)

    # 缩放步进帧耗时，不重建场景
    view.reset_zoom()
    view.centerOn(mp._root_node)
    app.processEvents()
    zoom_samples = []
    for i in range(16):
        z = 1.0 + (0.06 if i % 2 == 0 else -0.06)
        zoom_samples.append(timed(lambda z=z: (view.set_zoom(view.zoom_level * z),
                                                view.viewport().repaint())))
    report("zoom_step_repaint", zoom_samples)

    # 平移滚动帧耗时，不重建场景
    view.set_zoom(1.2)
    app.processEvents()
    scroll_samples = []
    vbar = view.verticalScrollBar()
    for i in range(24):
        val = vbar.value() + 40 if i % 2 == 0 else max(0, vbar.value() - 40)
        scroll_samples.append(timed(lambda v=val: (vbar.setValue(v),
                                                    view.viewport().repaint())))
    report("vertical_scroll_repaint", scroll_samples)

    # 选择高亮，不重建场景
    view.set_zoom(1.0)
    first = next(iter(mp._leaf_nodes.values()))
    sel_samples = []
    for _ in range(20):
        sel_samples.append(timed(lambda: (mp._select_leaf_single(
            first.rec["id"]), view.viewport().repaint())))
    report("select_highlight_repaint", sel_samples)

    # 搜索高亮，不重建场景
    search_samples = []
    for text in ("性能任务-0", "性能任务-1", "性能任务-2", "性能任务-3") * 3:
        search_samples.append(timed(lambda t=text: (
            mp.edt_search.setText(t), mp._apply_search_highlight())))
    mp.edt_search.setText("")
    mp._apply_search_highlight()
    report("search_highlight", search_samples)

    # 内联重命名就地刷新，不重建场景
    rid = first.rec["id"]
    old_title = first.rec["title"]
    view.centerOn(first)
    app.processEvents()
    rename_samples = []
    for i in range(10):
        new_title = "重命名%d" % i
        rename_samples.append(timed(lambda nt=new_title: (
            mp._after_rename(rid, old_title, nt, True),
            view.viewport().repaint())))
        old_title = new_title
    report("rename_inplace_repaint", rename_samples)

    # 折叠 / 展开最大组
    key = mp._group_order[0]
    collapse_samples = [timed(lambda: (mp._collapsed.__setitem__(key, True),
                                       mp._populate())) for _ in range(4)]
    report("collapse_group_490", collapse_samples)
    mp._collapsed.clear(); mp._populate()

    # 删除 1 条后的刷新链路
    victim = next(iter(mp._leaf_nodes.values())).rec["id"]
    del_samples = []
    for _ in range(5):
        t0 = time.perf_counter()
        mp._rows = None
        mp._delete_ids([victim])
        # 等 mutation_done -> refresh -> _on_rows
        deadline = time.perf_counter() + 5.0
        while mp._rows is None and time.perf_counter() < deadline:
            wait(5)
        del_samples.append((time.perf_counter() - t0) * 1000.0)
        # 撤销恢复再测下一条
        mp._run_history("undo")
        deadline = time.perf_counter() + 5.0
        t1 = mp._seq
        while mp._history_pending is not None and time.perf_counter() < deadline:
            wait(5)
        wait(30)
    report("delete_refresh_1", del_samples)

    mp._populate()
    app.processEvents()
    # 多轮重建稳定性：先释放脚本局部引用再 GC，测保留增长
    first = None
    gc.collect()
    tracemalloc.start()
    base = tracemalloc.get_traced_memory()[0]
    for _ in range(20):
        mp._populate()
        app.processEvents()
    gc.collect()
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    from windows.worklog.mindmap.items import _LeafNode, _LinkItem, _GroupNode
    alive = [sum(1 for o in gc.get_objects() if isinstance(o, cls))
             for cls in (_LeafNode, _LinkItem, _GroupNode)]
    print(json.dumps({
        "metric": "tracemalloc_growth_20_rebuild_kb",
        "retained_kb": round((cur - base) / 1024.0, 1),
        "peak_kb": round(peak / 1024.0, 1),
        "alive_nodes": alive,
    }, ensure_ascii=False))
    print(json.dumps({"metric": "items_after_20_rebuild",
                      "items": len(scene.items())}, ensure_ascii=False))

    # 500 上限边界：额外插入 11 条让节点数超过 500
    for i in range(11):
        wdb.insert_record({
            "work_date": today.toString("yyyy-MM-dd"), "member_id": mids[0],
            "title": "超限-%02d" % i, "category": "开发",
            "hours": 1.0, "progress": 0, "status": "进行中"})
    mp.refresh()
    wait(900)
    print(json.dumps({"metric": "over_limit_state",
                      "state_text": mp._lbl_state.text(),
                      "scene_items": len(scene.items()),
                      "over_ms": round(timed(mp._populate), 2)},
                     ensure_ascii=False))

    hub.detach_workers()
    hub.hide()
    hub.deleteLater()
    app.processEvents()
    print("BENCH_MM_OK")


if __name__ == "__main__":
    main()
