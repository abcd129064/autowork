# -*- coding: utf-8 -*-
"""页签 5 成员与分类：成员表、分类标签流与周目标设置。"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                               QHeaderView, QAbstractItemView,
                               QTableWidgetItem, QDialog)

from qfluentwidgets import (BodyLabel, TableWidget, LineEdit, PushButton,
                            PrimaryPushButton, FlowLayout, RoundMenu, Action,
                            CaptionLabel, MessageBox)

from core.design_tokens import SPACE, TYPE_SCALE_PX, FONT_WEIGHTS
from core.ops_link_delegate import LINKS_ROLE
from core.spin_fit_patch import FittedSpinBox, FittedDoubleSpinBox
from core.table_shortcuts import bind_refresh_shortcut
from core.utils import show_info_bar
from database import worklog_db
from windows.worklog.common import (CardBox, TagPill, WorklogPage,
                                    apply_dialog_surface, px_font, tag_colors,
                                    category_tag, member_color,
                                    text_color_tier)
from windows.worklog.controller import WorklogController
from windows.worklog.delegate import (ROLE_AVATAR, ROLE_TAG,
                                      install_worklog_delegate)

_COLUMNS = (("成员", 130), ("别名", 0), ("参与统计", 90), ("排序", 60),
            ("操作", 96))
_ROW_H = 38


class _NameDialog(QDialog):
    """添加或重命名分类的单词输入框。"""

    def __init__(self, title, initial="", parent=None):
        super().__init__(parent)
        apply_dialog_surface(self)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE[5], SPACE[4], SPACE[5], SPACE[4])
        lay.setSpacing(SPACE[3])
        self.edt = LineEdit(self)
        self.edt.setPlaceholderText("分类名，如「调研」")
        self.edt.setText(initial)
        lay.addWidget(self.edt)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(SPACE[2])
        foot.addStretch(1)
        btn_cancel = PushButton("取消", self)
        btn_cancel.clicked.connect(lambda _=False: self.reject())
        foot.addWidget(btn_cancel)
        btn_ok = PrimaryPushButton("保存", self)
        btn_ok.clicked.connect(lambda _=False: self.accept())
        foot.addWidget(btn_ok)
        lay.addLayout(foot)
        self.edt.selectAll()

    def text(self) -> str:
        return self.edt.text().strip()


class _MemberDialog(QDialog):
    """成员新增或编辑：名字必填，别名与排序号可选。"""

    def __init__(self, member=None, parent=None, default_sort=0):
        super().__init__(parent)
        self._member = member or {}
        apply_dialog_surface(self)
        self.setWindowTitle("编辑成员" if member else "添加成员")
        self.setModal(True)
        self.setFixedWidth(400)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE[5], SPACE[4], SPACE[5], SPACE[4])
        lay.setSpacing(SPACE[3])

        self.edt_name = self._row(lay, "成员名 *")
        self.edt_name.setPlaceholderText("如「张工」，录入下拉靠它记忆写法")
        self.edt_alias = self._row(lay, "别名")
        self.edt_alias.setPlaceholderText("可选，表格与时间轴优先显示别名")
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE[2])
        lbl = BodyLabel("排序", self)
        lbl.setFont(px_font(TYPE_SCALE_PX["base"]))
        lbl.setTextColor(*text_color_tier(1))
        lbl.setFixedWidth(76)
        row.addWidget(lbl)
        self.spin_sort = FittedSpinBox(self, sample="999")
        self.spin_sort.setRange(0, 999)
        self.spin_sort.setValue(int(default_sort))
        row.addWidget(self.spin_sort)
        row.addStretch(1)
        lay.addLayout(row)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(SPACE[2])
        foot.addStretch(1)
        btn_cancel = PushButton("取消", self)
        btn_cancel.clicked.connect(lambda _=False: self.reject())
        foot.addWidget(btn_cancel)
        btn_ok = PrimaryPushButton("保存", self)
        btn_ok.clicked.connect(lambda _=False: self._try_accept())
        foot.addWidget(btn_ok)
        lay.addLayout(foot)

        if member:
            self.edt_name.setText(member.get("name") or "")
            self.edt_alias.setText(member.get("alias") or "")
            self.spin_sort.setValue(int(member.get("sort") or 0))

    def _row(self, lay, label_text):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE[2])
        lbl = BodyLabel(label_text, self)
        lbl.setFont(px_font(TYPE_SCALE_PX["base"]))
        lbl.setTextColor(*text_color_tier(1))
        lbl.setFixedWidth(76)
        row.addWidget(lbl)
        edt = LineEdit(self)
        row.addWidget(edt, 1)
        lay.addLayout(row)
        return edt

    def _try_accept(self):
        if not self.edt_name.text().strip():
            show_info_bar("成员名不能为空", "warning", parent=self,
                          duration=2500)
            self.edt_name.setFocus()
            return
        self.accept()

    def values(self) -> dict:
        return {
            "name": self.edt_name.text().strip(),
            "alias": self.edt_alias.text().strip(),
            "sort": self.spin_sort.value(),
        }


class MembersPage(WorklogPage):
    """成员与分类维护页：写操作走 controller.mutate 的后台线程。"""

    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctl = WorklogController(self)
        self._members = []
        self._categories = []
        self._cat_usage = {}
        self._week_goal = 0.0
        self._loaded_once = False

        wrap = QWidget(self)
        grid = QGridLayout(wrap)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(SPACE[3])
        grid.addWidget(self._build_members_card(wrap), 0, 0)
        grid.addWidget(self._build_categories_card(wrap), 0, 1)
        grid.addWidget(self._build_goal_card(wrap), 1, 0, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setRowStretch(0, 1)
        self.lay.addWidget(wrap, 1)

        self._ctl.options_ready.connect(self._on_options)
        self._ctl.options_failed.connect(
            lambda msg: show_info_bar(msg, "error", title="加载失败",
                                      parent=self, duration=4000))
        self._ctl.mutation_done.connect(self._on_mutation_done)
        self._ctl.mutation_failed.connect(
            lambda tag, msg: show_info_bar(msg, "error", title="操作失败",
                                           parent=self, duration=4000))
        bind_refresh_shortcut(self, self.refresh)

    # 布局

    def _card_head(self, card, title, btn_text, on_click):
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(SPACE[2])
        lbl = BodyLabel(title, card)
        lbl.setFont(px_font(TYPE_SCALE_PX["lg"], FONT_WEIGHTS["semibold"]))
        lbl.setTextColor(*text_color_tier(1))
        head.addWidget(lbl)
        head.addStretch(1)
        btn = PrimaryPushButton(btn_text, card)
        btn.setFixedHeight(28)
        btn.setFont(px_font(TYPE_SCALE_PX["sm"]))
        fm = btn.fontMetrics()
        btn.setFixedWidth(fm.horizontalAdvance(btn_text) + SPACE[2] + 14)
        btn.clicked.connect(lambda _=False: on_click())
        head.addWidget(btn)
        card.lay.addLayout(head)
        return head

    def _build_members_card(self, parent):
        card = CardBox(parent=parent)
        self._card_members = card
        self._card_head(card, "成员管理", "＋ 添加成员", self._on_add_member)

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
        install_worklog_delegate(self._table, self._on_ops, None)
        card.lay.addWidget(self._table, 1)
        return card

    def _build_categories_card(self, parent):
        card = CardBox(parent=parent)
        self._card_categories = card
        self._card_head(card, "分类管理", "＋ 添加分类", self._on_add_category)
        self._cat_host = self._new_cat_host(card)
        card.lay.addWidget(self._cat_host, 1)
        return card

    def _build_goal_card(self, parent):
        card = CardBox(parent=parent)
        self._card_goal = card
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE[2])
        title = BodyLabel("周目标", card)
        title.setFont(px_font(TYPE_SCALE_PX["lg"], FONT_WEIGHTS["semibold"]))
        title.setTextColor(*text_color_tier(1))
        row.addWidget(title)
        hint = CaptionLabel("自然周全员目标工时，0 表示不启用", card)
        hint.setFont(px_font(TYPE_SCALE_PX["sm"]))
        hint.setTextColor(*text_color_tier(3))
        row.addWidget(hint)
        row.addStretch(1)
        self.spin_goal = FittedDoubleSpinBox(card, sample="168.0")
        self.spin_goal.setRange(0, 168)
        self.spin_goal.setDecimals(1)
        self.spin_goal.setSingleStep(0.5)
        self.spin_goal.refit(110)
        row.addWidget(self.spin_goal)
        unit = CaptionLabel("小时 / 周", card)
        unit.setFont(px_font(TYPE_SCALE_PX["sm"]))
        unit.setTextColor(*text_color_tier(3))
        row.addWidget(unit)
        self.btn_goal_save = PrimaryPushButton("保存目标", card)
        self.btn_goal_save.clicked.connect(lambda _=False: self._on_save_goal())
        row.addWidget(self.btn_goal_save)
        card.lay.addLayout(row)
        return card

    def _new_cat_host(self, parent):
        """标签流宿主整块重建，qfw FlowLayout 的 takeAt/replaceWidget 会弄错内部索引。"""
        host = QWidget(parent)
        flow = FlowLayout(host, needAni=False)
        flow.setContentsMargins(0, 0, 0, 0)
        flow.setHorizontalSpacing(SPACE[2])
        flow.setVerticalSpacing(SPACE[2])
        return host

    # 取数

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self._ctl.fetch_options()

    def refresh(self):
        self._ctl.fetch_options()

    def detach_workers(self):
        self._ctl.stop_all()

    def _on_options(self, data):
        data = data or {}
        self._members = data.get("members") or []
        self._categories = data.get("categories") or []
        self._cat_usage = data.get("category_usage") or {}
        self._week_goal = float(data.get("week_goal") or 0)
        self.spin_goal.blockSignals(True)
        self.spin_goal.setValue(self._week_goal)
        self.spin_goal.blockSignals(False)
        self._fill_members()
        self._fill_categories()

    def _fill_members(self):
        table = self._table
        table.setRowCount(0)
        for m in self._members:
            row = table.rowCount()
            table.insertRow(row)
            table.setRowHeight(row, _ROW_H)
            name = m.get("name") or ""
            values = (name, m.get("alias") or "", "",
                      str(int(m.get("sort") or 0)), "")
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled
                              | Qt.ItemFlag.ItemIsSelectable)
                table.setItem(row, col, item)
            table.item(row, 0).setData(
                ROLE_AVATAR, (name[:1] or "？", member_color(m.get("id")),
                              name))
            active = bool(m.get("active"))
            table.item(row, 2).setData(
                ROLE_TAG, ("是" if active else "否",)
                + tag_colors("success" if active else "neutral"))
            table.item(row, 4).setData(
                LINKS_ROLE,
                [("编辑", "primary", "edit"),
                 (("停用", "danger", "off") if active
                  else ("启用", "primary", "on"))])

    def _fill_categories(self):
        host = self._new_cat_host(self._card_categories)
        flow = host.layout()
        for cat in self._categories:
            name = cat.get("name") or ""
            active = bool(cat.get("active"))
            text = name if active else "%s（已停用）" % name
            pill = TagPill(text, host)
            fg, bg = (category_tag(name) if active
                      else tag_colors("neutral"))
            pill.set_tag(text, fg, bg)
            pill.setCursor(Qt.CursorShape.PointingHandCursor)
            pill.setToolTip("右键管理分类")
            pill.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            pill.customContextMenuRequested.connect(
                lambda _pos, c=cat: self._on_pill_menu(c))
            flow.addWidget(pill)
        old, self._cat_host = self._cat_host, host
        self._card_categories.lay.replaceWidget(old, host)
        old.hide()
        old.deleteLater()

    # 交互

    def _member_at(self, row):
        if 0 <= row < len(self._members):
            return self._members[row]
        return None

    def _name_taken(self, name: str, skip_id=None) -> bool:
        for m in self._members:
            if skip_id is not None and int(m.get("id") or 0) == int(skip_id):
                continue
            if (m.get("name") or "").strip() == name:
                return True
        return False

    def _on_ops(self, row, _col, action):
        m = self._member_at(row)
        if m is None:
            return
        if action == "edit":
            self._on_edit_member(m)
        elif action in ("off", "on"):
            self._ctl.mutate("member_active", worklog_db.set_member_active,
                             m.get("id"), action == "on")

    def _on_add_member(self):
        next_sort = max([int(m.get("sort") or 0)
                         for m in self._members] or [0]) + 1
        dlg = _MemberDialog(parent=self.window(), default_sort=next_sort)
        if not dlg.exec():
            return
        v = dlg.values()
        if self._name_taken(v["name"]):
            show_info_bar("成员名已存在", "warning", parent=self, duration=2500)
            return
        self._ctl.mutate("member_add", worklog_db.insert_member,
                         v["name"], v["alias"], v["sort"])

    def _on_edit_member(self, m):
        dlg = _MemberDialog(member=m, parent=self.window())
        if not dlg.exec():
            return
        v = dlg.values()
        if self._name_taken(v["name"], skip_id=m.get("id")):
            show_info_bar("成员名已存在", "warning", parent=self, duration=2500)
            return
        self._ctl.mutate("member_edit", worklog_db.update_member,
                         m.get("id"), v)

    def _on_add_category(self):
        dlg = _NameDialog("添加分类", parent=self.window())
        if not dlg.exec() or not dlg.text():
            return
        self._ctl.mutate("cat_add", worklog_db.add_category, dlg.text())

    def _on_pill_menu(self, cat):
        name = cat.get("name") or ""
        menu = RoundMenu(parent=self)
        if not cat.get("builtin"):
            act_rename = Action("重命名", self)
            act_rename.triggered.connect(lambda _=False:
                                           self._on_rename_category(name))
            menu.addAction(act_rename)
            if not self._cat_usage.get(name):
                act_del = Action("删除", self)
                act_del.triggered.connect(
                    lambda _=False: self._on_delete_category(name))
                menu.addAction(act_del)
        active = bool(cat.get("active"))
        act_toggle = Action("停用" if active else "启用", self)
        act_toggle.triggered.connect(
            lambda _=False: self._ctl.mutate(
                "cat_active", worklog_db.set_category_active, name,
                not active))
        menu.addAction(act_toggle)
        menu.exec(QCursor.pos())

    def _on_rename_category(self, old):
        dlg = _NameDialog("重命名分类", initial=old, parent=self.window())
        if not dlg.exec() or not dlg.text() or dlg.text() == old:
            return
        self._ctl.mutate("cat_rename", worklog_db.rename_category, old,
                         dlg.text())

    def _on_delete_category(self, name):
        if not MessageBox("删除分类",
                          "确定删除分类「%s」？" % name,
                          self.window()).exec():
            return
        self._ctl.mutate("cat_delete", worklog_db.delete_category, name)

    def _on_save_goal(self):
        value = round(float(self.spin_goal.value()), 1)
        self._ctl.mutate("goal", worklog_db.set_week_goal, value)

    def _on_mutation_done(self, tag, payload):
        if tag == "goal":
            self._week_goal = float(payload or 0)
            show_info_bar("周目标已保存" if payload else "周目标已关闭",
                          "success", parent=self, duration=2200)
            self.changed.emit()
            return
        texts = {
            "member_add": ("成员已添加", "成员名为空，未保存"),
            "member_edit": ("成员已保存", "保存失败，成员可能已不存在"),
            "member_active": ("成员状态已更新", "操作失败"),
            "cat_add": ("分类已添加", "分类已存在，未重复添加"),
            "cat_rename": ("分类已重命名", "重命名失败：内置分类或名字已存在"),
            "cat_delete": ("分类已删除", "删除失败：内置分类或仍被记录引用"),
            "cat_active": ("分类状态已更新", "操作失败"),
        }
        ok, bad = texts.get(tag, ("已完成", "操作失败"))
        show_info_bar(ok if payload else bad,
                      "success" if payload else "warning",
                      parent=self, duration=2000)
        self._ctl.fetch_options()
        self.changed.emit()


__all__ = ["MembersPage"]
