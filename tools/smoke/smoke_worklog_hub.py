# -*- coding: utf-8 -*-
"""冒烟：工作留痕面板（WorkLogHub）六页签、新增功能与主窗口集成点离屏自证。

数据库一律换成临时目录里的独立 SQLite，并强制关掉 MySQL 主库模式；
配置目录也指向同一临时目录，跑完不碰仓库的 config/、database/。

用法：
    python tools/smoke/smoke_worklog_hub.py
产物：stdout；退出码 0=全部通过，2=有断言失败，1=Hub 构造即失败
"""
import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import importlib.util

_handles = []
_spec = importlib.util.find_spec("PySide6")
_locs = list(getattr(_spec, "submodule_search_locations", None) or [])
if _locs:
    _pkg = _locs[0]
    for _d in (_pkg, os.path.dirname(_pkg),
               os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")):
        if os.path.isdir(_d):
            try:
                _handles.append(os.add_dll_directory(_d))
            except OSError:
                pass
    os.environ["QT_PLUGIN_PATH"] = os.path.join(_pkg, "plugins")
    os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH",
                          os.path.join(_pkg, "plugins", "platforms"))

import ast
import sqlite3
import tempfile

from PySide6.QtCore import QDate, QEventLoop, Qt, QTimer
from PySide6.QtGui import QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

OK = True


def wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def check(tag, cond, detail=""):
    global OK
    OK = OK and bool(cond)
    print(("  [PASS] " if cond else "  [FAIL] ") + tag
          + (" :: " + str(detail) if detail else ""))


def _by_class(root, name):
    return [w for w in root.findChildren(QWidget)
            if type(w).__name__ == name]


def _patch_exec(cls, ret=1):
    orig = cls.exec
    cls.exec = lambda self: ret
    return orig


def _table_texts(table):
    return [[table.item(r, c).text() if table.item(r, c) else ""
             for c in range(table.columnCount())]
            for r in range(table.rowCount())]


def isolate_env():
    tmp = tempfile.mkdtemp(prefix="wl_smoke_")
    import core.app_paths
    core.app_paths.get_app_dir = lambda: tmp
    import core.app_settings as fas
    fas.invalidate_cache()
    import database.backend as backend
    backend.is_mysql_test_mode = lambda: False
    import database.table_db as table_db
    from database import schema
    db_path = tmp + "/t.db"
    table_db.DB_PATH = db_path
    table_db._conn = None
    # 整个冒烟只建工作留痕两张表，不需要也不应再跑全库 DDL 迁移；标记已初始化避免多线程同时首次建库
    table_db._initialized = True
    sl = sqlite3.connect(db_path)
    for table in schema.WORKLOG_TABLES:
        sl.executescript(schema.to_sqlite_ddl(table))
    sl.commit()
    sl.close()
    return tmp


def seed_records():
    from database import worklog_db as wdb
    today = QDate.currentDate()
    mids = [wdb.insert_member(name, alias, sort=i + 1)
            for i, (name, alias) in enumerate(
                (("张工", "zhang"), ("李工", "li"), ("王工", "wang")))]
    titles = ("接口联调", "分页性能优化", "隧道巡检", "SOP 文档整理")
    count = 0
    for day in range(14):
        date = today.addDays(-day).toString("yyyy-MM-dd")
        for k in range(2):
            n = count
            wdb.insert_record(dict(
                work_date=date, member_id=mids[n % 3],
                title="%s-%d" % (titles[n % 4], n),
                project=("AutoWork", "球房运维", "")[n % 3],
                category=("开发", "运维", "文档", "测试")[n % 4],
                hours=round(0.5 + (n % 5) * 0.5, 1),
                progress=(n * 20) % 101,
                status="已完成" if n % 2 == 0 else "进行中"))
            count += 1
    wdb.set_week_goal(40.0)
    return mids, count


# ==================== 主窗口源码侧核对 ====================

_MAIN = os.path.join(ROOT, "main_window", "main_window.py")
_HUBS = os.path.join(ROOT, "main_window", "hub_pages.py")
_SHUT = os.path.join(ROOT, "main_window", "shutdown.py")

PAGE_TEXTS = ("记录量化", "时间轴", "思维导图", "统计汇总", "成员与分类", "番茄钟")


def _read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def _nav_icons_for_worklog(main_src):
    tree = ast.parse(main_src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "open_hub_popout")
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign):
            continue
        if not any(getattr(t, "id", "") == "nav_icons" for t in node.targets):
            continue
        value = node.value.func.value if isinstance(node.value, ast.Call) \
            else node.value
        for key_node, val_node in zip(value.keys, value.values):
            if ast.literal_eval(key_node) != "worklogHub":
                continue
            if not isinstance(val_node, ast.Dict):
                return None
            return [(ast.literal_eval(k), v.attr)
                    for k, v in zip(val_node.keys, val_node.values)]
    return None


def main() -> int:
    app = QApplication.instance() or QApplication(list(sys.argv))
    tmp = isolate_env()
    from database import worklog_db as wdb

    print("\n[1] WorkLogHub 结构")
    try:
        from windows.worklog.hub import WorkLogHub
        hub = WorkLogHub()
        hub.resize(1400, 860)
        hub.show()
        for _ in range(6):
            app.processEvents()
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("1.1 WorkLogHub 构造无异常", False, repr(e))
        return 1
    check("1.1 WorkLogHub 构造无异常", True)
    check("1.2 objectName=worklogHub", hub.objectName() == "worklogHub",
          hub.objectName())

    texts = [t for _p, t, _i in getattr(hub, "_page_meta", [])]
    check("1.3 六页签文本与顺序", tuple(texts) == PAGE_TEXTS, texts)
    names = [p.objectName() for p in hub.pages()]
    check("1.4 子页 objectName 均非空且唯一",
          len(set(names)) == 6 and all(names), names)

    sizes = [(i.font().pixelSize(), i.height()) for i in hub.pivot.items.values()]
    check("1.5 lock_pivot_width：item 13px/24px",
          sizes and all(s == (13, 24) for s in sizes), sizes)

    print("\n[2] 页头（稿 292-297）")
    lay = hub.layout()
    check("2.1 布局四槽 [页头, Pivot 行, 下划线, 页签体]",
          lay.count() == 4, lay.count())
    head = lay.itemAt(0).widget()
    check("2.2 页头是 QWidget 且含标题", head is not None)
    from qfluentwidgets import TitleLabel, CaptionLabel, MessageBox
    titles = head.findChildren(TitleLabel)
    check("2.3 标题「工作留痕」24px/700",
          bool(titles) and titles[0].text() == "工作留痕"
          and titles[0].font().pixelSize() == 24
          and titles[0].font().weight() == 700,
          [(t.text(), t.font().pixelSize(), t.font().weight()) for t in titles])
    subs = [c for c in head.findChildren(CaptionLabel) if "量化管理" in c.text()]
    check("2.4 副标题 13px", bool(subs) and subs[0].font().pixelSize() == 13,
          [(s.text(), s.font().pixelSize()) for s in subs])
    check("2.5 弹出按钮与提示文本已落进页头",
          hub.btn_popout.parent() is head and hub.lbl_popout_hint.parent() is head,
          (hub.btn_popout.parent(), hub.lbl_popout_hint.parent()))
    check("2.6 提示文本为设计稿文案「弹出此窗口」",
          hub.lbl_popout_hint.text() == "弹出此窗口", hub.lbl_popout_hint.text())
    check("2.7 Pivot 下划线在第 3 槽",
          type(lay.itemAt(2).widget()).__name__ == "Hairline",
          type(lay.itemAt(2).widget()).__name__)
    check("2.8 页签体在第 4 槽（QStackedWidget）",
          lay.itemAt(3).widget() is hub.stack)

    print("\n[3] 页签切换与线程收尾")
    bad_stack, bad_pivot = [], []
    for page in hub.pages():
        hub.switchTo(page)
        app.processEvents()
        cur = hub.stack.currentWidget()
        if cur is not page:
            bad_stack.append((page.objectName(), cur.objectName()))
        key = hub.pivot.currentRouteKey()
        if key != page.objectName():
            bad_pivot.append((page.objectName(), key))
    check("3.1 六页签 switchTo 全部生效", not bad_stack, bad_stack)
    check("3.2 Pivot 高亮随页签同步", not bad_pivot, bad_pivot)
    wait(900)
    try:
        hub.detach_workers()
        check("3.3 detach_workers 不抛", True)
    except Exception as e:
        check("3.3 detach_workers 不抛", False, repr(e))

    print("\n[4] 主窗口集成点（源码核对，懒加载 Hub 架构）")
    main_src = _read(_MAIN)
    check("4.1 _hub_factory 懒构建 worklogHub",
          'if key == "worklogHub":' in main_src
          and "from windows.worklog.hub import WorkLogHub" in main_src
          and "return WorkLogHub(parent)" in main_src)
    check("4.2 一级导航元组含 (worklogHub, FluentIcon.EDIT, \"工作留痕\")",
          '("worklogHub", FluentIcon.EDIT, "工作留痕")' in main_src)
    order = main_src.find('("toolHub", FluentIcon.DEVELOPER_TOOLS, "工具")')
    check("4.3 导航项排在「工具」之后、分隔线之前",
          0 < order < main_src.find('("worklogHub", FluentIcon.EDIT')
          < main_src.find("self.navigationInterface.addSeparator()"))
    check("4.4 懒容器登记并映射进启动默认页",
          "self._hub_containers[key] = container" in main_src
          and "pages.update(self._hub_containers)" in main_src)
    check("4.5 弹出窗标题映射含「工作留痕面板」",
          '"worklogHub": "工作留痕面板"' in main_src)
    check("4.6 设置页启动项下拉含「工作留痕」",
          '("工作留痕", "worklogHub")' in _read(_HUBS))
    check("4.7 关窗清理的 Hub 清单含 worklog_hub",
          '"worklog_hub"' in _read(_SHUT))
    check("4.8 未按设计稿误改 windows/management/window.py",
          "worklog" not in _read(os.path.join(
              ROOT, "windows", "management", "window.py")).lower())

    print("\n[5] nav_icons 覆盖六页签")
    pairs = _nav_icons_for_worklog(main_src)
    check("5.1 解析到 worklogHub 的 nav_icons", pairs is not None, pairs)
    if pairs is not None:
        check("5.2 键序 == 六页签文本", tuple(t for t, _i in pairs) == PAGE_TEXTS,
              pairs)

    print("\n[6] 弹出窗为左侧子导航形态")
    try:
        from qfluentwidgets import FluentIcon
        from main_window.hub_popout import HubPopoutWindow

        class _StubMain:
            def _append_log(self, *_a):
                pass

            def _load_settings(self):
                return {}

        bad_icons = [n for _t, n in (pairs or [])
                     if getattr(FluentIcon, n, None) is None]
        check("6.1 nav_icons 的 FluentIcon 成员都存在", not bad_icons, bad_icons)
        nav_icons = {t: getattr(FluentIcon, n) for t, n in (pairs or [])
                     if n not in bad_icons}
        pop = HubPopoutWindow(WorkLogHub, _StubMain(), "工作留痕面板",
                              nav_icons=nav_icons)
        for _ in range(6):
            app.processEvents()
        keys = list(pop.navigationInterface.panel.items.keys())
        check("6.2 左侧导航挂了六个子页", len(keys) == 6, keys)
        check("6.3 Hub 空壳已隐藏", pop.hub.isHidden())
        check("6.4 弹出窗内不再提供二次弹出",
              not pop.hub.btn_popout.isVisible()
              and not pop.hub.lbl_popout_hint.isVisible())
        check("6.5 switchTo 已重绑到弹出窗", pop.hub.switchTo == pop.switchTo)
        pop.close()
        pop.deleteLater()
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("6.x 弹出窗链路", False, repr(e))

    print("\n[7] 空库状态（各页签首屏）")
    rp = hub.records_page
    tp = hub.timeline_page
    mp = hub.mindmap_page
    sp = hub.stats_page
    mb = hub.members_page
    pp = hub.pomodoro_page
    hub.switchTo(rp)
    rp.refresh()
    wait(1000)
    check("7.1 记录页空态提示可见", rp._lbl_empty.isVisible()
          and rp._lbl_empty.text() == "本周还没有记录", rp._lbl_empty.text())
    check("7.2 空库时周目标进度条隐藏", not rp.goal_bar.isVisible())
    hub.switchTo(tp)
    tp.refresh()
    wait(800)
    check("7.3 时间轴空态文案", tp._lbl_state.isVisible()
          and tp._lbl_state.text() == "本周还没有留痕记录", tp._lbl_state.text())
    hub.switchTo(mp)
    mp.refresh()
    wait(800)
    check("7.4 思维导图空态文案", "还没有留痕记录" in mp._lbl_state.text()
          and mp._lbl_state.isVisible(), mp._lbl_state.text())
    hub.switchTo(sp)
    sp.refresh()
    wait(900)
    check("7.5 统计页空态文案", sp._lbl_state.text() == "本期还没有留痕记录",
          sp._lbl_state.text())
    hub.switchTo(mb)
    wait(400)
    mb._ctl.fetch_options()
    wait(800)
    check("7.6 成员与分类空库：0 成员、7 个内置分类",
          mb._table.rowCount() == 0
          and len(_by_class(mb._cat_host, "TagPill")) == 7,
          (mb._table.rowCount(), len(_by_class(mb._cat_host, "TagPill"))))
    hub.switchTo(pp)
    wait(300)
    pp._ctl.fetch_options()
    wait(700)
    check("7.7 番茄钟初始盘面",
          pp._dial._time_text == "25:00" and pp._dial._phase_text == "专注"
          and pp._dial._round_text == "第 1 / 4 轮", pp._dial._time_text)
    check("7.8 番茄钟空库时成员仅占位项", pp.cbo_member.count() == 1,
          pp.cbo_member.count())

    print("\n[8] 种子数据 + 记录量化页")
    mids, seeded = seed_records()
    check("8.0 种子数据写入", seeded >= 20 and len(mids) == 3, (seeded, mids))
    hub.switchTo(rp)
    rp._ctl.fetch_options()
    rp.refresh()
    wait(1600)
    from windows.worklog.delegate import ROLE_GROUP
    rows = rp._table.rowCount()
    groups = sum(1 for r in range(rows)
                 if rp._table.item(r, 0) and rp._table.item(r, 0).data(ROLE_GROUP))
    check("8.1 记录表按天分组渲染", rows > 0 and groups >= 2, (rows, groups))
    cards = [c.v_label.text() for c in (rp.card_hours, rp.card_tasks,
                                        rp.card_rate, rp.card_percap)]
    check("8.2 记录页汇总卡四格都有数", all(cards), cards)
    check("8.3 周目标进度条显示", rp.goal_bar.isVisible()
          and "40h" in rp.goal_bar._title.text()
          and rp.goal_bar._state.text().startswith("还差"), rp.goal_bar._title.text())
    rp.goal_bar.set_data(40, 40, "本周")
    check("8.3a 周目标恰好达成显示已达成",
          rp.goal_bar._state.text() == "已达成", rp.goal_bar._state.text())
    rp.goal_bar.set_data(45, 40, "本周")
    check("8.3b 周目标超额显示超出量",
          rp.goal_bar._state.text() == "超出 5h", rp.goal_bar._state.text())
    rp.goal_bar.set_data(0, 0, "本周")
    check("8.3c 目标为 0 时隐藏进度条", not rp.goal_bar.isVisible())
    rp._fill_goal()

    # 成员筛选
    rp.cbo_member.setCurrentIndex(rp.cbo_member.findData(mids[0]))
    wait(1400)
    check("8.4 成员筛选只留该成员", rp._rows
          and all(r["member_id"] == mids[0] for r in rp._rows),
          len(rp._rows or []))
    rp.cbo_member.setCurrentIndex(0)
    wait(1400)
    # 关键词搜索 + 空态
    rp.edt_search.setText("隧道")
    wait(1400)
    check("8.5 关键词搜索命中标题或项目", rp._rows
          and all("隧道" in (r["title"] + r["project"] + r["note"])
                  for r in rp._rows), len(rp._rows or []))
    rp.edt_search.setText("没有这个关键词xyz")
    wait(1500)
    check("8.6 无结果空态文案区分筛选",
          rp._lbl_empty.isVisible()
          and rp._lbl_empty.text() == "没有符合筛选条件的记录",
          rp._lbl_empty.text())
    rp.edt_search.setText("")
    wait(1500)
    # 日期步进
    old_day = rp.date_box.date()
    rp.date_box.step(-1)
    wait(1400)
    check("8.7 日期步进触发重查", rp.date_box.date() == old_day.addDays(-1))
    rp.date_box.step(1)
    wait(1400)

    # 进度步进
    rec_row = next(i for i, rid in enumerate(rp._row_ids) if rid)
    rec_id = rp._row_ids[rec_row]
    rp._on_step_progress(rec_row, 100)
    wait(1300)
    check("8.8 进度步进到 100 自动已完成",
          wdb.get_record(rec_id)["status"] == "已完成",
          wdb.get_record(rec_id)["progress"])

    # 定位：被筛选挡住时清筛选并选中
    target = wdb.insert_record(dict(
        work_date=QDate.currentDate().toString("yyyy-MM-dd"), member_id=mids[0],
        title="定位目标", project="AutoWork", category="开发", hours=1.0,
        progress=10, status="进行中"))
    rp.refresh()
    wait(1300)
    rp.cbo_member.setCurrentIndex(rp.cbo_member.findData(mids[1]))
    wait(1300)
    rp.locate_record({"id": target,
                      "work_date": QDate.currentDate().toString("yyyy-MM-dd")})
    wait(1600)
    sel = [i.row() for i in rp._table.selectionModel().selectedRows()]
    check("8.9 定位自动清筛选并选中目标",
          rp.cbo_member.currentData() == 0 and rp._pending_locate is None
          and target in rp._row_ids
          and sel and rp._row_ids[sel[0]] == target,
          (rp.cbo_member.currentData(), target in rp._row_ids, sel))
    rp._reset_filters_silent()
    rp.refresh()
    wait(1400)

    # 删除 → 回收站 → 恢复 → 彻底删除
    rid = wdb.insert_record(dict(
        work_date=QDate.currentDate().toString("yyyy-MM-dd"), member_id=mids[0],
        title="回收站测试", project="X", category="开发", hours=1.0,
        progress=0, status="进行中"))
    rp.refresh()
    wait(1300)
    row = rp._row_ids.index(rid)
    orig_msg = _patch_exec(MessageBox, 1)
    try:
        rp._on_ops_link(row, 8, "del")
        wait(1200)
    finally:
        MessageBox.exec = orig_msg
    check("8.10 删除走软删并可在回收站看到",
          wdb.query_records(keyword="回收站测试") == []
          and wdb.count_deleted() >= 1, wdb.count_deleted())

    from windows.worklog.recycle import RecycleBinDialog
    rb = RecycleBinDialog(hub)
    rb.show()
    wait(900)
    rb_texts = _table_texts(rb._table)
    rb_row = next((i for i, row in enumerate(rb_texts)
                   if "回收站测试" in row[2]), -1)
    check("8.11 回收站弹窗列出已删记录", rb_row >= 0, rb_texts[:2])
    rb._on_ops(rb_row, 6, "restore")
    wait(1000)
    check("8.12 回收站恢复后回到记录列表",
          len(wdb.query_records(keyword="回收站测试")) == 1
          and rb._table.rowCount() == 0, rb._table.rowCount())
    wdb.delete_record(rid)
    rb.refresh()
    wait(800)
    if rb._table.rowCount():
        orig_msg = _patch_exec(MessageBox, 1)
        try:
            rb._on_ops(0, 6, "purge")
            wait(900)
        finally:
            MessageBox.exec = orig_msg
    check("8.13 彻底删除后数据库无该行",
          wdb.get_record(rid) is None, wdb.get_record(rid))
    # 清空回收站
    dead = [wdb.insert_record(dict(
        work_date=QDate.currentDate().toString("yyyy-MM-dd"), member_id=mids[0],
        title="清空回收-%d" % i, category="开发", hours=0.5, progress=0,
        status="进行中")) for i in range(2)]
    for d in dead:
        wdb.delete_record(d)
    rb.refresh()
    wait(800)
    orig_msg = _patch_exec(MessageBox, 1)
    try:
        rb._on_purge_all()
        wait(900)
    finally:
        MessageBox.exec = orig_msg
    check("8.14 清空回收站", wdb.count_deleted() == 0, wdb.count_deleted())
    rb.close()

    print("\n[9] 录入对话框、模板与复制")
    from windows.worklog.dialogs import EditWorklogDialog
    h_members = wdb.list_members()
    h_cats = wdb.list_categories()
    h_projects = wdb.project_candidates()
    dlg = EditWorklogDialog(members=h_members, categories=h_cats,
                            projects=h_projects)
    dlg.show()
    app.processEvents()
    check("9.1 新建默认状态为进行中、项目为空",
          dlg.cbo_status.currentText() == "进行中"
          and dlg.cbo_project.currentText() == "",
          (dlg.cbo_status.currentText(), dlg.cbo_project.currentText()))
    check("9.2 日期选择器隐藏星期浮层",
          not dlg.date_box.weekday.isVisible()
          and not dlg.date_box._show_weekday)
    dlg.edt_title.setText("弹窗保存测试")
    dlg.spin_hours.setValue(1.5)
    main_tid = threading.get_ident()
    saved_threads = []
    dlg._on_saved_cb = lambda: saved_threads.append(threading.get_ident())
    before = len(wdb.query_records(keyword="弹窗保存测试"))
    dlg._submit(False)
    wait(800)
    check("9.3 表单保存走后台且回调在主线程",
          len(wdb.query_records(keyword="弹窗保存测试")) == before + 1
          and saved_threads == [main_tid]
          and dlg.result() == QDialog.DialogCode.Accepted,
          (saved_threads, dlg.result()))
    dlg.deleteLater()

    dlg2 = EditWorklogDialog(continuous=True, members=h_members,
                             categories=h_cats, projects=h_projects)
    dlg2.show()
    dlg2.edt_title.setText("连续录入一")
    dlg2._submit(True)
    wait(800)
    check("9.4 连续录入保存后留窗并清场",
          len(wdb.query_records(keyword="连续录入一")) == 1
          and dlg2.isVisible() and dlg2.edt_title.text() == ""
          and dlg2.cbo_status.currentText() == "进行中",
          (dlg2.isVisible(), dlg2.edt_title.text()))
    dlg2._busy = True
    dlg2.reject()
    check("9.5 保存中拒绝关闭", dlg2.isVisible())
    dlg2._busy = False
    dlg2._busy = True
    dlg2._on_saved(0, False)
    check("9.6 保存失败复位按钮且不关窗",
          not dlg2._busy and dlg2.btn_save.isEnabled()
          and dlg2.isVisible())
    dlg2.close()
    dlg2.deleteLater()

    dlg3 = EditWorklogDialog(members=h_members, categories=h_cats,
                             projects=h_projects)
    dlg3.show()
    before = len(wdb.query_records())
    dlg3._submit(False)
    wait(300)
    check("9.7 必填校验拦截空标题",
          len(wdb.query_records()) == before and dlg3.isVisible())
    dlg3.close()

    # 模板：启停候选过滤、保存、应用、删除
    tid = wdb.save_template({
        "name": "每日站会", "title": "站会同步", "project": "AutoWork",
        "category": "运维", "note": "daily", "member_id": mids[1],
        "hours": 0.5, "progress": 20, "status": "进行中"})
    dlg3._refresh_templates(select_id=tid)
    idx = dlg3.cbo_template.findData(tid)
    dlg3.cbo_template.setCurrentIndex(0)
    dlg3.cbo_template.setCurrentIndex(idx)
    got = dlg3.collect()
    check("9.8 选择模板带入字段",
          got["title"] == "站会同步" and got["project"] == "AutoWork"
          and got["category"] == "运维" and got["member_id"] == mids[1]
          and got["hours"] == 0.5 and got["progress"] == 20
          and got["status"] == "进行中", got)

    import windows.worklog.dialogs as dlgmod

    class _StubNameDlg:
        def __init__(self, initial="", parent=None):
            self._text = "界面模板"

        def exec(self):
            return 1

        def text(self):
            return self._text

    orig_name = dlgmod._TemplateNameDialog
    dlgmod._TemplateNameDialog = _StubNameDlg
    try:
        dlg3.edt_title.setText("界面模板任务")
        dlg3._on_save_template()
    finally:
        dlgmod._TemplateNameDialog = orig_name
    ui_tpl = next((t for t in wdb.list_templates() if t["name"] == "界面模板"), None)
    check("9.9 界面保存模板", ui_tpl is not None and ui_tpl["title"] == "界面模板任务",
          ui_tpl and ui_tpl["title"])
    if ui_tpl:
        dlg3.cbo_template.setCurrentIndex(dlg3.cbo_template.findData(ui_tpl["id"]))
        orig_msg = _patch_exec(MessageBox, 1)
        try:
            dlg3._on_delete_template()
        finally:
            MessageBox.exec = orig_msg
        check("9.10 界面删除模板",
              all(t["id"] != ui_tpl["id"] for t in wdb.list_templates()))
    dlg3.close()
    dlg3.deleteLater()

    # 复制为新记录：打开的是新增对话框且带原字段
    captured = []
    orig_exec = EditWorklogDialog.exec

    def _fake_exec(self):
        captured.append(self)
        return 0

    EditWorklogDialog.exec = _fake_exec
    try:
        rp.refresh()
        wait(1200)
        src = next(r for r in rp._rows if r["id"] == target)
        rp._on_copy_record(src)
    finally:
        EditWorklogDialog.exec = orig_exec
    check("9.11 复制为新记录打开新增弹窗并预填",
          bool(captured) and captured[0].windowTitle() == "新增工作记录"
          and captured[0].collect()["title"] == "定位目标"
          and not captured[0].collect()["id"],
          captured[0].collect() if captured else None)
    if captured:
        captured[0].deleteLater()
    wait(600)
    saved_members = rp._members
    rp._members = [{"id": 9, "name": "停用者", "alias": "", "active": 0}]
    captured.clear()
    EditWorklogDialog.exec = _fake_exec
    try:
        rp._on_add()
    finally:
        EditWorklogDialog.exec = orig_exec
        rp._members = saved_members
    check("9.12 无启用成员时新增入口拦截", not captured)
    wait(300)

    print("\n[10] 时间轴页")
    hub.switchTo(tp)
    tp.date_box.setDate(QDate.currentDate())
    tp.refresh()
    wait(1500)
    sections = tp._host_lay.count() - 1
    entries = _by_class(tp._host, "_EntryCard")
    check("10.1 时间轴出小节与条目卡",
          sections >= 2 and len(entries) >= sections, (sections, len(entries)))
    tp.cbo_mode.setCurrentIndex(1)
    app.processEvents()
    member_entries = _by_class(tp._host, "_EntryCard")
    avatars = _by_class(tp._host, "AvatarDot")
    check("10.2 切换按成员轴重建小节",
          len(member_entries) == len(entries) and bool(avatars),
          (len(entries), len(member_entries), len(avatars)))
    tp.cbo_mode.setCurrentIndex(0)
    app.processEvents()
    # 空周状态
    tp.date_box.setDate(QDate.currentDate().addDays(-35))
    wait(1400)
    check("10.3 空周显示只读空态",
          tp._lbl_state.isVisible()
          and tp._lbl_state.text() == "本周还没有留痕记录", tp._lbl_state.text())
    tp.date_box.setDate(QDate.currentDate())
    wait(1400)
    # 点击条目 → Hub 路由到记录页并定位
    rec = next(r for r in rp._rows if r["id"] == target)
    tp.locate_requested.emit(rec)
    wait(1600)
    sel = [i.row() for i in rp._table.selectionModel().selectedRows()]
    check("10.4 时间轴条目跳记录页并定位",
          hub.stack.currentWidget() is rp and sel
          and rp._row_ids[sel[0]] == target, sel)
    check("10.5 时间轴 F5 快捷键已绑定",
          bool(tp.findChildren(QShortcut)))

    print("\n[11] 思维导图页")
    hub.switchTo(mp)
    mp.refresh()
    wait(1600)
    scene = mp.canvas.view._scene
    kinds = {}
    for item in scene.items():
        kinds[type(item).__name__] = kinds.get(type(item).__name__, 0) + 1
    expect_links = kinds.get("_GroupNode", 0) + kinds.get("_LeafNode", 0)
    check("11.1 导图三级图元齐",
          kinds.get("_RootNode") == 1 and kinds.get("_GroupNode", 0) >= 2
          and kinds.get("_LeafNode", 0) >= 2, kinds)
    check("11.2 贝塞尔连线数量对得上", kinds.get("_LinkItem") == expect_links,
          (kinds.get("_LinkItem"), expect_links))
    node = next(i for i in scene.items()
                if type(i).__name__ == "_GroupNode")
    key, before = node.key, kinds.get("_LeafNode", 0)
    mp._on_group_clicked(node)
    app.processEvents()
    after = sum(1 for i in mp.canvas.view._scene.items()
                if type(i).__name__ == "_LeafNode")
    check("11.3 分支折叠后叶子消失", after < before, (before, after))
    node2 = next(i for i in mp.canvas.view._scene.items()
                 if type(i).__name__ == "_GroupNode" and i.key == key)
    mp._on_group_clicked(node2)
    app.processEvents()
    back = sum(1 for i in mp.canvas.view._scene.items()
               if type(i).__name__ == "_LeafNode")
    check("11.4 再展开叶子回来", back == before, (after, back))
    # 切换分组轴清空折叠态
    mp._on_group_clicked(next(i for i in mp.canvas.view._scene.items()
                              if type(i).__name__ == "_GroupNode"))
    app.processEvents()
    mp.cbo_axis.setCurrentIndex(2)
    app.processEvents()
    check("11.5 切换分类轴重建场景",
          any(type(i).__name__ == "_GroupNode"
              for i in mp.canvas.view._scene.items()))
    mp.cbo_axis.setCurrentIndex(0)
    app.processEvents()
    check("11.6 切回成员轴折叠态已清空",
          sum(1 for i in mp.canvas.view._scene.items()
              if type(i).__name__ == "_LeafNode") == before)
    # 周期切换
    mp.cbo_period.setCurrentIndex(0)
    wait(1300)
    check("11.7 切到今天周期仍出根节点",
          any(type(i).__name__ == "_RootNode"
              for i in mp.canvas.view._scene.items()))
    mp.cbo_period.setCurrentIndex(1)
    wait(1300)
    # 节点上限护栏
    big = [dict(work_date=QDate.currentDate().toString("yyyy-MM-dd"),
                member_id=mids[0], member_name="张工", member_alias="",
                member_sort=1, title="t", hours=1.0, progress=0,
                status="进行中", category="开发", project="")
           for _ in range(600)]
    mp._on_rows(big, mp._seq)
    app.processEvents()
    check("11.8 超 500 节点走空场景与提示",
          mp._lbl_state.isVisible() and "节点过多" in mp._lbl_state.text()
          and not any(type(i).__name__ == "_RootNode"
                      for i in mp.canvas.view._scene.items()),
          mp._lbl_state.text())
    mp.refresh()
    wait(1500)
    # 双击叶子打开编辑对话框
    leaf = next(i for i in mp.canvas.view._scene.items()
                if type(i).__name__ == "_LeafNode")
    captured = []

    def _fake_exec2(self):
        captured.append(self)
        return 0

    import windows.worklog.mindmap.page as mmmod
    orig_exec = mmmod.EditWorklogDialog.exec
    mmmod.EditWorklogDialog.exec = _fake_exec2
    try:
        mp._on_leaf_double(leaf)
    finally:
        mmmod.EditWorklogDialog.exec = orig_exec
    check("11.9 双击叶子打开对应记录的编辑框",
          bool(captured)
          and captured[0].collect()["id"] == leaf.rec["id"],
          captured[0].collect()["title"] if captured else None)
    if captured:
        captured[0].deleteLater()
    wait(600)

    print("\n[12] 统计汇总页")
    hub.switchTo(sp)
    sp._ctl.fetch_options()
    sp.refresh()
    wait(1700)
    scards = [c.v_label.text() for c in (sp.card_hours, sp.card_tasks,
                                         sp.card_rate, sp.card_percap)]
    check("12.1 统计页四卡有数", all(scards), scards)
    check("12.2 按日 = 近 7 天堆叠柱", len(sp.bars._bars) == 7,
          [(b[0], b[1]) for b in sp.bars._bars])
    check("12.3 环图按分类切片",
          len(sp.donut._slices) >= 2 and sp.donut._total > 0,
          [(s[0], s[1]) for s in sp.donut._slices])
    check("12.4 成员汇总表按成员出行", sp._table.rowCount() == 3,
          sp._table.rowCount())
    check("12.5 统计页周目标进度条显示",
          sp.goal_bar.isVisible() and "40h" in sp.goal_bar._title.text(),
          sp.goal_bar._title.text())
    sp.seg_period.setCurrentItem("week")
    wait(1500)
    check("12.6 切按周重查",
          len(sp.bars._bars) == 4 and sp._totals is not None,
          [b[0] for b in sp.bars._bars])
    sp.seg_period.setCurrentItem("month")
    wait(1500)
    check("12.7 切按月重查", len(sp.bars._bars) == 6,
          [b[0] for b in sp.bars._bars])
    sp.seg_period.setCurrentItem("day")
    wait(1500)
    # 成员筛选
    sp.cbo_member.setCurrentIndex(sp.cbo_member.findData(mids[0]))
    wait(1500)
    check("12.8 统计页成员筛选",
          sp._totals["members"] <= 1
          and all(r["member_id"] == mids[0] for r in (sp._summary or [])),
          (sp._totals["members"], len(sp._summary or [])))
    sp.cbo_member.setCurrentIndex(0)
    wait(1500)
    # 复制报告
    sp._on_copy_report()
    wait(900)
    text = QApplication.clipboard().text()
    check("12.9 复制本期文字报告走后台 + 剪贴板",
          bool(text) and "统计" in text, text.splitlines()[:1])
    # 个人日报 / 周报链接
    QApplication.clipboard().clear()
    sp._on_ops_link(0, 6, "day")
    wait(900)
    check("12.10 个人日报复制", "日报" in QApplication.clipboard().text(),
          QApplication.clipboard().text().splitlines()[:1])
    QApplication.clipboard().clear()
    sp._on_ops_link(0, 6, "week")
    wait(900)
    check("12.11 个人周报复制", "周报" in QApplication.clipboard().text(),
          QApplication.clipboard().text().splitlines()[:1])
    xlsx = os.path.join(tmp, "smoke.xlsx")
    accepted = sp._ctl.export_xlsx(xlsx, "2000-01-01", "2100-01-01", 0)
    wait(2000)
    check("12.12 导出 Excel 落盘",
          accepted and os.path.exists(xlsx) and os.path.getsize(xlsx) > 0,
          (accepted, os.path.exists(xlsx),
           os.path.getsize(xlsx) if os.path.exists(xlsx) else 0))
    # 空态分支
    sp._totals = {"hours": 0, "count": 0, "done_rate": 0, "per_capita": 0}
    sp._stacked, sp._cats, sp._summary = [], [], []
    sp._goal = {"hours": 0}
    sp._maybe_populate()
    check("12.13 无数据时统计页空态与图表隐藏",
          sp._lbl_state.text() == "本期还没有留痕记录"
          and not sp._charts_wrap.isVisible())
    sp.refresh()
    wait(1600)
    check("12.14 重查后图表恢复显示",
          sp._lbl_state.isHidden() and sp._charts_wrap.isVisible())
    check("12.15 统计页快捷键已绑定",
          bool(sp.findChildren(QShortcut)))

    print("\n[13] 成员与分类页")
    hub.switchTo(mb)
    wait(300)
    mb._ctl.fetch_options()
    wait(900)
    pills = _by_class(mb._cat_host, "TagPill")
    check("13.1 成员表与分类标签流渲染",
          mb._table.rowCount() == 3 and len(pills) == 7,
          (mb._table.rowCount(), len(pills)))
    check("13.2 分类胶囊带右键提示",
          bool(pills) and "右键" in pills[0].toolTip(), pills[0].toolTip())
    mb.spin_goal.setValue(35.5)
    mb._on_save_goal()
    wait(1300)
    check("13.3 保存周目标并广播到记录页/统计页",
          wdb.get_week_goal() == 35.5
          and "35.5h" in rp.goal_bar._title.text()
          and "35.5h" in sp.goal_bar._title.text(),
          (wdb.get_week_goal(), rp.goal_bar._title.text(),
           sp.goal_bar._title.text()))
    mb.spin_goal.setValue(0)
    mb._on_save_goal()
    wait(1300)
    check("13.4 周目标为 0 时进度条隐藏",
          not rp.goal_bar.isVisible() and not sp.goal_bar.isVisible())
    mb.spin_goal.setValue(40)
    mb._on_save_goal()
    wait(1300)

    mb._ctl.mutate("member_add", wdb.insert_member, "赵工", "zhao", 4)
    wait(1300)
    check("13.5 新增成员并刷新列表",
          mb._table.rowCount() == 4
          and any(m["name"] == "赵工" for m in mb._members),
          mb._table.rowCount())

    import windows.worklog.members.page as mmod

    class _DupMemberDlg:
        def __init__(self, *a, **k):
            pass

        def exec(self):
            return 1

        def values(self):
            return {"name": "张工", "alias": "", "sort": 9}

    orig_dlg = mmod._MemberDialog
    mmod._MemberDialog = _DupMemberDlg
    try:
        mb._on_add_member()
        wait(600)
    finally:
        mmod._MemberDialog = orig_dlg
    check("13.6 重名成员被界面拦截",
          len([m for m in mb._members if m["name"] == "张工"]) == 1
          and mb._table.rowCount() == 4, mb._table.rowCount())

    zhao_row = next(i for i, m in enumerate(mb._members)
                    if m["name"] == "赵工")
    mb._on_ops(zhao_row, 4, "off")
    wait(1200)
    check("13.7 停用成员保留历史数据",
          next(m for m in mb._members if m["name"] == "赵工")["active"] == 0)
    zhao_row = next(i for i, m in enumerate(mb._members)
                    if m["name"] == "赵工")
    mb._on_ops(zhao_row, 4, "on")
    wait(1200)
    check("13.8 恢复启用成员",
          next(m for m in mb._members if m["name"] == "赵工")["active"] == 1)

    mb._ctl.mutate("cat_add", wdb.add_category, "调研")
    wait(1100)
    check("13.9 添加自定义分类",
          len(_by_class(mb._cat_host, "TagPill")) == 8
          and "调研" in [c["name"] for c in wdb.list_categories()])
    orig_msg = _patch_exec(MessageBox, 1)
    try:
        mb._on_delete_category("调研")
        wait(1100)
    finally:
        MessageBox.exec = orig_msg
    check("13.10 删除未使用的自定义分类",
          "调研" not in [c["name"] for c in wdb.list_categories()]
          and len(_by_class(mb._cat_host, "TagPill")) == 7)
    # 被引用分类拒绝删除
    wdb.add_category("专项")
    wdb.insert_record(dict(
        work_date=QDate.currentDate().toString("yyyy-MM-dd"), member_id=mids[0],
        title="专项任务", project="", category="专项", hours=1.0,
        progress=0, status="进行中"))
    mb._ctl.fetch_options()
    wait(900)
    orig_msg = _patch_exec(MessageBox, 1)
    try:
        mb._on_delete_category("专项")
        wait(1000)
    finally:
        MessageBox.exec = orig_msg
    check("13.11 被记录引用的分类拒绝删除",
          "专项" in [c["name"] for c in wdb.list_categories()])
    check("13.12 成员页 F5 快捷键已绑定",
          bool(mb.findChildren(QShortcut)))

    print("\n[14] 番茄钟页")
    hub.switchTo(pp)
    wait(300)
    pp._ctl.fetch_options()
    wait(900)
    check("14.1 番茄钟盘面与今日统计初值",
          pp._dial._time_text == "25:00" and pp._dial._phase_text == "专注"
          and "0 个番茄" in pp._lbl_stats.text(), pp._lbl_stats.text())
    check("14.2 成员候选只列启用成员",
          pp.cbo_member.count() >= 4
          and all(pp.cbo_member.itemData(i) != 0 or i == 0
                  for i in range(pp.cbo_member.count())),
          pp.cbo_member.count())
    pp.spin_short.setValue(7)
    app.processEvents()
    from core import app_settings
    check("14.3 计时设置即时落盘",
          app_settings.get("worklog_pomodoro_settings", {}).get("short_min") == 7,
          app_settings.get("worklog_pomodoro_settings", {}).get("short_min"))
    pp.spin_short.setValue(5)

    class _Clock:
        def __init__(self):
            self.now = 5000.0

        def __call__(self):
            return self.now

    fc = _Clock()
    pp._engine.reset_cycle()
    pp._engine._clock = fc
    pp._refresh_ui()
    pp._on_toggle()
    check("14.4 开始计时：按钮变暂停且计时器启动",
          pp._engine.running and pp._timer.isActive()
          and pp.btn_toggle.text() == "暂停", pp.btn_toggle.text())
    fc.now += 10
    pp._on_toggle()
    rem = pp._engine.remaining()
    check("14.5 暂停保留剩余时间", not pp._engine.running
          and rem == 1490 and pp.btn_toggle.text() == "开始", rem)
    fc.now += 50
    check("14.6 暂停期间时间不流逝", pp._engine.remaining() == 1490)
    pp._on_toggle()
    pp._on_reset()
    check("14.7 重置恢复整段时长",
          not pp._engine.running and pp._engine.remaining() == 1500
          and not pp._timer.isActive())
    pp._on_skip()
    check("14.8 跳过专注进入短休息且不计完成",
          pp._engine.phase == "short_break" and pp._stats["sessions"] == 0,
          pp._engine.phase)
    pp._on_skip()
    check("14.9 跳过短休息回到专注", pp._engine.phase == "focus")

    # 完成一次专注并自动写入留痕
    pp.cbo_member.setCurrentIndex(pp.cbo_member.findData(mids[0]))
    pp.edt_title.setText("番茄钟任务")
    pp.cbo_project.setCurrentText("AutoWork")
    pp.cbo_category.setCurrentText("开发")
    if not pp.chk_log.isChecked():
        pp.chk_log.setChecked(True)
    if pp.chk_auto_next.isChecked():
        pp.chk_auto_next.setChecked(False)
    base_recs = len(wdb.query_records(keyword="番茄钟任务"))
    pp._on_toggle()
    fc.now += 25 * 60
    pp._on_tick()
    wait(1300)
    recs = wdb.query_records(keyword="番茄钟任务")
    check("14.10 专注完成：今日统计 +1 且阶段进入短休息",
          pp._stats["sessions"] == 1 and pp._stats["minutes"] == 25
          and pp._engine.phase == "short_break"
          and "1 个番茄" in pp._lbl_stats.text(),
          (pp._stats, pp._engine.phase))
    new_rec = recs[0] if recs else {}
    check("14.11 专注完成自动写入留痕记录",
          len(recs) == base_recs + 1 and new_rec.get("hours") == 0.42
          and new_rec.get("note") == "番茄钟专注 25 分钟"
          and new_rec.get("status") == "进行中"
          and new_rec.get("member_id") == mids[0], new_rec)
    check("14.12 写入留痕后记录页已刷新",
          any(r["title"] == "番茄钟任务" for r in (rp._rows or [])))
    # 自动开始下一阶段
    pp.chk_auto_next.setChecked(True)
    app.processEvents()
    pp._on_toggle()
    fc.now += 5 * 60
    pp._on_tick()
    wait(300)
    check("14.13 自动开始下一阶段",
          pp._engine.phase == "focus" and pp._engine.running
          and pp._timer.isActive(), (pp._engine.phase, pp._engine.running))
    pp.chk_auto_next.setChecked(False)
    pp._on_reset()
    # 关闭自动写入
    pp.chk_log.setChecked(False)
    pp._engine.reset_cycle()
    pp._refresh_ui()
    base_recs = len(wdb.query_records(keyword="番茄钟任务"))
    pp._on_toggle()
    fc.now += 25 * 60
    pp._on_tick()
    wait(900)
    check("14.14 关闭自动写入时只记统计不写记录",
          pp._stats["sessions"] == 2
          and len(wdb.query_records(keyword="番茄钟任务")) == base_recs)
    # 未填标题时提示且不写记录
    pp.chk_log.setChecked(True)
    pp.edt_title.setText("")
    pp._engine.reset_cycle()
    pp._refresh_ui()
    base_recs = len(wdb.query_records())
    pp._on_toggle()
    fc.now += 25 * 60
    pp._on_tick()
    wait(900)
    check("14.15 未填任务内容只记统计不写记录",
          pp._stats["sessions"] == 3
          and len(wdb.query_records()) == base_recs)
    pp._on_toggle()
    pp.detach_workers()
    check("14.16 detach_workers 停止计时器", not pp._timer.isActive())

    print("\n[15] 真实按钮点击与快捷键")
    hub.switchTo(rp)
    app.processEvents()
    wait(400)
    rp.refresh()
    wait(1300)
    seq0 = rp._seq
    # 前面弹窗往返会改变活动窗口，离屏下先激活 Hub 再谈控件焦点，否则快捷键不会派发
    hub.activateWindow()
    app.processEvents()
    rp._table.setFocus()
    app.processEvents()
    QTest.keyClick(rp._table, Qt.Key_F5)
    wait(600)
    check("15.1 记录页 F5 触发刷新", rp._seq > seq0,
          (seq0, rp._seq, hub.stack.currentWidget().objectName(),
           rp._table.hasFocus()))
    copy_row = next(r for r in range(rp._table.rowCount())
                    if rp._table.item(r, 1) and rp._table.item(r, 1).text())
    rp._table.selectRow(copy_row)
    app.processEvents()
    QApplication.clipboard().clear()
    QTest.keyClick(rp._table, Qt.Key_C, Qt.ControlModifier)
    wait(100)
    check("15.2 Ctrl+C 复制表格选区",
          bool(QApplication.clipboard().text()), QApplication.clipboard().text())
    hub.switchTo(pp)
    pp._engine.reset_cycle()
    pp._refresh_ui()
    pp.btn_toggle.click()
    app.processEvents()
    check("15.3 点击开始按钮启动计时",
          pp._engine.running and pp.btn_toggle.text() == "暂停",
          pp.btn_toggle.text())
    pp.btn_toggle.click()
    app.processEvents()
    check("15.4 再次点击暂停计时",
          not pp._engine.running and pp.btn_toggle.text() == "开始")
    pp.btn_skip.click()
    app.processEvents()
    check("15.5 点击跳过进入短休息", pp._engine.phase == "short_break",
          pp._engine.phase)
    pp.btn_reset.click()
    app.processEvents()
    check("15.6 点击重置恢复整段时长", pp._engine.remaining() == 300,
          pp._engine.remaining())
    pp._engine.reset_cycle()
    pp._refresh_ui()
    pp.detach_workers()
    hub.switchTo(mb)
    mb._ctl.fetch_options()
    wait(900)
    mb.spin_goal.setValue(32)
    mb.btn_goal_save.click()
    wait(1300)
    check("15.7 点击保存目标按钮落库并广播",
          wdb.get_week_goal() == 32
          and "32h" in rp.goal_bar._title.text(),
          (wdb.get_week_goal(), rp.goal_bar._title.text()))
    mb.spin_goal.setValue(40)
    mb.btn_goal_save.click()
    wait(1200)

    hub.hide()
    hub.deleteLater()
    app.processEvents()
    print("\n结果：" + ("全部通过" if OK else "存在失败项"))
    return 0 if OK else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
