# -*- coding: utf-8 -*-
"""RecordsPage 列显隐状态与持久化 mixin（方法与售后 RecordsPage 同名同职责）。"""

import weakref

from qfluentwidgets import Action

from database import ledger_db
from windows.run_video.records.column_menu import (
    _ColumnSettingsMenu, popup_column_menu)


class ColumnVisibilityMixin:
    """混入 RecordsPage 使用：要求页面已具备 self._table 与 self._btn_columns。"""

    def _default_hidden_keys(self) -> set:
        try:
            return set(ledger_db.default_hidden_table_columns())
        except Exception:
            return set()

    def _column_index_map(self) -> dict:
        """数据 key → 表格逻辑列号（跑视频无勾选列，列序与 TABLE_COLUMNS 一致）。"""
        from windows.run_video.common import TABLE_COLUMNS
        return {key: i for i, (key, _h, _w) in enumerate(TABLE_COLUMNS)}

    def _apply_column_visibility(self):
        try:
            hidden = set(ledger_db.load_hidden_table_columns() or [])
        except Exception:
            hidden = self._default_hidden_keys()
        for key, col in self._column_index_map().items():
            self._table.setColumnHidden(col, key in hidden)
        self._refresh_columns_button_state()

    def _save_column_visibility(self):
        hidden_keys = [key for key, col in self._column_index_map().items()
                       if self._table.isColumnHidden(col)]
        try:
            ledger_db.save_hidden_table_columns(hidden_keys)
        except Exception:
            pass  # 持久化失败降级为本次会话有效，不打断筛选浏览

    def _hidden_column_count(self) -> int:
        return sum(1 for col in self._column_index_map().values()
                   if self._table.isColumnHidden(col))

    def _update_columns_tooltip_text(self, hidden_count=None):
        btn = getattr(self, "_btn_columns", None)
        if btn is None:
            return  # __init__ 早期列显隐先于按钮创建
        if hidden_count is None:
            hidden_count = self._hidden_column_count()
        # 句式同售后且控制在 20 字以内（AGENTS §9.2）
        tip = (f"设置表格显示列（当前隐藏 {hidden_count} 列）"
               if hidden_count > 0 else "设置表格显示列（当前全部显示）")
        btn.setToolTip(tip)
        btn.setAccessibleName(tip)

    def _refresh_columns_button_state(self):
        self._update_columns_tooltip_text()
        ref = getattr(self, "_column_menu_ref", None)
        menu = ref() if ref is not None else None
        if menu is not None:
            try:
                menu.refresh_states()
            except RuntimeError:
                self._column_menu_ref = None

    def _open_column_menu_from_button(self, _checked=False):
        btn = self._btn_columns
        return self._popup_column_menu(
            btn.mapToGlobal(btn.rect().topLeft()), from_button=True)

    def _open_column_menu(self, pos):
        """表头右键入口：pos 为表头局部坐标，换算成全局屏幕坐标。"""
        from PySide6.QtCore import QPoint as _Pt
        gp = self._table.horizontalHeader().mapToGlobal(_Pt(pos))
        return self._popup_column_menu(gp)

    def _build_column_menu(self):
        """构建列菜单不 exec：列开关 + 分隔线 + 显示全部列 + 恢复默认显示。"""
        menu = _ColumnSettingsMenu(self, parent=self)
        idx_map = self._column_index_map()
        key_actions = {}
        for key, _col in idx_map.items():
            label_text = self._table.horizontalHeaderItem(_col).text() if self._table.horizontalHeaderItem(_col) else key
            act = Action(label_text, menu)
            act.setCheckable(True)
            act.setChecked(not self._table.isColumnHidden(_col))
            act.triggered.connect(
                lambda checked, k=key: self._on_column_action(k, checked))
            menu.addAction(act)
            key_actions[key] = act
        menu.addSeparator()
        act_all = Action("显示全部列", menu)
        act_all.triggered.connect(self._show_all_columns)
        menu.addAction(act_all)
        act_default = Action("恢复默认显示", menu)
        act_default.triggered.connect(self._reset_default_columns)
        menu.addAction(act_default)
        menu.bind_column_actions(key_actions, act_all, act_default)
        menu.focus_first_column()

        self_ref = weakref.ref(self)
        menu_ref = weakref.ref(menu)

        def _clear_open_ref():
            owner = self_ref()
            if owner is not None and owner._column_menu_ref is not None:
                if owner._column_menu_ref() is menu_ref():
                    owner._column_menu_ref = None

        menu.closedSignal.connect(_clear_open_ref)
        self._column_menu_ref = menu_ref
        return menu

    def _popup_column_menu(self, global_pos, from_button=False):
        return popup_column_menu(self, global_pos, from_button=from_button)

    def _on_column_action(self, key: str, checked: bool):
        col = self._column_index_map().get(key)
        if col is not None:
            self._table.setColumnHidden(col, not checked)
            self._save_column_visibility()
            self._refresh_columns_button_state()

    def _show_all_columns(self):
        self._apply_hidden_set(set())

    def _reset_default_columns(self):
        self._apply_hidden_set(self._default_hidden_keys())

    def _apply_hidden_set(self, hidden: set):
        for key, col in self._column_index_map().items():
            self._table.setColumnHidden(col, key in hidden)
        self._save_column_visibility()
        self._refresh_columns_button_state()


__all__ = ["ColumnVisibilityMixin"]
