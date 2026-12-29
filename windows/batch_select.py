# -*- coding: utf-8 -*-
"""表格多选批量能力共用实现：底部已选计数、纯悬浮批量卡片与右键批量菜单。"""

import os
import subprocess
from datetime import datetime

from PySide6.QtCore import QObject, QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel, CheckBox, FluentIcon, MenuAnimationType, PushButton,
    RoundMenu, Action, TransparentDropDownPushButton, isDarkTheme,
)

from core.utils import show_info_bar

__all__ = [
    "selection_summary_tip", "write_dicts_xlsx", "copy_table_rows_tsv",
    "RowBatchController",
]


def selection_summary_tip(selected_count: int, page_row_count: int) -> str:
    """底部括号里的选中提示：空选给空串，全选本页与部分选中分开措辞。"""
    if selected_count <= 0 or page_row_count <= 0:
        return ""
    if selected_count >= page_row_count:
        return f"本页全选 {selected_count} 条"
    return f"已选 {selected_count} 条"


def write_dicts_xlsx(path, header, keys, rows, sheet_title="数据"):
    """把行字典写成 xlsx 文本单元格，防长编号进 Excel 变日期或科学计数。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = str(sheet_title or "数据")[:31]
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="D9F2F4")
    for c, text in enumerate(header, 1):
        cell = ws.cell(row=1, column=c, value=str(text))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(c)].width = max(
            10, min(40, len(str(text)) * 2 + 6))
    for r, item in enumerate(rows, 2):
        for c, k in enumerate(keys, 1):
            val = str(item.get(k) if item.get(k) is not None else "")
            cell = ws.cell(row=r, column=c, value=val)
            if cell.data_type == "f":
                cell.data_type = "s"
            cell.number_format = "@"
    ws.freeze_panes = "A2"
    wb.save(path)
    return len(rows)


def copy_table_selection_cells(table) -> int:
    """按当前选中的格子复制 TSV；只读编辑框里拖选了文字则优先复制那段文字。"""
    focus = QApplication.focusWidget()
    if focus is not None and table.isAncestorOf(focus):
        getter = getattr(focus, "textCursor", None)
        if getter is not None:
            tc = focus.textCursor()
            if tc.hasSelection():
                QApplication.clipboard().setText(
                    tc.selectedText().replace("\u2029", "\n"))
                return len(tc.selectedText())
    items = table.selectedItems()
    if not items:
        return 0
    cells = sorted((it.row(), it.column(), it.text()) for it in items)
    lines, cur_row, parts = [], None, []
    for row, _col, text in cells:
        if row != cur_row:
            if parts:
                lines.append("\t".join(parts))
            cur_row, parts = row, []
        parts.append(text)
    if parts:
        lines.append("\t".join(parts))
    QApplication.clipboard().setText("\n".join(lines))
    return len(lines)


def copy_table_rows_tsv(table, rows, skip_cols=()) -> int:
    """把指定行号的可见单元格拼成 TSV 写剪贴板，换行压成空格防止串行。"""
    skip = set(skip_cols or ())
    lines = []
    for r in rows or ():
        vals = []
        for c in range(table.columnCount()):
            if c in skip or table.isColumnHidden(c):
                continue
            it = table.item(r, c)
            vals.append((it.text() if it else "").replace("\n", " "))
        if vals:
            lines.append("\t".join(vals))
    if lines:
        QApplication.clipboard().setText("\n".join(lines))
    return len(lines)


def _open_in_folder(path: str):
    """在资源管理器里定位导出文件，失败静默不反过来打断导出结果。"""
    try:
        subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
    except Exception:
        pass


def _patch_more_menu_anim(menu):
    """让「更多复制」下拉跟随全局动画开关，与运维面板其他菜单一致。"""
    from core.perf import is_animation_enabled

    def _exec(pos, ani=True, aniType=None):
        if not is_animation_enabled():
            aniType = MenuAnimationType.NONE
        RoundMenu.exec(menu, pos, ani=ani, aniType=aniType)
    menu.exec = _exec


class RowBatchController(QObject):
    """选中行批量操作控制器：挂在已有表格页上，不改页面布局和 eventFilter 继承链。

    primary_copy 为 (kind, 菜单文案, 按钮文案, 列 key, 是否去重)；
    extra_copy 为同结构列表放进「更多复制」。计数标签只在已显示「共 …」时随选区刷新，
    避免把「正在加载」「同步失败」这类临时状态盖掉。
    """

    def __init__(self, page, table, *, columns, sheet_title="数据",
                 export_prefix="选中", primary_copy=None, extra_copy=(),
                 skip_row_keys=(), skip_export_keys=(), base_count_fn=None,
                 count_label=None, rows_provider=None, extra_bar_factory=None,
                 primary_attr="_btn_batch_copy_names"):
        super().__init__(page)
        self.page = page
        self._table = table
        self.columns = list(columns)
        self._col_index = {k: i for i, (k, _t, _w) in enumerate(self.columns)}
        self._sheet_title = sheet_title
        self._export_prefix = export_prefix
        self._skip_row_keys = set(skip_row_keys or ())
        self._skip_export_keys = set(skip_export_keys or ())
        self._base_count_fn = base_count_fn
        self._count_label = count_label
        self._rows_provider = rows_provider
        self._primary_kind = primary_copy[0] if primary_copy else ""
        self._primary_label = primary_copy[1] if primary_copy else ""
        self._col_kinds = {}
        self._more_kinds = ["cells", "rows"]
        if primary_copy:
            self._col_kinds[primary_copy[0]] = (
                primary_copy[1], primary_copy[3], bool(primary_copy[4]))
        for kind, label, key, dedup in (extra_copy or ()):
            self._col_kinds[kind] = (label, key, bool(dedup))
            self._more_kinds.append(kind)

        self._batch_chk_prev = Qt.CheckState.Unchecked
        self._extra_buttons = []
        self._primary_btn = None

        bar = QWidget(page)
        bar.setObjectName("batchBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.bar = bar
        self.refresh_bar_style()
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(12, 6, 12, 6)
        lay.setSpacing(8)

        self._batch_chk_all = CheckBox("全选本页", bar)
        self._batch_chk_all.setToolTip("未选或半选时点击全选，已全选时点击清空")
        self._batch_chk_all.checkStateChanged.connect(self.on_batch_toggle_all)
        lay.addWidget(self._batch_chk_all)

        self._batch_lbl = BodyLabel("已选 0 条", bar)
        lay.addWidget(self._batch_lbl)

        if primary_copy:
            btn_p = PushButton(FluentIcon.COPY, primary_copy[2], bar)
            btn_p.setToolTip(f"{primary_copy[1]}，每行一个")
            btn_p.clicked.connect(
                lambda: self.copy_selected_text(self._primary_kind))
            lay.addWidget(btn_p)
            self._primary_btn = btn_p
            setattr(page, primary_attr, btn_p)

        self._btn_batch_export = PushButton(FluentIcon.DOWNLOAD, "导出选中", bar)
        self._btn_batch_export.setToolTip("把选中的行导出为 Excel，只含选中行")
        self._btn_batch_export.clicked.connect(self.export_selected)
        lay.addWidget(self._btn_batch_export)

        if extra_bar_factory is not None:
            self._extra_buttons = list(extra_bar_factory(bar) or ())
            for w in self._extra_buttons:
                lay.addWidget(w)

        self._btn_batch_more = TransparentDropDownPushButton("更多复制", bar)
        menu = RoundMenu("更多复制", self._btn_batch_more)
        for kind in self._more_kinds:
            label = self._kind_label(kind)
            act = Action(FluentIcon.COPY, label, bar)
            act.triggered.connect(
                lambda _=False, k=kind: self.copy_selected_text(k))
            menu.addAction(act)
        _patch_more_menu_anim(menu)
        self._btn_batch_more.setMenu(menu)
        lay.addWidget(self._btn_batch_more)

        self._btn_batch_clear = PushButton(FluentIcon.CANCEL, "取消选择", bar)
        self._btn_batch_clear.setToolTip("清空当前页选中的行")
        self._btn_batch_clear.clicked.connect(self.clear_selection)
        lay.addWidget(self._btn_batch_clear)

        bar.setVisible(False)
        # 与球桌管理页同名挂到 page 上，测试和右键入口都按同一套属性名找控件
        page._batch_bar = bar
        page._batch_chk_all = self._batch_chk_all
        page._batch_lbl = self._batch_lbl
        page._btn_batch_export = self._btn_batch_export
        page._btn_batch_more = self._btn_batch_more
        page._btn_batch_clear = self._btn_batch_clear

        self._table.itemSelectionChanged.connect(self.on_selection_changed)
        self._table.installEventFilter(self)
        self.page.installEventFilter(self)

    def _kind_label(self, kind: str) -> str:
        """复制 kind 对应菜单文案。"""
        if kind == "cells":
            return "复制选中内容"
        if kind == "rows":
            return "复制选中整行"
        return self._col_kinds.get(kind, (kind, "", False))[0]

    def selected_row_indices(self) -> list:
        """当前选中行号去重升序，一行选中多格也只算一行。"""
        return sorted({i.row() for i in self._table.selectedIndexes()})

    def current_rows(self) -> list:
        """当前页行号对应的原始 dict 列表，供导出选中按行号取值。"""
        if self._rows_provider is not None:
            return self._rows_provider() or []
        return getattr(self.page, "_current_rows", []) or []

    def refresh_count_label(self, force: bool = False):
        """刷新底部「共 N …」并拼上选中提示，保留原有筛选提示。"""
        lbl = self._count_label
        if lbl is None or self._base_count_fn is None:
            return
        if not force and not lbl.text().startswith("共 "):
            return
        base, tips = self._base_count_fn()
        tips = list(tips or [])
        sel_tip = selection_summary_tip(
            len(self.selected_row_indices()), self._table.rowCount())
        if sel_tip:
            tips.append(sel_tip)
        suffix = f"（{'　'.join(tips)}）" if tips else ""
        lbl.setText(f"{base}{suffix}")

    def on_selection_changed(self):
        """选区信号入口。"""
        self.sync_selection_ui()

    def sync_selection_ui(self, refresh_count: bool = False):
        """统一刷新底部计数、批量条显隐定位、全选三态和按钮可用态。"""
        k = len(self.selected_row_indices())
        total_rows = self._table.rowCount()
        self.refresh_count_label(force=refresh_count)
        # 与球桌管理一致：单选只刷底部已选数，选满 2 行才浮出卡片
        show_bar = k >= 2
        self.bar.setVisible(show_bar)
        if show_bar:
            self.refresh_bar_style()
            self.position_bar()
            self.bar.raise_()
        self._batch_lbl.setText(f"已选 {k} 条")
        if k == 0 or total_rows == 0:
            chk = Qt.CheckState.Unchecked
        elif k >= total_rows:
            chk = Qt.CheckState.Checked
        else:
            chk = Qt.CheckState.PartiallyChecked
        self._batch_chk_all.blockSignals(True)
        try:
            self._batch_chk_all.setCheckState(chk)
        finally:
            self._batch_chk_all.blockSignals(False)
        self._batch_chk_prev = chk
        for btn in (self._btn_batch_export, self._btn_batch_more,
                    self._btn_batch_clear):
            btn.setEnabled(k > 0)
        if self._primary_btn is not None:
            self._primary_btn.setEnabled(k > 0)
        for btn in self._extra_buttons:
            btn.setEnabled(k > 0)

    def after_populate(self):
        """重铺表格后清掉旧选区并同步一次，防同行数刷新残留旧选中。"""
        self._table.blockSignals(True)
        try:
            self._table.clearSelection()
        finally:
            self._table.blockSignals(False)
        self.sync_selection_ui()

    def on_batch_toggle_all(self, _state=None):
        """点全选框：未全选就全选本页，已全选就清空，避开 Qt 半选循环卡住。"""
        self.set_page_selected(self._batch_chk_prev != Qt.CheckState.Checked)

    def set_page_selected(self, select: bool):
        """整页选中或取消，全程只同步一次界面。"""
        self._table.blockSignals(True)
        try:
            if select:
                self._table.selectAll()
            else:
                self._table.clearSelection()
        finally:
            self._table.blockSignals(False)
        self.sync_selection_ui()

    def clear_selection(self):
        """清空本页选区。"""
        self.set_page_selected(False)

    def refresh_bar_style(self):
        """按深浅主题给悬浮卡片设实底圆角和细边框。"""
        bg, bd = ("#2C2C2C", "#383838") if isDarkTheme() else ("#FFFFFF", "#E0E0E0")
        self.bar.setStyleSheet(
            f"QWidget#batchBar {{ background-color: {bg};"
            f" border: 1px solid {bd}; border-radius: 8px; }}")

    def position_bar(self):
        """把卡片居中贴齐表格下沿内侧，跨嵌套容器用 mapTo 换算坐标。"""
        bar, tbl = self.bar, self._table
        anchor = bar.parentWidget()
        if anchor is None or tbl.width() <= 0:
            return
        avail_w = max(160, tbl.width() - 24)
        if bar.sizeHint().width() <= avail_w:
            bar.adjustSize()
        w = min(bar.sizeHint().width(), avail_w)
        h = max(40, bar.sizeHint().height())
        pos = tbl.mapTo(anchor, QPoint(0, 0))
        x = pos.x() + max(0, (tbl.width() - w) // 2)
        y = pos.y() + max(0, tbl.height() - h - 12)
        bar.setGeometry(x, y, w, h)

    def eventFilter(self, obj, event):
        """表格或页面尺寸/位置变化时跟着挪悬浮卡片，其余事件一律放行。"""
        if (obj is self._table or obj is self.page) and event.type() in (
                QEvent.Type.Resize, QEvent.Type.Move):
            if not self.bar.isHidden():
                self.position_bar()
        return super().eventFilter(obj, event)

    def copy_selected_text(self, kind: str):
        """按复制口径写剪贴板：选中格、整行 TSV 或指定单列去空值。"""
        rows = self.selected_row_indices()
        if not rows:
            return
        if kind == "cells":
            n = copy_table_selection_cells(self._table)
            if n:
                show_info_bar(f"已复制 {n} 行内容到剪贴板", "success",
                              parent=self.page, duration=2000)
            return
        if kind == "rows":
            col_ids = [i for i, (k, _t, _w) in enumerate(self.columns)
                       if k not in self._skip_row_keys]
            lines = []
            for r in rows:
                vals = []
                for c in col_ids:
                    it = self._table.item(r, c)
                    vals.append((it.text() if it else "").replace("\n", " "))
                lines.append("\t".join(vals))
            QApplication.clipboard().setText("\n".join(lines))
            show_info_bar(f"已复制 {len(lines)} 行记录到剪贴板", "success",
                          parent=self.page, duration=2000)
            return
        spec = self._col_kinds.get(kind)
        if spec is None:
            return
        label, key, dedup = spec
        col = self._col_index.get(key)
        if col is None:
            return
        noun = label.removeprefix("复制").strip()
        vals = []
        for r in rows:
            it = self._table.item(r, col)
            v = (it.text() if it else "").strip()
            if v and (not dedup or v not in vals):
                vals.append(v)
        if not vals:
            show_info_bar(f"选中行没有可复制的{noun}", "warning",
                          parent=self.page, duration=2500)
            return
        QApplication.clipboard().setText("\n".join(vals))
        show_info_bar(f"已复制 {len(vals)} 个{noun}", "success",
                      parent=self.page, duration=2000)

    def export_selected(self):
        """把当前页选中的行字典单独导出成 Excel。"""
        data = self.current_rows()
        dicts = [data[r] for r in self.selected_row_indices()
                 if 0 <= r < len(data)]
        if not dicts:
            return
        default = f"{self._export_prefix}_{len(dicts)}条_{datetime.now().strftime('%Y-%m-%d')}.xlsx"
        path, _sel = QFileDialog.getSaveFileName(
            self.page, "导出选中", default, "Excel 工作簿 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        cols = [(k, t) for k, t, *_rest in self.columns
                if k not in self._skip_export_keys]
        header = [t for _k, t in cols]
        keys = [k for k, _t in cols]
        try:
            n = write_dicts_xlsx(path, header, keys, dicts, self._sheet_title)
        except OSError as e:
            show_info_bar(str(e), "error", title="导出失败",
                          parent=self.page, duration=4000)
            return
        show_info_bar(
            f"已导出 {n} 条选中记录", "success", parent=self.page, duration=4000,
            action=("打开所在文件夹", lambda p=path: _open_in_folder(p)))

    def add_menu_action(self, menu, icon, text, slot, enabled=True):
        """往菜单加一条动作并吃掉 triggered 的 bool 参数。"""
        act = Action(icon, text, menu)
        act.setEnabled(bool(enabled))
        act.triggered.connect(lambda _=False, s=slot: s())
        menu.addAction(act)
        return act

    def build_batch_menu(self, count: int, extra_actions=()) -> RoundMenu:
        """多选右键菜单：只放对整批生效的复制、导出和全选/取消动作。"""
        menu = RoundMenu(parent=self._table)
        tip = Action(FluentIcon.INFO, f"已选 {count} 条记录", menu)
        tip.setEnabled(False)
        menu.addAction(tip)
        for kind in ["cells", "rows"]:
            self.add_menu_action(
                menu, FluentIcon.COPY, self._kind_label(kind),
                lambda k=kind: self.copy_selected_text(k))
        single_kinds = ([self._primary_kind] if self._primary_kind else []) + [
            k for k, _label, _key, _d in self._iter_extra_kinds()]
        for kind in single_kinds:
            self.add_menu_action(
                menu, FluentIcon.COPY, self._kind_label(kind),
                lambda k=kind: self.copy_selected_text(k))
        menu.addSeparator()
        self.add_menu_action(
            menu, FluentIcon.DOWNLOAD, f"导出选中为 Excel（{count} 条）",
            self.export_selected)
        extra = list(extra_actions or ())
        if extra:
            for icon, text, slot, enabled in extra:
                self.add_menu_action(menu, icon, text, slot, enabled)
        menu.addSeparator()
        self.add_menu_action(menu, FluentIcon.CHECKBOX, "全选本页",
                             lambda: self.set_page_selected(True))
        self.add_menu_action(menu, FluentIcon.CANCEL, "取消选择",
                             self.clear_selection)
        return menu

    def _iter_extra_kinds(self):
        """额外单列复制项迭代器，供右键菜单复用顺序。"""
        for kind in self._more_kinds[2:]:
            label, key, dedup = self._col_kinds[kind]
            yield kind, label, key, dedup

    def prepare_context_menu_rows(self, pos):
        """右键命中行处理：点在选区外则切到该行，选区内不塌缩多选。"""
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return None, []
        row = idx.row()
        sel_rows = self.selected_row_indices()
        if row not in sel_rows:
            self._table.selectRow(row)
            self.sync_selection_ui()
            sel_rows = self.selected_row_indices() or [row]
        return idx, sel_rows
