# -*- coding: utf-8 -*-
"""工作留痕数据层：成员、分类、记录、聚合、回收站与配置型模板。所有函数同步阻塞，调用方放到工作线程执行。"""

from datetime import date, datetime, timedelta

from core import app_settings
from database import table_db

# 内置分类顺序即分类管理页标签流顺序，颜色映射按名字挂在 windows/worklog/common.py
CATEGORIES = ("开发", "运维", "文档", "测试", "沟通", "学习", "其他")

# 完成率只认 DONE_STATUS，其余状态一律算未完成
STATUSES = ("已完成", "进行中", "未开始", "异常")
DONE_STATUS = "已完成"

HOURS_MAX = 24.0
PROGRESS_STEP = 5
WEEK_GOAL_MAX = 168.0

# 可写字段：既是 INSERT 列序也是 UPDATE 白名单
RECORD_FIELDS = (
    "work_date", "member_id", "title", "project", "category",
    "hours", "progress", "status", "note",
)

# 快捷搜索覆盖的列
_SEARCH_FIELDS = ("title", "project", "note")

# 导出表头与列宽，线下报表按这套中文名对列
_EXPORT_HEADERS = (
    ("work_date", "日期"), ("member_name", "成员"), ("title", "工作内容"),
    ("project", "项目"), ("category", "分类"), ("hours", "工时(h)"),
    ("progress", "进度(%)"), ("status", "状态"), ("note", "备注"),
)


def now_str() -> str:
    """统一时间串 'yyyy-MM-dd HH:mm:ss'，work_date 取前 10 位与它比较。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean(value) -> str:
    """None 或任意值转字符串，空串即未填，查询侧不需要 IS NULL 分支。"""
    return "" if value is None else str(value)


def _num(value, default=0.0) -> float:
    """聚合列转 float：MySQL 的 SUM/AVG 返回 Decimal，SQLite 返回 float/int。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _int(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


# ---------------- 周期区间 ----------------

def _to_date(anchor) -> date:
    """锚点转 date，空值或格式错误退回今天，避免坏入参把查询条件变成空串。"""
    text = _clean(anchor)[:10]
    if text:
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
    return date.today()


def day_range(anchor) -> tuple:
    d = _to_date(anchor)
    return d.isoformat(), d.isoformat()


def week_range(anchor) -> tuple:
    """自然周，周一起算，与售后周期设置口径一致。"""
    d = _to_date(anchor)
    start = d - timedelta(days=d.weekday())
    return start.isoformat(), (start + timedelta(days=6)).isoformat()


def month_range(anchor) -> tuple:
    d = _to_date(anchor)
    start = d.replace(day=1)
    next_month = start.replace(year=start.year + 1, month=1) if start.month == 12 \
        else start.replace(month=start.month + 1)
    return start.isoformat(), (next_month - timedelta(days=1)).isoformat()


PERIOD_RANGES = {"day": day_range, "week": week_range, "month": month_range}


def period_range(period: str, anchor) -> tuple:
    """周期键转起止日期，未知键退回按天，避免条件为空扫全表。"""
    return PERIOD_RANGES.get(period, day_range)(anchor)


def recent_days(anchor, count: int = 7) -> list:
    """含锚点当天在内的近 count 天，升序。"""
    d = _to_date(anchor)
    n = max(1, int(count))
    return [(d - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


# ---------------- 成员 ----------------

_MEMBER_FIELDS = ("name", "alias", "active", "sort")


def list_members(active_only: bool = False) -> list:
    """成员清单，默认含停用行；active_only 供录入下拉使用。"""
    conn = table_db.get_conn()
    sql = "SELECT id, name, alias, active, sort FROM worklog_members"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY sort, id"
    cur = conn.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def member_map() -> dict:
    """{member_id: 成员行}，界面据此把记录里的 id 翻成名字和头像首字。"""
    return {int(m["id"]): m for m in list_members()}


def get_member_by_name(name: str) -> dict | None:
    name = _clean(name).strip()
    if not name:
        return None
    conn = table_db.get_conn()
    cur = conn.execute(
        "SELECT id, name, alias, active, sort FROM worklog_members "
        "WHERE name = ? ORDER BY id LIMIT 1", (name,))
    row = cur.fetchone()
    if not row:
        return None
    cols = [d[0] for d in cur.description]
    return dict(zip(cols, row))


def ensure_member(name: str, alias: str = "") -> int:
    """按名字取成员 id，没有就新建。"""
    name = _clean(name).strip()
    if not name:
        return 0
    hit = get_member_by_name(name)
    if hit:
        return int(hit["id"])
    return insert_member(name, alias=alias)


def insert_member(name: str, alias: str = "", sort: int = 0,
                  active: int = 1) -> int:
    """新增成员并返回 id，重名由界面层拦截。"""
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        "INSERT INTO worklog_members (name, alias, active, sort) "
        "VALUES (?, ?, ?, ?)",
        (_clean(name).strip(), _clean(alias).strip(),
         1 if int(active) else 0, _int(sort)))
    conn.commit()
    return int(cur.lastrowid or 0)


def update_member(member_id: int, fields: dict) -> bool:
    """按 _MEMBER_FIELDS 白名单更新成员字段。"""
    sets, vals = [], []
    for key in _MEMBER_FIELDS:
        if key not in fields:
            continue
        sets.append(f"{key} = ?")
        if key in ("active", "sort"):
            vals.append(_int(fields[key]))
        else:
            vals.append(_clean(fields[key]).strip())
    if not sets:
        return False
    vals.append(int(member_id))
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        f"UPDATE worklog_members SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()
    return cur.rowcount > 0


def set_member_active(member_id: int, active: bool) -> bool:
    """停用或启用成员，历史记录的 member_id 保持不动，统计归属不丢。"""
    return update_member(member_id, {"active": 1 if active else 0})


# ---------------- 分类配置 ----------------

_CATEGORIES_KEY = "worklog_categories"


def _load_category_cfg() -> dict:
    """配置里的分类覆盖项 {名字: 是否启用}，dict 保序即用户添加顺序。"""
    raw = app_settings.get(_CATEGORIES_KEY) or []
    cfg: dict = {}
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("name")).strip()
            if name:
                cfg[name] = bool(item.get("active", True))
    return cfg


def _save_category_cfg(cfg: dict) -> bool:
    return bool(app_settings.set(
        _CATEGORIES_KEY, [{"name": k, "active": v} for k, v in cfg.items()]))


def list_categories(active_only: bool = False) -> list:
    """分类清单：内置 7 项在前、自定义追加在后，返回 [{"name","builtin","active"}]。"""
    cfg = _load_category_cfg()
    names = list(CATEGORIES) + [n for n in cfg if n not in CATEGORIES]
    out = [{"name": n, "builtin": n in CATEGORIES,
            "active": cfg.get(n, True)} for n in names]
    return [c for c in out if c["active"]] if active_only else out


def category_names(active_only: bool = True) -> tuple:
    return tuple(c["name"] for c in list_categories(active_only))


def add_category(name: str) -> bool:
    """新增自定义分类，已存在或与内置重名时返回 False。"""
    name = _clean(name).strip()
    if not name:
        return False
    cfg = _load_category_cfg()
    if name in CATEGORIES or name in cfg:
        return False
    cfg[name] = True
    _save_category_cfg(cfg)
    return True


def set_category_active(name: str, active: bool) -> bool:
    """停用或启用分类；被记录引用的分类只停用不删除。"""
    name = _clean(name).strip()
    if not name:
        return False
    cfg = _load_category_cfg()
    cfg[name] = bool(active)
    _save_category_cfg(cfg)
    return True


def rename_category(old: str, new: str) -> bool:
    """自定义分类改名，配置键和记录列一起换；内置项不放行，配色和文案按名字挂钩。"""
    old = _clean(old).strip()
    new = _clean(new).strip()
    if not old or not new or old == new:
        return False
    if old in CATEGORIES or new in CATEGORIES:
        return False
    cfg = _load_category_cfg()
    if old not in cfg or new in cfg:
        return False
    conn = table_db.unsynced_write_conn()
    next_cfg = {new if k == old else k: v for k, v in cfg.items()}
    if not _save_category_cfg(next_cfg):
        return False
    try:
        with table_db._batch_transaction(conn):
            conn.execute("UPDATE worklog_records SET category = ? WHERE category = ?",
                         (new, old))
    except Exception:
        # 配置文件和数据库没有跨介质事务，DB 回滚后补偿恢复旧配置，保持两边同名
        if not _save_category_cfg(cfg):
            raise RuntimeError("分类改名数据库更新失败，且旧配置补偿回滚失败")
        return False
    return True


def delete_category(name: str) -> bool:
    """删除未被未删记录引用的自定义分类；内置项和仍在使用中的分类拒绝删除。"""
    name = _clean(name).strip()
    if not name or name in CATEGORIES:
        return False
    cfg = _load_category_cfg()
    if name not in cfg:
        return False
    if category_usage(name) > 0:
        return False
    cfg.pop(name)
    return _save_category_cfg(cfg)


def category_usage(name: str) -> int:
    """该分类被多少条未删记录引用，大于 0 时界面只允许停用。"""
    conn = table_db.get_conn()
    row = conn.execute(
        "SELECT COUNT(*) FROM worklog_records WHERE category = ? AND deleted = 0",
        (_clean(name).strip(),)).fetchone()
    return _int(row[0] if row else 0)


def category_usage_map() -> dict:
    """一次查出各分类的未删记录引用数，省得界面逐项回库。"""
    conn = table_db.get_conn()
    rows = conn.execute(
        "SELECT category, COUNT(*) FROM worklog_records "
        "WHERE deleted = 0 GROUP BY category").fetchall()
    return {_clean(r[0]).strip(): _int(r[1]) for r in rows
            if _clean(r[0]).strip()}


def project_candidates() -> list:
    """历史项目名，去重排序后作为项目输入框候选。"""
    conn = table_db.get_conn()
    rows = conn.execute(
        "SELECT DISTINCT project FROM worklog_records "
        "WHERE deleted = 0 AND project <> '' ORDER BY project").fetchall()
    return [_clean(r[0]).strip() for r in rows]


# ---------------- 常用模板与周目标配置 ----------------

_TEMPLATES_KEY = "worklog_templates"
_WEEK_GOAL_KEY = "worklog_week_goal"
_LINKS_KEY = "worklog_mindmap_links"


def _template_row(item, fallback_id: int = 0) -> dict | None:
    if not isinstance(item, dict):
        return None
    name = _clean(item.get("name")).strip()
    title = _clean(item.get("title")).strip()
    if not name or not title:
        return None
    progress = min(max(_int(item.get("progress")), 0), 100)
    status = _clean(item.get("status")).strip()
    if progress >= 100:
        status = DONE_STATUS
    return {
        "id": max(1, _int(item.get("id")) or int(fallback_id)),
        "name": name,
        "title": title,
        "project": _clean(item.get("project")).strip(),
        "category": _clean(item.get("category")).strip(),
        "note": _clean(item.get("note")).strip(),
        "member_id": max(0, _int(item.get("member_id"))),
        "hours": round(min(max(_num(item.get("hours")), 0.0), HOURS_MAX), 2),
        "progress": progress,
        "status": status or "进行中",
    }


def list_templates() -> list:
    """常用任务模板列表，坏的配置项直接丢弃并按有效项补齐 id。"""
    raw = app_settings.get(_TEMPLATES_KEY) or []
    out, seen = [], set()
    if isinstance(raw, list):
        for i, item in enumerate(raw):
            tpl = _template_row(item, i + 1)
            if not tpl:
                continue
            if tpl["id"] in seen:
                tpl["id"] = max([t["id"] for t in out] or [0]) + 1
            seen.add(tpl["id"])
            out.append(tpl)
    return out


def _save_templates(items: list) -> bool:
    return bool(app_settings.set(_TEMPLATES_KEY, items))


def save_template(template: dict) -> int:
    """新增或更新模板，成功返回模板 id，名称为空或写入失败返回 0。"""
    data = dict(template or {})
    tpl = _template_row(data)
    if tpl is None:
        return 0
    tid = _int(data.get("id"))
    items = list_templates()
    if tid > 0:
        for i, item in enumerate(items):
            if item["id"] == tid:
                tpl["id"] = tid
                items[i] = tpl
                return tid if _save_templates(items) else 0
    tpl["id"] = max([t["id"] for t in items] or [0]) + 1
    items.append(tpl)
    return tpl["id"] if _save_templates(items) else 0


def delete_template(template_id: int) -> bool:
    tid = _int(template_id)
    items = list_templates()
    rest = [t for t in items if t["id"] != tid]
    if len(rest) == len(items):
        return False
    return _save_templates(rest)


def _link_pair(value):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    a, b = _int(value[0]), _int(value[1])
    if a <= 0 or b <= 0 or a == b:
        return None
    return (a, b) if a < b else (b, a)


def list_mindmap_links() -> list:
    """记录间的手动关联线，返回去重后的 (小id, 大id) 列表，脏数据直接丢弃。"""
    raw = app_settings.get(_LINKS_KEY) or []
    out, seen = [], set()
    if isinstance(raw, list):
        for item in raw:
            pair = _link_pair(item)
            if pair and pair not in seen:
                seen.add(pair)
                out.append(pair)
    return out


def _save_mindmap_links(pairs: list) -> bool:
    return bool(app_settings.set(_LINKS_KEY, [[a, b] for a, b in pairs]))


def add_mindmap_link(a, b) -> bool:
    """新增记录关联线；自关联、非法 id 或已存在返回 False。"""
    pair = _link_pair([a, b])
    if pair is None:
        return False
    links = list_mindmap_links()
    if pair in links:
        return False
    links.append(pair)
    return _save_mindmap_links(links)


def remove_mindmap_link(a, b) -> bool:
    """删除记录关联线；不存在返回 False。"""
    pair = _link_pair([a, b])
    if pair is None:
        return False
    links = list_mindmap_links()
    if pair not in links:
        return False
    links.remove(pair)
    return _save_mindmap_links(links)


def _prune_mindmap_links(record_ids) -> None:
    """记录被彻底删除后清掉相关关联线，避免新记录复用 id 时挂上旧关系。"""
    ids = {int(i) for i in record_ids if i}
    if not ids:
        return
    links = list_mindmap_links()
    kept = [p for p in links if p[0] not in ids and p[1] not in ids]
    if len(kept) != len(links):
        _save_mindmap_links(kept)


def get_week_goal() -> float:
    """周工时目标，单位小时；0 表示未设置。"""
    value = _num(app_settings.get(_WEEK_GOAL_KEY, 0.0))
    return round(min(max(value, 0.0), WEEK_GOAL_MAX), 1)


def set_week_goal(hours) -> float:
    """保存周工时目标，超出 0~168 的入参钳位后落盘。"""
    value = round(min(max(_num(hours), 0.0), WEEK_GOAL_MAX), 1)
    app_settings.set(_WEEK_GOAL_KEY, value)
    return value


# ---------------- 记录增删改 ----------------

def normalize_record(record: dict) -> dict:
    """收敛入参：工时和进度钳位、字符串去空白，进度到 100 自动落已完成。"""
    out = dict(record or {})
    if "hours" in out:
        try:
            hours = float(out["hours"])
        except (TypeError, ValueError):
            hours = 0.0
        out["hours"] = round(min(max(hours, 0.0), HOURS_MAX), 2)
    if "progress" in out:
        out["progress"] = min(max(_int(out["progress"]), 0), 100)
        if out["progress"] >= 100:
            out["status"] = DONE_STATUS
    for key in ("work_date", "title", "project", "category", "status", "note"):
        if key in out:
            out[key] = _clean(out[key]).strip()
    if "member_id" in out:
        out["member_id"] = _int(out["member_id"])
    return out


def _with_defaults(data: dict) -> dict:
    """新增路径的缺省值：日期取当天、状态取进行中。"""
    out = dict(data)
    if not out.get("work_date"):
        out["work_date"] = date.today().isoformat()
    if not out.get("status"):
        out["status"] = "进行中"
    return out


def insert_record(record: dict) -> int:
    """新增记录并返回自增 id，标题为空返回 0。"""
    data = _with_defaults(normalize_record(record))
    if not data.get("title"):
        return 0
    now = now_str()
    cols = list(RECORD_FIELDS) + ["created_at", "updated_at", "deleted"]
    vals = [data.get(c) for c in RECORD_FIELDS]
    # 聚合列不能落 None，NULL 进 SUM/AVG 会让统计口径随空值漂移
    vals[cols.index("hours")] = _num(data.get("hours"))
    vals[cols.index("progress")] = _int(data.get("progress"))
    vals[cols.index("member_id")] = _int(data.get("member_id"))
    for c in ("work_date", "title", "project", "category", "status", "note"):
        vals[cols.index(c)] = _clean(data.get(c))
    vals += [now, now, 0]
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        f"INSERT INTO worklog_records ({', '.join(cols)}) "
        f"VALUES ({', '.join(['?'] * len(cols))})", vals)
    conn.commit()
    return int(cur.lastrowid or 0)


def update_record(record_id: int, record: dict) -> bool:
    """按 RECORD_FIELDS 白名单改记录，updated_at 由本模块维护。"""
    data = normalize_record(record)
    sets, vals = [], []
    for c in RECORD_FIELDS:
        if c not in data:
            continue
        sets.append(f"{c} = ?")
        if c == "hours":
            vals.append(_num(data[c]))
        elif c in ("progress", "member_id"):
            vals.append(_int(data[c]))
        else:
            vals.append(_clean(data[c]))
    if not sets:
        return False
    sets.append("updated_at = ?")
    vals += [now_str(), int(record_id)]
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        f"UPDATE worklog_records SET {', '.join(sets)} "
        f"WHERE id = ? AND deleted = 0", vals)
    conn.commit()
    return cur.rowcount > 0


def get_record(record_id: int) -> dict | None:
    """按 id 取未删单条，编辑对话框的数据源。"""
    rows = _select_records(" WHERE r.id = ? AND r.deleted = 0",
                           [int(record_id)], limit=1)
    return rows[0] if rows else None


def delete_record(record_id: int) -> bool:
    """软删除，统计与列表不再可见，记录仍留在库里可经回收站恢复。"""
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        "UPDATE worklog_records SET deleted = 1, updated_at = ? "
        "WHERE id = ? AND deleted = 0", (now_str(), int(record_id)))
    conn.commit()
    return cur.rowcount > 0


def _clean_ids(record_ids) -> list:
    """去重并剔除非法 id，保留调用方顺序。"""
    out, seen = [], set()
    for value in record_ids or []:
        rid = _int(value)
        if rid > 0 and rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


def delete_records(record_ids) -> int:
    """批量软删除未删记录，返回实际更新行数；画布多选删除与撤销共用。"""
    ids = _clean_ids(record_ids)
    if not ids:
        return 0
    marks = ", ".join(["?"] * len(ids))
    conn = table_db.unsynced_write_conn()
    with table_db._batch_transaction(conn):
        cur = conn.execute(
            f"UPDATE worklog_records SET deleted = 1, updated_at = ? "
            f"WHERE deleted = 0 AND id IN ({marks})", [now_str()] + ids)
    return int(cur.rowcount or 0)


def restore_records(record_ids) -> int:
    """批量恢复软删记录，返回实际恢复行数；已被彻底删除的 id 自动跳过。"""
    ids = _clean_ids(record_ids)
    if not ids:
        return 0
    marks = ", ".join(["?"] * len(ids))
    conn = table_db.unsynced_write_conn()
    with table_db._batch_transaction(conn):
        cur = conn.execute(
            f"UPDATE worklog_records SET deleted = 0, updated_at = ? "
            f"WHERE deleted = 1 AND id IN ({marks})", [now_str()] + ids)
    return int(cur.rowcount or 0)


def set_progress(record_id: int, progress: int) -> dict | None:
    """改进度并回读整行，界面就地刷新进度条和状态标签；改不到返回 None。"""
    value = min(max(_int(progress), 0), 100)
    patch = normalize_record({"progress": value})
    if not update_record(record_id, patch):
        return None
    return get_record(record_id)


# ---------------- 回收站 ----------------

def list_deleted(keyword: str = "") -> list:
    """回收站记录，按删除时间倒序；关键词只搜标题、项目、备注。"""
    where = ["r.deleted = 1"]
    params = []
    kw = _clean(keyword).strip()
    if kw:
        like = " OR ".join(f"r.{f} LIKE ?" for f in _SEARCH_FIELDS)
        where.append(f"({like})")
        params.extend([f"%{kw}%"] * len(_SEARCH_FIELDS))
    sql = (f"SELECT {_SELECT_COLS}, r.deleted{_JOIN_MEMBER} WHERE "
           + " AND ".join(where)
           + " ORDER BY r.updated_at DESC, r.id DESC")
    conn = table_db.get_conn()
    return _record_rows(conn.execute(sql, params))


def count_deleted() -> int:
    conn = table_db.get_conn()
    row = conn.execute(
        "SELECT COUNT(*) FROM worklog_records WHERE deleted = 1").fetchone()
    return _int(row[0] if row else 0)


def restore_record(record_id: int) -> bool:
    """恢复软删记录；记录未被删或不存在时返回 False。"""
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        "UPDATE worklog_records SET deleted = 0, updated_at = ? "
        "WHERE id = ? AND deleted = 1", (now_str(), int(record_id)))
    conn.commit()
    return cur.rowcount > 0


def purge_record(record_id: int) -> bool:
    """彻底删除回收站里的记录；只允许删已软删的行，并清理它的关联线。"""
    conn = table_db.unsynced_write_conn()
    cur = conn.execute(
        "DELETE FROM worklog_records WHERE id = ? AND deleted = 1",
        (int(record_id),))
    conn.commit()
    if cur.rowcount > 0:
        _prune_mindmap_links([record_id])
        return True
    return False


def purge_all_deleted() -> int:
    """清空回收站，返回删掉的行数，并清理相关记录关联线。"""
    conn = table_db.unsynced_write_conn()
    ids = [r[0] for r in conn.execute(
        "SELECT id FROM worklog_records WHERE deleted = 1").fetchall()]
    cur = conn.execute("DELETE FROM worklog_records WHERE deleted = 1")
    conn.commit()
    if ids:
        _prune_mindmap_links(ids)
    return int(cur.rowcount or 0)


# ---------------- 查询 ----------------

def _build_where(date_from: str = "", date_to: str = "", member_id: int = 0,
                 category: str = "", status: str = "",
                 keyword: str = "") -> tuple:
    """拼 WHERE 子句与参数，空条件不参与过滤，member_id=0 表示全部成员。"""
    where = ["r.deleted = 0"]
    params = []
    if _clean(date_from).strip():
        where.append("r.work_date >= ?")
        params.append(_clean(date_from).strip()[:10])
    if _clean(date_to).strip():
        where.append("r.work_date <= ?")
        params.append(_clean(date_to).strip()[:10])
    if _int(member_id):
        where.append("r.member_id = ?")
        params.append(_int(member_id))
    if _clean(category).strip():
        where.append("r.category = ?")
        params.append(_clean(category).strip())
    if _clean(status).strip():
        where.append("r.status = ?")
        params.append(_clean(status).strip())
    kw = _clean(keyword).strip()
    if kw:
        # 关键词跨列是 OR，与其它条件之间必须是 AND，括号不能省
        like = " OR ".join(f"r.{f} LIKE ?" for f in _SEARCH_FIELDS)
        where.append(f"({like})")
        params.extend([f"%{kw}%"] * len(_SEARCH_FIELDS))
    return " WHERE " + " AND ".join(where), params


# LEFT JOIN 取成员名，一次查完供头像、显示名和排序使用；成员缺失时名称兜空串，历史记录不从列表消失
_JOIN_MEMBER = (" FROM worklog_records r "
                "LEFT JOIN worklog_members m ON m.id = r.member_id")
_SELECT_COLS = ("r.id, r.work_date, r.member_id, r.title, r.project, "
                "r.category, r.hours, r.progress, r.status, r.note, "
                "r.created_at, r.updated_at, "
                "COALESCE(m.name, '') AS member_name, "
                "COALESCE(m.alias, '') AS member_alias, "
                "COALESCE(m.sort, 0) AS member_sort, "
                "COALESCE(m.active, 1) AS member_active")


def _record_rows(cur) -> list:
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    for row in rows:
        row["hours"] = _num(row.get("hours"))
        row["progress"] = _int(row.get("progress"))
        row["member_id"] = _int(row.get("member_id"))
    return rows


def _select_records(where: str, params: list, limit: int = 0,
                    ascending: bool = False) -> list:
    """按给定 WHERE 取记录行，limit=0 表示不分页整表取。"""
    conn = table_db.get_conn()
    sql = f"SELECT {_SELECT_COLS}{_JOIN_MEMBER}{where}"
    # 同一天内按成员排序号再按 id，顺序与成员管理页一致；时间轴正序回看，记录表倒序看最新
    direction = "ASC" if ascending else "DESC"
    sql += (f" ORDER BY r.work_date {direction}, member_sort, "
            f"r.member_id, r.id")
    if int(limit) > 0:
        sql += " LIMIT ?"
        params = params + [int(limit)]
    return _record_rows(conn.execute(sql, params))


def query_records(date_from: str = "", date_to: str = "", member_id: int = 0,
                  category: str = "", status: str = "", keyword: str = "",
                  limit: int = 0, ascending: bool = False) -> list:
    """记录明细，记录表、时间轴、思维导图、Excel 导出共用出口；导出走 limit=0 的整表路径。"""
    where, params = _build_where(date_from, date_to, member_id,
                                 category, status, keyword)
    return _select_records(where, params, limit=limit, ascending=ascending)


def query_day(anchor, member_id: int = 0, category: str = "",
              status: str = "", keyword: str = "") -> list:
    start, end = day_range(anchor)
    return query_records(start, end, member_id, category, status, keyword)


def _agg_select(select: str, group: str, date_from: str, date_to: str,
                member_id: int, category: str, status: str,
                keyword: str) -> list:
    """聚合查询公共出口，WHERE 只构造一次。"""
    where, params = _build_where(date_from, date_to, member_id,
                                 category, status, keyword)
    conn = table_db.get_conn()
    cur = conn.execute(f"SELECT {select}{_JOIN_MEMBER}{where}{group}", params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


_TOTAL_SELECT = (
    "COUNT(*) AS n, COALESCE(SUM(r.hours), 0) AS hours, "
    "COUNT(DISTINCT r.member_id) AS members, "
    "COUNT(DISTINCT r.work_date) AS days, "
    f"SUM(CASE WHEN r.status = '{DONE_STATUS}' THEN 1 ELSE 0 END) AS done, "
    "COALESCE(AVG(r.progress), 0) AS avg_progress")


def totals(date_from: str = "", date_to: str = "", member_id: int = 0,
           category: str = "", status: str = "", keyword: str = "") -> dict:
    """区间总量；完成率与人均工时在 Python 侧算，避开 SQLite 和 MySQL 取整差异。"""
    rows = _agg_select(_TOTAL_SELECT, "", date_from, date_to,
                       member_id, category, status, keyword)
    row = rows[0] if rows else {}
    n = _int(row.get("n"))
    done = _int(row.get("done"))
    members = _int(row.get("members"))
    days = _int(row.get("days"))
    hours = _num(row.get("hours"))
    return {
        "count": n,
        "hours": round(hours, 2),
        "members": members,
        "days": days,
        "done": done,
        "done_rate": round(done * 100.0 / n, 1) if n else 0.0,
        "avg_progress": round(_num(row.get("avg_progress")), 1),
        "per_capita": round(hours / (members * days), 1)
        if members and days else 0.0,
    }


def daily_groups(date_from: str = "", date_to: str = "", member_id: int = 0,
                 category: str = "", status: str = "",
                 keyword: str = "") -> list:
    """按天聚合，记录页分组行与统计页柱图共用，日期倒序。"""
    rows = _agg_select(
        "r.work_date AS work_date, COUNT(*) AS n, "
        "COALESCE(SUM(r.hours), 0) AS hours, "
        "COUNT(DISTINCT r.member_id) AS members, "
        f"SUM(CASE WHEN r.status = '{DONE_STATUS}' THEN 1 ELSE 0 END) AS done",
        " GROUP BY r.work_date ORDER BY r.work_date DESC",
        date_from, date_to, member_id, category, status, keyword)
    out = []
    for row in rows:
        n = _int(row.get("n"))
        done = _int(row.get("done"))
        out.append({
            "work_date": _clean(row.get("work_date")),
            "count": n,
            "hours": round(_num(row.get("hours")), 2),
            "members": _int(row.get("members")),
            "done": done,
            "done_rate": round(done * 100.0 / n) if n else 0,
        })
    return out


def stacked_daily(date_from: str = "", date_to: str = "",
                  member_id: int = 0) -> list:
    """按天和成员聚合工时，统计页堆叠柱的切片数据，按日期升序。"""
    rows = _agg_select(
        "r.work_date AS work_date, r.member_id AS member_id, "
        "COALESCE(m.name, '') AS member_name, "
        "COALESCE(SUM(r.hours), 0) AS hours",
        " GROUP BY r.work_date, r.member_id, m.name "
        "ORDER BY r.work_date, r.member_id",
        date_from, date_to, member_id, "", "", "")
    for row in rows:
        row["hours"] = round(_num(row.get("hours")), 2)
        row["member_id"] = _int(row.get("member_id"))
        row["work_date"] = _clean(row.get("work_date"))
    return rows


def category_hours(date_from: str = "", date_to: str = "",
                   member_id: int = 0) -> list:
    """按分类聚合工时，降序；占比在界面按总工时归一。"""
    rows = _agg_select(
        "r.category AS category, COALESCE(SUM(r.hours), 0) AS hours, "
        "COUNT(*) AS n",
        " GROUP BY r.category ORDER BY hours DESC, r.category",
        date_from, date_to, member_id, "", "", "")
    out = []
    for row in rows:
        out.append({"category": _clean(row.get("category")) or "未分类",
                    "hours": round(_num(row.get("hours")), 2),
                    "count": _int(row.get("n"))})
    return out


def member_summary(date_from: str = "", date_to: str = "") -> list:
    """成员汇总表：任务数、已完成、工时、完成率、平均进度；停用成员不进表。"""
    rows = _agg_select(
        "r.member_id AS member_id, COALESCE(m.name, '') AS member_name, "
        "COALESCE(m.alias, '') AS member_alias, COALESCE(m.sort, 0) AS sort, "
        "COALESCE(m.active, 1) AS member_active, "
        "COUNT(*) AS n, COALESCE(SUM(r.hours), 0) AS hours, "
        f"SUM(CASE WHEN r.status = '{DONE_STATUS}' THEN 1 ELSE 0 END) AS done, "
        "COALESCE(AVG(r.progress), 0) AS avg_progress",
        " GROUP BY r.member_id, m.name, m.alias, m.sort, m.active "
        "ORDER BY sort, r.member_id",
        date_from, date_to, 0, "", "", "")
    out = []
    for row in rows:
        if not _int(row.get("member_active"), 1):
            continue
        n = _int(row.get("n"))
        done = _int(row.get("done"))
        out.append({
            "member_id": _int(row.get("member_id")),
            "member_name": _clean(row.get("member_name")),
            "member_alias": _clean(row.get("member_alias")),
            "count": n,
            "done": done,
            "hours": round(_num(row.get("hours")), 1),
            "done_rate": round(done * 100.0 / n) if n else 0,
            "avg_progress": round(_num(row.get("avg_progress"))),
        })
    return out


# ---------------- 文字报告与导出 ----------------

def build_report_text(date_from: str = "", date_to: str = "",
                      member_id: int = 0, title: str = "") -> str:
    """按成员分段的纯文本报告，放到 worker 线程执行避免阻塞界面。"""
    rows = query_records(date_from, date_to, member_id, ascending=True)
    if not rows:
        return f"{title or '工作留痕'}（{date_from} ~ {date_to}）：无记录"

    head = title or "工作留痕"
    span = date_from if date_from == date_to else f"{date_from} ~ {date_to}"
    lines = [f"{head}（{span}）", ""]
    buckets: dict = {}
    for row in rows:
        # 键带 member_sort，段落顺序与成员管理页的排序列一致，不随查询返回顺序漂移
        key = (_int(row.get("member_sort")), int(row["member_id"]),
               row.get("member_name") or "未指派")
        buckets.setdefault(key, []).append(row)
    summary = totals(date_from, date_to, member_id)
    for (_sort, _mid, name), items in buckets.items():
        hours = round(sum(float(i["hours"]) for i in items), 2)
        lines.append(f"【{name}】{len(items)} 项　{hours}h")
        for item in items:
            lines.append(
                f"  {item['work_date']}  {item['title']}"
                f"（{item['category'] or '未分类'} / {item['project'] or '无项目'}）"
                f" {item['hours']}h　{item['progress']}%　{item['status']}")
            note = _clean(item.get("note")).strip()
            if note:
                lines.append(f"      备注：{note}")
        lines.append("")
    lines.append(f"合计：{summary['count']} 项　{summary['hours']}h　"
                 f"完成率 {summary['done_rate']}%")
    return "\n".join(lines)


def export_xlsx(path: str, date_from: str = "", date_to: str = "",
                member_id: int = 0) -> int:
    """导出 xlsx 并返回行数，走 query_records 的整表路径，不受分页限制。"""
    from openpyxl import Workbook

    rows = query_records(date_from, date_to, member_id, limit=0)
    wb = Workbook()
    ws = wb.active
    ws.title = "工作留痕"
    ws.append([h for _, h in _EXPORT_HEADERS])
    for row in rows:
        ws.append([row.get(k) for k, _ in _EXPORT_HEADERS])
    for col, width in zip("ABCDEFGHI", (12, 12, 46, 14, 10, 9, 9, 10, 30)):
        ws.column_dimensions[col].width = width
    wb.save(path)
    return len(rows)
