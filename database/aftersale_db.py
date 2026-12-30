# -*- coding: utf-8 -*-
"""售后记录数据层：insert_record / update_record / delete_record：售后记录增删改。"""

import os
from datetime import datetime, timedelta

from core import app_settings
from database import aftersale_cycle, aftersale_settings, record_identity, table_db
from database import sync_outbox
from database import aftersale_queries
from database.aftersale_query_sql import (
    LIST_SORT_KEYS, _LIST_SORT, _RECORD_DATE_EXPR, _SEARCH_FIELDS,
    _build_order, _build_where, _yes_no_rank)
from database import aftersale_excel

# 字段枚举

# 类型
ISSUE_TYPES = (
    "硬件问题", "程序相关", "识别问题", "直播相关", "操作问题",
    "其他问题", "相机偏移", "新球助手", "安装调试", "不能扫码", "待查",
)

# 地区预置
REGIONS_PRESET = ("上海", "云南", "四川", "广东", "新疆", "江苏", "江西", "湖南", "西藏")

# 响应时间预置档位
RESPONSE_TIME_PRESET = ("1分钟内", "5分钟内", "30分钟内", "1小时内", "1小时以上")

# 团队默认人员
_CREW_PRESET = ("张峻涛", "沈喆", "孙跃源", "吴斌", "贺勤")

# 记录字段
RECORD_FIELDS = (
    "created_at", "occurred_at", "creator", "issue_type", "table_no",
    "room_name", "region", "problem", "cause", "resolved",
    "is_initiative", "is_our_problem", "solution", "resolver",
    "response_time", "is_important", "snk_code", "device_code", "cycle_start",
    "updated_at",
)

# 稳定同步身份：存量由旧业务键确定性回填，新记录随机 UUID；不再用两端各自增长的 id 或可能重复的业务文本判断同一条记录
RECORD_KEY_COLS = ("record_uuid",)


# 导出表头
_EXPORT_HEADERS = (
    ("issue_type", "类型"), ("room_name", "球房"), ("table_no", "桌号"),
    ("region", "地区"), ("problem", "问题"), ("cause", "发生原因"),
    ("resolved", "是否解决"), ("solution", "解决方案"), ("resolver", "解决人"),
    ("response_time", "响应时间"), ("created_at", "填写时间"),
    ("occurred_at", "发生时间"), ("creator", "填写人"),
    ("cycle_start", "周期"),
)


# 周期计算

# 周期模式：tue=周二起 / mon=自然周 / custom=自定义起始日+周期天数 / month=自然月
CYCLE_MODE_DEFAULT = {"type": "tue", "start": "", "span": 7}
_CYCLE_KEY = "aftersale_cycle"
_VALID_TYPES = ("tue", "mon", "custom", "month")

# 周期模式进程内缓存——get_cycle_options 会对每个 DISTINCT 日期调 cycle_start_of → load_cycle_mode，旧实现每次 open+json.load 读盘，241 个日期即 241 次读盘
# save_cycle_mode 写盘成功后置空失效；测试均 monkeypatch 注入替换函数，天然绕过缓存，不受影响
_cycle_mode_cache: dict | None = None


def load_cycle_mode() -> dict:
    """读取周期模式设置，缺省/非法回退周二起。命中进程内缓存直接返回副本。"""
    global _cycle_mode_cache
    if _cycle_mode_cache is not None:
        return dict(_cycle_mode_cache)

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    cfg = dict(CYCLE_MODE_DEFAULT)
    val = app_settings.get(_CYCLE_KEY) or {}
    if isinstance(val, dict):
        if val.get("type") in _VALID_TYPES:
            cfg["type"] = val["type"]
        if val.get("start"):
            cfg["start"] = str(val["start"])
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            raw = val.get("span")
            cfg["span"] = max(1, int(raw if raw not in (None, "") else 7))
        except (TypeError, ValueError):
            cfg["span"] = 7
    _cycle_mode_cache = dict(cfg)
    return cfg


def save_cycle_mode(mode: dict) -> dict:
    """保存周期模式设置，返回规范化配置。"""
    global _cycle_mode_cache

    cfg = load_cycle_mode()
    if mode.get("type") in _VALID_TYPES:
        cfg["type"] = mode["type"]
    if mode.get("start"):
        cfg["start"] = str(mode["start"])
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        raw = mode.get("span")
        cfg["span"] = max(1, int(raw if raw not in (None, "") else 7))
    except (TypeError, ValueError):
        cfg["span"] = 7
    # 置重算待办标志——周期配置已切换而物化列尚未重算，recalc_cycle_starts 成功后清除
    if app_settings.set(_CYCLE_KEY, cfg) and \
            app_settings.set(_CYCLE_RECALC_PENDING_KEY, True):
        # 写盘成功：置空周期模式缓存，下次读取按新配置生效
        _cycle_mode_cache = None
    return cfg


# 周期物化列重算待办标志

# 返工：保存周期成功 → 重算 worker 失败的场景下，周期下拉按新口径而数据按旧口径过滤，命中错/空且无自动追平路径。本标志实现自愈：save 置 True → recalc 成功清除 → 面板每次打开时检查，有残留即全量重算
_CYCLE_RECALC_PENDING_KEY = "aftersale_cycle_recalc_pending"


def _load_recalc_pending() -> bool:
    """读取重算待办标志。"""
    return bool(app_settings.get(_CYCLE_RECALC_PENDING_KEY))


def _save_recalc_pending(flag: bool) -> None:
    """写重算待办标志。"""
    if flag:
        app_settings.set(_CYCLE_RECALC_PENDING_KEY, True)
    else:
        app_settings.remove(_CYCLE_RECALC_PENDING_KEY)


# 常用句实现见 database.aftersale_settings


def load_quick_phrases() -> list:
    """读取常用句列表。"""
    return aftersale_settings.load_quick_phrases()


def add_quick_phrase(text: str) -> list:
    """新增常用句，写回配置，返回更新后的列表。"""
    return aftersale_settings.add_quick_phrase(text)


def cycle_span_days() -> int:
    """当前模式周期天数：tue/mon 固定 7 天，custom 取配置值，month 取当月天数。"""
    return aftersale_cycle.span_days(load_cycle_mode())


def cycle_start_of(dt: datetime) -> str:
    """计算给定时间所属周期的起始日，格式 yyyy/MM/dd。"""
    return aftersale_cycle.start_of(dt, load_cycle_mode())


def current_cycle_start() -> str:
    """当前周期起始日。"""
    return aftersale_cycle.current_start(load_cycle_mode())


def _parse_occurred(occurred: str):
    """解析日期串 YYYY-MM-DD，非法返回 None 由调用方回退。"""
    return aftersale_cycle.parse_occurred(occurred)


def cycle_label(cycle_start: str) -> str:
    """周期展示标签：周模式 '08/19 - 08/25'；month 模式 '2026-08'。"""
    return aftersale_cycle.label(cycle_start, load_cycle_mode())


def previous_cycle_start(cycle_start: str):
    """上一周期起始日；空/非法/非当前模式真实起点返回 None。"""
    return aftersale_cycle.previous_start(cycle_start, load_cycle_mode())


# 周期归属

def cycle_date_range(cycle_start: str) -> tuple:
    """周期起止日期：month 模式为整月，其余为起始日 + span-1 天。供统计弹窗「当前周期」趋势范围使用；month 模式按周期自身所在月份计算。非法输入返回 (None, None)。"""
    return aftersale_cycle.date_range(cycle_start, load_cycle_mode())


def _record_cycle(occurred_at: str, created_at: str):
    """记录归属周期：优先按 occurred_at 计算，缺失/非法时回退 created_at，。"""
    return aftersale_cycle.record_cycle(
        occurred_at, created_at, load_cycle_mode())


def _match_cycle(record: dict, cycle_start: str) -> bool:
    """记录是否属于所选周期：按记录时间动态计算后匹配，空周期不过滤。"""
    return aftersale_cycle.match_cycle(record, cycle_start, load_cycle_mode())


# 连接与工具

def _conn():
    """复用 table_db 双后端连接，SQLite 单连接和 MySQL thread-local。"""
    return table_db.get_conn()


def _lookup_table_binding(table_no: str, room_name=None) -> tuple:
    """按球房+桌号精确匹配球桌管理库，返回 (snk_code, device_code)。"""
    name = str(table_no or "").strip()
    if not name:
        return "", ""
    if room_name is None:
        snk = table_db.get_snk_by_name(name)
    else:
        room = str(room_name or "").strip()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把中间变量计算和数据库读写放在一起做，处理完的结果直接给后面用
            conn = _conn()
            cands = conn.execute(
                "SELECT snk_code, code FROM billiard_tables "
                "WHERE TRIM(name) = ? AND TRIM(roomName) = ? LIMIT 2",
                (name, room)).fetchall()
        except Exception:
            return "", ""
        if len(cands) != 1:
            return "", ""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        snk = str(cands[0][0] or "").strip()
        master_code = str(cands[0][1] or "").strip() if len(cands[0]) > 1 else ""
        return snk, (_lookup_kd_device(name) or master_code)
    device = _lookup_kd_device(name)
    return str(snk or ""), device


def _lookup_kd_device(name: str) -> str:
    """查 table_id 对应最近一期 kd_status 的 device_code。"""
    device = ""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        conn = _conn()
        # 快路径：先查最新分区，活跃设备绝大多数命中；未命中再回退全分区倒序反查，避免每条新增全扫全历史分区
        fp_row = conn.execute(
            "SELECT MAX(file_path) FROM kd_status WHERE file_path != ''").fetchone()
        fp = str(fp_row[0] or "") if fp_row else ""
        row = None
        if fp:
            row = conn.execute(
                "SELECT device_code FROM kd_status "
                "WHERE file_path = ? AND TRIM(table_id) = ? LIMIT 1",
                (fp, name)).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT device_code FROM kd_status WHERE TRIM(table_id) = ? "
                "ORDER BY file_path DESC LIMIT 1", (name,)).fetchone()
        device = str(row[0] or "").strip() if row else ""
    except Exception:
        pass
    return device


_IN_CHUNK = 500


def _id_chunks(ids):
    ids = list(ids)
    for i in range(0, len(ids), _IN_CHUNK):
        yield ids[i:i + _IN_CHUNK]


# 增删改

def insert_record(record: dict) -> int:
    """新增售后记录，返回新记录 id。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    now = datetime.now()
    created_at = now.strftime("%Y-%m-%d %H:%M:%S")
    occurred = str(record.get("occurred_at") or "").strip() or created_at[:10]
    occ_dt = _parse_occurred(occurred)
    cycle = cycle_start_of(occ_dt) if occ_dt else cycle_start_of(now)
    snk = str(record.get("snk_code") or "").strip()
    device = str(record.get("device_code") or "").strip()
    if not snk:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        lk_snk, lk_dev = _lookup_table_binding(
            record.get("table_no"), str(record.get("room_name") or ""))
        snk = lk_snk
        device = device or lk_dev
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    conn = _conn()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    record_uuid = record_identity.ensure_new_uuid("aftersale_records", record)
    with table_db._batch_transaction(conn):
        cur = conn.execute(
            "INSERT INTO aftersale_records "
            "(record_uuid, created_at, occurred_at, creator, issue_type, table_no, room_name, "
            "region, problem, cause, resolved, is_initiative, is_our_problem, "
            "solution, resolver, response_time, snk_code, device_code, "
            "cycle_start, updated_at, is_important) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (record_uuid, created_at, occurred,
             str(record.get("creator") or ""),
             str(record.get("issue_type") or ""),
             str(record.get("table_no") or ""),
             str(record.get("room_name") or ""),
             str(record.get("region") or ""),
             str(record.get("problem") or ""),
             str(record.get("cause") or ""),
             str(record.get("resolved") or "否"),
             str(record.get("is_initiative") or "否"),
             str(record.get("is_our_problem") or "是"),
             str(record.get("solution") or ""),
             str(record.get("resolver") or ""),
             str(record.get("response_time") or ""),
             snk, device, cycle, now_str,
             int(bool(record.get("is_important")))))
        # 离线时读回刚写行与队列一起提交，避免 outbox 写失败留下未排队业务数据
        sync_outbox.record_row_by_id(
            conn, "aftersale_records", cur.lastrowid, "insert")
    _invalidate_field_cands_cache()
    return cur.lastrowid


def update_record(record: dict) -> int:
    """按 id 更新记录。多人场景：MySQL autocommit 提交后其他用户刷新即可见。"""
    rec_id = record.get("id")
    if not rec_id:
        return 0
    # cycle_start 是派生列，服务端始终重算：即使调用方带了非空旧值也不能覆盖新发生时间
    conn = _conn()
    occurred = str(record.get("occurred_at") or "").strip()
    created_at = str(record.get("created_at") or "")
    snk = str(record.get("snk_code") or "").strip()
    device = str(record.get("device_code") or "").strip()
    if not snk:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        lk_snk, lk_dev = _lookup_table_binding(
            record.get("table_no"), str(record.get("room_name") or ""))
        snk = lk_snk
        device = device or lk_dev
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with table_db._batch_transaction(conn):
        ref = record_identity.write_ref(record)
        rec_id, = record_identity.resolve_ids(conn, "aftersale_records", [ref])
        if not created_at:
            row = conn.execute(
                "SELECT created_at FROM aftersale_records WHERE id=? AND deleted=0",
                (rec_id,)).fetchone()
            if row:
                created_at = str(row[0] or "")
        cycle = _record_cycle(occurred, created_at) or cycle_start_of(datetime.now())
        cur = conn.execute(
            "UPDATE aftersale_records SET occurred_at=?, creator=?, issue_type=?, "
            "table_no=?, room_name=?, region=?, problem=?, cause=?, resolved=?, "
            "is_initiative=?, is_our_problem=?, solution=?, "
            "resolver=?, response_time=?, snk_code=?, device_code=?, cycle_start=?, "
            "updated_at=?, is_important=? "
            "WHERE id=? AND deleted=0",
            (occurred,
             str(record.get("creator") or ""),
             str(record.get("issue_type") or ""),
             str(record.get("table_no") or ""),
             str(record.get("room_name") or ""),
             str(record.get("region") or ""),
             str(record.get("problem") or ""),
             str(record.get("cause") or ""),
             str(record.get("resolved") or "否"),
             str(record.get("is_initiative") or "否"),
             str(record.get("is_our_problem") or "是"),
             str(record.get("solution") or ""),
             str(record.get("resolver") or ""),
             str(record.get("response_time") or ""),
             snk, device, cycle, now_str,
             int(bool(record.get("is_important"))), rec_id))
        if cur.rowcount:
            sync_outbox.record_row_by_id(
                conn, "aftersale_records", rec_id, "update")
    _invalidate_field_cands_cache()
    return cur.rowcount


def delete_record(rec_id) -> int:
    """软删除：写墓碑并刷新版本，使删除可经回写/同步传播而不复活。"""
    if not rec_id:
        return 0
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    conn = _conn()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with table_db._batch_transaction(conn):
        rec_id, = record_identity.resolve_ids(conn, "aftersale_records", [rec_id])
        cur = conn.execute(
            "UPDATE aftersale_records SET deleted=1, deleted_at=?, updated_at=? "
            "WHERE id=? AND deleted=0", (now_str, now_str, rec_id))
        if cur.rowcount:
            sync_outbox.record_row_by_id(
                conn, "aftersale_records", rec_id, "delete")
    _invalidate_field_cands_cache()
    return cur.rowcount


def _batch_update_with_outbox(rec_ids, set_sql: str, make_params, action: str) -> int:
    """分块执行 UPDATE 并在同一事务内写同步 outbox，提交后刷新候选缓存。"""
    ids = [i for i in rec_ids if i]
    if not ids:
        return 0
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    conn = _conn()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = 0
    with table_db._batch_transaction(conn):
        ids = record_identity.resolve_ids(conn, "aftersale_records", ids)
        for chunk in _id_chunks(ids):
            # 这一段连着处理中间变量计算和数据库读写，前后顺序接起来看更清楚
            qs = ", ".join(["?"] * len(chunk))
            cur = conn.execute(
                f"UPDATE aftersale_records SET {set_sql} WHERE deleted=0 AND id IN ({qs})",
                make_params(chunk, now_str))
            total += int(cur.rowcount or 0)
        for rec_id in ids:
            sync_outbox.record_row_by_id(conn, "aftersale_records", rec_id, action)
    _invalidate_field_cands_cache()
    return total


def mark_resolved_batch(rec_ids) -> int:
    """批量标记已解决，返回受影响行数。"""
    return _batch_update_with_outbox(
        rec_ids, "resolved = '是', updated_at = ?",
        lambda chunk, ts: [ts] + chunk, "update")


def restore_resolved(previous: dict) -> int:
    """撤销「标记已解决」：按 {记录 id: 原 resolved 值} 恢复该字段。"""
    items = [(i, v) for i, v in (previous or {}).items() if i]
    if not items:
        return 0
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    conn = _conn()
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = 0
    with table_db._batch_transaction(conn):
        resolved = record_identity.resolve_ids(conn, "aftersale_records", [i for i, _ in items])
        items = [(rid, v) for rid, (_, v) in zip(resolved, items)]
        yes_ids = [i for i, v in items if str(v or "").strip() == "是"]
        no_ids = [i for i, v in items if str(v or "").strip() != "是"]
        for ids, val in ((yes_ids, "是"), (no_ids, "否")):
            if not ids:
                continue
            for chunk in _id_chunks(ids):
                # 这一段连着处理中间变量计算和数据库读写，前后顺序接起来看更清楚
                qs = ", ".join(["?"] * len(chunk))
                cur = conn.execute(
                    f"UPDATE aftersale_records SET resolved = ?, updated_at = ? "
                    f"WHERE deleted=0 AND id IN ({qs})", [val, now_str] + chunk)
                total += int(cur.rowcount or 0)
        for rec_id, _old in items:
            sync_outbox.record_row_by_id(
                conn, "aftersale_records", rec_id, "update")
    _invalidate_field_cands_cache()
    return total


def delete_records(rec_ids) -> int:
    """批量软删除并保留墓碑，返回本次首次删除行数。"""
    return _batch_update_with_outbox(
        rec_ids, "deleted=1, deleted_at=?, updated_at=?",
        lambda chunk, ts: [ts, ts] + chunk, "delete")


# 查询



# 非法周期起点判定：传入的 cycle_start 不是当前模式下的真实周期起点语义上无任何记录命中 → 追加 WHERE 1=0
def _cycle_is_valid_start(cycle_start: str):
    """周期起点合法性判定，返回 True / False / None。"""
    return aftersale_cycle.is_valid_start(cycle_start, load_cycle_mode())


# 物化列兜底回填的连续失效计数
_cycle_recalc_futile = 0


def _legacy_cycle_rows_pending() -> bool:
    """是否存在 cycle_start 为空但记录日期可解析的存量行。"""
    # 把中间变量计算和数据库读写放在一起做，处理完的结果直接给后面用
    conn = _conn()
    row = conn.execute(
        "SELECT 1 FROM aftersale_records WHERE cycle_start = '' AND "
        "(occurred_at LIKE '____-__-__%' OR created_at LIKE '____-__-__%') "
        "LIMIT 1").fetchone()
    return row is not None


def _ensure_cycle_materialized() -> None:
    """周期物化列兜底：检测到存量空值行时幂等回填一次。"""
    global _cycle_recalc_futile
    if _cycle_recalc_futile >= 2:
        return
    try:
        if _legacy_cycle_rows_pending():
            recalc_cycle_starts()
            if _legacy_cycle_rows_pending():
                _cycle_recalc_futile += 1
            else:
                _cycle_recalc_futile = 0
        else:
            _cycle_recalc_futile = 0
    except Exception:
        _cycle_recalc_futile += 1


def recalc_cycle_starts(batch: int = 2000) -> int:
    """按当前周期配置全表重算 cycle_start 物化列，返回更新行数。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    conn = _conn()
    updated = 0
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, occurred_at, created_at, cycle_start "
            "FROM aftersale_records WHERE id > ? ORDER BY id LIMIT ?",
            (last_id, int(batch))).fetchall()
        if not rows:
            break
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        last_id = rows[-1][0]
        updates = []
        for rec_id, occ, cre, cur in rows:
            new = _record_cycle(occ, cre) or ""
            if str(cur or "") != new:
                updates.append((new, rec_id))
        if updates:
            # 连续完成业务方法调用以及数值累计，每一步都在为下一句做铺垫
            conn.executemany(
                "UPDATE aftersale_records SET cycle_start = ? WHERE id = ?",
                updates)
            updated += len(updates)
    conn.commit()
    # 重算成功 → 清除待办标志
    try:
        if _load_recalc_pending():
            _save_recalc_pending(False)
    except Exception:
        pass
    return updated


def recalc_cycle_starts_on_load() -> int:
    """面板首载兜底：有待办标志或存量空值行 → 全量重算，否则仅索引探测。"""
    if _load_recalc_pending() or _legacy_cycle_rows_pending():
        return recalc_cycle_starts()
    return 0




# 查询实现


def _append_cycle_where(where: str, params: list, cycle_start: str) -> tuple:
    """兼容入口：周期筛选拼接。"""
    return aftersale_queries._append_cycle_where(where, params, cycle_start)


def query_page(page_no: int, page_size: int, keyword: str = "",
               cycle_start: str = "", issue_type: str = "",
               resolved: str = "", is_initiative: str = "",
               is_our_problem: str = "", sort_key: str = "",
               sort_order: str = "desc", extra: dict = None) -> tuple:
    """分页查询。"""
    return aftersale_queries.query_page(
        page_no, page_size, keyword, cycle_start, issue_type, resolved,
        is_initiative, is_our_problem, sort_key, sort_order, extra=extra)


def query_with_stats(page_no: int, page_size: int, keyword: str = "",
                     cycle_start: str = "", issue_type: str = "",
                     resolved: str = "", is_initiative: str = "",
                     is_our_problem: str = "", sort_key: str = "",
                     sort_order: str = "desc", extra: dict = None) -> tuple:
    """分页 + 同口径统计。"""
    return aftersale_queries.query_with_stats(
        page_no, page_size, keyword, cycle_start, issue_type, resolved,
        is_initiative, is_our_problem, sort_key, sort_order, extra=extra)


def query_stats_detail(keyword: str = "", cycle_start: str = "",
                       issue_type: str = "", trend_start: str = "",
                       trend_end: str = "") -> dict:
    """统计弹窗详细统计。"""
    return aftersale_queries.query_stats_detail(
        keyword, cycle_start, issue_type, trend_start, trend_end)


def query_rank(level: str = "room", limit: int = 10, sort: str = "total",
               start: str = "", end: str = "", cycle_start: str = "",
               resolved: str = "", is_initiative: str = "",
               is_our_problem: str = "", region: str = "",
               room_name: str = "", keyword: str = "",
               default_days: int | None = None) -> dict:
    """球房/球桌排行；default_days 指定无时间条件时的默认天数窗口（不传则不限日期）。"""
    return aftersale_queries.query_rank(
        level, limit, sort, start, end, cycle_start, resolved, is_initiative,
        is_our_problem, region, room_name, keyword, default_days=default_days)


def get_cycle_options() -> list:
    """周期下拉选项。"""
    return aftersale_queries.get_cycle_options()



# 填写记忆 / 自动刷新


def _load_settings_str(key: str) -> str:
    """读取配置中指定字符串键。"""
    return aftersale_settings.load_settings_str(key)


def load_last_creator() -> str:
    """上次填写的填写人。"""
    return aftersale_settings.load_last_creator()


def load_last_resolver() -> str:
    """上次填写的解决人。"""
    return aftersale_settings.load_last_resolver()


def save_last_people(creator: str, resolver: str) -> None:
    """记住本次填写的填写人/解决人，供下次打开面板恢复。"""
    return aftersale_settings.save_last_people(creator, resolver)


def remember_occurred_enabled() -> bool:
    """「记住上次发生日期」开关。"""
    return aftersale_settings.remember_occurred_enabled()


def load_last_occurred() -> str:
    """上次新增记录的发生日期；开关关闭或无记录返回空串。"""
    return aftersale_settings.load_last_occurred()


def save_last_occurred(occurred: str) -> None:
    """记住本次新增记录的发生日期。"""
    return aftersale_settings.save_last_occurred(occurred)


def set_remember_occurred(enabled: bool) -> None:
    """写「记住上次发生日期」开关；关闭时一并清除已记住日期。"""
    return aftersale_settings.set_remember_occurred(enabled)


def auto_refresh_enabled() -> bool:
    """「自动刷新记录」开关。"""
    return aftersale_settings.auto_refresh_enabled()


def auto_refresh_interval() -> int:
    """自动刷新间隔秒数。"""
    return aftersale_settings.auto_refresh_interval()


def set_auto_refresh(enabled: bool) -> None:
    """写「自动刷新记录」开关。"""
    return aftersale_settings.set_auto_refresh(enabled)


def set_auto_refresh_interval(seconds: int) -> None:
    """写自动刷新间隔秒数。"""
    return aftersale_settings.set_auto_refresh_interval(seconds)


def load_hidden_table_columns() -> list:
    """记录表隐藏列 key 列表。"""
    return aftersale_settings.load_hidden_table_columns()


def save_hidden_table_columns(keys) -> None:
    """持久化记录表隐藏列 key 列表。"""
    return aftersale_settings.save_hidden_table_columns(keys)


def default_hidden_table_columns() -> list:
    """出厂默认紧凑隐藏列 key 列表。"""
    return aftersale_settings.default_hidden_table_columns()


def load_page_size() -> int:
    """记录表每页条数。"""
    return aftersale_settings.load_page_size()


def save_page_size(size: int) -> None:
    """持久化记录表每页条数。"""
    return aftersale_settings.save_page_size(size)


def load_entry_draft() -> dict:
    """填写录入页未提交草稿。"""
    return aftersale_settings.load_entry_draft()


def save_entry_draft(draft: dict) -> None:
    """保存填写录入页草稿。"""
    return aftersale_settings.save_entry_draft(draft)


def clear_entry_draft() -> None:
    """清除填写录入页草稿。"""
    return aftersale_settings.clear_entry_draft()


def change_fingerprint() -> tuple:
    """全表轻量指纹 (条数, 最大 updated_at, 最大 id)——自动刷新判据。"""
    # 连续完成中间变量计算以及数据库读写，每一步都在为下一句做铺垫
    conn = _conn()
    row = conn.execute(
        "SELECT SUM(deleted=0), MAX(updated_at), MAX(id) "
        "FROM aftersale_records").fetchone()
    return (int(row[0] or 0), str(row[1] or ""), int(row[2] or 0))


# 动态候选进程内缓存——get_field_candidates 是 4 条 GROUP BY 全表聚合，录入页 showEvent 与新增/编辑弹窗每次打开都触发，数据未变时纯属重复劳动。写操作成功后置空失效
_field_cands_cache: dict | None = None


def _invalidate_field_cands_cache() -> None:
    """写操作成功后置空候选缓存与分页 COUNT 缓存。"""
    global _field_cands_cache
    _field_cands_cache = None
    from database.query_cache import count_cache
    count_cache.invalidate("aftersale")


def query_page_cursor(page_size: int = 50, cursor: str = "", **filters) -> dict:
    """keyset 游标顺序翻页入口。"""
    return aftersale_queries.query_page_cursor(page_size=page_size, cursor=cursor, **filters)


def get_field_candidates() -> dict:
    """动态候选：问题/解决人/地区/填写人。命中进程内缓存返回深副本。"""
    global _field_cands_cache
    if _field_cands_cache is not None:
        return {k: list(v) for k, v in _field_cands_cache.items()}
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    conn = _conn()
    out = {}
    for key, field in (("problems", "problem"),
                       ("resolvers", "resolver"),
                       ("regions", "region"),
                       ("creators", "creator")):
        # 连续完成数据库读写以及中间变量计算，每一步都在为下一句做铺垫
        cur = conn.execute(
            f"SELECT {field}, COUNT(*) FROM aftersale_records "
            f"WHERE deleted=0 AND {field} != '' GROUP BY {field} "
            f"ORDER BY COUNT(*) DESC LIMIT 60")
        out[key] = [r[0] for r in cur.fetchall()]
    # 问题候选合并预置常见项
    if not out["problems"]:
        out["problems"] = ["主机没有开机", "遥控器没反应", "程序没了",
                           "不能扫码", "识别不了", "记分牌显示不出来"]
    # 填写人/解决人候选合并团队默认人员
    for key in ("resolvers", "creators"):
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        seen = set()
        merged = []
        for name in list(_CREW_PRESET) + list(out[key]):
            if name and name not in seen:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                seen.add(name)
                merged.append(name)
        out[key] = merged[:60]
    _field_cands_cache = {k: list(v) for k, v in out.items()}
    return out


# Excel 导出 / 导入


def _safe_sheet_title(title: str) -> str:
    """Excel sheet 名约束。"""
    return aftersale_excel._safe_sheet_title(title)


def _write_export_sheet(ws, rows):
    """写导出 sheet 公共逻辑。"""
    return aftersale_excel._write_export_sheet(ws, rows)


def _write_stats_sheet(wb, rows):
    """写统计图表 sheet。"""
    return aftersale_excel._write_stats_sheet(wb, rows)


def export_xlsx(path: str, keyword: str = "", cycle_start: str = "",
                issue_type: str = "", resolved: str = "",
                is_initiative: str = "", is_our_problem: str = "",
                *, progress=None, is_cancelled=None, extra: dict = None):
    """按筛选条件导出 xlsx。"""
    kw = {}
    if extra:
        kw["extra"] = extra
    return aftersale_excel.export_xlsx(
        path, keyword, cycle_start, issue_type, resolved,
        is_initiative, is_our_problem, progress=progress,
        is_cancelled=is_cancelled, **kw)


def parse_excel_rows(xlsx_path: str, **kwargs):
    """解析售后汇总 Excel。"""
    return aftersale_excel.parse_excel_rows(xlsx_path, **kwargs)


def import_excel_rows(xlsx_path: str, **kwargs):
    """一次性导入历史 Excel。"""
    return aftersale_excel.import_excel_rows(xlsx_path, **kwargs)
