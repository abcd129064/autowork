# -*- coding: utf-8 -*-
"""售后查询执行层。"""

from datetime import date, datetime, timedelta

from database.aftersale_query_sql import (
    _RECORD_DATE_EXPR, _build_order, _build_where)
from database.table_db import clamp_page

RANK_DEFAULT_DAYS = 90


def _adb():
    """延迟取 aftersale_db。"""
    from database import aftersale_db
    return aftersale_db


def _conn():
    """连接由 aftersale_db 注入。"""
    return _adb()._conn()


def _record_fields():
    """记录字段元组。"""
    return _adb().RECORD_FIELDS


def _append_cycle_where(where: str, params: list, cycle_start: str) -> tuple:
    """把周期筛选并入 WHERE，返回 (where, params)。"""
    cyc = str(cycle_start or "").strip()
    if not cyc:
        return where, params
    valid = _adb()._cycle_is_valid_start(cyc)
    if valid is None:
        return where, params
    if not valid:
        # 非本模式真实周期起点 → 无记录命中
        where += (" AND " if where else " WHERE ") + " 1 = 0"
        return where, params
    # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
    _adb()._ensure_cycle_materialized()
    where += (" AND " if where else " WHERE ") + "cycle_start = ?"
    return where, params + [cyc]






def _append_external_where(where: str, params: list, extra: dict) -> tuple:
    """拼接排行明细/统计联动等外部精确筛选条件：region_eq：TRIM(region) = ? 精确地区，替代统计弹窗原先塞关键词 LIKE。"""
    if not extra:
        return where, params
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    conds = []
    new_params = list(params)
    for key, col in (("room_name_eq", "TRIM(room_name)"),
                     ("table_no_eq", "TRIM(table_no)"),
                     ("region_eq", "TRIM(region)")):
        val = str(extra.get(key) or "").strip()
        if val:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            conds.append(f"{col} = ?")
            new_params.append(val)
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    start = str(extra.get("start") or "").strip()
    end = str(extra.get("end") or "").strip()
    if start:
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        conds.append(f"{_RECORD_DATE_EXPR} >= ?")
        new_params.append(start)
    if end:
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        conds.append(f"{_RECORD_DATE_EXPR} <= ?")
        new_params.append(end)
    if not conds:
        return where, new_params
    where += (" AND " if where else " WHERE ") + " AND ".join(conds)
    return where, new_params


def query_page(page_no: int, page_size: int, keyword: str = "",
               cycle_start: str = "", issue_type: str = "",
               resolved: str = "", is_initiative: str = "",
               is_our_problem: str = "", sort_key: str = "",
               sort_order: str = "desc", extra: dict = None) -> tuple:
    """分页查询售后记录，返回 (total, rows)。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    page_no, page_size = clamp_page(page_no, page_size)
    conn = _conn()
    where, params = _build_where(keyword, issue_type, resolved,
                                 is_initiative, is_our_problem)
    where, params = _append_cycle_where(where, params, cycle_start)
    where, params = _append_external_where(where, params, extra)
    # COUNT 按筛选哈希短 TTL 缓存；翻页只重跑当前页 SELECT，不重复全表 COUNT，也不使用更慢的 COUNT(*) OVER()
    from database.query_cache import count_cache, make_filter_hash
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    total = count_cache.get_or_compute(
        "aftersale", make_filter_hash(where, params),
        lambda: conn.execute(
            f"SELECT COUNT(*) FROM aftersale_records{where}", params).fetchone()[0])
    offset = (page_no - 1) * page_size
    order = _build_order(sort_key, sort_order)
    cur = conn.execute(
        f"SELECT id, record_uuid, {', '.join(_record_fields())} FROM aftersale_records"
        f"{where} ORDER BY {order} LIMIT ? OFFSET ?",
        params + [page_size, offset])
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    return int(total or 0), rows


def query_with_stats(page_no: int, page_size: int, keyword: str = "",
                     cycle_start: str = "", issue_type: str = "",
                     resolved: str = "", is_initiative: str = "",
                     is_our_problem: str = "", sort_key: str = "",
                     sort_order: str = "desc", extra: dict = None) -> tuple:
    """分页查询 + 同口径统计，返回 (total, rows, stats)。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    total, rows = query_page(page_no, page_size, keyword, cycle_start,
                             issue_type, resolved, is_initiative,
                             is_our_problem, sort_key, sort_order, extra=extra)
    conn = _conn()
    # 统计与列表同口径。单次 SQL 聚合替代旧实现的「二次全表取回 + Python 逐条 sum」——压测 100k 下该路径 439.5ms → 毫秒级
    where, params = _build_where(keyword, issue_type, "")
    where, params = _append_cycle_where(where, params, cycle_start)
    where, params = _append_external_where(where, params, extra)
    stats = _query_summary_dict(conn, where, params)
    return total, rows, stats


def _query_summary_dict(conn, where: str, params) -> dict:
    """按统一 where 口径聚合总数/已解决/主动/我方问题与解决率。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    row = conn.execute(
        "SELECT COUNT(*), SUM(resolved = '是'), SUM(is_initiative = '是'), "
        "SUM(is_our_problem = '是') FROM aftersale_records" + where,
        params).fetchone()
    n_all = int(row[0] or 0)
    n_resolved = int(row[1] or 0)
    n_init = int(row[2] or 0)
    n_our = int(row[3] or 0)
    rate = int(round(n_resolved * 100 / n_all)) if n_all else 0
    return {"total": n_all, "resolved": n_resolved,
            "unresolved": n_all - n_resolved,
            "initiative": n_init, "our_problem": n_our, "rate": rate}


def query_stats_detail(keyword: str = "", cycle_start: str = "",
                       issue_type: str = "", trend_start: str = "",
                       trend_end: str = "") -> dict:
    """售后统计弹窗详细统计：summary: {total, resolved, unresolved, rate, initiative, our_problem}。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    conn = _conn()
    where, params = _build_where(keyword, issue_type, "")
    where, params = _append_cycle_where(where, params, cycle_start)

    # summary：单条 SQL 聚合
    summary = _query_summary_dict(conn, where, params)

    date_col = _RECORD_DATE_EXPR
    # 每日趋势：按记录日期聚合，trend_start/trend_end 仅作用于 daily 序列
    daily_where, daily_params = where, list(params)
    if trend_start:
        # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
        daily_where += (" AND " if daily_where else " WHERE ") + \
                       f"{date_col} >= ?"
        daily_params.append(str(trend_start))
    if trend_end:
        # 连续完成数值累计以及业务方法调用，每一步都在为下一句做铺垫
        daily_where += (" AND " if daily_where else " WHERE ") + \
                       f"{date_col} <= ?"
        daily_params.append(str(trend_end))
    # 先把数据库读写准备好，再接着处理中间变量计算，几步连着做完
    rows = conn.execute(
        f"SELECT {date_col} AS d, COUNT(*), SUM(resolved = '是') "
        f"FROM aftersale_records{daily_where} GROUP BY {date_col} "
        f"ORDER BY d ASC", daily_params).fetchall()
    daily = [{"date": str(d or ""), "count": int(c), "resolved": int(r or 0)}
             for d, c, r in rows if d]

    # 按地区聚合
    rows = conn.execute(
        "SELECT region, COUNT(*) FROM aftersale_records" + where +
        " GROUP BY region ORDER BY COUNT(*) DESC, region ASC", params).fetchall()
    regions = [{"region": str(r or "").strip() or "未填地区", "count": int(c)}
               for r, c in rows]

    # 按问题类型聚合
    rows = conn.execute(
        "SELECT issue_type, COUNT(*), SUM(resolved = '是') "
        "FROM aftersale_records" + where +
        " GROUP BY issue_type ORDER BY COUNT(*) DESC, issue_type ASC",
        params).fetchall()
    types = [{"issue_type": str(t or "").strip() or "未分类",
              "count": int(c), "resolved": int(rd or 0),
              "unresolved": int(c) - int(rd or 0)}
             for t, c, rd in rows]
    return {"summary": summary, "daily": daily,
            "regions": regions, "types": types}


# 球房/球桌售后排行

# 排行排序白名单：sort 键 → ORDER BY 片段
_RANK_SORT = {
    "total": "total DESC, rn ASC",
    "total_asc": "total ASC, rn ASC",
    "unresolved": "unres DESC, total DESC, rn ASC",
    "our_problem": "ourp DESC, total DESC, rn ASC",
    "last_occurred": "lastd DESC, total DESC, rn ASC",
}


def query_rank(level: str = "room", limit: int = 10, sort: str = "total",
               start: str = "", end: str = "", cycle_start: str = "",
               resolved: str = "", is_initiative: str = "",
               is_our_problem: str = "", region: str = "",
               room_name: str = "", keyword: str = "",
               default_days: int | None = None) -> dict:
    """球房/球桌售后排行。不传时间条件时默认不限日期；显式传 default_days（如 RANK_DEFAULT_DAYS）时按近 N 天（含今天共 N 天）过滤，与 Web 排行页口径一致。"""
    if level not in ("room", "table"):
        raise ValueError("level 仅支持 room/table")
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    order = _RANK_SORT.get(sort) or _RANK_SORT["total"]
    conn = _conn()
    where, params = _build_where(keyword, "", resolved, is_initiative,
                                 is_our_problem)
    where, params = _append_cycle_where(where, params, cycle_start)
    region_v = str(region or "").strip()
    if region_v:
        # 连续完成数值累计以及业务方法调用，每一步都在为下一句做铺垫
        where += " AND TRIM(region) = ?"
        params.append(region_v)
    drill = str(room_name or "").strip()
    if drill:
        # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
        where += " AND TRIM(room_name) = ?"
        params.append(drill)
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    start_v = str(start or "").strip()
    end_v = str(end or "").strip()
    if default_days and not cycle_start and not start_v and not end_v:
        today = date.today()
        start_v = (today - timedelta(days=max(1, int(default_days)) - 1)).isoformat()
        end_v = today.isoformat()
    if start_v:
        # 连续完成数值累计以及业务方法调用，每一步都在为下一句做铺垫
        where += f" AND {_RECORD_DATE_EXPR} >= ?"
        params.append(start_v)
    if end_v:
        # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
        where += f" AND {_RECORD_DATE_EXPR} <= ?"
        params.append(end_v)

    # 排行：排除未填球房
    where_rank = where + " AND TRIM(room_name) != ''"
    if level == "table":
        where_rank += " AND TRIM(table_no) != ''"
    if level == "table":
        sel = "TRIM(room_name) AS rn, TRIM(table_no) AS tn"
        group = "TRIM(room_name), TRIM(table_no)"
    else:
        sel = "TRIM(room_name) AS rn, '' AS tn"
        group = "TRIM(room_name)"
    cur = conn.execute(
        f"SELECT {sel}, COUNT(*) AS total, "
        f"SUM(resolved = '否') AS unres, "
        f"SUM(is_our_problem = '是') AS ourp, "
        f"SUM(is_initiative = '是') AS init_, "
        f"MAX({_RECORD_DATE_EXPR}) AS lastd "
        f"FROM aftersale_records{where_rank} "
        f"GROUP BY {group} ORDER BY {order} LIMIT ?",
        list(params) + [max(1, int(limit))])

    # summary：同 WHERE 全量口径
    row = conn.execute(
        "SELECT COUNT(*), SUM(resolved = '否'), "
        "COUNT(DISTINCT CASE WHEN TRIM(room_name) != '' "
        f"THEN TRIM(room_name) END) FROM aftersale_records{where}",
        params).fetchone()
    total_n = int(row[0] or 0)
    unresolved_n = int(row[1] or 0)
    rooms_n = int(row[2] or 0)
    row = conn.execute(
        "SELECT COUNT(*) FROM (SELECT DISTINCT TRIM(room_name), "
        f"TRIM(table_no) FROM aftersale_records{where} "
        "AND TRIM(room_name) != '' AND TRIM(table_no) != '') t",
        params).fetchone()
    tables_n = int(row[0] or 0)

    rows = []
    for i, r in enumerate(cur.fetchall(), 1):
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        rn, tn = str(r[0] or ""), str(r[1] or "")
        n = int(r[2] or 0)
        rows.append({
            "rank": i, "room_name": rn, "table_no": tn,
            "name": f"{rn} · {tn}" if level == "table" else rn,
            "total": n,
            "share": int(round(n * 100 / total_n)) if total_n else 0,
            "unresolved": int(r[3] or 0),
            "our_problem": int(r[4] or 0),
            "initiative": int(r[5] or 0),
            "last_occurred": str(r[6] or ""),
        })
    return {"rows": rows,
            "summary": {"total": total_n, "unresolved": unresolved_n,
                        "rooms": rooms_n, "tables": tables_n}}


def get_cycle_options() -> list:
    """周期下拉选项：库中记录实际归属的周期（按 occurred_at 动态计算，。"""
    from datetime import datetime
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    conn = _conn()
    cur = conn.execute(
        f"SELECT DISTINCT {_RECORD_DATE_EXPR} AS d FROM aftersale_records")
    cycles = set()
    for (d,) in cur.fetchall():
        if not d:
            continue
        try:
            dt = datetime.strptime(d, "%Y-%m-%d")
        except ValueError:
            continue
        c = _adb().cycle_start_of(dt)
        if c:
            cycles.add(c)
    cycles.discard(None)
    return sorted(cycles, reverse=True)


def query_page_cursor(page_size: int = 50, cursor: str = "", keyword: str = "",
                      cycle_start: str = "", issue_type: str = "",
                      resolved: str = "", is_initiative: str = "",
                      is_our_problem: str = "", extra: dict = None) -> dict:
    """keyset 游标顺序翻页。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    ps = clamp_page(1, page_size)[1]
    where, params = _build_where(keyword, issue_type, resolved,
                                 is_initiative, is_our_problem)
    where, params = _append_cycle_where(where, params, cycle_start)
    # 内联可选外部精确筛选
    if extra:
        conds = []
        for key, col in (("room_name_eq", "TRIM(room_name)"),
                         ("table_no_eq", "TRIM(table_no)"),
                         ("region_eq", "TRIM(region)")):
            val = str(extra.get(key) or "").strip()
            if val:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                conds.append(f"{col} = ?")
                params.append(val)
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        start = str(extra.get("start") or "").strip()
        end = str(extra.get("end") or "").strip()
        if start:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            conds.append(f"{_RECORD_DATE_EXPR} >= ?")
            params.append(start)
        if end:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            conds.append(f"{_RECORD_DATE_EXPR} <= ?")
            params.append(end)
        if conds:
            where += (" AND " if where else " WHERE ") + " AND ".join(conds)
    cs = str(cursor or "").strip()
    if cs:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            c_at, c_id_s = cs.rsplit("|", 1)
            c_id = int(c_id_s)
            cond = ("(created_at < ? OR (created_at = ? AND id < ?))")
            where += (" AND " if where else " WHERE ") + cond
            params.extend([c_at, c_at, c_id])
        except (ValueError, TypeError):
            pass
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    cur = _conn().execute(
        f"SELECT id, record_uuid, {', '.join(_record_fields())} FROM aftersale_records"
        f"{where} ORDER BY created_at DESC, id DESC LIMIT ?",
        params + [ps + 1])
    cols = [d[0] for d in cur.description]
    all_rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    has_more = len(all_rows) > ps
    rows = all_rows[:ps]
    next_cursor = (f"{rows[-1].get('created_at') or ''}|{rows[-1]['id']}"
                   if rows and has_more else "")
    return {"rows": rows, "next_cursor": next_cursor,
            "has_more": has_more, "page_size": ps}
