# -*- coding: utf-8 -*-
"""行数据 → 单元格呈现描述（纯数据规格，不建控件，供单测与视图共用）。"""

from PySide6.QtGui import QColor

from core.design_tokens import SEMANTIC
from windows.run_video.common import TABLE_COLUMNS, _OPS_LINKS, _category_color
from windows.run_video.records.query_state import short_dt

# 字体类别键 → page.py 循环外预构建的 QFont（DemiBold 600，遵守 token 字重上限）
FONT_NORMAL = ""
FONT_BOLD = "bold"

_DESC_LIMIT = 60
_REMARK_LIMIT = 60


class CellSpec(object):
    """一个单元格的呈现描述。__slots__ 减少整页上千个实例的内存占用。"""

    __slots__ = ("text", "tooltip", "font", "fg", "bg",
                 "align_center", "links")

    def __init__(self, text="", tooltip="", font=FONT_NORMAL, fg=None,
                 bg=None, align_center=False, links=None):
        self.text = text
        self.tooltip = tooltip
        self.font = font
        self.fg = fg
        self.bg = bg
        self.align_center = align_center
        self.links = links


def _clip(text: str, limit: int):
    """超长截断并只在真截断时挂完整文本 tooltip。"""
    if len(text) > limit:
        return text[:limit] + "…", text
    return text, ""


def _plain_cell(rec: dict, key: str) -> CellSpec:
    return CellSpec(text=str(rec.get(key) or ""))


def _category_cell(rec: dict) -> CellSpec:
    """分类纯字色（定稿方案，与售后 _badge_cell 一致）：只上语义字色加粗，不铺整格底。"""
    text = str(rec.get("category") or "")
    return CellSpec(text=text, font=FONT_BOLD, fg=_category_color(text),
                    bg=None, align_center=True)


def _yes_semantic_cell(rec: dict, key: str, yes_semantic: str) -> CellSpec:
    """是/否列：'是' 用语义色加粗强调，其余保持普通字居中；不套用历史 30 字截断。"""
    text = str(rec.get(key) or "")
    is_yes = (text == "是")
    return CellSpec(
        text=text,
        font=FONT_BOLD if is_yes else FONT_NORMAL,
        fg=QColor(SEMANTIC[yes_semantic]) if is_yes else None,
        align_center=True)


def _clipped_cell(rec: dict, key: str, limit: int) -> CellSpec:
    text, tooltip = _clip(str(rec.get(key) or ""), limit)
    return CellSpec(text=text, tooltip=tooltip)


def cell_for(key: str, rec: dict) -> CellSpec:
    """单列呈现规则；key 取自 TABLE_COLUMNS，未登记的键按普通文本列兜底。"""
    if key == "created_at":
        return CellSpec(text=short_dt(rec.get("created_at")))
    if key == "category":
        return _category_cell(rec)
    if key == "occurred_at":
        # 单元格只显示日期前 10 位，历史带时分秒串的完整值在行 tooltip 中保留
        occ = str(rec.get("occurred_at") or "")
        return CellSpec(text=occ[:10] if len(occ) >= 10 else occ)
    if key == "description":
        return _clipped_cell(rec, key, _DESC_LIMIT)
    if key == "remark":
        return _clipped_cell(rec, key, _REMARK_LIMIT)
    if key == "repro":
        return _yes_semantic_cell(rec, key, "success")
    if key == "new_program":
        return _yes_semantic_cell(rec, key, "info")
    if key == "ops":
        return CellSpec(text="", links=_OPS_LINKS)
    return _plain_cell(rec, key)


def data_cells(rec: dict) -> list:
    """一条记录的整行单元格描述，列序严格等于 TABLE_COLUMNS。"""
    return [cell_for(key, rec) for key, _header, _width in TABLE_COLUMNS]


__all__ = ["CellSpec", "cell_for", "data_cells", "FONT_NORMAL", "FONT_BOLD"]
