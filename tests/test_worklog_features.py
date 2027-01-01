# -*- coding: utf-8 -*-
"""工作留痕新增能力回归：回收站、分类删除、常用模板、周目标与番茄钟状态机。"""
import sqlite3

import pytest

import database.backend as backend
import database.table_db as table_db
import database.worklog_db as wdb
from database import schema


@pytest.fixture
def db(monkeypatch, tmp_path):
    path = str(tmp_path / "t.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    sl = sqlite3.connect(path)
    for table in schema.WORKLOG_TABLES:
        sl.executescript(schema.to_sqlite_ddl(table))
    sl.commit()
    sl.close()
    return path


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    import core.app_paths
    import core.app_settings as fas
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    fas.invalidate_cache()
    fas._migrated = False
    yield
    fas.invalidate_cache()
    fas._migrated = False


def _rec(**kw):
    base = {"work_date": "2026-11-06", "member_id": 1, "title": "接口联调",
            "project": "AutoWork", "category": "开发", "hours": 3.0,
            "progress": 40, "status": "进行中", "note": ""}
    base.update(kw)
    return base


# ==================== 回收站 ====================

def test_recycle_lists_deleted_with_member_and_keyword(db):
    mid = wdb.insert_member("张工", "zhang")
    rid = wdb.insert_record(_rec(member_id=mid, title="隧道巡检", note="晚班"))
    assert wdb.delete_record(rid) is True
    rows = wdb.list_deleted()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == rid and row["deleted"] == 1
    assert row["member_name"] == "张工" and row["member_alias"] == "zhang"
    assert wdb.count_deleted() == 1
    assert len(wdb.list_deleted("隧道")) == 1
    assert wdb.list_deleted("不存在") == []
    assert wdb.query_records() == []


def test_restore_record_returns_to_live_queries(db):
    mid = wdb.insert_member("张工")
    rid = wdb.insert_record(_rec(member_id=mid))
    assert wdb.restore_record(rid) is False       # 未删除的记录不能恢复
    wdb.delete_record(rid)
    assert wdb.restore_record(rid) is True
    assert wdb.count_deleted() == 0
    assert len(wdb.query_records()) == 1
    assert wdb.restore_record(rid) is False       # 重复恢复无目标
    assert wdb.restore_record(999999) is False


def test_purge_only_touches_deleted_rows(db):
    rid = wdb.insert_record(_rec(title="保留"))
    wdb.delete_record(rid)
    assert wdb.purge_record(rid) is True
    assert wdb.list_deleted() == []
    live = wdb.insert_record(_rec(title="在库"))
    assert wdb.purge_record(live) is False
    assert wdb.get_record(live) is not None


def test_batch_delete_and_restore_round_trip(db):
    ids = [wdb.insert_record(_rec(title="批量%d" % i)) for i in range(3)]
    assert wdb.delete_records(ids[:2]) == 2
    assert [r["id"] for r in wdb.query_records()] == [ids[2]]
    # 重复 id 去重，已删或不存在 id 不计数，仅剩下那条未删记录被更新
    assert wdb.delete_records([ids[0], ids[0], ids[2], 999999, "bad"]) == 1
    assert wdb.count_deleted() == 3
    assert wdb.delete_records([]) == 0
    assert wdb.restore_records(ids[:2]) == 2
    assert wdb.restore_records(ids[:2]) == 0
    assert len(wdb.query_records()) == 2 and wdb.count_deleted() == 1
    assert wdb.restore_records([ids[2]]) == 1
    assert len(wdb.query_records()) == 3 and wdb.count_deleted() == 0
    # 彻底删除的记录无法恢复
    wdb.delete_record(ids[0])
    wdb.purge_record(ids[0])
    assert wdb.restore_records([ids[0]]) == 0


def test_purge_all_deleted_counts_rows(db):
    ids = [wdb.insert_record(_rec(title="t%d" % i)) for i in range(3)]
    for rid in ids[:2]:
        wdb.delete_record(rid)
    assert wdb.purge_all_deleted() == 2
    assert wdb.count_deleted() == 0
    assert len(wdb.query_records()) == 1


# ==================== 分类删除与引用统计 ====================

def test_delete_category_requires_custom_and_unused(db, cfg):
    wdb.add_category("调研")
    assert wdb.delete_category("开发") is False   # 内置分类不可删
    assert wdb.delete_category("不存在") is False
    rid = wdb.insert_record(_rec(category="调研"))
    assert wdb.delete_category("调研") is False   # 仍被记录引用
    wdb.delete_record(rid)
    assert wdb.delete_category("调研") is True
    assert "调研" not in [c["name"] for c in wdb.list_categories()]
    assert wdb.delete_category("调研") is False


def test_category_usage_map_counts_live_only(db):
    wdb.insert_record(_rec(category="开发"))
    wdb.insert_record(_rec(category="开发"))
    dead = wdb.insert_record(_rec(category="运维"))
    wdb.delete_record(dead)
    assert wdb.category_usage_map() == {"开发": 2}
    assert wdb.category_usage("开发") == 2


# ==================== 常用模板 ====================

def test_template_crud_and_persistence(cfg):
    tid = wdb.save_template({
        "name": "每日站会", "title": "站会同步", "project": "AutoWork",
        "category": "沟通", "hours": 0.5, "progress": 100, "status": "进行中",
        "member_id": 2, "note": "例行",
    })
    assert tid > 0
    rows = wdb.list_templates()
    assert len(rows) == 1
    tpl = rows[0]
    assert tpl["name"] == "每日站会" and tpl["hours"] == 0.5
    assert tpl["progress"] == 100 and tpl["status"] == "已完成"
    assert tpl["member_id"] == 2

    assert wdb.save_template({"id": tid, "name": "每日站会", "title": "改标题"}) == tid
    assert wdb.list_templates()[0]["title"] == "改标题"

    tid2 = wdb.save_template({"name": "巡检", "title": "隧道巡检"})
    assert tid2 > tid
    assert wdb.delete_template(tid2) is True
    assert len(wdb.list_templates()) == 1
    assert wdb.delete_template(9999) is False


def test_template_rejects_empty_and_tolerates_dirty_config(cfg):
    assert wdb.save_template({"name": "", "title": "x"}) == 0
    assert wdb.save_template({"name": "x", "title": "  "}) == 0
    import core.app_settings as fas
    fas.set("worklog_templates", "坏数据")
    assert wdb.list_templates() == []
    fas.set("worklog_templates", [
        {"name": "有效", "title": "任务"},
        {"name": "", "title": "丢弃"},
        "不是字典",
        {"name": "无编号", "title": "任务二", "hours": "oops"},
    ])
    rows = wdb.list_templates()
    assert [r["name"] for r in rows] == ["有效", "无编号"]
    assert rows[0]["id"] != rows[1]["id"]
    assert rows[1]["hours"] == 0.0


# ==================== 周目标 ====================

def test_week_goal_round_trip_and_clamp(cfg):
    assert wdb.get_week_goal() == 0.0
    assert wdb.set_week_goal(40.5) == 40.5
    assert wdb.get_week_goal() == 40.5
    assert wdb.set_week_goal(-10) == 0.0
    assert wdb.set_week_goal(999) == 168.0
    assert wdb.get_week_goal() == 168.0
    assert wdb.set_week_goal("不是数字") == 0.0


# ==================== 番茄钟状态机 ====================

class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def _engine(**settings):
    from windows.worklog.pomodoro.engine import PomodoroEngine
    clock = _Clock()
    base = {"focus_min": 25, "short_min": 5, "long_min": 15, "rounds": 4}
    base.update(settings)
    return PomodoroEngine(base, clock=clock), clock


def test_settings_normalize_clamps_and_fills_defaults():
    from windows.worklog.pomodoro.engine import normalize_settings
    s = normalize_settings({"focus_min": 0, "short_min": 999, "rounds": "x",
                            "auto_log": 0})
    assert s["focus_min"] == 1 and s["short_min"] == 60
    assert s["rounds"] == 4 and s["auto_log"] is False
    assert s["long_min"] == 15 and s["auto_next"] is False


def test_engine_focus_then_short_break_and_pause_resume():
    eng, clock = _engine()
    assert eng.phase == "focus" and eng.remaining() == 1500
    assert eng.tick() is None
    eng.start()
    clock.advance(600)
    assert eng.remaining() == 900 and 0.39 < eng.progress() < 0.41
    eng.pause()
    clock.advance(100)
    assert eng.remaining() == 900
    eng.start()
    clock.advance(900)
    ev = eng.tick()
    assert ev["finished"] == "focus" and ev["focus_done"] is True
    assert ev["next_phase"] == "short_break" and ev["minutes"] == 25
    assert eng.phase == "short_break" and eng.running is False
    assert eng.remaining() == 300


def test_engine_long_break_after_rounds_and_cycle_reset():
    eng, clock = _engine(focus_min=1, short_min=1, long_min=2, rounds=2)
    for i in range(2):
        eng.start()
        clock.advance(60)
        ev = eng.tick()
        assert ev["focus_done"] is True
        assert ev["next_phase"] == ("short_break" if i == 0 else "long_break")
        if i == 0:
            eng.start()
            clock.advance(60)
            assert eng.tick()["next_phase"] == "focus"
    assert eng.phase == "long_break"
    eng.start()
    clock.advance(120)
    ev = eng.tick()
    assert ev["next_phase"] == "focus" and eng.cycle_done == 0


def test_engine_skip_and_reset():
    eng, clock = _engine()
    assert eng.skip() == "short_break" and eng.cycle_done == 0
    assert eng.skip() == "focus"
    eng.start()
    clock.advance(700)
    eng.reset()
    assert eng.running is False and eng.remaining() == 1500
    assert eng.phase == "focus"
    eng.cycle_done = 3
    eng.reset_cycle()
    assert eng.cycle_done == 0 and eng.remaining() == 1500
    # 重置周期后阶段总时长同步复位，否则下一次完成会按上一阶段时长记分钟
    assert eng.progress() == 0
    eng.start()
    clock.advance(1500)
    assert eng.tick()["minutes"] == 25


def test_engine_update_settings_idle_vs_running():
    eng, clock = _engine()
    eng.update_settings({"focus_min": 10, "short_min": 3, "rounds": 3})
    assert eng.duration() == 600 and eng.remaining() == 600
    eng.start()
    clock.advance(100)
    eng.update_settings({"focus_min": 50, "short_min": 3, "rounds": 3})
    assert eng.remaining() == 500            # 运行中不跳变当前阶段
    assert eng.duration() == 3000
    clock.advance(500)
    ev = eng.tick()
    # 当前阶段按开始时的 10 分钟时长走完，日志按实际专注分钟记，不能被中途改设置放大
    assert ev["minutes"] == 10


def test_clock_format_and_day_stats():
    from windows.worklog.pomodoro.engine import format_clock, load_day_stats
    assert format_clock(0) == "00:00"
    assert format_clock(1.2) == "00:02"
    assert format_clock(1500) == "25:00"
    assert load_day_stats(None, "2026-11-06") == {
        "date": "2026-11-06", "sessions": 0, "minutes": 0}
    assert load_day_stats({"date": "2026-11-05", "sessions": 3}, "2026-11-06")["sessions"] == 0
    assert load_day_stats({"date": "2026-11-06", "sessions": "x"}, "2026-11-06")["minutes"] == 0
    assert load_day_stats({"date": "2026-11-06", "sessions": 2,
                           "minutes": 50}, "2026-11-06")["sessions"] == 2


def test_mindmap_links_round_trip_and_dirty_config(cfg):
    assert wdb.list_mindmap_links() == []
    assert wdb.add_mindmap_link(2, 1) is True
    assert wdb.add_mindmap_link(1, 2) is False            # 无序对去重
    assert wdb.add_mindmap_link(1, 1) is False
    assert wdb.add_mindmap_link(0, 3) is False
    assert wdb.list_mindmap_links() == [(1, 2)]
    assert wdb.remove_mindmap_link(2, 1) is True
    assert wdb.remove_mindmap_link(1, 2) is False
    import core.app_settings as fas
    fas.set("worklog_mindmap_links", "坏数据")
    assert wdb.list_mindmap_links() == []
    fas.set("worklog_mindmap_links", [[5, 3], [3, 5], [1, 1], "x", [2], [0, 4]])
    assert wdb.list_mindmap_links() == [(3, 5)]


def test_purge_record_prunes_mindmap_links(db, cfg):
    a = wdb.insert_record(_rec(title="关联一"))
    b = wdb.insert_record(_rec(title="关联二"))
    c = wdb.insert_record(_rec(title="关联三"))
    assert wdb.add_mindmap_link(a, b) and wdb.add_mindmap_link(b, c)
    wdb.delete_record(a)
    wdb.purge_record(a)
    assert wdb.list_mindmap_links() == [tuple(sorted((b, c)))]
    wdb.delete_record(c)
    assert wdb.purge_all_deleted() == 1
    assert wdb.list_mindmap_links() == []


def test_pomodoro_settings_keys_registered():
    from core.app_settings import KEY_DOMAIN
    for key in ("worklog_templates", "worklog_week_goal",
                "worklog_pomodoro_settings", "worklog_pomodoro_stats",
                "worklog_mindmap_links"):
        assert KEY_DOMAIN.get(key) == "misc"


def test_pomodoro_notify_setting_default_and_coercion():
    from windows.worklog.pomodoro.engine import normalize_settings
    assert normalize_settings({})["notify"] is True
    assert normalize_settings({"notify": 0})["notify"] is False
    assert normalize_settings({"notify": 1})["notify"] is True


def test_system_notify_falls_back_when_unavailable(monkeypatch):
    import core.system_notify as sn
    monkeypatch.setattr(sn, "notifications_supported", lambda: False)
    assert sn.notify_system("专注完成", "正文") is False


def test_system_notify_delegates_and_weakens_click(monkeypatch):
    import core.system_notify as sn

    class Clicker:
        def __init__(self):
            self.hits = 0

        def fire(self):
            self.hits += 1

    class FakeNotifier:
        def __init__(self):
            self.calls = []

        def send(self, title, body, msecs, on_click):
            self.calls.append((title, body, msecs, on_click))

    fake = FakeNotifier()
    clicker = Clicker()
    monkeypatch.setattr(sn, "notifications_supported", lambda: True)
    monkeypatch.setattr(sn, "_notifier", fake)
    assert sn.notify_system("番茄钟 · 专注完成", "正文", msecs=1234,
                            on_click=clicker.fire) is True
    assert len(fake.calls) == 1
    title, body, msecs, cb = fake.calls[0]
    assert (title, body, msecs) == ("番茄钟 · 专注完成", "正文", 1234)
    cb()
    assert clicker.hits == 1

    class BoomNotifier:
        def send(self, *args):
            raise RuntimeError("no tray")

    monkeypatch.setattr(sn, "_notifier", BoomNotifier())
    assert sn.notify_system("t", "b") is False


# ==================== 导图撤销栈 ====================

def test_history_stack_linear_undo_redo_and_limit():
    from windows.worklog.mindmap.history import HistoryEntry, HistoryStack
    stack = HistoryStack(limit=2)
    assert not stack.can_undo() and not stack.can_redo()
    calls = []
    e1 = HistoryEntry("一", lambda: calls.append("u1"), lambda: calls.append("r1"))
    e2 = HistoryEntry("二", lambda: calls.append("u2"), lambda: calls.append("r2"))
    e3 = HistoryEntry("三", lambda: calls.append("u3"), lambda: calls.append("r3"))
    stack.push(e1)
    stack.push(e2)
    assert stack.peek_undo() is e2 and stack.undo_depth() == 2
    stack.commit_undo()
    assert stack.peek_undo() is e1 and stack.peek_redo() is e2
    stack.push(e3)                           # 新操作清空重做栈，且只保留最近 2 条
    assert not stack.can_redo() and stack.peek_undo() is e3
    assert stack.undo_depth() == 2
    stack.commit_undo()
    stack.commit_undo()
    assert not stack.can_undo() and stack.peek_redo() is e1
    assert stack.peek_undo() is None
    stack.commit_redo()
    assert stack.peek_undo() is e1 and stack.peek_redo() is e3
    stack.clear()
    assert not stack.can_undo() and not stack.can_redo()
    assert stack.peek_undo() is None and stack.peek_redo() is None
