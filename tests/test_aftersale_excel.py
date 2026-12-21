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
