# -*- coding: utf-8 -*-
"""记录回收站：查看软删记录，支持恢复与彻底删除。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout,
                               QHeaderView, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from qfluentwidgets import (BodyLabel, CaptionLabel, FluentIcon, MessageBox,
                            PushButton, SearchLineEdit, TableWidget,
                            TitleLabel)

from core.design_tokens import SPACE, TYPE_SCALE_PX, FONT_WEIGHTS
from core.ops_link_delegate import LINKS_ROLE
from core.utils import show_info_bar
from database import worklog_db
from windows.worklog.common import (CardBox, apply_dialog_surface,
                                    category_tag, fmt_hours, member_color,
                                    px_font, text_color_tier)
from windows.worklog.controller import WorklogController
from windows.worklog.delegate import (ROLE_AVATAR, ROLE_TAG,
                                      install_worklog_delegate)

_COLUMNS = (("删除时间", 144), ("成员", 108), ("工作内容", 0),
            ("项目", 110), ("分类", 84), ("工时", 60), ("操作", 136))
_ROW_H = 38


class RecycleBinDialog(QDialog):
    """记录回收站弹窗：列表只读，恢复或彻底删除后发出 changed 让调用页刷新。"""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        apply_dialog_surface(self)
        self.setWindowTitle("记录回收站")
        self.setModal(True)
        self.resize(880, 540)
        self._ctl = WorklogController(self)
        self._seq = 0
        self._rows = []
        self._loaded_once = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._build_head(root)
        self._build_toolbar(root)
        self._build_table(root)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.refresh)

        ctl = self._ctl
        ctl.deleted_ready.connect(self._on_rows)
        ctl.load_failed.connect(self._on_load_failed)
        ctl.mutation_done.connect(self._on_mutation_done)
        ctl.mutation_failed.connect(
            lambda _tag, msg: show_info_bar(msg, "error", title="操作失败",
                                           parent=self, duration=4000))

    # 布局

    def _build_head(self, root):
        head = QWidget(self)
        lay = QVBoxLayout(head)
        lay.setContentsMargins(SPACE[5], SPACE[4], SPACE[5], SPACE[2])
        lay.setSpacing(4)
        title = TitleLabel("记录回收站", head)
        title.setFont(px_font(TYPE_SCALE_PX["lg"], FONT_WEIGHTS["bold"]))
        lay.addWidget(title)
        sub = CaptionLabel("已删除的记录在此保留，恢复后重新进入统计", head)
        sub.setFont(px_font(TYPE_SCALE_PX["sm"]))
        sub.setTextColor(*text_color_tier(3))
        lay.addWidget(sub)
        root.addWidget(head)

    def _build_toolbar(self, root):
        bar = QWidget(self)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(SPACE[5], SPACE[2], SPACE[5], SPACE[3])
        lay.setSpacing(SPACE[2])
        self.edt_search = SearchLineEdit(bar)
        self.edt_search.setFixedWidth(220)
        self.edt_search.setPlaceholderText("搜索内容/项目/备注")
        self.edt_search.textChanged.connect(
            lambda _t: self._search_timer.start())
        lay.addWidget(self.edt_search)
        lay.addStretch(1)
        self.btn_purge_all = PushButton(FluentIcon.DELETE, "清空回收站", bar)
        self.btn_purge_all.clicked.connect(lambda _=False: self._on_purge_all())
        lay.addWidget(self.btn_purge_all)
        root.addWidget(bar)

    def _build_table(self, root):
        wrap = QWidget(self)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(SPACE[5], 0, SPACE[5], SPACE[4])
        lay.setSpacing(0)
        card = CardBox(padding=0, parent=wrap)
        self._table = TableWidget(card)
        self._table.setColumnCount(len(_COLUMNS))
        self._table.setHorizontalHeaderLabels([c[0] for c in _COLUMNS])
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_ROW_H)
        self._table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setWordWrap(False)
        self._table.setShowGrid(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for i, (_name, w) in enumerate(_COLUMNS):
            if w:
                self._table.setColumnWidth(i, w)
            else:
                header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        install_worklog_delegate(self._table, self._on_ops)
        card.lay.addWidget(self._table)
        self._lbl_empty = BodyLabel("回收站是空的", card)
        self._lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty.setFont(px_font(TYPE_SCALE_PX["base"]))
        self._lbl_empty.setTextColor(*text_color_tier(3))
        self._lbl_empty.hide()
        self._card = card
        lay.addWidget(card, 1)
        root.addWidget(wrap, 1)

    # 取数

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.refresh()

    def closeEvent(self, event):
        self._ctl.stop_all()
        super().closeEvent(event)

    def done(self, result):
        self._ctl.stop_all()
        super().done(result)

    def refresh(self):
        self._seq += 1
        self._ctl.query_deleted(self._seq, self.edt_search.text().strip())

    def _on_rows(self, rows, seq):
        if seq != self._seq:
            return
        self._rows = rows or []
        self._fill_table()

    def _on_load_failed(self, msg, seq):
        if seq != self._seq:
            return
        show_info_bar(msg, "error", title="回收站加载失败", parent=self,
                      duration=4000)

    def _fill_table(self):
        table = self._table
        table.setRowCount(0)
        for rec in self._rows:
            row = table.rowCount()
            table.insertRow(row)
            table.setRowHeight(row, _ROW_H)
            name = rec.get("member_alias") or rec.get("member_name") or ""
            values = (str(rec.get("updated_at") or "")[:16],
                      name or "未指派",
                      rec.get("title") or "",
                      rec.get("project") or "",
                      "", fmt_hours(rec.get("hours")), "")
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled
                              | Qt.ItemFlag.ItemIsSelectable)
                table.setItem(row, col, item)
            table.item(row, 1).setData(
                ROLE_AVATAR, (name[:1] or "？", member_color(rec.get("member_id")),
                              name or "未指派"))
            table.item(row, 4).setData(
                ROLE_TAG, (rec.get("category") or "",)
                + category_tag(rec.get("category")))
            table.item(row, 6).setData(
                LINKS_ROLE, [("恢复", "primary", "restore"),
                             ("彻底删除", "danger", "purge")])
        empty = not self._rows
        if empty:
            self._lbl_empty.setText(
                "没有符合条件的记录" if self.edt_search.text().strip()
                else "回收站是空的")
        self._lbl_empty.setVisible(empty)
        self.btn_purge_all.setEnabled(not empty)
        if empty:
            self._place_empty()

    def _place_empty(self):
        self._lbl_empty.setGeometry(0, self._table.height() // 3,
                                    self._card.width(), 40)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._lbl_empty.isVisible():
            self._place_empty()

    # 交互

    def _rec_at(self, row):
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def _on_ops(self, row, _col, action):
        rec = self._rec_at(row)
        if rec is None:
            return
        if action == "restore":
            self._ctl.mutate("restore", worklog_db.restore_record,
                             rec.get("id"))
        elif action == "purge":
            self._on_purge(rec)

    def _on_purge(self, rec):
        if not MessageBox("彻底删除",
                          "彻底删除后无法恢复，确定删除「%s」？"
                          % (rec.get("title") or ""), self).exec():
            return
        self._ctl.mutate("purge", worklog_db.purge_record, rec.get("id"))

    def _on_purge_all(self):
        if not self._rows:
            return
        if not MessageBox("清空回收站",
                          "共有 %d 条已删除记录，清空后无法恢复，确定继续？"
                          % len(self._rows), self).exec():
            return
        self._ctl.mutate("purge_all", worklog_db.purge_all_deleted)

    def _on_mutation_done(self, tag, payload):
        if tag == "restore":
            if payload:
                show_info_bar("记录已恢复", "success", parent=self, duration=2200)
                self.changed.emit()
            else:
                show_info_bar("恢复失败，记录可能已被彻底删除", "warning",
                              parent=self, duration=3000)
        elif tag == "purge":
            show_info_bar("记录已彻底删除" if payload else "删除失败",
                          "success" if payload else "warning",
                          parent=self, duration=2200)
        elif tag == "purge_all":
            show_info_bar("已清空回收站，共删除 %d 条记录" % int(payload or 0),
                          "success", parent=self, duration=2500)
        else:
            return
        self.refresh()


__all__ = ["RecycleBinDialog"]
