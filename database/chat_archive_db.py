# -*- coding: utf-8 -*-
"""企微售后群消息归档数据层：背景与目标见 docs/企微售后群消息归档-剪贴板采集器设计与落地2026-10-06.md 与 docs/售后群消息归档可行性评估2026-10-05.md。"""
import json
from datetime import datetime

from database import table_db

# 采集来源标识存的是字符串不是枚举：库里已有历史行，改名等于让旧数据失去来源标签
SOURCE_CLIP = "wecom_clip"      # 企微客户端剪贴板采集器
SOURCE_MANUAL = "manual"        # 人工导出/手工粘贴导入
SOURCE_OFFICIAL = "official"    # 企微官方会话内容存档 SDK

# 消息字段拼 INSERT 的列名与占位符都按这个元组展开，schema.py 改列时必须同步这里，否则写入会「列数对不上」，而错误信息只会说 SQL 语法错
MESSAGE_FIELDS = (
    "msg_id", "source", "room_id", "room_name",
    "sender_id", "sender_name", "sender_raw", "sender_kind",
    "msg_type", "content", "media_count", "msg_ts",
    "msg_ts_inferred_year", "mentions", "pull_batch", "created_at",
)

# 标签字段
TAG_FIELDS = ("msg_id", "category", "matched_rule", "confidence",
              "tagged_by", "created_at")

# 未打标消息在透视表中的归类名
UNCATEGORIZED = "未分类"

# INSERT 分块大小：SQLite 默认 SQLITE_MAX_VARIABLE_NUMBER=999，16 列 × 60 行 = 960 个占位符，留余量
_INSERT_CHUNK = 60
# 已存在 msg_id 的 IN 查询分块
_LOOKUP_CHUNK = 400


def _now_str() -> str:
    """统一的入库时间串；与 msg_ts 同格式，两者能直接按字典序比较。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean(value) -> str:
    """None → 空串：表列都是 NOT NULL 默认空，写入侧不再逐列判空。"""
    return "" if value is None else str(value)


def _to_int(value, default: int = 0) -> int:
    """宽松转 int：入站契约里的数字可能来自 JSON 文本，转不动就落默认值，不能因为一条消息的 media_count 异常让整批导入失败。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _row_to_dict(cursor, row) -> dict:
    """按 cursor.description 生成列名；不手写列序，SELECT * 也能安全取字段。"""
    cols = [d[0] for d in cursor.description]
    return dict(zip(cols, row))


# 消息写入

def existing_msg_ids(msg_ids) -> set:
    """返回给定 msg_id 中已存在于归档库的子集。"""
    ids = [str(x) for x in msg_ids if str(x or "").strip()]
    if not ids:
        return set()
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    conn = table_db.get_conn()
    found = set()
    # 分块查询只为绕开 SQLite 的变量数上限，MySQL 侧同样按块执行，单块 400 个占位符在两边都远低于限制
    for i in range(0, len(ids), _LOOKUP_CHUNK):
        # 先把中间变量计算准备好，再接着处理数据库读写，几步连着做完
        chunk = ids[i:i + _LOOKUP_CHUNK]
        marks = ", ".join(["?"] * len(chunk))
        cur = conn.execute(
            f"SELECT msg_id FROM chat_archive_messages "
            f"WHERE msg_id IN ({marks})", chunk)
        found.update(r[0] for r in cur.fetchall())
    return found


def normalize_row(row: dict, default_room_id: str = "",
                  default_room_name: str = "", default_batch: str = "") -> dict:
    """把入站契约消息规整成 chat_archive_messages 的一行。"""
    out = {}
    for f in MESSAGE_FIELDS:
        out[f] = _clean(row.get(f))
    # 默认值兜底：采集侧偶尔取不到群标识/群名，用调用方给的上一层默认值补齐，否则这批数据会因 room_id 为空而无法按群查询
    if not out["room_id"]:
        out["room_id"] = _clean(default_room_id)
    if not out["room_name"]:
        out["room_name"] = _clean(default_room_name)
    if not out["pull_batch"]:
        out["pull_batch"] = _clean(default_batch)
    mentions = row.get("mentions")
    if isinstance(mentions, (list, tuple)):
        out["mentions"] = json.dumps(list(mentions), ensure_ascii=False)
    elif mentions:
        out["mentions"] = _clean(mentions)
    else:
        out["mentions"] = ""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    out["media_count"] = _to_int(row.get("media_count"), 0)
    out["msg_ts_inferred_year"] = 1 if row.get("msg_ts_inferred_year") else 0
    out["created_at"] = _now_str()
    return out


def insert_messages(rows, default_room_id: str = "",
                    default_room_name: str = "", default_batch: str = "") -> dict:
    """幂等写入归档消息，返回 {"inserted": n, "skipped": n, "invalid": n}。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    normalized = []
    invalid = 0
    seen = set()
    for row in rows or []:
        item = normalize_row(row, default_room_id, default_room_name,
                             default_batch)
        if not item["msg_id"]:
            invalid += 1
            continue
        # 批内重复计入 invalid 而不是静默丢弃：同一批里出现重复 msg_id 说明采集侧把同一段扫了两遍，计数能让这种异常在报告里露头
        if item["msg_id"] in seen:
            invalid += 1
            continue
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        seen.add(item["msg_id"])
        normalized.append(item)
    if not normalized:
        return {"inserted": 0, "skipped": 0, "invalid": invalid}
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    exists = existing_msg_ids([r["msg_id"] for r in normalized])
    fresh = [r for r in normalized if r["msg_id"] not in exists]
    if not fresh:
        return {"inserted": 0, "skipped": len(normalized), "invalid": invalid}
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    table_db.require_online_for_unsynced_writes()
    conn = table_db.get_conn()
    cols = ", ".join(MESSAGE_FIELDS)
    marks = "(" + ", ".join(["?"] * len(MESSAGE_FIELDS)) + ")"
    # MySQL autocommit=True 下每个分块原本都会独立落盘；整批显式圈事务，任一块失败都回滚到调用前，重采不会重复计算已成功分块
    with table_db._batch_transaction(conn):
        for i in range(0, len(fresh), _INSERT_CHUNK):
            # 把中间变量计算和数据库读写放在一起做，处理完的结果直接给后面用
            chunk = fresh[i:i + _INSERT_CHUNK]
            conn.execute(
                f"INSERT INTO chat_archive_messages ({cols}) "
                f"VALUES {', '.join([marks] * len(chunk))}",
                [r[f] for r in chunk for f in MESSAGE_FIELDS])
    return {"inserted": len(fresh), "skipped": len(normalized) - len(fresh),
            "invalid": invalid}


# 采集断点

def get_cursor(scope: str) -> dict:
    """读采集断点；不存在时返回各字段为空串的字典。空串即「首次采集」的语义：调用方拿 next_cursor 直接拼请求参数，多一层 None 判断反而容易漏。"""
    # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
    conn = table_db.get_conn()
    cur = conn.execute(
        "SELECT scope, next_cursor, last_msg_ts, last_success_ts, updated_at "
        "FROM chat_archive_cursor WHERE scope = ?", (_clean(scope),))
    row = cur.fetchone()
    if not row:
        return {"scope": _clean(scope), "next_cursor": "", "last_msg_ts": "",
                "last_success_ts": "", "updated_at": ""}
    return _row_to_dict(cur, row)


def set_cursor(scope: str, next_cursor: str = "", last_msg_ts: str = "",
               last_success_ts: str = "") -> None:
    """写采集断点。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    table_db.require_online_for_unsynced_writes()
    conn = table_db.get_conn()
    scope = _clean(scope)
    now = _now_str()
    # 没传成功时间就按「本次即成功」记：否则断档自愈会把一次真实的成功采集当成「从没成功过」，下次启动又从头拉一遍
    last_success_ts = _clean(last_success_ts) or now
    cur = conn.execute("SELECT 1 FROM chat_archive_cursor WHERE scope = ?",
                       (scope,))
    if cur.fetchone():
        conn.execute(
            "UPDATE chat_archive_cursor SET next_cursor = ?, last_msg_ts = ?, "
            "last_success_ts = ?, updated_at = ? WHERE scope = ?",
            (_clean(next_cursor), _clean(last_msg_ts), last_success_ts, now,
             scope))
    else:
        conn.execute(
            "INSERT INTO chat_archive_cursor "
            "(scope, next_cursor, last_msg_ts, last_success_ts, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (scope, _clean(next_cursor), _clean(last_msg_ts), last_success_ts,
             now))
    conn.commit()


def latest_msg_ts(source: str = "", room_id: str = "") -> str:
    """已归档消息的最大 msg_ts。返回空串而不是 None：调用方拿它直接拼「有没有新消息」的判断，多一处 None 判空就多一处漏判。"""
    sql = "SELECT MAX(msg_ts) FROM chat_archive_messages WHERE 1 = 1"
    params = []
    if source:
        # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
        sql += " AND source = ?"
        params.append(source)
    if room_id:
        # 把数值累计和业务方法调用放在一起做，处理完的结果直接给后面用
        sql += " AND room_id = ?"
        params.append(room_id)
    # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
    cur = table_db.get_conn().execute(sql, params)
    row = cur.fetchone()
    return _clean(row[0]) if row and row[0] else ""


# 查询与统计

def _msg_where(room_id: str = "", date_from: str = "", date_to: str = "",
               keyword: str = "", source: str = "", msg_type: str = ""):
    """构造消息查询 WHERE 子句。日期过滤用 msg_ts 的字符串比较，可以吃到 idx_chat_archive_room_ts 索引；不用 substr(msg_ts)以免索引失效。"""
    sql = " WHERE 1 = 1"
    params = []
    if room_id:
        # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
        sql += " AND room_id = ?"
        params.append(room_id)
    if source:
        # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
        sql += " AND source = ?"
        params.append(source)
    if msg_type:
        # 连续完成数值累计以及业务方法调用，每一步都在为下一句做铺垫
        sql += " AND msg_type = ?"
        params.append(msg_type)
    if date_from:
        # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
        sql += " AND msg_ts >= ?"
        params.append(f"{date_from} 00:00:00")
    if date_to:
        # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
        sql += " AND msg_ts <= ?"
        params.append(f"{date_to} 23:59:59")
    if keyword:
        # 两侧带 % 的 LIKE 吃不到索引，只在前端已限定时间/群的场景下用；全库模糊搜索在 MySQL 侧会退化成全表扫，报告页不给这个入口
        sql += " AND content LIKE ?"
        params.append(f"%{keyword}%")
    return sql, params


def count_messages(room_id: str = "", date_from: str = "", date_to: str = "",
                   keyword: str = "", source: str = "",
                   msg_type: str = "") -> int:
    """按条件统计归档消息条数。与 query_messages 分开而不是查完再 len()：报告页要先拿到总数才能算页数，为算页数把全量行拉进内存，几万条消息就是几十 MB。"""
    # 这一段处理数据库读写，把需要的行查出来存好
    where, params = _msg_where(room_id, date_from, date_to, keyword, source,
                               msg_type)
    cur = table_db.get_conn().execute(
        f"SELECT COUNT(*) FROM chat_archive_messages{where}", params)
    row = cur.fetchone()
    return int(row[0]) if row else 0


def query_messages(room_id: str = "", date_from: str = "", date_to: str = "",
                   keyword: str = "", source: str = "", msg_type: str = "",
                   limit: int = 200, offset: int = 0) -> list:
    """按时间倒序分页查询归档消息。"""
    where, params = _msg_where(room_id, date_from, date_to, keyword, source,
                               msg_type)
    # 排序带上 msg_id 兜底：同一秒常有多条消息，只按 msg_ts 排序时翻页会出现重复或漏行
    params = list(params) + [int(limit), int(offset)]
    cur = table_db.get_conn().execute(
        f"SELECT * FROM chat_archive_messages{where} "
        f"ORDER BY msg_ts DESC, msg_id DESC LIMIT ? OFFSET ?", params)
    return [_row_to_dict(cur, r) for r in cur.fetchall()]


def stats_by_room(date_from: str = "", date_to: str = "",
                  source: str = "") -> list:
    """按群统计消息量。这里取的是 MAX(room_name)，只是「稳定可复现」而非「时间上最新」的展示名：要真取最新名得再按 msg_ts 做子查询，报告页不需要这个精度，故不复用 after_sale 的窗口函数写法。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    sql = ("SELECT room_id, MAX(room_name) AS room_name, "
           "COUNT(*) AS msg_count, MIN(msg_ts) AS first_ts, "
           "MAX(msg_ts) AS last_ts "
           "FROM chat_archive_messages")
    where, params = _msg_where(date_from=date_from, date_to=date_to,
                               source=source)
    cur = table_db.get_conn().execute(
        f"{sql}{where} GROUP BY room_id ORDER BY msg_count DESC", params)
    return [_row_to_dict(cur, r) for r in cur.fetchall()]


def stats_by_day(room_id: str = "", date_from: str = "", date_to: str = "",
                 source: str = "") -> list:
    """按天统计消息量。不用 DATE()：两个方言对 DATE 的入参与返回类型并不一致，substr 对定长"YYYY-MM-DD HH:MM:SS" 是纯字符串操作，行为完全可预期。"""
    # 连续完成中间变量计算以及数据库读写，每一步都在为下一句做铺垫
    where, params = _msg_where(room_id=room_id, date_from=date_from,
                               date_to=date_to, source=source)
    cur = table_db.get_conn().execute(
        f"SELECT substr(msg_ts, 1, 10) AS day, COUNT(*) AS msg_count "
        f"FROM chat_archive_messages{where} "
        f"GROUP BY substr(msg_ts, 1, 10) ORDER BY day", params)
    return [_row_to_dict(cur, r) for r in cur.fetchall()]


def query_pivot(room_id: str = "", date_from: str = "", date_to: str = "",
                category: str = "", source: str = "") -> list:
    """群 × 时间段 × 问题类型三维透视。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    sql = ("SELECT m.room_id AS room_id, MAX(m.room_name) AS room_name, "
           "COALESCE(NULLIF(t.category, ''), ?) AS category, "
           "COUNT(DISTINCT m.msg_id) AS msg_count, MIN(m.msg_ts) AS first_ts, "
           "MAX(m.msg_ts) AS last_ts "
           "FROM chat_archive_messages m "
           "LEFT JOIN chat_archive_tags t ON t.msg_id = m.msg_id")
    where, params = _msg_where(room_id=room_id, date_from=date_from,
                               date_to=date_to, source=source)
    # 参数顺序必须与 SQL 里占位符出现顺序严格一致：SELECT 里的 ? 在最前，其次是 WHERE 片段，最后是 GROUP BY 的那个；顺序错会静默查空结果
    params = [UNCATEGORIZED] + params
    if category:
        # 过滤条件必须重复写 COALESCE：写成 t.category = ? 时未打标的消息会被 WHERE 过滤掉，与上面「未打标归未分类」的口径自相矛盾
        where += " AND COALESCE(NULLIF(t.category, ''), ?) = ?"
        params.extend([UNCATEGORIZED, category])
    cur = table_db.get_conn().execute(
        f"{sql}{where} GROUP BY m.room_id, "
        f"COALESCE(NULLIF(t.category, ''), ?) "
        f"ORDER BY msg_count DESC", params + [UNCATEGORIZED])
    return [_row_to_dict(cur, r) for r in cur.fetchall()]


# 人工作业

def delete_room(room_id: str) -> int:
    """删除某群全部归档消息，返回删除条数。同时清掉这些消息的标签；不动 chat_archive_cursor。不自动重置断点是有意的：断点还前进着，重采才会从上次的位置继续；一并清掉会让采集器把整个群的历史从头再扫一遍。"""
    # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
    table_db.require_online_for_unsynced_writes()
    conn = table_db.get_conn()
    with table_db._batch_transaction(conn):
        cur = conn.execute(
            "SELECT msg_id FROM chat_archive_messages WHERE room_id = ?",
            (_clean(room_id),))
        # 先删标签再删消息：两表没有外键级联，顺序反了会留下孤儿标签。两步必须在同一事务，消息删除失败时标签删除也要回滚
        ids = [r[0] for r in cur.fetchall()]
        if not ids:
            return 0
        for i in range(0, len(ids), _LOOKUP_CHUNK):
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            chunk = ids[i:i + _LOOKUP_CHUNK]
            marks = ", ".join(["?"] * len(chunk))
            conn.execute(f"DELETE FROM chat_archive_tags WHERE msg_id IN ({marks})",
                         chunk)
        conn.execute("DELETE FROM chat_archive_messages WHERE room_id = ?",
                     (_clean(room_id),))
    return len(ids)


def add_tag(msg_id: str, category: str, matched_rule: str = "",
            confidence: float = 0.0, tagged_by: str = "rule") -> int:
    """给消息打一个标签并返回标签 id。同一消息可有多个不同分类标签，规则与人工也可并存；完全相同的 (msg_id, category, tagged_by) 原子 upsert 更新证据而不重复堆行。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    table_db.require_online_for_unsynced_writes()
    conn = table_db.get_conn()
    msg_id, category, tagged_by = _clean(msg_id), _clean(category), _clean(tagged_by)
    with table_db._batch_transaction(conn):
        # 这几条 SQL 连着查库取数，把后面要用的记录都捞出来
        conn.execute(
            "INSERT INTO chat_archive_tags "
            "(msg_id, category, matched_rule, confidence, tagged_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(msg_id, category, tagged_by) DO UPDATE SET "
            "matched_rule=excluded.matched_rule, confidence=excluded.confidence, "
            "created_at=excluded.created_at",
            (msg_id, category, _clean(matched_rule), float(confidence or 0),
             tagged_by, _now_str()))
        row = conn.execute(
            "SELECT id FROM chat_archive_tags WHERE msg_id=? AND category=? "
            "AND tagged_by=? LIMIT 1", (msg_id, category, tagged_by)).fetchone()
    return int(row[0] or 0) if row else 0


def tags_for(msg_id: str) -> list:
    """取某条消息的全部标签。"""
    cur = table_db.get_conn().execute(
        "SELECT * FROM chat_archive_tags WHERE msg_id = ? ORDER BY id",
        (_clean(msg_id),))
    return [_row_to_dict(cur, r) for r in cur.fetchall()]
