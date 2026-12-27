# -*- coding: utf-8 -*-
"""售后查询 SQL 构造纯逻辑。"""

# 关键词搜索覆盖列，全字段模糊匹配
_SEARCH_FIELDS = (
    "table_no", "room_name", "problem", "region",
    "cause", "solution", "resolver", "creator",
)

# 记录日期表达式：优先 occurred_at，否则回退 created_at，与 Python _record_cycle 的回退语义一致。两侧方言语法一致
_RECORD_DATE_EXPR = (
    "substr(CASE WHEN occurred_at LIKE '____-__-__%' "
    "THEN occurred_at ELSE created_at END, 1, 10)")


def _build_where(keyword: str, issue_type: str, resolved: str,
                 is_initiative: str = "", is_our_problem: str = "") -> tuple:
    """构造筛选 WHERE 子句与参数。"""
    conds, params = [], []
    # 软删除隔离：Web 回收站中的记录桌面端一律不可见。该列由 schema.py 声明、_ensure_initialized 自动补列，历史库首次迁移后即存在；本函数是列表/统计的共同 WHERE 入口
    conds.append("deleted = 0")
    if issue_type:
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        conds.append("issue_type = ?")
        params.append(str(issue_type).strip())
    if resolved:
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        conds.append("resolved = ?")
        params.append(str(resolved).strip())
    if is_initiative:
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        conds.append("is_initiative = ?")
        params.append(str(is_initiative).strip())
    if is_our_problem:
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        conds.append("is_our_problem = ?")
        params.append(str(is_our_problem).strip())
    kw = str(keyword or "").strip()
    if kw:
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        like = f"%{kw}%"
        kw_cond = " OR ".join([f"{f} LIKE ?" for f in _SEARCH_FIELDS])
        conds.append(f"({kw_cond})")
        params.extend([like] * len(_SEARCH_FIELDS))
    where = (" WHERE " + " AND ".join(conds)) if conds else ""
    return where, params


def _yes_no_rank(col: str) -> str:
    """是/否文字列 → 数值排序表达式，是=1 否=0 空值=-1。"""
    return f"CASE {col} WHEN '是' THEN 1 WHEN '否' THEN 0 ELSE -1 END"


# 列表排序白名单：页面数据键 → ORDER BY 表达式元组 location 拆成三列逐级排序；三个是否判定列用 CASE 映射成 0/1，避免 SQLite 按字节、MySQL 按排序规则比较中文导致的跨后端顺序不一致
_LIST_SORT = {
    "created_at": ("created_at",),
    "occurred_at": ("occurred_at",),
    "issue_type": ("issue_type",),
    "location": ("room_name", "region", "table_no"),
    "problem": ("problem",),
    "cause": ("cause",),
    "solution": ("solution",),
    "resolved": (_yes_no_rank("resolved"),),
    "is_our_problem": (_yes_no_rank("is_our_problem"),),
    "is_initiative": (_yes_no_rank("is_initiative"),),
    "response_time": ("response_time",),
}
LIST_SORT_KEYS = frozenset(_LIST_SORT)


def _build_order(sort_key: str, sort_order: str) -> str:
    """排序键 + 方向 → ORDER BY 片段；未知键回退 id DESC。末尾统一补 id DESC：排序值并列时跨页不会来回漂移，同一查询可复现。"""
    cols = _LIST_SORT.get(str(sort_key or "").strip())
    if not cols:
        return "id DESC"
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    direction = "ASC" if str(sort_order or "").lower() == "asc" else "DESC"
    parts = [f"{col} {direction}" for col in cols]
    parts.append("id DESC")
    return ", ".join(parts)
