# -*- coding: utf-8 -*-
"""Web /api/records 统计口径回归（P1-2，2026-12-21）。

缺陷：旧实现统计复用含 resolved/is_initiative/is_our_problem 的列表
WHERE，筛「已解决」时 unresolved 恒 0，与桌面 query_with_stats「统计
不带状态筛选」口径相悖。修复后统计单独构造 WHERE（保留关键词/类型/
周期/日期/地区/球房/桌号），4 条 COUNT 合并为单条 SUM 聚合。

不安装 Web 依赖：沿用 test_db_transaction_boundaries 的 AST 提取范式，
只执行 records/_build_where/_cycle_range 函数本体，_db 注入 SQLite 假连接。
"""
import ast
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from database import schema

_APP_PATH = Path(__file__).resolve().parents[1] / "web" / "aftersale_api" / "app.py"


class _Cur:
    """pymysql DictCursor 的 SQLite 替身。

    忠实模拟 pymysql 的 query % args 格式化：%s → 占位符、%% → 字面 %
    （DATE_EXPR 的 LIKE 模式尾缀依赖这一步还原）；args=None 时不做格式化。
    """

    def __init__(self, conn):
        self._conn = conn
        self._cur = None

    def execute(self, sql, params=None):
        if params is not None:
            sql = sql % tuple(["?"] * len(params))
        self._cur = self._conn.execute(sql, params or [])

    def fetchone(self):
        row = self._cur.fetchone()
        if row is None:
            return None
        return {d[0]: row[i] for i, d in enumerate(self._cur.description)}

    def fetchall(self):
        cols = [d[0] for d in self._cur.description]
        return [dict(zip(cols, r)) for r in self._cur.fetchall()]

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


class _Conn:
    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _Cur(self._conn)

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _load_records(conn):
    """AST 提取生产函数本体与两个常量，注入 SQLite 假连接后执行。"""
    tree = ast.parse(_APP_PATH.read_text(encoding="utf-8"))
    wanted = {"records", "_build_where", "_cycle_range", "tables_search"}
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in wanted:
            n.decorator_list = []
            nodes.append(n)
        elif isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in ("DATE_EXPR", "_SORTABLE")
                for t in n.targets):
            nodes.append(n)
    ns = {
        "Query": lambda *a, **k: a[0] if a else None,
        "Depends": lambda f: None, "require_auth": lambda: None,
        "_db": lambda: _Conn(conn),
        "os": os, "datetime": datetime, "timedelta": timedelta,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(_APP_PATH), "exec"), ns)
    return ns["records"], ns


def _seed(conn):
    """4 条可见 + 1 条软删除；resolved 覆盖 是/否（空串值域由 CHECK 约束单测覆盖）。"""
    conn.executescript(schema.to_sqlite_ddl("aftersale_records"))
    rows = (
        # created_at, problem, resolved, is_initiative, is_our_problem, deleted
        ("2026-12-22 10:00:00", "开机失败", "是", "是", "否", 0),
        ("2026-12-22 11:00:00", "识别漂移", "否", "否", "是", 0),
        ("2026-12-23 09:00:00", "扫码异常", "否", "是", "是", 0),
        ("2026-12-23 15:00:00", "待查问题", "否", "否", "否", 0),
        ("2026-12-23 16:00:00", "回收站行", "是", "是", "是", 1),
    )
    # 墓碑配对约束 chk_aftersale_deleted_at_state：deleted=1 必须带 deleted_at，deleted=0 为 NULL
    params = [(f"uuid-{i}", *r[:5], r[5],
               "2026-12-23 16:05:00" if r[5] else None)
              for i, r in enumerate(rows)]
    conn.executemany(
        "INSERT INTO aftersale_records "
        "(record_uuid, created_at, creator, issue_type, room_name, table_no, "
        "problem, resolved, is_initiative, is_our_problem, deleted, deleted_at, cycle_start) "
        "VALUES (?, ?, 'tester', '硬件问题', '球房A', '1', ?, ?, ?, ?, ?, ?, "
        "'2026/12/22')",
        params)
    conn.commit()


def _mk(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "web.db"))
    _seed(conn)
    records, _ns = _load_records(conn)
    return records, conn


def _mk_rows(tmp_path, rows, billiard=False):
    """自定义行种子：rows 为 dict 列表（列名→值），uuid 自动逐行唯一。

    billiard=True 时另建 billiard_tables 并返回 tables_search 函数。
    """
    conn = sqlite3.connect(str(tmp_path / "web.db"))
    conn.executescript(schema.to_sqlite_ddl("aftersale_records"))
    for i, r in enumerate(rows):
        r = dict(r)
        r.setdefault("record_uuid", f"uuid-{i}")
        cols = ", ".join(r)
        ph = ", ".join(["?"] * len(r))
        conn.execute(f"INSERT INTO aftersale_records ({cols}) VALUES ({ph})",
                     list(r.values()))
    if billiard:
        conn.executescript(schema.to_sqlite_ddl("billiard_tables"))
    conn.commit()
    records, ns = _load_records(conn)
    return records, ns, conn


def test_stats_baseline_no_filter(tmp_path):
    """无筛选：stats 与列表同总数；未解决（resolved='否'）计入 unresolved"""
    records, _conn = _mk(tmp_path)
    out = records(page=1, page_size=50)
    assert out["total"] == 4
    assert out["stats"] == {
        "total": 4, "unresolved": 3, "initiative": 2, "our_problem": 2}


def test_stats_ignore_status_filters(tmp_path):
    """核心回归：筛 resolved/is_* 时列表收窄但统计保持全景口径。

    旧实现此处 unresolved 恒 0、initiative/our_problem 随筛选退化。
    """
    records, _conn = _mk(tmp_path)
    for flt in ({"resolved": "是"}, {"resolved": "否"},
                {"is_initiative": "是"}, {"is_our_problem": "是"}):
        out = records(page=1, page_size=50, **flt)
        assert out["stats"] == {
            "total": 4, "unresolved": 3, "initiative": 2,
            "our_problem": 2}, flt
    # 列表本身仍按状态筛选收窄
    assert records(page=1, page_size=50, resolved="是")["total"] == 1
    assert records(page=1, page_size=50, resolved="否")["total"] == 3


def test_stats_follow_scope_filters(tmp_path):
    """关键词/软删除口径：统计随范围筛选变化，回收站行永不计入"""
    records, _conn = _mk(tmp_path)
    out = records(page=1, page_size=50, keyword="识别漂移")
    assert out["total"] == 1
    assert out["stats"] == {
        "total": 1, "unresolved": 1, "initiative": 0, "our_problem": 1}
    # 软删除行不在任何口径里（keyword 命中回收站行也是 0）
    out = records(page=1, page_size=50, keyword="回收站行")
    assert out["total"] == 0
    assert out["stats"]["total"] == 0


def test_stats_cycle_scope(tmp_path):
    """周期筛选同样作用于统计：合法周二起点只圈定该周期记录"""
    records, _conn = _mk(tmp_path)
    # 2026-12-22 是周二（tue 模式合法起点），窗口 [12-22, 12-29)
    out = records(page=1, page_size=50, cycle_start="2026/12/22",
                  resolved="是")
    assert out["total"] == 1  # 列表：周期内且已解决
    assert out["stats"]["total"] == 4  # 统计：周期内全部（不带状态筛选）
    # 非当前模式合法起点 → 1=0，列表与统计同为空
    out = records(page=1, page_size=50, cycle_start="2026/12/23")
    assert out["total"] == 0 and out["stats"]["total"] == 0


# ==================== P2 口径对齐（2026-12-21） ====================

def test_cycle_filter_uses_materialized_column(tmp_path):
    """周期筛选走 cycle_start 物化列等值，不再按日期表达式范围圈定。

    行 B 的 created_at 落在周期窗口内但物化列归属其他周期（如周期模式
    切换后重算前的存量），必须被排除——与桌面 _append_cycle_where 同口径。
    """
    rows = [
        {"created_at": "2026-12-22 10:00:00", "problem": "A",
         "cycle_start": "2026/12/22"},
        {"created_at": "2026-12-23 10:00:00", "problem": "B",
         "cycle_start": "2026/12/15"},
    ]
    records, _ns, _conn = _mk_rows(tmp_path, rows)
    out = records(page=1, page_size=50, cycle_start="2026/12/22")
    assert out["total"] == 1
    assert out["rows"][0]["problem"] == "A"


def test_occurred_at_invalid_falls_back_to_created_at(tmp_path):
    """occurred_at 非空但外形非法 → 回退 created_at（桌面 LIKE 外形校验口径）。

    旧 NULLIF 口径会把 'garbage' 当归属日期，导致按发生日期筛不到该行。
    """
    rows = [
        {"created_at": "2026-12-22 10:00:00", "occurred_at": "garbage",
         "problem": "坏日期行"},
        {"created_at": "2026-12-22 11:00:00", "occurred_at": "2026-12-25",
         "problem": "正常行"},
    ]
    records, _ns, _conn = _mk_rows(tmp_path, rows)
    out = records(page=1, page_size=50, occurred_at="2026-12-22")
    assert out["total"] == 1 and out["rows"][0]["problem"] == "坏日期行"
    out = records(page=1, page_size=50, occurred_at="2026-12-25")
    assert out["total"] == 1 and out["rows"][0]["problem"] == "正常行"


def test_keyword_covers_region_and_resolver(tmp_path):
    """关键词覆盖 region/resolver（桌面 8 列同口径，旧 Web 只有 6 列）"""
    rows = [
        {"created_at": "2026-12-22 10:00:00", "problem": "普通问题",
         "region": "广东", "resolver": ""},
        {"created_at": "2026-12-22 11:00:00", "problem": "普通问题",
         "region": "", "resolver": "张峻涛"},
    ]
    records, _ns, _conn = _mk_rows(tmp_path, rows)
    out = records(page=1, page_size=50, keyword="广东")
    assert out["total"] == 1 and out["rows"][0]["region"] == "广东"
    out = records(page=1, page_size=50, keyword="张峻涛")
    assert out["total"] == 1 and out["rows"][0]["resolver"] == "张峻涛"


def test_yes_no_sort_uses_case_mapping(tmp_path):
    """是/否列排序按 CASE 数值（是1 否0 空-1），与桌面 _yes_no_rank 一致。

    chk_aftersale_flags 禁止新写入 resolved=''，故空串分支用该 CASE 表达式直接对
    字面量求值验证（ELSE -1 仍兼容历史遗留空串），不往带 CHECK 的表插非法值。
    """
    app_src = _APP_PATH.read_text(encoding="utf-8")
    assert "CASE {s_by} WHEN '是' THEN 1 WHEN '否' THEN 0 ELSE -1 END" in app_src
    case_expr = "CASE resolved WHEN '是' THEN 1 WHEN '否' THEN 0 ELSE -1 END"
    rows = [
        {"created_at": "2026-12-22 10:00:00", "problem": "已解决",
         "resolved": "是"},
        {"created_at": "2026-12-22 11:00:00", "problem": "未解决",
         "resolved": "否"},
    ]
    records, _ns, conn = _mk_rows(tmp_path, rows)
    out = records(page=1, page_size=50, sort_by="resolved", sort_order="asc")
    assert [r["problem"] for r in out["rows"]] == ["未解决", "已解决"]
    out = records(page=1, page_size=50, sort_by="resolved", sort_order="desc")
    assert [r["problem"] for r in out["rows"]] == ["已解决", "未解决"]

    labels = {"是": "已解决", "否": "未解决", "": "空值"}
    for direction, expected in (("ASC", ["空值", "未解决", "已解决"]),
                                ("DESC", ["已解决", "未解决", "空值"])):
        got = [labels[r[0]] for r in conn.execute(
            f"SELECT resolved FROM (SELECT '是' AS resolved UNION ALL SELECT '否' "
            f"UNION ALL SELECT '') ORDER BY {case_expr} {direction}").fetchall()]
        assert got == expected


def test_tables_search_excludes_all_test_rooms(tmp_path):
    """球房搜索排除全部 4 个测试球房 + 手动版本设备（tableType='2'）"""
    rows = [{"created_at": "2026-12-22 10:00:00", "problem": "x"}]
    _records, ns, conn = _mk_rows(tmp_path, rows, billiard=True)
    conn.executemany(
        "INSERT INTO billiard_tables (name, roomName) VALUES (?, ?)",
        [("1-1", "公司测试"), ("2-1", "办公室测试"), ("3-1", "外借测试"),
         ("6-1", "公司球房测试"),
         ("4-1", "真实球房"), ("5-1", "真实球房分馆")])
    # 手动版本设备（tableType='2'）：真实球房名也不得带出
    conn.execute(
        "INSERT INTO billiard_tables (name, roomName, tableType) "
        "VALUES ('7-1', '真实球房', '2')")
    conn.commit()
    out = ns["tables_search"](room="球房", limit=30, user=None)
    names = {r["name"] for r in out["rows"]}
    assert names == {"4-1", "5-1"}, names
    # 测试球房自身被搜时也不出现（含独立的「公司球房测试」）
    out = ns["tables_search"](room="测试", limit=30, user=None)
    assert out["rows"] == []
    out = ns["tables_search"](room="公司球房", limit=30, user=None)
    assert out["rows"] == []