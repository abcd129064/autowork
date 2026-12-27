# -*- coding: utf-8 -*-
"""行数据 → 单元格呈现：这样「呈现规则」可以单独测试，page.py 只负责把 CellSpec 应用到表格。"""

from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtGui import QColor
from qfluentwidgets import isDarkTheme

from core.design_tokens import SEMANTIC, lighten
from windows.aftersale.common import TABLE_COLUMNS, _YES_NO_COLORS
from windows.aftersale.records.query_state import short_dt as _short_dt

# 重要标记行底色：勾选「重要」后该条在列表中淡黄显示
_IMPORTANT_BG_LIGHT = QColor(255, 243, 205)
_IMPORTANT_BG_DARK = QColor(64, 57, 28)

# 操作列链接清单：
# 未解决行 3 段、已解决行 2 段，按行取而非按行号
OPS_LINKS_UNRESOLVED = (("已解决", "primary", "resolve"),
                        ("编辑", "primary", "edit"),
                        ("删除", "danger", "delete"))
OPS_LINKS_RESOLVED = (("编辑", "primary", "edit"),
                      ("删除", "danger", "delete"))

# 字体类别 → page.py 预构建的 QFont 实例
FONT_NORMAL = ""
FONT_SMALL = "small"
FONT_BOLD = "bold"


class CellSpec(object):
    """一个单元格的呈现描述：用 __slots__ 是因为一张表几百行 × 十几列会产生上千个实例，少一份 __dict__ 在滚动时能明显降低内存抖动。"""

    __slots__ = ("text", "font", "fg", "bg", "align_center", "links")

    def __init__(self, text="", font=FONT_NORMAL, fg=None, bg=None,
                 align_center=False, links=None):
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self.text = text
        self.font = font
        self.fg = fg
        self.bg = bg
        self.align_center = align_center
        self.links = links


def row_background(rec: dict):
    """行底色：重要标记行随主题淡黄/暗黄，其余 None。"""
    if not bool(rec.get("is_important")):
        return None
    # 深浅两套都偏暗黄而不是纯黄：纯黄在深色主题下会刺眼到看不清文字
    return _IMPORTANT_BG_DARK if isDarkTheme() else _IMPORTANT_BG_LIGHT


def _badge_color(key: str, is_yes: bool) -> str:
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    yes_c, _no_c = _YES_NO_COLORS[key]
    color = yes_c if is_yes else SEMANTIC["neutral"]
    if isDarkTheme():
        # SEMANTIC 为浅色底选的低饱和色，深色背景上「否」的石板灰近乎全黑、「是」的蓝也偏暗 → 统一提亮 35%
        color = lighten(color, 0.35)
    return color


def _badge_cell(key: str, rec: dict, row_bg) -> CellSpec:
    """是/否徽章文本化：只用语义色加粗文字强调「是」，不再铺整格半透明底色。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    is_yes = str(rec.get(key) or "") == "是"
    color = _badge_color(key, is_yes)
    return CellSpec(text="是" if is_yes else "否", font=FONT_BOLD,
                    fg=QColor(color), bg=None, align_center=True)


def cell_for(key: str, rec: dict, row_bg=None) -> CellSpec:
    """单列呈现规则。"""
    if key == "created_at":
        # 显示文本截短丢年份，排序交给 SQL 按原始 created_at 列做
        return CellSpec(
            text="%s\n%s" % (_short_dt(rec.get("created_at")),
                             str(rec.get("creator") or "")),
            font=FONT_SMALL)
    if key == "location":
        # 显示文本是换行与全角空格拼串，排序由 SQL 按球房、地区、桌号逐级做
        return CellSpec(
            text="%s\n%s　%s" % (str(rec.get("room_name") or ""),
                                  str(rec.get("region") or ""),
                                  str(rec.get("table_no") or "")),
            font=FONT_SMALL)
    if key == "response_time":
        # 显示文本混入解决人行，排序仍按原始 response_time 列
        return CellSpec(
            text="%s\n%s" % (str(rec.get("response_time") or "—"),
                             str(rec.get("resolver") or "")),
            font=FONT_SMALL)
    if key in _YES_NO_COLORS:
        return _badge_cell(key, rec, row_bg)
    if key == "ops":
        # 操作列：空文本 + 链接清单，由视图级委托按矩形自绘并反查命中，零子控件。清单按行取
        links = (OPS_LINKS_RESOLVED
                 if str(rec.get("resolved") or "") == "是"
                 else OPS_LINKS_UNRESOLVED)
        return CellSpec(text="", links=links)
    return CellSpec(text=str(rec.get(key) or ""))


def data_cells(rec: dict):
    """一条记录的整行单元格描述。表头、列宽、单元格三处共用 TABLE_COLUMNS 这一份定义，加列时只改一处，不会出现表头多一列、数据整体错位。"""
    row_bg = row_background(rec)
    # 先算行底色再逐列取规格：徽章需要知道行底色才能决定要不要加底
    return [cell_for(key, rec, row_bg) for key, _h, _w in TABLE_COLUMNS]


__all__ = ["CellSpec", "data_cells", "row_background",
           "cell_for", "OPS_LINKS_RESOLVED", "OPS_LINKS_UNRESOLVED",
           "FONT_NORMAL", "FONT_SMALL", "FONT_BOLD"]
