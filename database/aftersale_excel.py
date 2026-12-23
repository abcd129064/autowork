# -*- coding: utf-8 -*-
"""售后 Excel 导出/导入（A3 excel 切片）。

从 database/aftersale_db.py 下沉：表头样式、按类型分 sheet、统计图表、
导出筛选、历史 Excel 解析与批量导入。连接/周期/字段常量仍由
aftersale_db 单一维护，函数内延迟取用，既有 adb._conn /
adb._record_cycle / adb._EXPORT_HEADERS 等 monkeypatch 点继续生效。
"""

import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime

from database.aftersale_queries import _append_cycle_where
from database.aftersale_query_sql import _build_where


def _adb():
    """在调用点才导入 aftersale_db，用来打断模块级循环依赖。

    aftersale_db 反向 import 本模块，两边都在顶层导入会在启动阶段死锁；
    延迟导入同时保住了 monkeypatch aftersale_db._conn 这类测试钩子。
    """
    from database import aftersale_db
    return aftersale_db


@dataclass
class ImportParseResult:
    """导入预览的解析结果：合法行与两类未写入原因分开计数。"""

    headers: list
    rows: list
    skipped: int = 0
    errors: int = 0
    error_rows: list = field(default_factory=list)

    @property
    def will_write(self) -> int:
        return len(self.rows)


class _Progress:
    """把长循环的进度压成百分比变化事件，避免逐行跨线程发信号淹没主线程。"""

    def __init__(self, callback=None):
        self._callback = callback
        self._last = -1

    def __call__(self, done: int, total: int):
        if self._callback is None:
            return
        pct = 100 if total <= 0 else max(0, min(100, int(done * 100 / total)))
        if pct == self._last:
            return
        self._last = pct
        self._callback(int(done), int(total))


# ==================== 导出 / 导入 ====================

# 导出文件独立于应用主题，固定浅色方案；强调色取应用主色的深青系
# （brand-900 #0B4B52 / brand-600 #0E7C86），语义色与 core.design_tokens.SEMANTIC 对齐：
# success #1a9e6c / warning #c98a2d / danger #cf4452 / neutral #5c6675。
# 全部使用显式 6 位 RGB（不用主题色索引），微软雅黑为 Windows 自带字体，
# 在 Excel 2016+ 与 WPS 桌面端都能直接回退到系统中文字体，不依赖 Office 字体。
_EXPORT_FONT = "Microsoft YaHei"
_EXPORT_COLORS = {
    "brand_900": "0B4B52",
    "brand_700": "0E5F66",
    "brand_600": "0E7C86",
    "brand_400": "5AAFB8",
    "brand_100": "D9F2F4",
    "brand_050": "EDF4F5",
    "zebra": "F5FAFB",
    "panel": "F8FCFC",
    "text": "1F2937",
    "muted": "5C6675",
    "success": "1A9E6C",
    "success_bg": "E8F5EF",
    "warning": "C98A2D",
    "warning_bg": "FDF3E7",
    "info": "0078D4",
    "info_bg": "E8F2FC",
    "danger": "CF4452",
    "danger_bg": "FCEBED",
    "border": "D8E0E5",
    "hair": "E6EBEF",
    "rule": "5AAFB8",
    "axis": "C9D4DA",
    "grid": "E5EBEF",
}

# 问题类型标签配色（前景深色 + 浅底色）：按 ISSUE_TYPES 枚举顺序取色，
# 枚举外的新类型按名称稳定哈希取色，保证同一类型在不同导出里颜色一致。
_TYPE_PALETTE = (
    ("1F5FA8", "E8F1FA"),
    ("0E7C86", "E3F3F5"),
    ("6748B8", "EFEBFA"),
    ("B26A00", "FDF3E7"),
    ("B23A5B", "FCECEF"),
    ("1A7F52", "E6F5EE"),
    ("7A5C1E", "F7F0DF"),
    ("3B6E8F", "E8F2F8"),
    ("8E3A7A", "F6ECF5"),
    ("4D6B2F", "EEF5E6"),
    ("A15C1F", "FBEFE3"),
    ("5C6675", "EDF1F5"),
)

# 主表列布局：(列宽, 水平对齐, 自动换行, 字体角色)。键与 _EXPORT_HEADERS 一一对应；
# 列序由 _EXPORT_HEADERS 决定，本表只描述呈现，不改字段顺序或含义。
# 角色：type=类型彩色标签，key=分组维度深青强调，body=正文，
# muted=时间/人员元信息降权，status=是否解决语义色，tier=响应档位按快慢分色。
_EXPORT_COLUMN_LAYOUT = {
    "issue_type": (12, "left", False, "type"),
    "room_name": (20, "left", True, "body"),
    "table_no": (10, "center", False, "body"),
    "region": (10, "center", False, "body"),
    "problem": (28, "left", True, "body"),
    "cause": (28, "left", True, "body"),
    "resolved": (11, "center", False, "status"),
    "solution": (32, "left", True, "body"),
    "resolver": (11, "center", False, "body"),
    "response_time": (12, "center", False, "tier"),
    # 时间值是 19 位定长 ASCII（YYYY-MM-DD HH:MM:SS），列宽小于 20 会裁末位
    "created_at": (20, "center", False, "muted"),
    "occurred_at": (20, "center", False, "muted"),
    "creator": (10, "center", False, "muted"),
    "cycle_start": (16, "center", False, "key"),
}

# 表头批注（hover 显示的口径标注，不占单元格值、不影响回导）
_EXPORT_HEADER_NOTES = {
    "issue_type": "问题类型；按类型拆分 sheet 也以本列为准。",
    "room_name": "球房名称（自由文本）。",
    "table_no": "桌号按文本保存，保留 9-8、290-00、007 等原始写法。",
    "region": "所属地区。",
    "problem": "问题现象；长文本自动换行，完整值可在编辑栏查看。",
    "cause": "发生原因；长文本自动换行，完整值可在编辑栏查看。",
    "resolved": "仅精确值为「是」统计为已解决；否、空值及其它写法均计入未解决。",
    "solution": "解决方案；长文本自动换行，完整值可在编辑栏查看。",
    "resolver": "解决人。",
    "response_time": "响应时间档位（自由输入）；按快慢分色：绿=快、蓝=中、琥珀=慢。",
    "created_at": "填写时间，按文本保存，避免被 Excel/WPS 识别为日期序列。",
    "occurred_at": "发生时间，按文本保存，避免被 Excel/WPS 识别为日期序列。",
    "creator": "填写人。",
    "cycle_start": "按发生时间与周期设置动态归属，不落库；与列表筛选口径一致。",
}

# 右侧统计侧栏（P:W）：只占用已有数据行的行号，不新增行、不碰 A:N 与第 1 行，
# 因此不影响 parse_excel_rows 的表头识别、数据行数、跳过数与 error_rows。
_SIDEBAR_FIRST_COL = 16
_SIDEBAR_LAST_COL = 23
_SIDEBAR_COLUMNS = ("P", "Q", "R", "S", "T", "U", "V", "W")
_SIDEBAR_WIDTHS = (22, 12, 10, 10, 10, 10, 10, 10)

# 自动换行行高上限：24 + (_ROW_MAX_LINES - 1) * 14 = 94pt（约 6 行）。
# 实测库内 99% 的记录折行 ≤ 4 行，超过 6 行的极端长文只截断显示、
# 单元格值仍完整保留；上限过高会让单条记录独占大半页并拖长打印页数。
_ROW_MAX_LINES = 6


def _visual_units(text: str) -> int:
    """估算文本显示宽度：中文/全角按 2 个字符位，ASCII 按 1 个。

    只用于估算自动换行后的行高，不参与任何数据口径或校验。
    """
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _estimate_row_height(rec: dict, headers) -> float:
    """按各列列宽与换行文本估算行高，保证长描述在 Excel/WPS 都不被裁切。

    wrap_text 不写显式行高时两端默认按单行 15 磅裁切显示，换行等于白做；
    这里按可换行列的最大折行数估高（10pt 约 14 磅/行），上限由
    _ROW_MAX_LINES 单点控制。只影响显示，不参与任何数据校验。
    """
    lines = 1
    for key, _header in headers:
        width, _align, wrap, _role = _EXPORT_COLUMN_LAYOUT.get(
            key, (16, "left", True, "body"))
        if not wrap:
            continue
        text = str(rec.get(key) or "")
        if not text:
            continue
        # 留 2 字符余量给单元格内边距与缩进，避免估少一行被裁切
        capacity = max(4, width - 2)
        count = sum(max(1, -(-_visual_units(part) // capacity))
                    for part in text.splitlines() or [""])
        lines = max(lines, count)
    if lines <= 1:
        return 24
    return min(24 + (lines - 1) * 14, 24 + (_ROW_MAX_LINES - 1) * 14)


def _apply_print_setup(ws, *, title_rows=None, print_area=None):
    """统一打印设置：横向 A4、按宽度缩放、重复表头、页边距与页脚页码。

    fitToHeight=0 必须显式写：openpyxl 默认 1，会把几千行压成一页高；
    fitToPage=True 不开时 fitToWidth 不生效。
    """
    from openpyxl.worksheet.properties import PageSetupProperties

    ws.sheet_view.showGridLines = False
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    if title_rows:
        ws.print_title_rows = title_rows
    if print_area:
        ws.print_area = print_area
    # 页边距单位是英寸；0.3 英寸比默认 0.7 多出约 2cm 可用宽度，14 列不用再压字号
    ws.page_margins.left = 0.3
    ws.page_margins.right = 0.3
    ws.page_margins.top = 0.5
    ws.page_margins.bottom = 0.5
    ws.page_margins.header = 0.2
    ws.page_margins.footer = 0.2
    ws.print_options.horizontalCentered = True
    ws.print_options.verticalCentered = False
    ws.print_options.gridLines = False
    ws.oddFooter.center.text = "第 &P 页 / 共 &N 页"
    ws.oddFooter.center.size = 9
    ws.oddFooter.center.color = _EXPORT_COLORS["muted"]


def _safe_sheet_title(title: str) -> str:
    """把问题类型名净化成合法 sheet 名，非法字符转 - 并截断到 31 字符。

    Excel 的限制是硬性的：名字超 31 字符或含冒号、斜杠、问号、星号、方括号时
    create_sheet 直接抛异常，而类型名来自用户自由输入，不净化会让整次导出失败。
    净化后可能只剩空串，因此还要兜底「未分类」，否则空名字同样被拒绝。
    """
    for ch in ':/\\?*[]':
        title = title.replace(ch, "-")
    return title[:31] or "未分类"


def _is_resolved_yes(rec: dict) -> bool:
    """是否解决口径的唯一判定：只有精确的「是」算已解决。

    导出主表着色与统计表计数必须共用这一处判定（不做 strip），否则带空格的
    历史脏值会在主表被染成绿色、统计表却计入未解决，同一份文件两套口径。
    """
    return rec.get("resolved") == "是"


def _pct_text(part: int, total: int) -> str:
    """把计数换算成一位小数的百分比文本（仅展示用，不做口径判定）。"""
    if total <= 0:
        return "0.0%"
    return f"{part * 100.0 / total:.1f}%"


def _type_color(issue_type) -> tuple:
    """返回问题类型的 (前景深色, 浅底色)，按枚举顺序或名称哈希稳定取色。"""
    name = str(issue_type or "未分类")
    types = list(_adb().ISSUE_TYPES)
    if name in types:
        idx = types.index(name)
    else:
        idx = sum(ord(ch) for ch in name) % len(_TYPE_PALETTE)
    return _TYPE_PALETTE[idx % len(_TYPE_PALETTE)]


def _response_tone(text: str) -> str:
    """响应档位文本映射到语义色键（快=success 中=info 慢=warning），不改值。"""
    s = str(text or "").strip()
    if not s:
        return "muted"
    # 先匹配长的/包含关系的档位：「24小时」内含「4小时」、「12小时」内含「2小时」，
    # 若先判 2/4 小时会把慢档误染成蓝色
    if any(k in s for k in ("即时", "10分钟", "15分钟", "30分钟", "1小时")):
        return "success"
    if any(k in s for k in ("8小时", "12小时", "24小时", "天", "周")):
        return "warning"
    if any(k in s for k in ("2小时", "4小时")):
        return "info"
    return "muted"


def _sheet_metrics(rows):
    """汇总单个 sheet 范围（本周期或上一周期）的指标与分布计数。"""
    from collections import Counter

    total = len(rows)
    yes = sum(1 for rec in rows if _is_resolved_yes(rec))
    rooms = {str(rec.get("room_name") or "").strip() for rec in rows
             if str(rec.get("room_name") or "").strip()}
    regions = {str(rec.get("region") or "").strip() for rec in rows
               if str(rec.get("region") or "").strip()}
    dates = []
    for rec in rows:
        d = str(rec.get("occurred_at") or rec.get("created_at") or "").strip()[:10]
        if d:
            dates.append(d)
    return {
        "total": total,
        "yes": yes,
        "no": total - yes,
        "yes_rate": (yes / total) if total else 0.0,
        "no_rate": ((total - yes) / total) if total else 0.0,
        "type_counts": Counter(
            str(rec.get("issue_type") or "未分类") for rec in rows),
        "region_counts": Counter(
            str(rec.get("region") or "").strip() for rec in rows
            if str(rec.get("region") or "").strip()),
        "response_counts": Counter(
            str(rec.get("response_time") or "").strip() or "未填写"
            for rec in rows),
        "resolver_counts": Counter(
            str(rec.get("resolver") or "").strip() for rec in rows
            if str(rec.get("resolver") or "").strip()),
        "rooms": rooms,
        "regions": regions,
        "span": (f"{min(dates)} ~ {max(dates)}" if dates else "未填写"),
    }


_COMPARE_EMPTY = "上周期无记录"
_COMPARE_UNMATCHED = "无法匹配上一周期"
_COMPARE_ZERO_NOTE = "上期为 0，变化率不适用"


def _compare_metric(cur, prev, *, kind="count", polarity="neutral",
                    matched=True, prev_scope_empty=False,
                    empty_note=_COMPARE_EMPTY, current_missing=False):
    """单个指标的上一周期对比结果（静态值；缺失留 None，不写占位）。

    kind: count / float / rate（rate 为 0~1 比值）；
    polarity: neutral / up_good（上升为好）/ up_bad（上升为坏）。
    数值列缺失留 None，原因放在对比状态与缺失标注两列文本里。
    """
    formats = {
        "count": ("#,##0", "+0;-0;0", "+0.0%;-0.0%;0.0%"),
        "float": ("0.0", "+0.0;-0.0;0.0", "+0.0%;-0.0%;0.0%"),
        "rate": ("0.0%", "+0.0%;-0.0%;0.0%", "+0.0%;-0.0%;0.0%"),
    }
    value_fmt, diff_fmt, rate_fmt = formats.get(kind, formats["count"])
    result = {
        "prev": None, "diff": None, "rate": None,
        "status": "无法对比", "note": "", "tone": "muted",
        "value_fmt": value_fmt, "diff_fmt": diff_fmt,
        "rate_fmt": rate_fmt,
    }
    if not matched:
        result["note"] = _COMPARE_UNMATCHED
        return result
    if prev_scope_empty:
        result["note"] = empty_note
        return result
    if kind == "count":
        cur_v = int(cur or 0)
        prev_v = int(prev or 0)
        diff = cur_v - prev_v
    elif kind == "rate":
        cur_v = float(cur or 0)
        prev_v = float(prev or 0)
        diff = round(cur_v - prev_v, 4)
    else:
        cur_v = float(cur or 0)
        prev_v = float(prev or 0)
        diff = round(cur_v - prev_v, 2)
    result["prev"] = prev_v
    result["diff"] = diff
    if prev_v == 0:
        result["status"] = "无法对比"
        result["note"] = _COMPARE_ZERO_NOTE
        result["tone"] = "muted"
        return result
    rate = round((cur_v - prev_v) / prev_v, 3)
    if abs(rate) < 0.0005:
        rate = 0.0
    result["rate"] = rate
    if diff > 0:
        status = "上升"
    elif diff < 0:
        status = "下降"
    else:
        status = "持平"
    result["status"] = status
    if current_missing:
        result["note"] = "本周期无记录"
    if polarity == "up_good":
        if diff > 0:
            tone = "success"
        elif diff < 0:
            tone = "danger"
        else:
            tone = "muted"
    elif polarity == "up_bad":
        if diff > 0:
            tone = "danger"
        elif diff < 0:
            tone = "success"
        else:
            tone = "muted"
    else:
        tone = "info" if diff > 0 else "muted"
    result["tone"] = tone
    return result


def _write_export_side_panel(ws, rows, *, first_row=2, avail_rows=None):
    """在数据表右侧 P:W 写本表统计侧栏，不触碰 A:N 数据区与第 1 行。

    回导解析只认第 1 行表头登记列并按 max_row 逐行扫描；侧栏最多占用
    avail_rows 行（即数据行数），不新增行，因此不改变回导条数、跳过数与
    错误行。返回图表引用所需的行号元数据。
    """
    from collections import Counter
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    total = len(rows)
    if total <= 0 or avail_rows is None:
        return {}
    limit = max(0, min(int(avail_rows), total))
    if limit <= 0:
        return {}

    colors = _EXPORT_COLORS
    yes = sum(1 for rec in rows if _is_resolved_yes(rec))
    no = total - yes
    type_counts = Counter(str(rec.get("issue_type") or "未分类") for rec in rows)
    region_counts = Counter(
        str(rec.get("region") or "").strip() for rec in rows
        if str(rec.get("region") or "").strip())
    response_counts = Counter(
        str(rec.get("response_time") or "").strip() or "未填写" for rec in rows)
    resolver_counts = Counter(
        str(rec.get("resolver") or "").strip() for rec in rows
        if str(rec.get("resolver") or "").strip())
    rooms = {str(rec.get("room_name") or "").strip() for rec in rows
             if str(rec.get("room_name") or "").strip()}
    regions = {str(rec.get("region") or "").strip() for rec in rows
               if str(rec.get("region") or "").strip()}
    dates = []
    for rec in rows:
        d = str(rec.get("occurred_at") or rec.get("created_at") or "").strip()[:10]
        if d:
            dates.append(d)
    span = f"{min(dates)} ~ {max(dates)}" if dates else "未填写"

    records = []

    def _add(kind, **kw):
        records.append({"kind": kind, **kw})

    _add("title", text=f"本表概览 · {ws.title}")
    _add("kpi", label="记录总数", value=total, extra="条", tone="brand")
    _add("kpi", label="已解决", value=yes, extra=_pct_text(yes, total),
         tone="success", ref="yes_row")
    _add("kpi", label="未解决", value=no, extra=_pct_text(no, total),
         tone="warning", ref="no_row")
    _add("kpi", label="球房 / 地区",
         value=f"{len(rooms)} 家 · {len(regions)} 个地区",
         text_value=True, tone="brand")
    _add("kpi", label="时间范围", value=span, text_value=True, tone="muted")
    if len(type_counts) > 1:
        _add("group", label="问题类型分布", col_q="数量", col_r="占比")
        top = type_counts.most_common(5)
        for name, cnt in top:
            _add("dist", label=name, value=cnt, extra=_pct_text(cnt, total),
                 tone="type", raw=name, group="type_rows")
        rest = total - sum(c for _, c in top)
        if rest > 0:
            _add("dist", label=f"其他 {len(type_counts) - len(top)} 类",
                 value=rest, extra=_pct_text(rest, total), tone="muted",
                 group="type_rows")
    if region_counts:
        _add("group", label="地区分布", col_q="数量", col_r="占比")
        top = region_counts.most_common(3)
        for name, cnt in top:
            _add("dist", label=name, value=cnt,
                 extra=_pct_text(cnt, total), tone="body",
                 group="region_rows")
        rest = sum(region_counts.values()) - sum(c for _, c in top)
        if rest > 0:
            _add("dist", label=f"其他 {len(region_counts) - len(top)} 地区",
                 value=rest, extra=_pct_text(rest, total), tone="muted",
                 group="region_rows")
    if response_counts:
        _add("group", label="响应档位", col_q="数量", col_r="占比")
        for name, cnt in response_counts.most_common(3):
            _add("dist", label=name, value=cnt, extra=_pct_text(cnt, total),
                 tone="tier", raw=name)
    if resolver_counts:
        _add("group", label="解决人 TOP", col_q="数量", col_r="占比")
        for name, cnt in resolver_counts.most_common(3):
            _add("dist", label=name, value=cnt, extra=_pct_text(cnt, total),
                 tone="body")
    _add("note", text="注：未解决含「否」、空值及其他写法")

    hair_side = Side(style="thin", color=colors["hair"])
    title_fill = PatternFill("solid", fgColor=colors["brand_900"],
                             bgColor=colors["brand_900"])
    group_fill = PatternFill("solid", fgColor=colors["brand_100"],
                             bgColor=colors["brand_100"])
    panel_fill = PatternFill("solid", fgColor=colors["panel"],
                             bgColor=colors["panel"])
    fill_cache = {}

    def _fill(hex_color):
        f = fill_cache.get(hex_color)
        if f is None:
            f = PatternFill("solid", fgColor=hex_color, bgColor=hex_color)
            fill_cache[hex_color] = f
        return f

    title_font = Font(name=_EXPORT_FONT, size=11, bold=True, color="FFFFFF")
    group_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"])
    label_font = Font(name=_EXPORT_FONT, size=10, color=colors["muted"])
    small_font = Font(name=_EXPORT_FONT, size=9, color=colors["muted"])
    value_fonts = {
        "brand": Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"]),
        "success": Font(name=_EXPORT_FONT, size=10, bold=True,
                        color=colors["success"]),
        "warning": Font(name=_EXPORT_FONT, size=10, bold=True,
                        color=colors["warning"]),
        "info": Font(name=_EXPORT_FONT, size=10, bold=True,
                     color=colors["info"]),
        "muted": Font(name=_EXPORT_FONT, size=10, color=colors["muted"]),
        "body": Font(name=_EXPORT_FONT, size=10, color=colors["text"]),
    }
    left_align = Alignment(horizontal="left", vertical="center", indent=1)
    right_align = Alignment(horizontal="right", vertical="center", indent=1)
    bottom_hair = Border(bottom=hair_side)

    meta = {"used_rows": 0}
    first_col = _SIDEBAR_FIRST_COL
    last_col = _SIDEBAR_LAST_COL
    for offset, spec in enumerate(records):
        if offset >= limit:
            break
        r = first_row + offset
        meta["used_rows"] = offset + 1
        kind = spec["kind"]
        if kind == "note":
            cell = ws.cell(row=r, column=first_col, value=spec["text"])
            cell.font = small_font
            cell.alignment = Alignment(horizontal="left", vertical="center",
                                       indent=1)
            continue
        if kind == "title":
            for c in range(first_col, last_col + 1):
                ws.cell(row=r, column=c).fill = title_fill
            cell = ws.cell(row=r, column=first_col, value=spec["text"])
            cell.font = title_font
            cell.alignment = left_align
            continue
        row_fill = group_fill if kind == "group" else panel_fill
        for c in range(first_col, last_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.fill = row_fill
            cell.border = bottom_hair
        p = ws.cell(row=r, column=first_col, value=spec["label"])
        if kind == "group":
            p.font = group_font
            p.alignment = left_align
            q = ws.cell(row=r, column=first_col + 1,
                        value=spec.get("col_q", ""))
            q.font = small_font
            q.alignment = right_align
            rr = ws.cell(row=r, column=first_col + 2,
                         value=spec.get("col_r", ""))
            rr.font = small_font
            rr.alignment = right_align
            continue
        if kind == "kpi":
            tone = spec.get("tone", "brand")
            p.font = label_font
            p.alignment = left_align
            if spec.get("text_value"):
                q = ws.cell(row=r, column=first_col + 1, value=spec["value"])
                q.font = value_fonts.get(tone, value_fonts["body"])
                q.alignment = left_align
            else:
                q = ws.cell(row=r, column=first_col + 1,
                            value=int(spec["value"]))
                q.font = value_fonts.get(tone, value_fonts["brand"])
                q.alignment = right_align
                q.number_format = "#,##0"
                rr = ws.cell(row=r, column=first_col + 2,
                             value=spec.get("extra", ""))
                rr.font = value_fonts.get(tone, value_fonts["muted"])
                rr.alignment = right_align
            if spec.get("ref"):
                meta[spec["ref"]] = r
            continue
        tone = spec.get("tone", "body")
        if tone == "type":
            fg, bg = _type_color(spec.get("raw"))
            p.font = Font(name=_EXPORT_FONT, size=10, bold=True, color=fg)
            p.fill = _fill(bg)
            meta.setdefault("bar_colors", []).append(fg)
        elif tone == "tier":
            tier_key = _response_tone(spec.get("raw"))
            p.font = value_fonts.get(tier_key, value_fonts["muted"])
        else:
            p.font = value_fonts.get(tone, value_fonts["body"])
        p.alignment = left_align
        q = ws.cell(row=r, column=first_col + 1, value=int(spec["value"]))
        q.font = value_fonts["body"]
        q.alignment = right_align
        q.number_format = "#,##0"
        rr = ws.cell(row=r, column=first_col + 2, value=spec.get("extra", ""))
        rr.font = small_font
        rr.alignment = right_align
        grp = spec.get("group")
        if grp:
            if grp in meta:
                meta[grp] = (meta[grp][0], r)
            else:
                meta[grp] = (r, r)
    return meta


_SIDEBAR_WIDTHS_COMPARE = (22, 14, 12, 14, 11, 11, 13, 24)


def _write_compare_side_panel(ws, rows, *, compare, first_row=2,
                              avail_rows=None, first_col=None,
                              col_widths=_SIDEBAR_WIDTHS_COMPARE, title=None):
    """上一周期对比版统计块（仅当导出指定周期时启用）。

    默认 P:W = 指标 / 本周期 / 占比说明 / 上一周期 / 差额 / 变化率 /
    对比状态 / 缺失标注；统计 sheet 复用同一布局写 A:H，字段命名与数值
    格式完全一致。数值列缺失留 None（不写 0/— 占位），原因写在状态与
    标注两列文本里；数据 sheet 传入 avail_rows=数据行数，保证只占已有
    数据行、不扩 max_row（回导零影响）。
    """
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    total = len(rows)
    if total <= 0:
        return {}

    colors = _EXPORT_COLORS
    cur = _sheet_metrics(rows)
    matched = bool(compare.get("matched"))
    prev = _sheet_metrics(compare.get("prev_rows") or []) if matched else None
    prev_empty = bool(matched and prev is not None and prev["total"] == 0)
    empty_note = compare.get("empty_note") or _COMPARE_EMPTY
    cur_label = compare.get("current_label") or ""
    prev_label = compare.get("previous_label") or "无法匹配"
    types = cur["type_counts"]
    regions = cur["region_counts"]
    responses = cur["response_counts"]
    resolvers = cur["resolver_counts"]
    ptypes = prev["type_counts"] if prev else {}
    pregions = prev["region_counts"] if prev else {}
    presponses = prev["response_counts"] if prev else {}
    presolvers = prev["resolver_counts"] if prev else {}
    total = cur["total"]

    def metric(cur_val, prev_val, *, kind="count", polarity="neutral"):
        return _compare_metric(
            cur_val, prev_val, kind=kind, polarity=polarity,
            matched=matched, prev_scope_empty=prev_empty,
            empty_note=empty_note)

    plan = []

    def add_row(kind, **kw):
        plan.append({"kind": kind, **kw})

    _TEXT_FMTS = {"value_fmt": "@", "diff_fmt": "@", "rate_fmt": "@"}

    def text_cmp(prev_text):
        """文本指标：缺失口径与数值指标一致，有值时标「不适用」。"""
        base = {"prev": None, "diff": None, "rate": None, "tone": "muted",
                **_TEXT_FMTS}
        if not matched:
            return {**base, "status": "无法对比", "note": _COMPARE_UNMATCHED}
        if prev_empty:
            return {**base, "status": "无法对比", "note": empty_note}
        return {**base, "prev": prev_text, "status": "不适用",
                "note": "文本项，不参与数值对比"}

    def add_kpi(label, cur_val, extra, tone, kind, polarity,
                prev_val=None, text_value=False, ref=None, prev_text=None):
        if text_value:
            cmp = text_cmp(prev_text)
        else:
            cmp = metric(cur_val, prev_val, kind=kind, polarity=polarity)
        add_row("kpi", label=label, cur=cur_val, extra=extra, tone=tone,
                text_value=text_value, cmp=cmp, ref=ref)

    add_kpi("记录总数", total, "条", "brand", "count", "neutral",
            prev["total"] if prev else None)
    add_kpi("已解决", cur["yes"], _pct_text(cur["yes"], total), "success",
            "count", "up_good", prev["yes"] if prev else None, ref="yes_row")
    add_kpi("未解决", cur["no"], _pct_text(cur["no"], total), "warning",
            "count", "up_bad", prev["no"] if prev else None, ref="no_row")
    add_kpi("已解决率", cur["yes_rate"], "精确=是", "success",
            "rate", "up_good", prev["yes_rate"] if prev else None)
    add_kpi("未解决率", cur["no_rate"], "含否/空值/其它", "warning",
            "rate", "up_bad", prev["no_rate"] if prev else None)
    avg = (total / len(types)) if types else 0.0
    prev_avg = (prev["total"] / len(ptypes)) if (prev and ptypes) else 0.0
    add_kpi("平均每类数量", avg, f"{len(types)} 个类型", "body",
            "float", "neutral", prev_avg if prev else None)
    add_kpi("球房数", len(cur["rooms"]), "按名称去重", "brand", "count",
            "neutral", len(prev["rooms"]) if prev else None)
    add_kpi("地区数", len(cur["regions"]), "按名称去重", "brand", "count",
            "neutral", len(prev["regions"]) if prev else None)
    top_types = types.most_common(1) if types else []
    top_name, top_cnt = (top_types[0] if top_types else ("无", 0))
    prev_top = ptypes.most_common(1)[0][0] if ptypes else "无"
    add_kpi("最多问题类型", top_name,
            f"{top_cnt} 条 · {_pct_text(top_cnt, total)}" if types else "—",
            "body", "count", "neutral", text_value=True, prev_text=prev_top)
    add_kpi("时间范围", cur["span"], "", "muted", "count", "neutral",
            text_value=True, prev_text=prev["span"] if prev else None)
    if len(types) > 1:
        add_row("group", label="问题类型分布")
        top = types.most_common(5)
        for name, cnt in top:
            add_row("dist", label=name, cur=cnt,
                    extra=_pct_text(cnt, total), tone="type", raw=name,
                    cmp=metric(cnt, ptypes.get(name, 0)), group="type_rows")
        rest = total - sum(c for _, c in top)
        if rest > 0:
            prev_rest = (prev["total"]
                         - sum(ptypes.get(n, 0) for n, _ in top)
                         if prev else 0)
            add_row("dist", label=f"其他 {len(types) - len(top)} 类",
                    cur=rest, extra=_pct_text(rest, total), tone="muted",
                    cmp=metric(rest, max(0, prev_rest)), group="type_rows")
    if regions:
        add_row("group", label="地区分布")
        top = regions.most_common(3)
        for name, cnt in top:
            add_row("dist", label=name, cur=cnt,
                    extra=_pct_text(cnt, total), tone="body",
                    cmp=metric(cnt, pregions.get(name, 0)), group="region_rows")
        rest = sum(regions.values()) - sum(c for _, c in top)
        if rest > 0:
            prev_rest = (sum(pregions.values())
                         - sum(pregions.get(n, 0) for n, _ in top)
                         if prev else 0)
            add_row("dist", label=f"其他 {len(regions) - len(top)} 地区",
                    cur=rest, extra=_pct_text(rest, total), tone="muted",
                    cmp=metric(rest, max(0, prev_rest)), group="region_rows")
    if responses:
        add_row("group", label="响应档位")
        for name, cnt in responses.most_common(3):
            add_row("dist", label=name, cur=cnt,
                    extra=_pct_text(cnt, total), tone="tier", raw=name,
                    cmp=metric(cnt, presponses.get(name, 0)))
    if resolvers:
        add_row("group", label="解决人 TOP")
        for name, cnt in resolvers.most_common(3):
            add_row("dist", label=name, cur=cnt,
                    extra=_pct_text(cnt, total), tone="body",
                    cmp=metric(cnt, presolvers.get(name, 0)))
    add_row("note",
            text="注：已解决仅统计精确值「是」；差额=本周期-上一周期，"
                 "变化率=(本周期-上一周期)/上一周期，上期为0时不计算；"
                 "无法匹配、上周期无记录或上期为0时数值留空并标注")

    if avail_rows is None:
        limit = len(plan)
    else:
        limit = max(0, min(int(avail_rows), total))
    if limit <= 0:
        return {}

    cur_label = compare.get("current_label") or ""
    prev_label = compare.get("previous_label") or "无法匹配"
    block_title = title or f"本表概览 · {ws.title}"
    first_col = _SIDEBAR_FIRST_COL if first_col is None else int(first_col)
    last_col = first_col + 7

    hair_side = Side(style="thin", color=colors["hair"])
    title_fill = PatternFill("solid", fgColor=colors["brand_900"],
                             bgColor=colors["brand_900"])
    group_fill = PatternFill("solid", fgColor=colors["brand_100"],
                             bgColor=colors["brand_100"])
    panel_fill = PatternFill("solid", fgColor=colors["panel"],
                             bgColor=colors["panel"])
    fill_cache = {}

    def _fill(hex_color):
        f = fill_cache.get(hex_color)
        if f is None:
            f = PatternFill("solid", fgColor=hex_color, bgColor=hex_color)
            fill_cache[hex_color] = f
        return f

    title_font = Font(name=_EXPORT_FONT, size=11, bold=True, color="FFFFFF")
    head_font = Font(name=_EXPORT_FONT, size=9, bold=True, color="FFFFFF")
    group_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"])
    label_font = Font(name=_EXPORT_FONT, size=10, color=colors["muted"])
    small_font = Font(name=_EXPORT_FONT, size=9, color=colors["muted"])
    warn_small = Font(name=_EXPORT_FONT, size=9, color=colors["warning"])
    value_fonts = {
        "brand": Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"]),
        "success": Font(name=_EXPORT_FONT, size=9, bold=True,
                        color=colors["success"]),
        "warning": Font(name=_EXPORT_FONT, size=9, bold=True,
                        color=colors["warning"]),
        "info": Font(name=_EXPORT_FONT, size=9, bold=True,
                     color=colors["info"]),
        "danger": Font(name=_EXPORT_FONT, size=9, bold=True,
                       color=colors["danger"]),
        "muted": Font(name=_EXPORT_FONT, size=10, color=colors["muted"]),
        "body": Font(name=_EXPORT_FONT, size=10, color=colors["text"]),
    }
    current_fonts = {
        "brand": Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"]),
        "success": Font(name=_EXPORT_FONT, size=10, bold=True,
                        color=colors["success"]),
        "warning": Font(name=_EXPORT_FONT, size=10, bold=True,
                        color=colors["warning"]),
        "muted": Font(name=_EXPORT_FONT, size=10, color=colors["muted"]),
        "body": Font(name=_EXPORT_FONT, size=10, color=colors["text"]),
    }
    left_align = Alignment(horizontal="left", vertical="center", indent=1)
    right_align = Alignment(horizontal="right", vertical="center", indent=1)
    center_align = Alignment(horizontal="center", vertical="center",
                             wrap_text=True)
    bottom_hair = Border(bottom=hair_side)

    if col_widths:
        for offset, width in enumerate(col_widths):
            ws.column_dimensions[
                get_column_letter(first_col + offset)].width = width

    meta = {"used_rows": 0}
    header_row = first_row
    meta["used_rows"] = 1
    for c in range(first_col, last_col + 1):
        ws.cell(row=header_row, column=c).fill = title_fill
    p = ws.cell(row=header_row, column=first_col, value=block_title)
    p.font = title_font
    p.alignment = left_align
    heads = (f"本周期\n{cur_label}", "占比/说明",
             f"上一周期\n{prev_label}", "差额", "变化率",
             "对比状态", "缺失标注")
    for off, text in enumerate(heads, 1):
        cell = ws.cell(row=header_row, column=first_col + off, value=text)
        cell.font = head_font
        cell.alignment = center_align
    h = ws.row_dimensions[header_row].height
    ws.row_dimensions[header_row].height = max(float(h or 15), 34.0)

    for spec in plan:
        if meta["used_rows"] >= limit:
            break
        r = first_row + meta["used_rows"]
        meta["used_rows"] += 1
        if ws.row_dimensions[r].height is None:
            ws.row_dimensions[r].height = 22
        kind = spec["kind"]
        if kind == "note":
            cell = ws.cell(row=r, column=first_col, value=spec["text"])
            cell.font = small_font
            cell.alignment = Alignment(horizontal="left", vertical="center",
                                       indent=1)
            continue
        row_fill = group_fill if kind == "group" else panel_fill
        for c in range(first_col, last_col + 1):
            cell = ws.cell(row=r, column=c)
            cell.fill = row_fill
            cell.border = bottom_hair
        p = ws.cell(row=r, column=first_col, value=spec["label"])
        if kind == "group":
            p.font = group_font
            p.alignment = left_align
            q = ws.cell(row=r, column=first_col + 1, value="数量")
            q.font = small_font
            q.alignment = right_align
            rr = ws.cell(row=r, column=first_col + 2, value="占比")
            rr.font = small_font
            rr.alignment = right_align
            continue
        cmp = spec["cmp"]
        if kind == "kpi":
            tone = spec.get("tone", "brand")
            p.font = label_font
            p.alignment = left_align
            if spec.get("text_value"):
                q = ws.cell(row=r, column=first_col + 1, value=spec["cur"])
                q.font = current_fonts.get(tone, current_fonts["body"])
                q.alignment = left_align
                if spec.get("extra"):
                    rr = ws.cell(row=r, column=first_col + 2,
                                 value=spec.get("extra", ""))
                    rr.font = small_font
                    rr.alignment = right_align
            else:
                if cmp.get("value_fmt") == "#,##0":
                    cur_value = int(spec["cur"])
                else:
                    cur_value = float(spec["cur"])
                q = ws.cell(row=r, column=first_col + 1, value=cur_value)
                q.font = current_fonts.get(tone, current_fonts["brand"])
                q.alignment = right_align
                q.number_format = cmp.get("value_fmt", "#,##0")
                rr = ws.cell(row=r, column=first_col + 2,
                             value=spec.get("extra", ""))
                rr.font = current_fonts.get(tone, current_fonts["muted"])
                rr.alignment = right_align
            if spec.get("ref"):
                meta[spec["ref"]] = r
        else:
            tone = spec.get("tone", "body")
            if tone == "type":
                fg, bg = _type_color(spec.get("raw"))
                p.font = Font(name=_EXPORT_FONT, size=10, bold=True, color=fg)
                p.fill = _fill(bg)
                meta.setdefault("bar_colors", []).append(fg)
            elif tone == "tier":
                key = _response_tone(spec.get("raw"))
                p.font = value_fonts.get(key, current_fonts["muted"])
            else:
                p.font = current_fonts.get(tone, current_fonts["body"])
            p.alignment = left_align
            q = ws.cell(row=r, column=first_col + 1, value=int(spec["cur"]))
            q.font = current_fonts["body"]
            q.alignment = right_align
            q.number_format = "#,##0"
            rr = ws.cell(row=r, column=first_col + 2,
                         value=spec.get("extra", ""))
            rr.font = small_font
            rr.alignment = right_align
            grp = spec.get("group")
            if grp:
                if grp in meta:
                    meta[grp] = (meta[grp][0], r)
                else:
                    meta[grp] = (r, r)

        # 对比列 S..W：数值缺失留空（None），状态/标注用文本说明
        tone_key = cmp.get("tone", "muted")
        dtone = value_fonts.get(tone_key, value_fonts["muted"])
        s = ws.cell(row=r, column=first_col + 3, value=cmp.get("prev"))
        if cmp.get("prev") is None:
            s.font = small_font
        else:
            s.font = current_fonts["body"]
            s.number_format = cmp.get("value_fmt", "@")
        s.alignment = (left_align if spec.get("text_value") else right_align)
        t = ws.cell(row=r, column=first_col + 4, value=cmp.get("diff"))
        t.font = dtone if cmp.get("diff") is not None else small_font
        t.alignment = right_align
        if cmp.get("diff") is not None:
            t.number_format = cmp.get("diff_fmt", "+0;-0;0")
        u = ws.cell(row=r, column=first_col + 5, value=cmp.get("rate"))
        u.font = dtone if cmp.get("rate") is not None else small_font
        u.alignment = right_align
        if cmp.get("rate") is not None:
            u.number_format = cmp.get("rate_fmt", "+0.0%;-0.0%;0.0%")
        status = cmp.get("status", "")
        v = ws.cell(row=r, column=first_col + 6, value=status)
        if status in ("上升", "下降", "持平"):
            v.font = dtone
        elif status == "不适用":
            v.font = small_font
        else:
            v.font = warn_small
        v.alignment = center_align
        w = ws.cell(row=r, column=first_col + 7,
                    value=cmp.get("note") or None)
        w.font = warn_small if cmp.get("note") else small_font
        w.alignment = left_align
    return meta


def _add_export_side_charts(ws, meta, *, first_row=2):
    """按侧栏统计在下方补解决状态饼图与类型/地区柱图。

    图表是浮动对象，不占单元格、不改变 max_row，也不影响回导扫描。
    """
    if not meta:
        return
    yes_row = meta.get("yes_row")
    no_row = meta.get("no_row")
    if not (yes_row and no_row and no_row > yes_row):
        return
    from openpyxl.chart import BarChart, PieChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.marker import DataPoint
    from openpyxl.chart.shapes import GraphicalProperties
    from openpyxl.drawing.line import LineProperties

    colors = _EXPORT_COLORS
    anchor = first_row + int(meta.get("used_rows", 0)) + 1
    val_col = _SIDEBAR_FIRST_COL + 1
    cat_col = _SIDEBAR_FIRST_COL

    def _point(idx, color):
        dp = DataPoint(idx=idx)
        dp.graphicalProperties = GraphicalProperties(
            solidFill=color,
            ln=LineProperties(solidFill="FFFFFF", w=15875))
        return dp

    pie = PieChart()
    pie.title = _chart_title("解决状态", size=10)
    pie.add_data(Reference(ws, min_col=val_col, min_row=yes_row,
                           max_row=no_row), titles_from_data=False)
    pie.set_categories(Reference(ws, min_col=cat_col, min_row=yes_row,
                                 max_row=no_row))
    pie.series[0].data_points = [
        _point(0, colors["success"]), _point(1, colors["warning"])]
    pie.dLbls = DataLabelList()
    pie.dLbls.showPercent = True
    pie.dLbls.showVal = False
    pie.dLbls.showCatName = False
    pie.dLbls.showSerName = False
    pie.dLbls.showLegendKey = False
    pie.dLbls.position = "bestFit"
    pie.dLbls.txPr = _chart_rich_text(8, colors["text"])
    pie.legend.position = "r"
    pie.legend.txPr = _chart_rich_text(8, colors["muted"])
    pie.width = 7.5
    pie.height = 5.5
    ws.add_chart(pie, f"P{anchor}")

    bar_span = meta.get("type_rows") or meta.get("region_rows")
    if not bar_span or bar_span[1] <= bar_span[0]:
        return
    start, end = bar_span
    bar = BarChart()
    bar.type = "col"
    bar.style = None
    bar.gapWidth = 60
    bar.overlap = 0
    bar.title = _chart_title(
        "问题类型分布" if meta.get("type_rows") else "地区分布", size=10)
    bar.add_data(Reference(ws, min_col=val_col, min_row=start,
                           max_row=end), titles_from_data=False)
    bar.set_categories(Reference(ws, min_col=cat_col, min_row=start,
                                 max_row=end))
    bar.legend = None
    bar.x_axis.delete = False
    bar.y_axis.delete = False
    bar.x_axis.majorTickMark = "none"
    bar.y_axis.majorTickMark = "none"
    bar.x_axis.txPr = _chart_rich_text(8, colors["muted"])
    bar.y_axis.txPr = _chart_rich_text(8, colors["muted"])
    bar.y_axis.majorGridlines.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["grid"]))
    bar.y_axis.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["axis"]))
    bar.x_axis.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["axis"]))
    series = bar.series[0]
    series.graphicalProperties = GraphicalProperties(
        solidFill=colors["brand_600"])
    series.graphicalProperties.line = LineProperties(
        solidFill=colors["brand_600"])
    point_colors = meta.get("bar_colors") if meta.get("type_rows") else None
    if point_colors:
        series.data_points = [_point(i, c) for i, c in enumerate(point_colors)]
    if end - start + 1 <= 8:
        bar.dLbls = DataLabelList()
        bar.dLbls.showVal = True
        bar.dLbls.position = "outEnd"
        bar.dLbls.numFmt = "0"
        bar.dLbls.txPr = _chart_rich_text(8, colors["muted"])
    bar.width = 7.5
    bar.height = 5.5
    ws.add_chart(bar, f"P{anchor + 12}")


def _write_export_sheet(ws, rows, *, on_row=None, is_cancelled=None,
                        tab_color=None, compare=None, compare_full=False):
    """写导出 sheet：可读性样式 + 数据行 + 列宽 + 冻结/筛选/打印设置

    视觉规范：深青表头白字 + medium 强调分隔线、隔行浅底（第 3/5/7…行）、
    仅横线与外框（去网格线后靠留白分列）、长文本换行并按列宽估算行高。
    彩色编码：问题类型按枚举调色板着浅底标签色；是否解决按语义色
    （是=绿粗体浅底，否=琥珀粗体浅底，空值/脏值中性灰常规）；响应档位
    按快慢分色（快=绿、中=蓝、慢=琥珀）；时间与人员元信息降权灰色。
    右侧 P:W 写本表统计侧栏（指标卡 + 类型/地区/响应/解决人分布 + 口径标注）
    并悬挂解决状态饼图与分布柱图，不占 A:N 数据区、不新增行，回导不受影响。
    传入 compare 时改为「上一周期对比」版侧栏：每个指标补充上一周期数值、
    差额、变化率、对比状态与缺失标注（字段名/数值格式与统计 sheet 一致）；
    compare_full=True（类型 sheet 不参与回导）允许侧栏完整展开。
    所有数据保持字符串 + '@' 文本格式，桌号 9-8/290-00、周期、时间不会被
    Excel/WPS 改格式；表头文本/顺序、第 1 行表头第 2 行起数据与回导口径一致。
    周期列按发生时间动态归属，与列表筛选口径一致；on_row 每写完一条调用
    供进度上报，is_cancelled 返回真时立即停写并返回 False。
    """
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    colors = _EXPORT_COLORS
    headers = _adb()._EXPORT_HEADERS
    last_col = len(headers)

    # 边框只画横线与外框：去网格线后视觉更轻，打印省墨；Side 与 Border 复用
    no_side = Side()
    edge_side = Side(style="thin", color=colors["border"])
    hair_side = Side(style="thin", color=colors["hair"])
    rule_side = Side(style="medium", color=colors["rule"])
    border_cache = {}

    def _border(tag, first=False, last=False):
        key = (tag, bool(first), bool(last))
        cached = border_cache.get(key)
        if cached is not None:
            return cached
        if tag == "head":
            sides = dict(top=edge_side, bottom=rule_side)
        elif tag == "hair":
            sides = dict(bottom=hair_side)
        elif tag == "last":
            sides = dict(bottom=edge_side)
        else:
            sides = {}
        result = Border(
            left=edge_side if first else no_side,
            right=edge_side if last else no_side,
            top=sides.get("top", no_side),
            bottom=sides.get("bottom", no_side))
        border_cache[key] = result
        return result

    # 样式对象在循环外一次性创建：5000+ 行时避免逐格新建 Font/Fill
    head_fill = PatternFill("solid", fgColor=colors["brand_700"],
                            bgColor=colors["brand_700"])
    zebra_fill = PatternFill("solid", fgColor=colors["zebra"],
                             bgColor=colors["zebra"])
    yes_fill = PatternFill("solid", fgColor=colors["success_bg"],
                           bgColor=colors["success_bg"])
    no_fill = PatternFill("solid", fgColor=colors["warning_bg"],
                          bgColor=colors["warning_bg"])
    head_font = Font(name=_EXPORT_FONT, size=10, bold=True, color="FFFFFF")
    role_fonts = {
        "key": Font(name=_EXPORT_FONT, size=10, color=colors["brand_900"]),
        "body": Font(name=_EXPORT_FONT, size=10, color=colors["text"]),
        "muted": Font(name=_EXPORT_FONT, size=10, color=colors["muted"]),
    }
    status_font = role_fonts["muted"]
    yes_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                    color=colors["success"])
    # 「否」属待处理状态：琥珀色加粗 + 浅底，与已解决形成红绿灯式对比
    no_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                   color=colors["warning"])
    tier_fonts = {
        "success": Font(name=_EXPORT_FONT, size=10, color=colors["success"]),
        "info": Font(name=_EXPORT_FONT, size=10, color=colors["info"]),
        "warning": Font(name=_EXPORT_FONT, size=10, color=colors["warning"]),
        "muted": role_fonts["muted"],
    }
    type_fill_cache = {}
    type_font_cache = {}

    def _type_fill(hex_color):
        f = type_fill_cache.get(hex_color)
        if f is None:
            f = PatternFill("solid", fgColor=hex_color, bgColor=hex_color)
            type_fill_cache[hex_color] = f
        return f

    def _type_font(hex_color):
        f = type_font_cache.get(hex_color)
        if f is None:
            f = Font(name=_EXPORT_FONT, size=10, bold=True, color=hex_color)
            type_font_cache[hex_color] = f
        return f

    # 对齐对象也按列复用；左对齐文字加 1 字符缩进，与边框留出呼吸间距
    aligns = {}
    widths = {}
    roles = {}
    for col_key, _header in headers:
        width, align, wrap, role = _EXPORT_COLUMN_LAYOUT.get(
            col_key, (16, "left", True, "body"))
        widths[col_key] = width
        roles[col_key] = role
        if align == "left":
            aligns[col_key] = Alignment(
                horizontal="left",
                vertical="top" if wrap else "center",
                wrap_text=wrap, indent=1)
        else:
            aligns[col_key] = Alignment(
                horizontal="center", vertical="center", wrap_text=wrap)
    header_align = Alignment(horizontal="center", vertical="center",
                             wrap_text=True)

    for c, (_key, header) in enumerate(headers, 1):
        cell = ws.cell(row=1, column=c, value=header)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = header_align
        cell.number_format = "@"
        cell.border = _border("head", first=(c == 1), last=(c == last_col))
        note = _EXPORT_HEADER_NOTES.get(_key)
        if note:
            cell.comment = Comment(note, "AutoWork", width=260, height=90)
    ws.row_dimensions[1].height = 28

    total_rows = len(rows)
    for r, rec in enumerate(rows, 2):
        if is_cancelled is not None and is_cancelled():
            return False
        # 奇数列行（第 3、5…行）铺浅底，偶数行白底；状态色填充在之后覆盖
        row_fill = zebra_fill if r % 2 == 1 else None
        row_tag = "last" if r == total_rows + 1 else "hair"
        for c, (key, _h) in enumerate(headers, 1):
            val = rec.get(key) or ""
            # 周期不落库，按发生时间实时归属，保证导出与列表筛选是同一个口径
            if key == "cycle_start":
                cs = _adb()._record_cycle(rec.get("occurred_at"),
                                   rec.get("created_at"))
                val = _adb().cycle_label(cs) if cs else ""
            text = str(val)
            cell = ws.cell(row=r, column=c, value=text)
            if cell.data_type == "f":
                # '=' 开头的备注文本不能被 openpyxl 写成公式（两端都会显示错误）
                cell.data_type = "s"
            cell.number_format = "@"
            cell.alignment = aligns[key]
            cell.border = _border(row_tag, first=(c == 1),
                                  last=(c == last_col))
            font, fill = role_fonts.get(roles[key], role_fonts["body"]), row_fill
            role = roles[key]
            if role == "type":
                if text.strip():
                    fg, bg = _type_color(text)
                    font = _type_font(fg)
                    fill = _type_fill(bg)
                else:
                    font = status_font
            elif role == "status":
                # 与统计表共用「精确等于 是」的口径，不做 strip；脏值不冒充「否」
                if _is_resolved_yes(rec):
                    font, fill = yes_font, yes_fill
                elif text == "否":
                    font, fill = no_font, no_fill
                else:
                    font = status_font
            elif role == "tier":
                font = tier_fonts.get(_response_tone(text), status_font)
            cell.font = font
            if fill is not None:
                cell.fill = fill
        ws.row_dimensions[r].height = _estimate_row_height(rec, headers)
        if on_row is not None:
            on_row(r - 1, total_rows)

    # 列宽与呈现规格同源：增删列时只改 _EXPORT_HEADERS 与布局表
    for c, (key, _h) in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(c)].width = widths[key]
    ws.freeze_panes = "A2"
    # 只有存在数据行时才加自动筛选：空表（含 0 条时仅表头）加筛选没有意义
    if rows:
        ws.auto_filter.ref = (
            f"A1:{get_column_letter(last_col)}{total_rows + 1}")
        # 右侧统计侧栏 + 悬浮图表：只占已有数据行，不扩 max_row，回导零影响。
        # 指定周期导出时改为「上一周期对比」版侧栏，全部周期不输出对比。
        if compare is not None:
            # 主表（worksheet[0]）有回导扫描约束，侧栏不得超出数据行；
            # 类型 sheet 不参与回导，允许侧栏完整展开（小样本 sheet 也能
            # 看到全部分布对比），因此按 compare_full 传入不设行数上限。
            meta = _write_compare_side_panel(
                ws, rows, compare=compare, first_row=2,
                avail_rows=None if compare_full else total_rows)
        else:
            for col, width in zip(_SIDEBAR_COLUMNS, _SIDEBAR_WIDTHS):
                ws.column_dimensions[col].width = width
            meta = _write_export_side_panel(ws, rows, first_row=2,
                                            avail_rows=total_rows)
        _add_export_side_charts(ws, meta, first_row=2)
    ws.sheet_properties.tabColor = tab_color or colors["brand_600"]
    ws.sheet_view.zoomScale = 90
    _apply_print_setup(
        ws, title_rows="1:1",
        print_area=f"A1:{get_column_letter(last_col)}{total_rows + 1}")
    return True


def _chart_rich_text(size, color, bold=False):
    """图表文本属性（字体/字号/颜色）：图表不认 styles.Font，只认 DrawingML。"""
    from openpyxl.chart.text import RichText
    from openpyxl.drawing.text import (
        CharacterProperties, Font as DrawingFont, Paragraph,
        ParagraphProperties)

    def _props():
        rpr = CharacterProperties(sz=int(size * 100), b=bool(bold))
        rpr.solidFill = color
        # 西文与东亚文字都指定微软雅黑，中文标题不落到主题默认宋体
        font = DrawingFont(typeface=_EXPORT_FONT)
        rpr.latin = font
        rpr.ea = font
        return rpr

    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=_props()),
                                 endParaRPr=_props())])


def _chart_title(text, *, size=12, color=None, bold=True):
    from openpyxl.chart.text import Text
    from openpyxl.chart.title import Title
    color = color or _EXPORT_COLORS["text"]
    return Title(tx=Text(rich=_chart_rich_text(size, color, bold)))


def _write_stats_sheet(wb, rows, compare=None):
    """统计图表 sheet：类型×状态数据表 + 类型数量柱状图 + 解决状态饼图

    布局：A1:D{last} 数据表（含合计行），F2 起柱状图；合计行下空一行后
    在 A 列放 已解决/未解决 两行供饼图引用，饼图锚定 D 列，A 列底部写三行
    口径注释（不合并单元格、不参与任何图表 Reference）。数据行位与图表引用
    全部由 last/pr 推导，不允许插入标题横幅行——否则柱图会把合计当类型。
    样式与主表统一：深青表头白字、斑马纹、仅横线+外框、数字右对齐，
    图表全部显式指定配色/字体，不依赖内置 style。注释下方 A:C 列追加
    「关键指标」与「地区分布」两块彩色统计（静态值，不参与图表引用）。
    传入 compare 时在既有内容与图表区下方 A:H 追加「上一周期数据对比」块，
    字段命名与数值格式复用数据 sheet 的对比侧栏；A1:D 类型表、合计行、
    饼图源与图表引用位置保持不变。
    """
    # 没有数据就不建统计 sheet：空图表的坐标轴没有意义，还会让人误判统计失败
    if not rows:
        return
    from openpyxl.chart import BarChart, PieChart, Reference
    from openpyxl.chart.label import DataLabelList
    from openpyxl.chart.marker import DataPoint
    from openpyxl.chart.shapes import GraphicalProperties
    from openpyxl.drawing.line import LineProperties
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    colors = _EXPORT_COLORS
    ws = wb.create_sheet("统计图表")
    # 统计各类型 总数/已解决/未解决；判定与主表着色共用 _is_resolved_yes
    counts = {}
    for rec in rows:
        t = str(rec.get("issue_type") or "未分类")
        item = counts.setdefault(t, [0, 0, 0])
        item[0] += 1
        if _is_resolved_yes(rec):
            item[1] += 1
        else:
            item[2] += 1
    # 按总数降序；并列时按类型名排序，同一批数据两次导出的并列顺序保持稳定
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1][0], kv[0]))
    # 关键指标与地区分布口径：球房/地区按去空白去重，地区空值不计入分布
    rooms = {str(rec.get("room_name") or "").strip() for rec in rows
             if str(rec.get("room_name") or "").strip()}
    from collections import Counter
    region_counts = Counter(
        str(rec.get("region") or "").strip() for rec in rows
        if str(rec.get("region") or "").strip())

    no_side = Side()
    edge_side = Side(style="thin", color=colors["border"])
    hair_side = Side(style="thin", color=colors["hair"])
    rule_side = Side(style="medium", color=colors["rule"])
    border_cache = {}

    def _border(tag, first=False, last=False):
        key = (tag, bool(first), bool(last))
        cached = border_cache.get(key)
        if cached is not None:
            return cached
        top = bottom = no_side
        if tag == "head":
            top, bottom = edge_side, rule_side
        elif tag == "subhead":
            top, bottom = edge_side, edge_side
        elif tag == "hair":
            bottom = hair_side
        elif tag == "last":
            bottom = edge_side
        elif tag == "total":
            top, bottom = rule_side, edge_side
        result = Border(left=edge_side if first else no_side,
                        right=edge_side if last else no_side,
                        top=top, bottom=bottom)
        border_cache[key] = result
        return result

    head_fill = PatternFill("solid", fgColor=colors["brand_700"],
                            bgColor=colors["brand_700"])
    zebra_fill = PatternFill("solid", fgColor=colors["zebra"],
                             bgColor=colors["zebra"])
    total_fill = PatternFill("solid", fgColor=colors["brand_050"],
                             bgColor=colors["brand_050"])
    head_font = Font(name=_EXPORT_FONT, size=10, bold=True, color="FFFFFF")
    type_font = Font(name=_EXPORT_FONT, size=10, color=colors["text"])
    count_font = Font(name=_EXPORT_FONT, size=10, color=colors["text"])
    yes_font = Font(name=_EXPORT_FONT, size=10, color=colors["success"])
    # 未解决用琥珀色区分（与数据表「否」一致），让待办规模一眼可见
    no_font = Font(name=_EXPORT_FONT, size=10, color=colors["warning"])
    total_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                      color=colors["brand_900"])
    type_head_align = Alignment(horizontal="left", vertical="center",
                                wrap_text=True, indent=1)
    type_align = Alignment(horizontal="left", vertical="center",
                           wrap_text=True, indent=1)
    # 数字列右对齐：表头与数字同向，避免居中表头配右齐数字的错位感
    num_align = Alignment(horizontal="right", vertical="center", indent=1)

    for c, h in enumerate(("类型", "数量", "已解决", "未解决"), 1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = type_head_align if c == 1 else num_align
        cell.border = _border("head", first=(c == 1), last=(c == 4))
    ws.row_dimensions[1].height = 26

    total = total_yes = total_no = 0
    for r, (t, (n, yes, no)) in enumerate(ordered, 2):
        for c, val in enumerate((t, n, yes, no), 1):
            cell = ws.cell(row=r, column=c, value=val)
            if c == 1:
                cell.font = type_font
                cell.alignment = type_align
            else:
                cell.font = yes_font if c == 3 else no_font if c == 4 else count_font
                cell.alignment = num_align
                cell.number_format = "#,##0"
            cell.border = _border("hair", first=(c == 1), last=(c == 4))
            if r % 2 == 1:
                cell.fill = zebra_fill
        ws.row_dimensions[r].height = 22
        total += n
        total_yes += yes
        total_no += no

    # 合计行号：第 1 行表头 + len(ordered) 条类型数据行之后。
    # 原实现写 len(ordered)+1 会把最后一条类型行覆盖成「合计」，柱图也漏掉该类型。
    last = len(ordered) + 2
    for c, val in enumerate(("合计", total, total_yes, total_no), 1):
        cell = ws.cell(row=last, column=c, value=val)
        cell.font = total_font
        cell.fill = total_fill
        cell.alignment = type_align if c == 1 else num_align
        cell.border = _border("total", first=(c == 1), last=(c == 4))
        if c > 1:
            cell.number_format = "#,##0"
    ws.row_dimensions[last].height = 24

    # 饼图数据源：与合计行空一行，避免「状态/数量」紧贴合计被当成第 5 列数据
    pr = last + 3
    for c, h in enumerate(("状态", "数量"), 1):
        cell = ws.cell(row=pr - 1, column=c, value=h)
        cell.font = head_font
        cell.fill = head_fill
        cell.alignment = type_head_align if c == 1 else num_align
        cell.border = _border("subhead", first=(c == 1), last=(c == 2))
    ws.row_dimensions[pr - 1].height = 22
    for offset, (label, value, label_font) in enumerate((
            ("已解决", total_yes, yes_font),
            ("未解决", total_no, no_font))):
        r = pr + offset
        tag = "last" if offset == 1 else "hair"
        a = ws.cell(row=r, column=1, value=label)
        a.font = label_font
        a.alignment = type_align
        a.border = _border(tag, first=True, last=False)
        b = ws.cell(row=r, column=2, value=value)
        b.font = count_font
        b.alignment = num_align
        b.number_format = "#,##0"
        b.border = _border(tag, first=False, last=True)
        ws.row_dimensions[r].height = 22

    # 口径注释放在图表引用之外的单格里，不合并、不进表头，避免干扰图表取值；
    # 每行带「注：」前缀，防止未来文案以 = 开头被下游当成公式
    note_font = Font(name=_EXPORT_FONT, size=9, color=colors["muted"])
    note_align = Alignment(horizontal="left", vertical="center")
    for i, text in enumerate((
            "注：已解决仅统计值为「是」的记录",
            "注：否、空值及其他写法均计入未解决",
            "注：未填问题类型归入「未分类」",
            "注：合计行不参与柱状图与饼图"), 1):
        cell = ws.cell(row=pr + 2 + i, column=1, value=text)
        cell.font = note_font
        cell.alignment = note_align

    # ---- 关键指标 + 地区分布（A:C 列，避开 D 列起的饼图覆盖区）----
    kpi_row = pr + 8
    kpi_head_fill = PatternFill("solid", fgColor=colors["brand_900"],
                                bgColor=colors["brand_900"])
    kpi_panel_fill = PatternFill("solid", fgColor=colors["panel"],
                                 bgColor=colors["panel"])
    kpi_head_font = Font(name=_EXPORT_FONT, size=10, bold=True, color="FFFFFF")
    kpi_label_font = Font(name=_EXPORT_FONT, size=10, color=colors["muted"])
    kpi_note_font = Font(name=_EXPORT_FONT, size=9, color=colors["muted"])
    for c, h in enumerate(("关键指标", "数值", "说明"), 1):
        cell = ws.cell(row=kpi_row, column=c, value=h)
        cell.font = kpi_head_font
        cell.fill = kpi_head_fill
        cell.alignment = type_head_align if c == 1 else num_align
        cell.border = _border("subhead", first=(c == 1), last=(c == 3))
    ws.row_dimensions[kpi_row].height = 24
    rate_yes = total_yes / total if total else 0.0
    rate_no = total_no / total if total else 0.0
    top_name, top_stats = (ordered[0] if ordered else ("无", [0, 0, 0]))
    metrics = [
        ("已解决率", rate_yes, "0.0%", "精确=是", yes_font),
        ("未解决率", rate_no, "0.0%", "含否/空值/其它", no_font),
        ("平均每类数量", total / len(ordered) if ordered else 0.0, "0.0",
         f"{len(ordered)} 个类型", count_font),
        ("覆盖球房", len(rooms), "#,##0", "按名称去重", count_font),
        ("覆盖地区", len(region_counts), "#,##0", "按名称去重", count_font),
        ("最多问题类型", top_name, "@",
         f"{top_stats[0]} 条 · {_pct_text(top_stats[0], total)}" if ordered else "—",
         Font(name=_EXPORT_FONT, size=10, bold=True,
              color=_type_color(top_name)[0]) if ordered else count_font),
    ]
    for i, (label, value, fmt, note_text, font) in enumerate(metrics):
        r = kpi_row + 1 + i
        for c in range(1, 4):
            cell = ws.cell(row=r, column=c)
            cell.fill = kpi_panel_fill
            cell.border = _border("hair", first=(c == 1), last=(c == 3))
        a = ws.cell(row=r, column=1, value=label)
        a.font = kpi_label_font
        a.alignment = type_align
        b = ws.cell(row=r, column=2, value=value)
        b.font = font
        b.number_format = fmt
        b.alignment = type_align if fmt == "@" else num_align
        cnote = ws.cell(row=r, column=3, value=note_text)
        cnote.font = kpi_note_font
        cnote.alignment = Alignment(horizontal="left", vertical="center")
        ws.row_dimensions[r].height = 22

    reg_row = kpi_row + 8
    region_top = region_counts.most_common(5)
    if region_top:
        reg_head_fill = PatternFill("solid", fgColor=colors["brand_100"],
                                    bgColor=colors["brand_100"])
        reg_head_font = Font(name=_EXPORT_FONT, size=10, bold=True,
                             color=colors["brand_900"])
        for c, h in enumerate(("地区分布", "数量", "占比"), 1):
            cell = ws.cell(row=reg_row, column=c, value=h)
            cell.font = reg_head_font
            cell.fill = reg_head_fill
            cell.alignment = type_head_align if c == 1 else num_align
            cell.border = _border("subhead", first=(c == 1), last=(c == 3))
        ws.row_dimensions[reg_row].height = 24
        rest = sum(region_counts.values()) - sum(c for _, c in region_top)
        reg_lines = list(region_top)
        if rest > 0:
            reg_lines.append((f"其他 {len(region_counts) - len(region_top)} 个地区",
                              rest))
        for i, (name, cnt) in enumerate(reg_lines):
            r = reg_row + 1 + i
            for c in range(1, 4):
                cell = ws.cell(row=r, column=c)
                cell.fill = kpi_panel_fill
                cell.border = _border("hair", first=(c == 1), last=(c == 3))
            p = ws.cell(row=r, column=1, value=name)
            fg, bg = _type_color(name)
            p.font = Font(name=_EXPORT_FONT, size=10, bold=True, color=fg)
            p.fill = PatternFill("solid", fgColor=bg, bgColor=bg)
            p.alignment = type_align
            q = ws.cell(row=r, column=2, value=int(cnt))
            q.font = count_font
            q.alignment = num_align
            q.number_format = "#,##0"
            pct = ws.cell(row=r, column=3, value=_pct_text(cnt, total))
            pct.font = kpi_note_font
            pct.alignment = num_align
            ws.row_dimensions[r].height = 22

    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 10
    ws.column_dimensions["C"].width = 12
    ws.column_dimensions["D"].width = 10
    ws.sheet_properties.tabColor = colors["brand_600"]
    ws.sheet_view.zoomScale = 90
    _apply_print_setup(ws)

    # 上一周期对比块：放在所有既有内容与图表区下方（A:H），字段名与数据
    # sheet 的 P:W 侧栏完全一致；不动 A1:D 类型表、合计行、饼图源与图表引用
    if compare is not None:
        for col, width in (("E", 10), ("F", 10), ("G", 12), ("H", 24)):
            ws.column_dimensions[col].width = width
        _write_compare_side_panel(
            ws, rows, compare=compare, first_row=ws.max_row + 3,
            avail_rows=None, first_col=1, col_widths=(),
            title=f"上一周期数据对比 · {ws.title}")

    # 柱状图：各问题类型数量。min_row/max_row 刻意停在合计行之前，
    # 把「合计」排除在外，否则总数会被当成一个类型重复累加
    bar = BarChart()
    bar.type = "col"
    bar.style = None       # 内置 style 会注入主题色覆盖下方显式配色
    bar.gapWidth = 60
    bar.overlap = 0
    bar.title = _chart_title("各问题类型数量", size=12)
    bar.y_axis.title = _chart_title("数量", size=9,
                                    color=colors["muted"], bold=False)
    bar.add_data(Reference(ws, min_col=2, max_col=2,
                           min_row=1, max_row=last - 1),
                 titles_from_data=True)
    bar.set_categories(Reference(ws, min_col=1, min_row=2,
                                 max_row=last - 1))
    bar.legend = None      # 单序列图例没有信息量
    bar.x_axis.delete = False
    bar.y_axis.delete = False
    bar.x_axis.majorTickMark = "none"
    bar.y_axis.majorTickMark = "none"
    bar.x_axis.txPr = _chart_rich_text(9, colors["muted"])
    bar.y_axis.txPr = _chart_rich_text(9, colors["muted"])
    if len(ordered) > 6:
        # 类型名较多时倾斜类目标签，避免长名称横排叠字
        body_pr = getattr(bar.x_axis.txPr, "bodyPr", None)
        if body_pr is not None:
            body_pr.rot = -2700000
    bar.x_axis.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["axis"]))
    bar.y_axis.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["axis"]))
    bar.y_axis.majorGridlines.spPr = GraphicalProperties(
        ln=LineProperties(solidFill=colors["grid"]))
    series = bar.series[0]
    series.graphicalProperties = GraphicalProperties(
        solidFill=colors["brand_600"])
    series.graphicalProperties.line = LineProperties(
        solidFill=colors["brand_600"])
    # 类别超过 8 个时值标签会互相叠字，关闭标签只保留 Y 轴刻度与主网格
    if len(ordered) <= 8:
        bar.dLbls = DataLabelList()
        bar.dLbls.showVal = True
        bar.dLbls.position = "outEnd"
        bar.dLbls.numFmt = "0"
        bar.dLbls.txPr = _chart_rich_text(9, colors["muted"])
    bar.width = 16
    bar.height = 9
    ws.add_chart(bar, "F2")

    # 饼图：已解决/未解决占比。数据必须另起两行放在类型表之外，
    # 否则饼图会把每个问题类型都当成一个扇区
    pie = PieChart()
    pie.title = _chart_title("解决状态占比", size=12)
    pie.add_data(Reference(ws, min_col=2, min_row=pr - 1, max_row=pr + 1),
                 titles_from_data=True)
    pie.set_categories(Reference(ws, min_col=1, min_row=pr, max_row=pr + 1))

    def _slice(idx, color):
        point = DataPoint(idx=idx)
        point.graphicalProperties = GraphicalProperties(
            solidFill=color,
            ln=LineProperties(solidFill="FFFFFF", w=19050))
        return point

    pie.series[0].data_points = [
        _slice(0, colors["success"]),
        _slice(1, colors["warning"]),
    ]
    pie.dLbls = DataLabelList()
    pie.dLbls.showPercent = True
    pie.dLbls.showVal = False
    pie.dLbls.showCatName = False
    pie.dLbls.showSerName = False
    pie.dLbls.showLegendKey = False
    pie.dLbls.position = "bestFit"
    pie.dLbls.txPr = _chart_rich_text(9, colors["text"])
    pie.legend.position = "r"
    pie.legend.txPr = _chart_rich_text(9, colors["muted"])
    pie.width = 12
    pie.height = 9
    # 锚定 D 列而不是 A 列：A:D 是数据表，放左侧会直接把表格盖住
    ws.add_chart(pie, f"D{pr}")


def export_xlsx(path: str, keyword: str = "", cycle_start: str = "",
                issue_type: str = "", resolved: str = "",
                is_initiative: str = "", is_our_problem: str = "",
                *, progress=None, is_cancelled=None, extra: dict = None):
    """按筛选条件导出全部记录（不分页）为 xlsx，返回条数；取消时返回 None。

    表头与 售后问题汇总8月.xlsx 对齐，附加 填写时间/填写人/周期 三列。
    导出结构：
    - Sheet「售后记录」：全部记录（原样）
    - 每个有数据的问题类型一个 Sheet（如「硬件问题」），便于按类型分发
    - Sheet「统计图表」：类型数量柱状图 + 解决状态饼图

    指定 cycle_start 时，每个 sheet 额外输出「上一周期数据对比」：按同一套
    筛选条件查询上一周期（tue/mon/custom 回退一个周期，month 回退上个自然
    月），为每个指标补充上一周期数值、差额（本周期-上一周期）与变化率
    （差额/上一周期），上期为 0 或缺失时数值留空并明确标注；选择全部周期
    （cycle_start 为空）不输出对比内容。

    progress(done, total) 汇报整数百分比（0→100）；is_cancelled 可在写行、
    Excel 保存等间隙请求取消。先写同目录临时文件再原子替换，已存在的旧导出
    在取消或失败时保持原样，不会被半成品覆盖。
    """
    from openpyxl import Workbook

    report = _Progress(progress)
    cancelled = is_cancelled or (lambda: False)
    if cancelled():
        return None
    report(0, 100)
    conn = _adb()._conn()
    where, params = _build_where(keyword, issue_type, resolved,
                                 is_initiative, is_our_problem)
    # 周期筛选拼进 WHERE，与列表/统计共用同一段 SQL 谓词；
    # 若改回取全量再在 Python 里过滤，导出和分页列表会算出不同结果
    where, params = _append_cycle_where(where, params, cycle_start)
    # 外部精确条件（排行明细跳转等）同步作用于主数据导出，保证「所见即所得」；
    # 上一周期对比查询不带当期 start/end 区间，避免环比口径错位。
    if extra:
        from database.aftersale_queries import _append_external_where
        where, params = _append_external_where(where, params, extra)
    cur = conn.execute(
        f"SELECT {', '.join(_adb().RECORD_FIELDS)} FROM aftersale_records"
        f"{where} ORDER BY id DESC", params)
    # cur.description 给出 SELECT 的真实列序，转成字典后下游按字段名取值，
    # 不再依赖列下标，改 SELECT 字段顺序也不会静默错位
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    total = len(rows)
    if cancelled():
        return None
    report(5, 100)

    # 上一周期对比：仅当选择了具体周期时计算，全部周期（cycle_start 为空）
    # 不输出任何对比内容。上一周期查询复用同一套筛选条件（关键词/类型/
    # 是否解决/是否主动/是否我方问题），只把周期谓词换成上一周期起点，
    # 保证两周期口径一致；推不出上一周期时 matched=False（标注无法匹配）。
    compare = None
    cyc = str(cycle_start or "").strip()
    if cyc:
        prev_start = _adb().previous_cycle_start(cyc)
        prev_rows = []
        if prev_start:
            pwhere, pparams = _build_where(
                keyword, issue_type, resolved, is_initiative, is_our_problem)
            pwhere, pparams = _append_cycle_where(pwhere, pparams,
                                                  prev_start)
            pcur = conn.execute(
                f"SELECT {', '.join(_adb().RECORD_FIELDS)} "
                f"FROM aftersale_records{pwhere} ORDER BY id DESC", pparams)
            pcols = [d[0] for d in pcur.description]
            prev_rows = [dict(zip(pcols, r)) for r in pcur.fetchall()]
            if cancelled():
                return None
        compare = {
            "matched": bool(prev_start),
            "prev_rows": prev_rows,
            "current_label": _adb().cycle_label(cyc),
            "previous_label": (_adb().cycle_label(prev_start)
                               if prev_start else "无法匹配"),
            "empty_note": _COMPARE_EMPTY,
        }

    prev_by_type = {}
    for rec in (compare["prev_rows"] if compare else []):
        prev_by_type.setdefault(str(rec.get("issue_type") or "未分类"),
                                []).append(rec)

    def _sheet_compare(type_name):
        """类型 sheet 的对比数据：上一周期只取同类型记录，口径与当前一致。"""
        if compare is None:
            return None
        return dict(compare, prev_rows=prev_by_type.get(type_name, []))

    wb = Workbook()
    # 主 sheet：全部记录，占总进度 5% 到 50%
    ws = wb.active
    ws.title = "售后记录"

    def _main_written(done, _rows_total):
        if total:
            report(5 + (done * 45) // total, 100)

    if not _write_export_sheet(ws, rows, on_row=_main_written,
                               is_cancelled=cancelled,
                               compare=compare) or cancelled():
        return None
    report(50, 100)

    # 按问题类型分类：预置枚举顺序在前，库中额外类型排后
    by_type = {}
    for rec in rows:
        by_type.setdefault(str(rec.get("issue_type") or "未分类"),
                           []).append(rec)
    written = [0]

    def _group_written(done, _rows_total):
        # 多个类型 sheet 共用同一条 50% 到 90% 的进度带，避免每个 sheet 都从零跳
        if total:
            report(50 + ((written[0] + done) * 40) // total, 100)

    for t in _adb().ISSUE_TYPES:
        if t not in by_type:
            continue
        if cancelled():
            return None
        ws_t = wb.create_sheet(_safe_sheet_title(t))
        # 用 pop 而非 get：建过 sheet 的类型要摘出去，剩下的才是枚举未登记的新类型
        group = by_type.pop(t)
        if not _write_export_sheet(ws_t, group, on_row=_group_written,
                                   is_cancelled=cancelled,
                                   tab_color=_type_color(t)[0],
                                   compare=_sheet_compare(t),
                                   compare_full=True) or cancelled():
            return None
        written[0] += len(group)
    for t, group in by_type.items():
        if cancelled():
            return None
        ws_t = wb.create_sheet(_safe_sheet_title(t))
        if not _write_export_sheet(ws_t, group, on_row=_group_written,
                                   is_cancelled=cancelled,
                                   tab_color=_type_color(t)[0],
                                   compare=_sheet_compare(t),
                                   compare_full=True) or cancelled():
            return None
        written[0] += len(group)
    report(90, 100)

    # 统计图表 sheet
    if cancelled():
        return None
    report(92, 100)
    _write_stats_sheet(wb, rows, compare=compare)
    if cancelled():
        return None

    # 导出路径由用户手填，父目录可能不存在；abspath 让相对路径也按当前目录展开
    target_path = os.path.abspath(path)
    out_dir = os.path.dirname(target_path)
    os.makedirs(out_dir, exist_ok=True)
    tmp_path = None
    replaced = False
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="~autowork_export_",
                                        suffix=".xlsx", dir=out_dir)
        os.close(fd)
        if cancelled():
            return None
        report(95, 100)
        # openpyxl 的保存本身不可中断；保存完成后再查一次取消，丢弃临时成品
        wb.save(tmp_path)
        if cancelled():
            return None
        os.replace(tmp_path, target_path)
        replaced = True
    finally:
        if tmp_path and not replaced:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    report(100, 100)
    return total


def parse_excel_rows(xlsx_path: str, *, progress=None, is_cancelled=None,
                     with_report=False):
    """解析售后汇总 Excel，只读不写库；取消时返回 None。

    默认仍返回 (Excel 表头列表, 记录字典列表)，兼容旧调用方；with_report=True
    返回 ImportParseResult，附带将写入、跳过、错误计数及错误行明细，供预览展示。
    规则：
    - 表头按中文名定位（类型/球房/桌号/地区/问题/发生原因/是否解决/解决方案/解决人/响应时间）
    - 类型列在 Excel 中为分组首行标记，逐行向下填充
    - 所有已登记列都为空的行跳过；有内容但缺任一必需字段的行计入错误，不写入
    - 是否解决空值默认「否」
    - created_at 填解析时间，creator 标记「Excel导入」，周期按当前配置归属

    progress(done, total) 按已扫描的数据行数汇报；取消只在行间生效，不会留下
    半条记录。导入正式写库前还会重新解析，因此预览与真正写入使用同一套校验。
    """
    from openpyxl import load_workbook

    report = _Progress(progress)
    cancelled = is_cancelled or (lambda: False)
    if cancelled():
        return None
    # data_only=True 读公式的缓存结果，否则拿到的是「=A1」这样的公式文本
    wb = load_workbook(xlsx_path, data_only=True)
    try:
        ws = wb.worksheets[0]  # 取第一个工作表（Sheet1 正式表）

        # 表头定位：首行按中文名匹配列号
        header_map = {}
        excel_headers = []
        for c in range(1, ws.max_column + 1):
            h = str(ws.cell(row=1, column=c).value or "").strip()
            # 只登记非空表头：历史表格右侧常留空列，不能把空串当列名
            if h:
                header_map[h] = c
                excel_headers.append(h)
        need = ("类型", "球房", "桌号", "地区", "问题")
        missing = [h for h in need if h not in header_map]
        # 缺必需列直接报错：按空值继续会整表字段错位，脏数据比异常难查得多
        if missing:
            raise ValueError(f"表头缺少必需列: {'、'.join(missing)}")

        def _val(row_idx, header):
            # 统一返回 str：Excel 里桌号可能是数字也可能是文本，混用会丢前导零
            c = header_map.get(header)
            if not c:
                # 可选列在历史表格里常整列不存在，按空串处理而不是中断整次解析
                return ""
            v = ws.cell(row=row_idx, column=c).value
            return str(v or "").strip()

        total_rows = max(0, ws.max_row - 1)
        report(0, total_rows)
        now = datetime.now()
        created_at = now.strftime("%Y-%m-%d %H:%M:%S")
        # 历史表格没有发生时间，退化为导入当日，保证周期归属不为空
        occurred = created_at[:10]
        cycle = _adb().cycle_start_of(now)
        last_type = ""
        data = []
        skipped = 0
        errors = 0
        error_rows = []
        for r in range(2, ws.max_row + 1):
            if cancelled():
                return None
            values = {h: _val(r, h) for h in excel_headers}
            if not any(values.values()):
                skipped += 1
            else:
                # 类型列按分组只在首行写值，后续行沿用上一行，不能当空类型处理
                raw_type = values.get("类型", "")
                issue_type = raw_type or last_type
                if raw_type:
                    last_type = raw_type
                missing_values = [
                    h for h in need
                    if not (issue_type if h == "类型" else values.get(h, ""))
                ]
                if missing_values:
                    # 缺字段的脏行既不能写入也不能静默算作跳过，单独报错让用户修表
                    errors += 1
                    error_rows.append((r, "缺少" + "、".join(missing_values)))
                else:
                    # 只认「是/否」，空值和各种变体写法统一折成「否」，避免统计口径分裂
                    resolved = values.get("是否解决") or "否"
                    if resolved not in ("是", "否"):
                        resolved = "否"
                    data.append({
                        "created_at": created_at, "occurred_at": occurred,
                        "creator": "Excel导入", "issue_type": issue_type,
                        "table_no": values.get("桌号", ""),
                        "room_name": values.get("球房", ""),
                        "region": values.get("地区", ""),
                        "problem": values.get("问题", ""),
                        "cause": values.get("发生原因", ""),
                        "resolved": resolved,
                        "solution": values.get("解决方案", ""),
                        "resolver": values.get("解决人", ""),
                        "response_time": values.get("响应时间", ""),
                        "cycle_start": cycle,
                    })
            report(r - 1, total_rows)
        if cancelled():
            return None
        report(total_rows, total_rows)
        if cancelled():
            return None
        if with_report:
            return ImportParseResult(excel_headers, data, skipped, errors,
                                     error_rows)
        return excel_headers, data
    finally:
        # 尽早释放 openpyxl 的临时资源，Windows 下也避免文件句柄拖住后续操作
        wb.close()


def import_excel_rows(xlsx_path: str, *, progress=None,
                      is_cancelled=None):
    """一次性导入历史 Excel（售后问题汇总 格式），返回导入条数；取消返回 None。

    解析规则见 parse_excel_rows，预览与正式写入共用同一套校验。进度先按
    扫描行汇报 0 到 70，随后 75 表示准备写入、85 表示开始落库、100 表示提交完成。
    提交本身不可中断；提交后即使收到取消请求也按已成功返回条数，由协作 worker
    回抛成功，避免数据已经写进库但界面误报取消。
    """
    report = _Progress(progress)
    cancelled = is_cancelled or (lambda: False)

    def _parse_progress(done, total_rows):
        if progress is None:
            return
        pct = 0 if total_rows <= 0 else (done * 70) // total_rows
        report(pct, 100)

    parsed = parse_excel_rows(xlsx_path, progress=_parse_progress,
                              is_cancelled=cancelled, with_report=True)
    if parsed is None:
        return None
    if cancelled():
        return None
    report(75, 100)
    # 周期是派生列：导入文件中的历史 cycle_start 可能跨模式失效，按发生/填写时间重算。
    data = [dict(rec, cycle_start=(_adb()._record_cycle(
        rec.get("occurred_at"), rec.get("created_at")) or ""))
        for rec in parsed.rows]
    if not data:
        if cancelled():
            return None
        report(100, 100)
        return 0
    # order 是字段顺序的唯一来源，必须与下面 INSERT 的字段列表逐项对齐
    order = ("created_at", "occurred_at", "creator", "issue_type", "table_no",
             "room_name", "region", "problem", "cause", "resolved",
             "solution", "resolver", "response_time", "cycle_start")
    if cancelled():
        return None
    report(85, 100)
    conn = _adb()._conn()
    # report 会同步回调，取消可能恰好在准备写完时到达；落库前最后确认一次
    if cancelled():
        return None
    # 同步身份要求每条新记录拥有独立 record_uuid，不能依赖历史空串默认值；
    # 相同业务内容的导入行也各自保留，避免唯一索引把批量写入中断在第一行之后。
    from database.record_identity import new_record_uuid
    from database import sync_outbox, table_db
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [(new_record_uuid(),) + tuple(rec[k] for k in order) + ("", "", now_str)
            for rec in data]
    with table_db._batch_transaction(conn):
        conn.executemany(
            "INSERT INTO aftersale_records "
            "(record_uuid, created_at, occurred_at, creator, issue_type, table_no, room_name, "
            "region, problem, cause, resolved, solution, resolver, response_time, "
            "snk_code, device_code, cycle_start, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        for row in rows:
            sync_outbox.record_row_by_key(
                conn, "aftersale_records", row[0], "insert")
    # 筛选候选值来自全表扫描缓存，导入后不失效就看不到这批新出现的值
    _adb()._invalidate_field_cands_cache()
    report(100, 100)
    return len(data)
