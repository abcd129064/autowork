# -*- coding: utf-8 -*-
"""database.aftersale_excel 回归（A3 excel 切片）。"""
import os
import sys

import pytest

pytest.importorskip("openpyxl")

from openpyxl import Workbook, load_workbook

from database import aftersale_db as adb
from database import aftersale_excel as ax

TUE = {"type": "tue", "start": "", "span": 7}


def test_safe_sheet_title():
    assert ax._safe_sheet_title("硬件:问题/类型") == "硬件-问题-类型"
    assert ax._safe_sheet_title("a" * 40) == "a" * 31
    assert ax._safe_sheet_title("") == "未分类"


def test_write_export_sheet_headers_cycle_and_freeze(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    ws = wb.active
    rows = [{"issue_type": "硬件问题", "room_name": "甲",
             "occurred_at": "2026-08-19 10:00:00", "created_at": "2026-08-19"}]
    ax._write_export_sheet(ws, rows)
    headers = [ws.cell(row=1, column=c).value for c in range(1, 15)]
    assert headers[0] == "类型"
    assert headers[-1] == "周期"
    # 周期列按发生时间动态计算，与列表口径一致
    cycle_col = headers.index("周期") + 1
    assert ws.cell(row=2, column=cycle_col).value == "08/18 - 08/24"
    assert ws.freeze_panes == "A2"


def test_parse_excel_rows_fills_type_and_skips_blank(monkeypatch, tmp_path):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    ws = wb.active
    ws.append(["类型", "球房", "桌号", "地区", "问题", "是否解决"])
    ws.append(["硬件问题", "甲", "T1", "广东", "不亮", "是"])
    ws.append(["", "甲", "T2", "广东", "异响", ""])   # 类型向下填充，解决空→否
    ws.append(["", "", "", "", "", ""])               # 全空跳过
    path = tmp_path / "in.xlsx"
    wb.save(path)

    headers, data = ax.parse_excel_rows(str(path))
    assert "类型" in headers and "问题" in headers
    assert len(data) == 2
    assert data[0]["issue_type"] == "硬件问题"
    assert data[1]["issue_type"] == "硬件问题"
    assert data[1]["resolved"] == "否"
    assert data[0]["creator"] == "Excel导入"
    assert data[0]["cycle_start"] == adb.cycle_start_of(
        __import__("datetime").datetime.now())


def test_export_sheet_visual_hierarchy_status_colors_and_print_setup(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    ws = wb.active
    ws.title = "售后记录"
    long_text = "故障描述" * 80
    rows = [
        {"issue_type": "硬件问题", "room_name": "甲球房", "table_no": "9-8",
         "region": "华东", "problem": "=SUM(A1:A2)", "cause": long_text,
         "resolved": "是", "solution": "更换", "resolver": "张三",
         "response_time": "1小时内", "created_at": "2026-08-19 10:00:00",
         "occurred_at": "2026-08-19 09:30:00", "creator": "李四"},
        {"issue_type": "硬件问题", "room_name": "甲球房", "table_no": "290-00",
         "region": "华东", "problem": "异常", "resolved": "否",
         "response_time": "30分钟内"},
        {"issue_type": "软件问题", "room_name": "乙球房", "table_no": "007",
         "region": "华南", "problem": "脏值", "resolved": " 是 ",
         "response_time": "2小时内"},
        {"issue_type": "软件问题", "room_name": "乙球房", "table_no": "T4",
         "region": "华南", "problem": "空值", "resolved": "",
         "response_time": "24小时内"},
    ]
    assert ax._write_export_sheet(ws, rows) is True
    headers = [ws.cell(row=1, column=c).value for c in range(1, 15)]
    assert headers[0] == "类型" and headers[-1] == "周期"
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == "A1:N5"
    assert ws.sheet_view.showGridLines is False

    # 表头视觉：深青底白字、居中换行、行高 28，并带口径批注
    head = ws.cell(row=1, column=1)
    assert head.fill.fgColor.rgb.endswith("0E5F66")
    assert head.font.name == ax._EXPORT_FONT and head.font.bold
    assert head.font.color.rgb.endswith("FFFFFF")
    assert head.alignment.horizontal == "center" and head.alignment.wrap_text
    assert ws.row_dimensions[1].height == 28
    status_head = ws.cell(row=1, column=7)
    assert status_head.comment is not None
    assert "精确值为「是」" in status_head.comment.text
    assert ws.cell(row=1, column=13).comment is not None

    # 文本保真：桌号/时间/周期都是 '@' 字符串，= 开头不会被写成公式
    problem = ws.cell(row=2, column=5)
    assert problem.value == "=SUM(A1:A2)" and problem.data_type == "s"
    assert problem.number_format == "@"
    assert problem.alignment.horizontal == "left"
    assert problem.alignment.vertical == "top" and problem.alignment.wrap_text
    table_cell = ws.cell(row=2, column=3)
    assert table_cell.value == "9-8" and table_cell.number_format == "@"
    assert ws.cell(row=2, column=14).value == "08/18 - 08/24"
    # 时间值固定 19 位 ASCII，列宽 20 才不裁秒位；长文本列宽与布局表同源
    assert ws.column_dimensions["K"].width == 20
    assert ws.column_dimensions["L"].width == 20
    assert ws.column_dimensions["E"].width == 28
    # 行高：单行 24；超长文本封顶 _ROW_MAX_LINES 行
    assert ws.row_dimensions[3].height == 24
    assert ws.row_dimensions[2].height == 24 + (ax._ROW_MAX_LINES - 1) * 14

    # 类型列彩色标签：按枚举取前景/浅底色，不同类型颜色不同
    issue = ws.cell(row=2, column=1)
    type_fg, type_bg = ax._type_color("硬件问题")
    assert issue.font.bold and issue.font.color.rgb.endswith(type_fg)
    assert issue.fill.fgColor.rgb.endswith(type_bg)
    assert type_fg != ax._type_color("软件问题")[0]

    # 响应档位按快慢分色：1小时内=绿、30分钟内=绿、2小时内=蓝、24小时内=琥珀
    assert ws.cell(row=2, column=10).font.color.rgb.endswith("1A9E6C")
    assert ws.cell(row=3, column=10).font.color.rgb.endswith("1A9E6C")
    assert ws.cell(row=4, column=10).font.color.rgb.endswith("0078D4")
    assert ws.cell(row=5, column=10).font.color.rgb.endswith("C98A2D")

    # 状态着色：是=绿粗体+浅绿底；否=琥珀粗体+浅底；脏值/空值=中性灰常规
    yes = ws.cell(row=2, column=7)
    assert yes.font.bold and yes.font.color.rgb.endswith("1A9E6C")
    assert yes.fill.fgColor.rgb.endswith("E8F5EF")
    no = ws.cell(row=3, column=7)
    assert no.font.bold and no.font.color.rgb.endswith("C98A2D")
    assert no.fill.fgColor.rgb.endswith("FDF3E7")
    dirty = ws.cell(row=4, column=7)
    assert not dirty.font.bold and dirty.font.color.rgb.endswith("5C6675")
    assert dirty.fill.fill_type is None
    empty = ws.cell(row=5, column=7)
    assert not empty.font.bold and empty.font.color.rgb.endswith("5C6675")

    # 斑马纹：第 3、5 行浅底；第 2 行正文列白底
    assert ws.cell(row=3, column=2).fill.fgColor.rgb.endswith("F5FAFB")
    assert ws.cell(row=5, column=2).fill.fgColor.rgb.endswith("F5FAFB")
    assert ws.cell(row=2, column=2).fill.fill_type is None

    # 右侧 P:W 统计侧栏：仅占已有数据行，不扩 max_row；4 行时含标题+总数+已解决+未解决
    assert ws.max_row == 5
    assert ws["P2"].value == "本表概览 · 售后记录"
    assert ws["P2"].font.bold and ws["P2"].font.color.rgb.endswith("FFFFFF")
    assert ws["P3"].value == "记录总数" and ws["Q3"].value == 4
    assert ws["P4"].value == "已解决" and ws["Q4"].value == 1
    assert ws["R4"].value == "25.0%"
    assert ws["P5"].value == "未解决" and ws["Q5"].value == 3
    from openpyxl.chart import PieChart
    assert len(ws._charts) == 1 and isinstance(ws._charts[0], PieChart)

    # 打印：横向 A4 按宽缩放、重复表头、打印区域、页脚页码、网格线关闭
    assert ws.page_setup.orientation == "landscape"
    assert int(ws.page_setup.paperSize) == int(ws.PAPERSIZE_A4)
    assert ws.sheet_properties.pageSetUpPr.fitToPage is True
    assert ws.page_setup.fitToWidth == 1 and ws.page_setup.fitToHeight == 0
    assert ws.print_title_rows in ("1:1", "$1:$1")
    assert "$A$1:$N$5" in ws.print_area
    assert ws.page_margins.left == 0.3 and ws.page_margins.right == 0.3
    assert ws.print_options.horizontalCentered is True
    assert ws.print_options.gridLines is False
    assert "第 &P 页" in ws.oddFooter.center.text


def test_stats_sheet_style_charts_and_invariants(monkeypatch, tmp_path):
    from openpyxl.chart import BarChart, PieChart

    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    wb.active.title = "售后记录"
    rows = [
        {"issue_type": "硬件问题", "resolved": "是", "region": "华东"},
        {"issue_type": "硬件问题", "resolved": "否", "region": "华东"},
        {"issue_type": "硬件问题", "resolved": " 是 ", "region": "华南"},
        {"issue_type": "软件问题", "resolved": "是", "region": "华南"},
        {"issue_type": "软件问题", "resolved": "", "region": "华北"},
        {"issue_type": "", "resolved": "否", "region": "华东"},
    ]
    ax._write_stats_sheet(wb, rows)
    assert wb.sheetnames == ["售后记录", "统计图表"]
    ws = wb["统计图表"]

    # 统计口径：只有精确「是」算已解决，与主表着色同源
    assert [ws.cell(row=1, column=c).value for c in range(1, 5)] == [
        "类型", "数量", "已解决", "未解决"]
    assert [ws.cell(row=2, column=c).value for c in range(1, 5)] == [
        "硬件问题", 3, 1, 2]
    assert [ws.cell(row=3, column=c).value for c in range(1, 5)] == [
        "软件问题", 2, 1, 1]
    assert [ws.cell(row=4, column=c).value for c in range(1, 5)] == [
        "未分类", 1, 0, 1]
    assert [ws.cell(row=5, column=c).value for c in range(1, 5)] == [
        "合计", 6, 2, 4]
    # 合计与饼图源必须是静态 int，不能写公式（data_only 读取无缓存会变空）
    for r in range(2, 6):
        for c in range(2, 5):
            assert isinstance(ws.cell(row=r, column=c).value, int)
    # 不变量：Σ数量 == 合计 == 记录数；每类型 已解决+未解决==数量
    assert sum(ws.cell(row=r, column=2).value for r in range(2, 5)) == 6
    for r in range(2, 5):
        assert (ws.cell(row=r, column=3).value
                + ws.cell(row=r, column=4).value
                == ws.cell(row=r, column=2).value)

    # 样式：深青表头白字、合计行加粗浅底、数字右对齐 #,##0、未解决琥珀色
    head = ws.cell(row=1, column=1)
    assert head.fill.fgColor.rgb.endswith("0E5F66") and head.font.bold
    assert head.font.color.rgb.endswith("FFFFFF")
    total = ws.cell(row=5, column=1)
    assert total.font.bold and total.font.color.rgb.endswith("0B4B52")
    assert total.fill.fgColor.rgb.endswith("EDF4F5")
    assert ws.cell(row=5, column=2).number_format == "#,##0"
    assert ws.cell(row=5, column=2).alignment.horizontal == "right"
    assert ws.cell(row=2, column=3).font.color.rgb.endswith("1A9E6C")
    assert ws.cell(row=2, column=4).font.color.rgb.endswith("C98A2D")
    assert ws.column_dimensions["A"].width == 22
    assert ws.freeze_panes is None and ws.auto_filter.ref is None

    # 饼图源与合计行之间空一行（pr = last + 3 = 8）
    assert ws.cell(row=6, column=1).value is None
    assert [ws.cell(row=7, column=c).value for c in range(1, 3)] == ["状态", "数量"]
    assert [ws.cell(row=8, column=c).value for c in range(1, 3)] == ["已解决", 2]
    assert [ws.cell(row=9, column=c).value for c in range(1, 3)] == ["未解决", 4]
    assert all(isinstance(ws.cell(row=r, column=2).value, int) for r in (8, 9))

    # 口径注释在图表引用之外的单格里，不合并、9pt 中性灰
    notes = [ws.cell(row=r, column=1).value for r in range(11, 15)]
    assert notes == [
        "注：已解决仅统计值为「是」的记录",
        "注：否、空值及其他写法均计入未解决",
        "注：未填问题类型归入「未分类」",
        "注：合计行不参与柱状图与饼图",
    ]
    assert len(ws.merged_cells.ranges) == 0
    note = ws.cell(row=11, column=1)
    assert note.font.sz == 9 and note.font.color.rgb.endswith("5C6675")

    # 关键指标块（pr+8=16）：静态数值、百分比格式、语义配色
    assert [ws.cell(row=16, column=c).value for c in range(1, 4)] == [
        "关键指标", "数值", "说明"]
    assert [ws.cell(row=17, column=c).value for c in range(1, 4)] == [
        "已解决率", 2 / 6, "精确=是"]
    assert ws.cell(row=17, column=2).number_format == "0.0%"
    assert ws.cell(row=17, column=2).font.color.rgb.endswith("1A9E6C")
    assert [ws.cell(row=18, column=c).value for c in range(1, 4)] == [
        "未解决率", 4 / 6, "含否/空值/其它"]
    assert ws.cell(row=18, column=2).font.color.rgb.endswith("C98A2D")
    assert ws.cell(row=19, column=1).value == "平均每类数量"
    assert ws.cell(row=19, column=2).value == 2.0
    assert ws.cell(row=20, column=1).value == "覆盖球房"
    assert ws.cell(row=20, column=2).value == 0
    assert ws.cell(row=21, column=1).value == "覆盖地区"
    assert ws.cell(row=21, column=2).value == 3
    assert ws.cell(row=22, column=1).value == "最多问题类型"
    assert ws.cell(row=22, column=2).value == "硬件问题"
    assert ws.cell(row=22, column=3).value == "3 条 · 50.0%"
    # 地区分布块（kpi_row+8=24）：按数量降序、彩色标签
    assert [ws.cell(row=24, column=c).value for c in range(1, 4)] == [
        "地区分布", "数量", "占比"]
    assert [ws.cell(row=25, column=c).value for c in range(1, 4)] == [
        "华东", 3, "50.0%"]
    assert [ws.cell(row=26, column=c).value for c in range(1, 4)] == [
        "华南", 2, "33.3%"]
    assert [ws.cell(row=27, column=c).value for c in range(1, 4)] == [
        "华北", 1, "16.7%"]
    assert ws.cell(row=25, column=1).font.bold
    assert ws.cell(row=25, column=1).fill.fill_type == "solid"

    # 图表显式配置：柱图去内置 style/图例、开启值标签；饼图按语义配色
    assert len(ws._charts) == 2
    bar, pie = ws._charts
    assert isinstance(bar, BarChart) and isinstance(pie, PieChart)
    assert bar.style is None and bar.legend is None
    assert bar.dLbls is not None and bar.dLbls.showVal is True
    assert bar.width == 16 and bar.height == 9
    assert pie.dLbls.showPercent is True
    assert len(pie.series[0].data_points) == 2
    assert pie.width == 12 and pie.height == 9

    path = tmp_path / "styled.xlsx"
    wb.save(path)
    loaded = load_workbook(path)
    try:
        assert "统计图表" in loaded.sheetnames
        assert len(loaded["统计图表"]._charts) == 2
        assert loaded["统计图表"].cell(row=2, column=1).value == "硬件问题"
    finally:
        loaded.close()


def test_stats_sheet_zero_resolved_keeps_zero_row(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    wb.active.title = "售后记录"
    rows = [{"issue_type": "硬件问题", "resolved": "否"} for _ in range(2)]
    ax._write_stats_sheet(wb, rows)
    ws = wb["统计图表"]
    # 合计行=第 3 行，pr=last+3=6：表头第 5 行，已解决 0 / 未解决 2 两行都保留
    assert [ws.cell(row=3, column=c).value for c in range(1, 5)] == [
        "合计", 2, 0, 2]
    assert [ws.cell(row=6, column=c).value for c in range(1, 3)] == ["已解决", 0]
    assert [ws.cell(row=7, column=c).value for c in range(1, 3)] == ["未解决", 2]
    assert ws.cell(row=2, column=3).value == 0


def test_export_side_panel_full_blocks_and_charts(monkeypatch, tmp_path):
    from openpyxl.chart import BarChart, PieChart

    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    ws = wb.active
    ws.title = "售后记录"
    types = ["硬件问题", "软件问题", "操作问题"]
    regions = ["华东", "华南", "华北"]
    responses = ["30分钟内", "2小时内", "24小时内"]
    resolvers = ["张三", "李四", "王五"]
    rows = []
    for i in range(30):
        rows.append({
            "issue_type": types[i % 3],
            "region": regions[i % 3],
            "response_time": responses[i % 3],
            "resolver": resolvers[i % 3],
            "room_name": "球房%d" % (i % 4),
            "table_no": "%02d" % i,
            "problem": "问题%d" % i,
            "resolved": "是" if i % 2 == 0 else "否",
            "occurred_at": "2026-08-%02d 10:00:00" % (1 + i % 28),
            "created_at": "2026-08-20 10:00:00",
        })
    assert ax._write_export_sheet(ws, rows) is True
    # 侧栏只占已有数据行，不扩 max_row、不动 A:N
    assert ws.max_row == 31
    assert ws.max_column == 23
    labels = {ws.cell(row=r, column=16).value for r in range(2, 32)}
    for name in ("本表概览 · 售后记录", "记录总数", "已解决", "未解决",
                 "问题类型分布", "地区分布", "响应档位", "解决人 TOP"):
        assert name in labels
    # 类型分布行：彩色标签 + 数量/占比
    type_row = next(r for r in range(2, 32)
                    if ws.cell(row=r, column=16).value == "硬件问题")
    assert ws.cell(row=type_row, column=16).font.bold
    assert ws.cell(row=type_row, column=16).fill.fill_type == "solid"
    assert ws.cell(row=type_row, column=17).value == 10
    assert ws.cell(row=type_row, column=18).value == "33.3%"
    # 响应档位行按快慢分色
    tier_row = next(r for r in range(2, 32)
                    if ws.cell(row=r, column=16).value == "30分钟内")
    assert ws.cell(row=tier_row, column=16).font.color.rgb.endswith("1A9E6C")
    # 两张悬浮图表：解决状态饼图 + 类型柱图（多色数据点）
    assert len(ws._charts) == 2
    pie, bar = ws._charts
    assert isinstance(pie, PieChart) and isinstance(bar, BarChart)
    assert len(pie.series[0].data_points) == 2
    assert len(bar.series[0].data_points) == 3
    assert bar.title is not None
    # 保存回读 + 回导：侧栏零影响（跳过 0、错误 0、条数不变）
    path = tmp_path / "rich.xlsx"
    wb.save(path)
    loaded = load_workbook(path)
    try:
        assert len(loaded["售后记录"]._charts) == 2
        assert loaded["售后记录"]["P2"].value == "本表概览 · 售后记录"
    finally:
        loaded.close()
    report = ax.parse_excel_rows(str(path), with_report=True)
    assert report.skipped == 0 and report.errors == 0
    assert len(report.rows) == 30


def test_export_empty_workbook_keeps_header_only(monkeypatch, tmp_path):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    ws = wb.active
    ws.title = "售后记录"
    assert ax._write_export_sheet(ws, []) is True
    headers = [ws.cell(row=1, column=c).value for c in range(1, 15)]
    assert headers[0] == "类型" and headers[-1] == "周期"
    assert ws.max_row == 1
    assert ws.auto_filter.ref is None
    assert ws.freeze_panes == "A2"
    assert "$A$1:$N$1" in ws.print_area
    assert ws["P2"].value is None and len(ws._charts) == 0
    ax._write_stats_sheet(wb, [])
    assert wb.sheetnames == ["售后记录"]
    path = tmp_path / "empty.xlsx"
    wb.save(path)
    parsed_headers, data = ax.parse_excel_rows(str(path))
    assert "类型" in parsed_headers and "周期" in parsed_headers
    assert data == []


# ==================== 上一周期数据对比（仅指定周期导出时启用） ====================


def _cmp_rows():
    return [
        {"issue_type": "硬件问题", "room_name": "甲", "table_no": "T1",
         "region": "华东", "problem": "P1", "resolved": "是",
         "response_time": "1小时内", "resolver": "张三",
         "occurred_at": "2026-08-19 10:00:00"},
        {"issue_type": "硬件问题", "room_name": "甲", "table_no": "T2",
         "region": "华东", "problem": "P2", "resolved": "否",
         "response_time": "2小时内", "resolver": "张三",
         "occurred_at": "2026-08-20 10:00:00"},
        {"issue_type": "软件问题", "room_name": "乙", "table_no": "T3",
         "region": "华南", "problem": "P3", "resolved": "是",
         "response_time": "24小时内", "resolver": "李四",
         "occurred_at": "2026-08-21 10:00:00"},
        {"issue_type": "软件问题", "room_name": "乙", "table_no": "T4",
         "region": "西南", "problem": "P4", "resolved": "否",
         "response_time": "", "resolver": "",
         "occurred_at": "2026-08-22 10:00:00"},
        {"issue_type": "操作问题", "room_name": "丙", "table_no": "T5",
         "region": "华北", "problem": "P5", "resolved": "否",
         "response_time": "", "resolver": "",
         "occurred_at": "2026-08-23 10:00:00"},
    ]


def _cmp_prev():
    return [
        {"issue_type": "硬件问题", "room_name": "甲", "table_no": "P1",
         "region": "华东", "problem": "Q1", "resolved": "是",
         "response_time": "1小时内", "resolver": "张三",
         "occurred_at": "2026-08-12 10:00:00"},
        {"issue_type": "软件问题", "room_name": "乙", "table_no": "P2",
         "region": "华南", "problem": "Q2", "resolved": "否",
         "response_time": "2小时内", "resolver": "李四",
         "occurred_at": "2026-08-13 10:00:00"},
    ]


def _compare_dict(prev_rows=None, matched=True):
    return {
        "matched": matched,
        "prev_rows": _cmp_prev() if prev_rows is None else prev_rows,
        "current_label": "08/18 - 08/24",
        "previous_label": "08/11 - 08/17" if matched else "无法匹配",
        "empty_note": ax._COMPARE_EMPTY,
    }


def test_compare_metric_invariants_and_missing_states():
    # 数值格式：差额写数值配 +0;-0;0，变化率写比值配 +0.0%;-0.0%;0.0%
    r = ax._compare_metric(10, 8, kind="count", polarity="up_good")
    assert (r["prev"], r["diff"], r["rate"]) == (8, 2, 0.25)
    assert r["status"] == "上升" and r["tone"] == "success"
    assert r["value_fmt"] == "#,##0"
    assert r["diff_fmt"] == "+0;-0;0"
    assert r["rate_fmt"] == "+0.0%;-0.0%;0.0%"
    assert ax._compare_metric(5, 8, kind="count", polarity="up_good")["tone"] == "danger"
    down_bad = ax._compare_metric(5, 8, kind="count", polarity="up_bad")
    assert down_bad["status"] == "下降" and down_bad["tone"] == "success"
    flat = ax._compare_metric(8, 8, kind="count")
    assert (flat["diff"], flat["rate"], flat["status"]) == (0, 0.0, "持平")
    assert flat["tone"] == "muted"
    # rate / float 类型：差额与变化率分别为比值、小数
    rr = ax._compare_metric(0.5, 0.25, kind="rate", polarity="up_good")
    assert rr["value_fmt"] == "0.0%"
    assert rr["diff"] == 0.25 and rr["rate"] == 1.0
    fr = ax._compare_metric(2.0, 1.5, kind="float")
    assert fr["value_fmt"] == "0.0" and fr["diff"] == 0.5
    assert fr["rate"] == 0.333
    # 基期为 0：保留上一周期 0 与差额，变化率留 None 且明确标注
    zero = ax._compare_metric(3, 0, kind="count")
    assert zero["prev"] == 0 and zero["diff"] == 3 and zero["rate"] is None
    assert zero["status"] == "无法对比"
    assert zero["note"] == ax._COMPARE_ZERO_NOTE
    # 上周期整体无记录：三项数值全留空；无法匹配上一周期同理
    empty = ax._compare_metric(3, 0, prev_scope_empty=True)
    assert empty["prev"] is None and empty["diff"] is None and empty["rate"] is None
    assert empty["status"] == "无法对比" and empty["note"] == ax._COMPARE_EMPTY
    unmatched = ax._compare_metric(3, 0, matched=False)
    assert unmatched["prev"] is None and unmatched["diff"] is None
    assert unmatched["rate"] is None and unmatched["status"] == "无法对比"
    assert unmatched["note"] == ax._COMPARE_UNMATCHED


def test_compare_side_panel_fields_formats_and_prev_zero(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    rows = _cmp_rows() * 6   # 行数足够，侧栏完整展开
    wb = Workbook()
    ws = wb.active
    ws.title = "售后记录"
    assert ax._write_export_sheet(ws, rows, compare=_compare_dict()) is True

    # 字段命名与顺序固定：P..W 八列
    assert [ws.cell(row=2, column=c).value for c in range(16, 24)] == [
        "本表概览 · 售后记录", "本周期\n08/18 - 08/24", "占比/说明",
        "上一周期\n08/11 - 08/17", "差额", "变化率", "对比状态", "缺失标注"]
    assert ws.max_row == 31   # 仍不扩 max_row，回导零影响
    # 记录总数：本周期 30，上一周期 2，差额 28，变化率 1400%
    total_row = next(r for r in range(3, 32)
                     if ws.cell(row=r, column=16).value == "记录总数")
    assert [ws.cell(row=total_row, column=c).value for c in range(17, 23)] == [
        30, "条", 2, 28, 14.0, "上升"]
    assert ws.cell(row=total_row, column=19).number_format == "#,##0"
    assert ws.cell(row=total_row, column=20).number_format == "+0;-0;0"
    assert ws.cell(row=total_row, column=21).number_format == "+0.0%;-0.0%;0.0%"
    assert ws.cell(row=total_row, column=22).font.color.rgb.endswith("0078D4")
    # 已解决/未解决方向语义：上升分别绿/红
    yes_row = next(r for r in range(3, 32)
                   if ws.cell(row=r, column=16).value == "已解决")
    no_row = next(r for r in range(3, 32)
                  if ws.cell(row=r, column=16).value == "未解决")
    assert ws.cell(row=yes_row, column=17).value == 12
    assert ws.cell(row=yes_row, column=19).value == 1
    assert ws.cell(row=yes_row, column=20).value == 11
    assert ws.cell(row=yes_row, column=22).font.color.rgb.endswith("1A9E6C")
    assert ws.cell(row=no_row, column=17).value == 18
    assert ws.cell(row=no_row, column=20).value == 17
    assert ws.cell(row=no_row, column=22).font.color.rgb.endswith("CF4452")
    # 类型分布：上一周期为 0 的类型 → 差额=本期数量，变化率留空并标注
    op_row = next(r for r in range(3, 32)
                  if ws.cell(row=r, column=16).value == "操作问题")
    assert ws.cell(row=op_row, column=17).value == 6
    assert ws.cell(row=op_row, column=19).value == 0
    assert ws.cell(row=op_row, column=20).value == 6
    assert ws.cell(row=op_row, column=21).value is None
    assert ws.cell(row=op_row, column=22).value == "无法对比"
    assert ws.cell(row=op_row, column=23).value == "上期为 0，变化率不适用"
    # 图表仍基于本周期本列生成：饼图+柱图
    assert len(ws._charts) == 2


def test_compare_side_panel_unmatched_and_empty_notes(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    rows = _cmp_rows() * 6
    for compare, note in (
            (_compare_dict(matched=False, prev_rows=[]), "无法匹配上一周期"),
            (_compare_dict(prev_rows=[]), "上周期无记录")):
        wb = Workbook()
        ws = wb.active
        ws.title = "售后记录"
        ax._write_export_sheet(ws, rows, compare=compare)
        total_row = next(r for r in range(3, 32)
                         if ws.cell(row=r, column=16).value == "记录总数")
        assert ws.cell(row=total_row, column=17).value == 30
        for col in (19, 20, 21):
            assert ws.cell(row=total_row, column=col).value is None
        assert ws.cell(row=total_row, column=22).value == "无法对比"
        assert ws.cell(row=total_row, column=23).value == note


def test_compare_stats_sheet_block_keeps_existing_layout(monkeypatch):
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    wb = Workbook()
    wb.active.title = "售后记录"
    ax._write_stats_sheet(wb, _cmp_rows(), compare=_compare_dict())
    ws = wb["统计图表"]
    # 既有类型表/合计/饼图源/关键指标位置不变
    assert [ws.cell(row=r, column=c).value for r in (2, 3, 4) for c in (1, 2, 3, 4)] == [
        "硬件问题", 2, 1, 1, "软件问题", 2, 1, 1, "操作问题", 1, 0, 1]
    assert [ws.cell(row=5, column=c).value for c in range(1, 5)] == [
        "合计", 5, 2, 3]
    assert [ws.cell(row=8, column=c).value for r in (8,) for c in (1, 2)] == [
        "已解决", 2]
    assert ws.cell(row=16, column=1).value == "关键指标"
    assert len(ws._charts) == 2
    # 对比块在既有内容下方，字段命名与数据 sheet 侧栏一致
    head_row = next(r for r in range(1, ws.max_row + 1)
                    if ws.cell(row=r, column=1).value
                    == "上一周期数据对比 · 统计图表")
    assert head_row > 27
    assert [ws.cell(row=head_row, column=c).value for c in range(2, 9)] == [
        "本周期\n08/18 - 08/24", "占比/说明", "上一周期\n08/11 - 08/17",
        "差额", "变化率", "对比状态", "缺失标注"]
    def find(label):
        return next(r for r in range(head_row + 1, ws.max_row + 1)
                    if ws.cell(row=r, column=1).value == label)
    total_row = find("记录总数")
    assert [ws.cell(row=total_row, column=c).value for c in range(2, 8)] == [
        5, "条", 2, 3, 1.5, "上升"]
    assert ws.cell(row=total_row, column=4).number_format == "#,##0"
    assert ws.cell(row=total_row, column=5).number_format == "+0;-0;0"
    assert ws.cell(row=total_row, column=6).number_format == "+0.0%;-0.0%;0.0%"
    # 关键指标对应的比率/均值同样有对比；格式与统计表一致
    yes_rate = find("已解决率")
    assert ws.cell(row=yes_rate, column=2).value == 2 / 5
    assert ws.cell(row=yes_rate, column=4).value == 0.5
    assert ws.cell(row=yes_rate, column=2).number_format == "0.0%"
    assert ws.cell(row=yes_rate, column=4).number_format == "0.0%"
    assert ws.cell(row=yes_rate, column=5).value == round(0.4 - 0.5, 4)
    assert ws.cell(row=yes_rate, column=7).value == "下降"
    assert ws.cell(row=find("平均每类数量"), column=2).number_format == "0.0"
    # 类型/地区分布按同一口径：上周期为 0 留空变化率并标注
    op_row = find("操作问题")
    assert ws.cell(row=op_row, column=2).value == 1
    assert ws.cell(row=op_row, column=4).value == 0
    assert ws.cell(row=op_row, column=5).value == 1
    assert ws.cell(row=op_row, column=6).value is None
    assert ws.cell(row=op_row, column=7).value == "无法对比"
    assert ws.cell(row=op_row, column=8).value == "上期为 0，变化率不适用"
    # 最多问题类型/时间范围按文本项标注不适用
    text_row = find("最多问题类型")
    assert ws.cell(row=text_row, column=4).value == "硬件问题"
    assert ws.cell(row=text_row, column=7).value == "不适用"
    assert ws.cell(row=text_row, column=8).value == "文本项，不参与数值对比"

    # 全部周期（不传 compare）不产生任何对比块
    wb2 = Workbook()
    wb2.active.title = "售后记录"
    ax._write_stats_sheet(wb2, _cmp_rows())
    ws2 = wb2["统计图表"]
    assert all("上一周期" not in str(cell.value or "")
               for row in ws2.iter_rows() for cell in row)


@pytest.fixture
def compare_db(monkeypatch, tmp_path):
    import sqlite3

    import database.backend as backend
    import database.table_db as table_db
    from database import schema

    path = str(tmp_path / "cmp.db")
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(adb, "load_cycle_mode", lambda: dict(TUE))
    sl = sqlite3.connect(path)
    sl.executescript(schema.to_sqlite_ddl("aftersale_records"))
    sl.commit()
    sl.close()
    return path


def _seed_compare_db(path, recs):
    import sqlite3

    sl = sqlite3.connect(path)
    for i, rec in enumerate(recs):
        sl.execute(
            "INSERT INTO aftersale_records "
            "(record_uuid, created_at, occurred_at, creator, issue_type, "
            "table_no, room_name, region, problem, cause, resolved, "
            "is_initiative, is_our_problem, solution, resolver, "
            "response_time, snk_code, device_code, cycle_start, "
            "updated_at, is_important, deleted) "
            "VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, '', ?, '否', '是', '', "
            "?, ?, '', '', ?, '', 0, 0)",
            (f"cmp-uuid-{i}", rec["occurred_at"], rec["occurred_at"],
             rec["issue_type"], rec["table_no"], rec["room_name"],
             rec["region"], rec["problem"], rec["resolved"],
             rec["resolver"], rec["response_time"], rec["cycle_start"]))
    sl.commit()
    sl.close()


def _export_compare_records():
    cur = _cmp_rows()
    for rec in cur:
        rec["cycle_start"] = "2026/08/18"
    prev = _cmp_prev()
    for rec in prev:
        rec["cycle_start"] = "2026/08/11"
    return cur + prev


def test_export_xlsx_compare_covers_every_sheet_and_all_period_skips(
        compare_db, tmp_path):
    _seed_compare_db(compare_db, _export_compare_records())
    out = tmp_path / "周期导出.xlsx"
    n = adb.export_xlsx(str(out), cycle_start="2026/08/18")
    assert n == 5
    wb = load_workbook(out, data_only=True)
    try:
        assert {"售后记录", "硬件问题", "软件问题", "操作问题", "统计图表"} <= set(
            wb.sheetnames)
        expect_heads = [
            "本周期\n08/18 - 08/24", "占比/说明", "上一周期\n08/11 - 08/17",
            "差额", "变化率", "对比状态", "缺失标注"]
        expect = {
            "售后记录": (5, 2, 3, 1.5, "上升"),
            "硬件问题": (2, 1, 1, 1.0, "上升"),
            "软件问题": (2, 1, 1, 1.0, "上升"),
        }
        for name in ("售后记录", "硬件问题", "软件问题", "操作问题"):
            ws = wb[name]
            assert ws["P2"].value == f"本表概览 · {name}"
            assert [ws.cell(row=2, column=c).value for c in range(17, 24)] == expect_heads
            total_row = next(r for r in range(3, ws.max_row + 1)
                             if ws.cell(row=r, column=16).value == "记录总数")
            if name in expect:
                cur, prev, diff, rate, status = expect[name]
                assert [ws.cell(row=total_row, column=c).value
                        for c in range(17, 23)] == [cur, "条", prev, diff, rate, status]
                assert ws.cell(row=total_row, column=19).number_format == "#,##0"
                assert ws.cell(row=total_row, column=20).number_format == "+0;-0;0"
                assert ws.cell(row=total_row, column=21).number_format == "+0.0%;-0.0%;0.0%"
                assert prev + diff == cur
            else:
                # 操作问题上周期无记录：数值列留空，状态/标注明确
                assert ws.cell(row=total_row, column=17).value == 1
                assert ws.cell(row=total_row, column=19).value is None
                assert ws.cell(row=total_row, column=20).value is None
                assert ws.cell(row=total_row, column=21).value is None
                assert ws.cell(row=total_row, column=22).value == "无法对比"
                assert ws.cell(row=total_row, column=23).value == "上周期无记录"

        # 统计图表 sheet：既有结构与指标保留，新增同口径对比块
        ws = wb["统计图表"]
        assert [ws.cell(row=5, column=c).value for c in range(1, 5)] == [
            "合计", 5, 2, 3]
        head_row = next(r for r in range(1, ws.max_row + 1)
                        if ws.cell(row=r, column=1).value
                        == "上一周期数据对比 · 统计图表")
        assert [ws.cell(row=head_row, column=c).value for c in range(2, 9)] == expect_heads
        def find(label):
            return next(r for r in range(head_row + 1, ws.max_row + 1)
                        if ws.cell(row=r, column=1).value == label)
        tr = find("记录总数")
        assert [ws.cell(row=tr, column=c).value for c in range(2, 8)] == [
            5, "条", 2, 3, 1.5, "上升"]
        op = find("操作问题")
        assert ws.cell(row=op, column=4).value == 0
        assert ws.cell(row=op, column=5).value == 1
        assert ws.cell(row=op, column=6).value is None
        assert ws.cell(row=op, column=7).value == "无法对比"
        assert ws.cell(row=op, column=8).value == "上期为 0，变化率不适用"
    finally:
        wb.close()

    # 导出 → 回导不变量：对比侧栏零影响
    report = ax.parse_excel_rows(str(out), with_report=True)
    assert len(report.rows) == 5 and report.skipped == 0 and report.errors == 0

    # 全部周期导出：不输出任何对比内容，侧栏恢复原有概览版
    out_all = tmp_path / "全部周期.xlsx"
    assert adb.export_xlsx(str(out_all)) == 7
    wb_all = load_workbook(out_all, data_only=True)
    try:
        ws = wb_all["售后记录"]
        assert ws["P2"].value == "本表概览 · 售后记录"
        assert ws.cell(row=2, column=22).value is None
        for sheet in wb_all.worksheets:
            for row in sheet.iter_rows(values_only=True):
                for value in row:
                    text = str(value or "")
                    assert "上一周期" not in text and text not in ("差额", "变化率")
    finally:
        wb_all.close()
