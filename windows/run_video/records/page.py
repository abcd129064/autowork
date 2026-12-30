# -*- coding: utf-8 -*-
"""跑视频「记录与统计」容器页：装配部件、呈现单元格与分发用户动作。"""

from database.record_identity import write_ref
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHeaderView, QAbstractItemView,
                              QFileDialog, QTableWidgetItem, QStackedWidget)

from qfluentwidgets import TableWidget, FluentIcon, MessageBox, RoundMenu, Action, PushButton

from core.design_tokens import UI_V2
from core.ops_link_delegate import LINKS_ROLE, install_ops_links
from core.perf import apply_table_smooth_mode
from core.table_shortcuts import bind_refresh_shortcut, bind_table_copy_shortcut
from core.utils import show_info_bar
from windows.stat_charts import StatsOpener, _ledger_options
from windows.table_skeleton import TableSkeleton

from windows.run_video.common import TABLE_COLUMNS, _popup_ani_type
from windows.run_video.records.column_visibility import ColumnVisibilityMixin
from windows.run_video.records.controller import RecordsController
from windows.run_video.records.dialogs import EditLedgerDialog, SignerStatsDialog
from windows.run_video.records.filter_bar import FilterLogicMixin, build_filter_bar
from windows.run_video.records.query_flow import QueryFlowMixin
from windows.run_video.records.query_state import row_tooltip, short_dt, total_text
from windows.batch_select import RowBatchController
from windows.run_video.records.table_adapter import FONT_BOLD, data_cells
from windows.run_video.records.view_parts import (
    RecordsStatePanel, build_stats_cards, build_records_footer,
    update_card_selection)  # noqa: F401

_ROW_HEIGHT = 32  # 用户定稿行高（与售后一致）


class RecordsPage(ColumnVisibilityMixin, FilterLogicMixin, QueryFlowMixin, QWidget):
    """记录与统计页：指标卡 + 筛选 + 分页表格 + 列显隐 + 行编辑/删除 + 统计/导出。"""

    _PERF_PANEL_KEY = "video"

    def __init__(self, parent=None):
        super().__init__(parent)
        self._page_no, self._page_size, self._total, self._seq, self._stats_seq = 1, 50, 0, 0, 0
        self._rows = []
        self._manual_refresh = False
        self._load_in_flight = self._loaded_once_done = self._resetting_filters = False
        self._load_error = ""
        self._last_fingerprint = self._preserve_view = None
        self._signer_stats_open = False
        self._auto_timer = QTimer(self)
        self._auto_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._auto_timer.timeout.connect(self._auto_refresh_tick)
        self._controller = RecordsController(self)
        self._connect_controller()
        self._bold_font = QFont()
        self._bold_font.setWeight(QFont.Weight.DemiBold)  # 600 token 字重上限
        self._init_ui()
        self._sync_auto_timer()
        self._stats_opener = StatsOpener(_ledger_options, "run_video", self)
        self._stats_opener.finished.connect(self._on_stats_finished)

    def _connect_controller(self):
        c = self._controller
        pairs = ((c.rows_ready, self._on_loaded), (c.load_failed, self._on_load_error),
                 (c.stats_ready, self._on_stats_loaded), (c.signers_ready, self._on_signers_ready),
                 (c.candidates_ready, self._on_candidates_ready), (c.fingerprint_ready, self._dispatch_fingerprint),
                 (c.mutation_done, self._on_mutation_done), (c.mutation_failed, self._on_mutation_failed),
                 (c.export_done, self._on_export_done), (c.export_failed, self._on_export_failed),
                 (c.signer_stats_ready, self._on_signer_stats_ready), (c.signer_stats_failed, self._on_signer_stats_failed))
        for sig, slot in pairs:
            sig.connect(slot)

    def _dispatch_fingerprint(self, fp): self._on_fingerprint(fp)

    def detach_workers(self):
        self._auto_timer.stop()
        self._search_timer.stop()
        self._controller.stop_all()

    @property
    def _worker(self): return self._controller._query_worker

    @property
    def _auto_worker(self): return self._controller._auto_worker

    def _apply_smooth_mode(self):
        apply_table_smooth_mode(self._table, panel=self._PERF_PANEL_KEY)

    def _init_ui(self):
        s, h = UI_V2["space"], int(UI_V2["size"]["control"])
        root = QVBoxLayout(self)
        root.setContentsMargins(s["md"], s["sm"], s["md"], s["sm"])
        root.setSpacing(s["sm"])
        build_stats_cards(self, self, root)
        build_filter_bar(self, self)
        root.addWidget(self._toolbar_scroll)

        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._on_filter_changed)

        self._table = TableWidget(self)
        install_ops_links(self._table, self._on_ops_link)
        self._apply_smooth_mode()
        bind_table_copy_shortcut(self._table)
        bind_refresh_shortcut(self, self.refresh_async)
        self._table.setColumnCount(len(TABLE_COLUMNS))
        self._table.setHorizontalHeaderLabels([c[1] for c in TABLE_COLUMNS])
        for setter, val in (
                (self._table.setSelectionBehavior, QAbstractItemView.SelectionBehavior.SelectRows),
                (self._table.setSelectionMode, QAbstractItemView.SelectionMode.ExtendedSelection),
                (self._table.setEditTriggers, QAbstractItemView.EditTrigger.NoEditTriggers),
                (self._table.setContextMenuPolicy, Qt.ContextMenuPolicy.CustomContextMenu),
                (self._table.setAlternatingRowColors, True), (self._table.setWordWrap, False)):
            setter(val)
        vh = self._table.verticalHeader()
        vh.setVisible(False)
        vh.setDefaultSectionSize(_ROW_HEIGHT)
        self._table.doubleClicked.connect(lambda _idx: self._on_edit())
        self._table.customContextMenuRequested.connect(self._show_context_menu)

        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)  # 操作列固定宽，描述列吃剩余宽度
        for i, (_k, _h, w) in enumerate(TABLE_COLUMNS):
            self._table.setColumnWidth(i, w)
        desc_col = next(i for i, (k, _h, _w) in enumerate(TABLE_COLUMNS) if k == "description")
        header.setSectionResizeMode(desc_col, QHeaderView.ResizeMode.Stretch)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._open_column_menu)

        self._skeleton = TableSkeleton(self._table)
        self._state_panel = RecordsStatePanel(self)
        self._table_stack = QStackedWidget(self)
        self._table_stack.addWidget(self._table)
        self._table_stack.addWidget(self._state_panel)
        self._table_stack.setCurrentWidget(self._table)
        root.addWidget(self._table_stack, 1)

        self._column_menu_ref = None
        build_records_footer(self, self, root)
        self._apply_column_visibility()
        self._update_source_label()
        update_card_selection(self)

        def _extra_bar(bar):
            btn = PushButton(FluentIcon.DELETE, "批量删除", bar)
            btn.setToolTip("删除当前选中的跑视频记录")
            btn.clicked.connect(self._on_batch_delete_selected)
            self._btn_batch_delete = btn
            return [btn]

        self._batch_ctl = RowBatchController(
            self, self._table, columns=TABLE_COLUMNS,
            sheet_title="跑视频记录", export_prefix="跑视频选中",
            primary_copy=("video_name", "复制视频名", "复制视频名", "video_name", False),
            extra_copy=(("room_name", "复制球房", "room_name", True),),
            skip_row_keys=("ops",), skip_export_keys=("ops",),
            base_count_fn=lambda: (total_text(self._total), []),
            count_label=self._lbl_stats,
            rows_provider=lambda: self._rows,
            extra_bar_factory=_extra_bar,
        )

    def _update_source_label(self):
        from database import backend
        from core.design_tokens import SEMANTIC, ui_color
        from qfluentwidgets import isDarkTheme
        if not backend.is_mysql_test_mode():
            text, c = "数据源: 本地 SQLite", ui_color("secondary", isDarkTheme())
        elif backend.get_state() == backend.STATE_ONLINE:
            text, c = "数据源: MySQL", SEMANTIC["success"]
        else:
            text, c = "MySQL 不可用，数据源: 本地 SQLite", SEMANTIC["warning"]
        self._lbl_source.setText(text)
        self._lbl_source.setStyleSheet(f"color: {c};")

    def _populate(self):
        table = self._table
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            table.clearContents()
            table.clearSelection()
            table.setRowCount(len(self._rows))
            for r, row in enumerate(self._rows):
                specs, tip = data_cells(row), row_tooltip(row)
                for c, (key, _h, _w) in enumerate(TABLE_COLUMNS):
                    spec = specs[c]
                    it = QTableWidgetItem(spec.text)
                    if key == "frame":
                        it.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    if spec.font == FONT_BOLD:
                        it.setFont(self._bold_font)
                    if spec.fg is not None:
                        it.setForeground(spec.fg)
                    if spec.bg is not None:
                        it.setBackground(spec.bg)
                    if spec.align_center:
                        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if spec.links is not None:
                        it.setData(LINKS_ROLE, spec.links)
                    elif tip:
                        it.setToolTip(tip)
                    table.setItem(r, c, it)
        finally:
            table.setUpdatesEnabled(True)
            table.blockSignals(False)
        self._batch_ctl.after_populate()

    @staticmethod
    def _short_dt(val) -> str: return short_dt(val)

    # 行操作与右键（module 级 EditLedgerDialog / MessageBox 保留供测试打桩）

    def _on_ops_link(self, row: int, _col: int, action: str):
        if 0 <= row < len(self._rows):
            if action == "edit":
                self._on_edit(self._rows[row])
            elif action == "delete":
                self._on_delete(self._rows[row])

    def _show_context_menu(self, pos):
        """行右键菜单：多选给批量动作，单行保留编辑/删除；表头右键归列显隐菜单。"""
        idx, sel_rows = self._batch_ctl.prepare_context_menu_rows(pos)
        if idx is None or not (0 <= idx.row() < len(self._rows)):
            return
        if len(sel_rows) >= 2:
            cnt = len(sel_rows)
            menu = self._batch_ctl.build_batch_menu(
                cnt, extra_actions=[
                    (FluentIcon.DELETE, f"批量删除（{cnt} 条）",
                     self._on_batch_delete_selected, True)])
        else:
            rec, menu = self._rows[idx.row()], RoundMenu(parent=self._table)
            for icon, text, slot in ((FluentIcon.EDIT, "编辑", self._on_edit),
                                     (FluentIcon.DELETE, "删除", self._on_delete)):
                act = Action(icon, text, menu)
                act.triggered.connect(lambda _=False, r=rec, s=slot: s(r))
                menu.addAction(act)
        menu.closedSignal.connect(menu.deleteLater)
        menu.exec_(self._table.viewport().mapToGlobal(pos), aniType=_popup_ani_type())

    def _selected_row_indices(self):
        """当前选中行号列表。"""
        return self._batch_ctl.selected_row_indices()

    def _copy_selected_text(self, kind):
        """按口径复制选中行。"""
        self._batch_ctl.copy_selected_text(kind)

    def _export_selected(self):
        """导出当前页选中行为 Excel。"""
        self._batch_ctl.export_selected()

    def _clear_selection(self):
        """清空本页选中。"""
        self._batch_ctl.clear_selection()

    def _on_batch_delete_selected(self):
        """批量删除选中记录：确认后在同一事务内软删。"""
        rows = self._selected_row_indices()
        ids = [write_ref(self._rows[r]) for r in rows
               if 0 <= r < len(self._rows) and self._rows[r].get("id") is not None]
        if not ids:
            return
        if self._controller.is_running("del_worker"):
            show_info_bar("已有删除任务进行中，请稍候", "warning",
                          title="请稍候", parent=self, duration=2000)
            return
        box = MessageBox("批量删除确认",
                         f"确定删除选中的 {len(ids)} 条跑视频记录吗？\n删除后不可恢复", self)
        box.yesButton.setText("删除")
        box.cancelButton.setText("取消")
        if box.exec():
            self._controller.delete_records(ids)
            self._clear_selection()

    def _on_add(self):
        EditLedgerDialog({}, self, continuous=True, on_saved=self._load).exec()

    def _on_edit(self, row=None):
        if row is None:
            idx = self._table.currentRow()
            if idx < 0 or idx >= len(self._rows):
                return
            row = self._rows[idx]
        dlg = EditLedgerDialog(dict(row), self)
        if dlg.exec() and getattr(dlg, "collected", None):
            self._controller.update_record(write_ref(row), dlg.collected)

    def _on_delete(self, row):
        box = MessageBox("删除确认",
                         f"确定删除这条跑视频记录吗？\n{row.get('category')}，{row.get('kind')}，{row.get('room_name')}", self)
        if box.exec():
            self._controller.delete_record(write_ref(row))

    def _on_mutation_done(self, tag, _payload=None):
        if tag in ("edit", "delete"):
            self._load()
            show_info_bar("已保存修改" if tag == "edit" else "已删除", "success",
                          title="编辑" if tag == "edit" else "删除", parent=self, duration=2500)

    def _on_mutation_failed(self, tag, msg):
        show_info_bar(msg, "error", title="保存失败" if tag == "edit" else "删除失败", parent=self, duration=4000)

    # 导出 / 署名统计 / 图表异步反馈（后台任务不遮表格，按钮防重并给可读状态文案）

    def _set_task_text(self, text: str):
        self._lbl_task.setText(text)
        self._lbl_task.setVisible(bool(text))

    def _on_open_stats_chart(self):
        self._btn_stats_chart.setEnabled(False)
        self._set_task_text("正在生成统计图表…")
        self._stats_opener.open_analysis(self._current_filters())

    def _on_stats_finished(self, ok, msg):
        self._btn_stats_chart.setEnabled(True)
        self._set_task_text("")
        show_info_bar(msg, message_type="success" if ok else "error", parent=self)

    def _on_show_stats(self):
        if self._signer_stats_open or self._controller.is_running("signer_stats_worker"):
            return
        if self._controller.signer_stats():
            self._btn_stats.setEnabled(False)
            self._set_task_text("正在统计署名…")

    def _on_signer_stats_ready(self, stats):
        self._btn_stats.setEnabled(True)
        self._set_task_text("")
        if not self._signer_stats_open:
            self._signer_stats_open = True
            try:
                SignerStatsDialog(stats or [], self).exec()
            finally:
                self._signer_stats_open = False

    def _on_signer_stats_failed(self, msg):
        self._btn_stats.setEnabled(True)
        self._set_task_text("")
        show_info_bar(msg, "error", title="统计失败", parent=self, duration=4000)

    def _on_export(self):
        path, _sel = QFileDialog.getSaveFileName(self, "导出跑视频记录", "跑视频_export.xlsx", "Excel 文件 (*.xlsx)")
        if path and self._controller.export_xlsx(path):
            self._btn_export.setEnabled(False)
            self._set_task_text("正在后台导出 Excel…")

    def _finish_export_ui(self):
        self._btn_export.setEnabled(True)
        self._set_task_text("")

    def _on_export_done(self, count):
        self._finish_export_ui()
        show_info_bar(f"已导出 {count} 条", "success", title="导出成功", parent=self, duration=3000)

    def _on_export_failed(self, msg):
        self._finish_export_ui()
        show_info_bar(msg, "error", title="导出失败", parent=self, duration=4000)
