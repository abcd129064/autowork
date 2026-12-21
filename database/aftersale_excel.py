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

def _safe_sheet_title(title: str) -> str:
    """把问题类型名净化成合法 sheet 名，非法字符转 - 并截断到 31 字符。

    Excel 的限制是硬性的：名字超 31 字符或含冒号、斜杠、问号、星号、方括号时
    create_sheet 直接抛异常，而类型名来自用户自由输入，不净化会让整次导出失败。
    净化后可能只剩空串，因此还要兜底「未分类」，否则空名字同样被拒绝。
    """
    for ch in ':/\\?*[]':
        title = title.replace(ch, "-")
    return title[:31] or "未分类"


def _write_export_sheet(ws, rows, *, on_row=None, is_cancelled=None):
    """写导出 sheet 公共逻辑：表头（加粗浅青底）+ 数据行 + 列宽 + 冻结首行

    周期列按发生时间动态归属，与列表筛选口径一致。on_row 每写完一条调用，
    供导出任务上报进度；is_cancelled 返回真时立即停写并返回 False。
    """
    from openpyxl.styles import Font, PatternFill, Alignment

    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="D9F2F4")
    headers = _adb()._EXPORT_HEADERS
    # 列序完全由 _EXPORT_HEADERS 决定，各 sheet 只按位置写值，不再硬编码字段
    for c, (_key, header) in enumerate(headers, 1):
        cell = ws.cell(row=1, column=c, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
    for r, rec in enumerate(rows, 2):
        if is_cancelled is not None and is_cancelled():
            return False
        for c, (key, _h) in enumerate(headers, 1):
            # 统一转成字符串再写入，否则纯数字桌号会被 Excel 当数值，前导零丢失
            val = rec.get(key) or ""
            # 周期不落库，按发生时间实时归属，保证导出与列表筛选是同一个口径
            if key == "cycle_start":
                cs = _adb()._record_cycle(rec.get("occurred_at"),
                                   rec.get("created_at"))
                val = _adb().cycle_label(cs) if cs else ""
            ws.cell(row=r, column=c, value=str(val))
        if on_row is not None:
            on_row(r - 1, len(rows))
    # 列宽与 _EXPORT_HEADERS 的列序一一对应，增删列时必须同步调整这一行
    widths = (12, 24, 10, 8, 28, 30, 10, 30, 10, 12, 18, 12, 10, 16)
    for c, w in enumerate(widths, 1):
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = w
    # 冻结首行，几千条记录滚动时表头始终可见
    ws.freeze_panes = "A2"
    return True


def _write_stats_sheet(wb, rows):
    """统计图表 sheet：类型×状态数据表 + 类型数量柱状图 + 解决状态饼图

    布局：A1:D{last} 数据表（含合计行），F2 起柱状图；
    数据表下方 A 列放 已解决/未解决 两行供饼图引用，饼图锚定 D 列。
    """
    # 没有数据就不建统计 sheet：空图表的坐标轴没有意义，还会让人误判统计失败
    if not rows:
        return
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.chart import BarChart, PieChart, Reference

    ws = wb.create_sheet("统计图表")
    # 统计各类型 总数/已解决/未解决
    counts = {}
    for rec in rows:
        t = str(rec.get("issue_type") or "未分类")
        item = counts.setdefault(t, [0, 0, 0])
        item[0] += 1
        # 只有「是」算已解决，空值和历史脏值一律计未解决，与列表页展示保持一致
        if rec.get("resolved") == "是":
            item[1] += 1
        else:
            item[2] += 1
    # 按总数降序，让问题最集中的类型排在最前，图表读起来才有优先级
    ordered = sorted(counts.items(), key=lambda kv: kv[1][0], reverse=True)

    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="D9F2F4")
    for c, h in enumerate(("类型", "数量", "已解决", "未解决"), 1):
        cell = ws.cell(row=1, column=c, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center")
    total = total_yes = total_no = 0
    for r, (t, (n, yes, no)) in enumerate(ordered, 2):
        ws.cell(row=r, column=1, value=t)
        ws.cell(row=r, column=2, value=n)
        ws.cell(row=r, column=3, value=yes)
        ws.cell(row=r, column=4, value=no)
        total += n
        total_yes += yes
        total_no += no
    last = len(ordered) + 1  # 合计行号
    ws.cell(row=last, column=1, value="合计").font = header_font
    ws.cell(row=last, column=2, value=total)
    ws.cell(row=last, column=3, value=total_yes)
    ws.cell(row=last, column=4, value=total_no)

    # 柱状图：各问题类型数量。min_row/max_row 刻意停在合计行之前，
    # 把「合计」排除在外，否则总数会被当成一个类型重复累加
    bar = BarChart()
    bar.type = "col"
    bar.style = 10
    bar.title = "各问题类型数量"
    bar.y_axis.title = "数量"
    bar.add_data(Reference(ws, min_col=2, max_col=2,
                           min_row=1, max_row=last - 1),
                 titles_from_data=True)
    bar.set_categories(Reference(ws, min_col=1, min_row=2,
                                 max_row=last - 1))
    bar.width = 16
    bar.height = 9
    ws.add_chart(bar, "F2")

    # 饼图：已解决/未解决占比。数据必须另起两行放在类型表之外，
    # 否则饼图会把每个问题类型都当成一个扇区
    pr = last + 2  # 饼图数据起始行
    ws.cell(row=pr - 1, column=1, value="状态").font = header_font
    ws.cell(row=pr - 1, column=2, value="数量").font = header_font
    ws.cell(row=pr, column=1, value="已解决")
    ws.cell(row=pr, column=2, value=total_yes)
    ws.cell(row=pr + 1, column=1, value="未解决")
    ws.cell(row=pr + 1, column=2, value=total_no)
    pie = PieChart()
    pie.title = "解决状态占比"
    pie.add_data(Reference(ws, min_col=2, min_row=pr - 1, max_row=pr + 1),
                 titles_from_data=True)
    pie.set_categories(Reference(ws, min_col=1, min_row=pr, max_row=pr + 1))
    pie.width = 12
    pie.height = 9
    # 锚定 D 列而不是 A 列：A:D 是数据表，放左侧会直接把表格盖住
    ws.add_chart(pie, f"D{pr}")


def export_xlsx(path: str, keyword: str = "", cycle_start: str = "",
                issue_type: str = "", resolved: str = "",
                is_initiative: str = "", is_our_problem: str = "",
                *, progress=None, is_cancelled=None):
    """按筛选条件导出全部记录（不分页）为 xlsx，返回条数；取消时返回 None。

    表头与 售后问题汇总8月.xlsx 对齐，附加 填写时间/填写人/周期 三列。
    导出结构：
    - Sheet「售后记录」：全部记录（原样）
    - 每个有数据的问题类型一个 Sheet（如「硬件问题」），便于按类型分发
    - Sheet「统计图表」：类型数量柱状图 + 解决状态饼图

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

    wb = Workbook()
    # 主 sheet：全部记录，占总进度 5% 到 50%
    ws = wb.active
    ws.title = "售后记录"

    def _main_written(done, _rows_total):
        if total:
            report(5 + (done * 45) // total, 100)

    if not _write_export_sheet(ws, rows, on_row=_main_written,
                               is_cancelled=cancelled) or cancelled():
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
                                   is_cancelled=cancelled) or cancelled():
            return None
        written[0] += len(group)
    for t, group in by_type.items():
        if cancelled():
            return None
        ws_t = wb.create_sheet(_safe_sheet_title(t))
        if not _write_export_sheet(ws_t, group, on_row=_group_written,
                                   is_cancelled=cancelled) or cancelled():
            return None
        written[0] += len(group)
    report(90, 100)

    # 统计图表 sheet
    if cancelled():
        return None
    report(92, 100)
    _write_stats_sheet(wb, rows)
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
    data = parsed.rows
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
    conn.executemany(
        "INSERT INTO aftersale_records "
        "(record_uuid, created_at, occurred_at, creator, issue_type, table_no, room_name, "
        "region, problem, cause, resolved, solution, resolver, response_time, "
        "snk_code, device_code, cycle_start) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        # 17 个占位符 = record_uuid + order 的 14 个业务字段 + snk_code/device_code
        # 两个空串；历史表格没有球桌绑定与身份列，由导入时补齐
        [(new_record_uuid(),) + tuple(rec[k] for k in order) + ("", "")
         for rec in data])
    conn.commit()
    # 筛选候选值来自全表扫描缓存，导入后不失效就看不到这批新出现的值
    _adb()._invalidate_field_cands_cache()
    report(100, 100)
    return len(data)
