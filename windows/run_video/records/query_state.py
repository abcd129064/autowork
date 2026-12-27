# -*- coding: utf-8 -*-
"""跑视频记录页的纯查询态逻辑（只依赖标准库 calendar/datetime，便于独立加载测试）。"""
import calendar
from datetime import timedelta

__all__ = ["short_dt", "date_range", "current_filters",
           "pages_of", "clamp_page", "page_text", "total_text", "row_tooltip"]

# 下拉框的「不筛选」占位文案：归一成空串后再传 SQL，避免把占位词当真实值查询
_UNSET_CATEGORY = "全部分类"
_UNSET_KIND = "全部类别"
_UNSET_SIGNER = "全部署名"


def _clean(val) -> str:
    """任意值 → 去首尾空白字符串；None 归一为空串而不是 'None'。"""
    return str(val or "").strip()


def _as_int(val) -> int:
    """宽容取整：None / 空串 / 脏值一律当 0，避免分页计算抛异常。"""
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def short_dt(val) -> str:
    """'2026-08-22 21:14:33' → '08-22 21:14'；长度不足 16 位原样返回，防切出半个日期。"""
    s = _clean(val)
    return s[5:16] if len(s) >= 16 else s


def date_range(mode: str, base, end=None) -> tuple:
    """按日期模式与基准日期算出 (date_from, date_to) ISO 串；空串表示不过滤。"""
    mode = _clean(mode)
    if mode == "全部":
        return "", ""
    if mode == "自定义":
        first, last = base, (end or base)
        if last < first:
            first, last = last, first
        return first.isoformat(), last.isoformat()
    if mode == "近7天":
        return (base - timedelta(days=6)).isoformat(), base.isoformat()
    if mode == "近30天":
        return (base - timedelta(days=29)).isoformat(), base.isoformat()
    if mode == "本月":
        last_day = calendar.monthrange(base.year, base.month)[1]
        return (base.replace(day=1).isoformat(),
                base.replace(day=last_day).isoformat())
    return base.isoformat(), base.isoformat()  # 今天 / 未知模式回落当天


def _label(val, unset: str) -> str:
    text = _clean(val)
    return "" if text == unset else text


def current_filters(category, kind, signer, keyword,
                    date_from, date_to, repro) -> dict:
    """控件当前值 → 查询参数 dict；三个「全部 X」占位词归一为空串。"""
    return {
        "category": _label(category, _UNSET_CATEGORY),
        "kind": _label(kind, _UNSET_KIND),
        "signer": _label(signer, _UNSET_SIGNER),
        "keyword": _clean(keyword),
        "date_from": _clean(date_from),
        "date_to": _clean(date_to),
        "repro": _clean(repro),
    }


def pages_of(total, page_size) -> int:
    """总页数至少 1；page_size 非正数按 1 页兜底，防初始化时序除零。"""
    size = _as_int(page_size)
    if size <= 0:
        return 1
    return max(1, (_as_int(total) + size - 1) // size)


def clamp_page(page_no, total, page_size) -> int:
    """页码夹进 [1, 总页数]：删记录后停在末页也不会变成非法页码。"""
    return min(max(_as_int(page_no), 1), pages_of(total, page_size))


def page_text(page_no, total, page_size) -> str:
    """页脚页码文案「1/2」（与跑视频既有测试锁定格式一致）。"""
    return "%d/%d" % (clamp_page(page_no, total, page_size),
                      pages_of(total, page_size))


def total_text(total) -> str:
    """页脚总数文案「共 65 条」。"""
    return "共 %d 条" % _as_int(total)


def row_tooltip(rec: dict) -> str:
    """整行悬停 tooltip：恒定包含全部业务字段。

    被用户在「设置表格显示列」里隐藏的列，其值仍然在这里完整可见；
    标签与列头逐字一致（AGENTS §9.3 同概念同词），不使用中点或连续斜杠。
    """
    r = rec or {}
    fields = (
        ("填写时间", r.get("created_at")),
        ("日期", r.get("occurred_at")),
        ("分类", r.get("category")),
        ("类别", r.get("kind")),
        ("球房", r.get("room_name")),
        ("视频名", r.get("video_name")),
        ("帧数", r.get("frame")),
        ("描述", r.get("description")),
        ("复现", r.get("repro")),
        ("新程序", r.get("new_program")),
        ("备注", r.get("remark")),
        ("署名", r.get("signer")),
    )
    return "\n".join("%s: %s" % (label, "" if v is None else str(v))
                     for label, v in fields)
