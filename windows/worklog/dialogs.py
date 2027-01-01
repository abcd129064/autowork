# -*- coding: utf-8 -*-
"""工作留痕录入对话框：新增、编辑、连续录入与常用模板。"""
from __future__ import annotations

import logging

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QWidget,
                               QLabel)
from qfluentwidgets import (BodyLabel, ComboBox, EditableComboBox, LineEdit,
                            PushButton, PrimaryPushButton, Slider,
                            CaptionLabel, TitleLabel, FluentIcon, MessageBox,
                            ZhDatePicker)

from core.design_tokens import DIALOG_SIZE, SPACE, TYPE_SCALE_PX, FONT_WEIGHTS
from core.spin_fit_patch import FittedDoubleSpinBox
from core.utils import show_info_bar
from database import worklog_db
from workers.worklog_worker import spawn
from windows.worklog.common import (DateBox, Hairline, accent_press,
                                    accent_soft, apply_dialog_surface,
                                    parse_iso, px_font, text_color_tier,
                                    CATEGORIES, STATUSES)

LOGGER = logging.getLogger(__name__)

_LABEL_W = 76
_PCT_W = 40
_DEFAULT_STATUS = "进行中"


class _FieldRow(QWidget):
    """一个字段行：76px 标签加弹性控件区。"""

    def __init__(self, label: str, parent=None, required: bool = False,
                 top_align: bool = False):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE[3])
        lbl = BodyLabel(label + (" *" if required else ""), self)
        lbl.setFixedWidth(_LABEL_W)
        lbl.setFont(px_font(TYPE_SCALE_PX["base"]))
        lbl.setTextColor(*text_color_tier(1))
        if top_align:
            lbl.setContentsMargins(0, 6, 0, 0)
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft
                             | Qt.AlignmentFlag.AlignTop)
        else:
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft
                             | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(lbl)
        self.ctl = QHBoxLayout()
        self.ctl.setContentsMargins(0, 0, 0, 0)
        self.ctl.setSpacing(SPACE[2])
        row.addLayout(self.ctl, 1)


class _TemplateNameDialog(QDialog):
    """保存模板时输入名称的小弹窗。"""

    def __init__(self, initial="", parent=None):
        super().__init__(parent)
        apply_dialog_surface(self)
        self.setWindowTitle("保存为模板")
        self.setModal(True)
        self.setFixedWidth(360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(SPACE[5], SPACE[4], SPACE[5], SPACE[4])
        lay.setSpacing(SPACE[3])
        self.edt = LineEdit(self)
        self.edt.setPlaceholderText("模板名称，如每日站会")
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
        btn_ok.clicked.connect(lambda _=False: self._accept_if_valid())
        foot.addWidget(btn_ok)
        lay.addLayout(foot)
        self.edt.selectAll()

    def _accept_if_valid(self):
        if not self.edt.text().strip():
            show_info_bar("模板名称不能为空", "warning", parent=self,
                          duration=2500)
            self.edt.setFocus()
            return
        self.accept()

    def text(self) -> str:
        return self.edt.text().strip()


class EditWorklogDialog(QDialog):
    """新增或编辑一条工作记录；continuous=True 时保存后留在窗口继续录入下一条。"""

    _save_done = Signal(object, bool)
    _save_failed = Signal(str)

    def __init__(self, record: dict = None, parent=None,
                 continuous: bool = False, on_saved=None,
                 members: list = None, categories: list = None,
                 projects: list = None, templates: list = None):
        super().__init__(parent)
        apply_dialog_surface(self)
        self._record = dict(record or {})
        self._editing = bool(self._record.get("id"))
        self._continuous = bool(continuous) and not self._editing
        self._busy = False
        self._save_worker = None
        self._on_saved_cb = on_saved
        self._save_done.connect(self._on_saved)
        self._save_failed.connect(self._on_save_error)
        self._templates = list(templates or [])
        self._members = list(members or [])
        self._categories = list(categories or [])
        self._projects = list(projects or [])
        self.setWindowTitle("编辑工作记录" if self._editing else "新增工作记录")
        self.setModal(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._build_head(root)
        self._build_body(root)
        self._build_foot(root)

        self._fill_options(members or [], categories or [], projects or [])
        self._refresh_templates()
        self.set_values(self._record)

        w, h = DIALOG_SIZE["S"]
        self.resize(w, max(h, self.sizeHint().height()))

    # 三段布局

    def _build_head(self, root):
        head = QWidget(self)
        lay = QHBoxLayout(head)
        lay.setContentsMargins(SPACE[4], SPACE[4], SPACE[4], SPACE[2])
        lay.setSpacing(SPACE[2])
        lay.addWidget(TitleLabel(self.windowTitle(), head))
        if self._continuous:
            tag = QLabel("连续录入", head)
            tag.setFont(px_font(TYPE_SCALE_PX["sm"], FONT_WEIGHTS["semibold"]))
            tag.setStyleSheet(
                "QLabel { color: %s; background: %s; border-radius: 4px; "
                "padding: 1px 7px; }" % (accent_press(), accent_soft()))
            lay.addWidget(tag)
        lay.addStretch(1)
        root.addWidget(head)

    def _build_body(self, root):
        body = QWidget(self)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(SPACE[4], SPACE[1], SPACE[4], SPACE[4])
        lay.setSpacing(SPACE[3])

        r = _FieldRow("常用模板", body)
        self.cbo_template = ComboBox(body)
        self.cbo_template.setMinimumWidth(160)
        self.cbo_template.currentIndexChanged.connect(self._on_template_picked)
        r.ctl.addWidget(self.cbo_template, 1)
        self.btn_tpl_save = PushButton("保存为模板", body)
        self.btn_tpl_save.clicked.connect(lambda _=False: self._on_save_template())
        r.ctl.addWidget(self.btn_tpl_save)
        self.btn_tpl_del = PushButton("删除模板", body)
        self.btn_tpl_del.clicked.connect(lambda _=False: self._on_delete_template())
        r.ctl.addWidget(self.btn_tpl_del)
        lay.addWidget(r)

        r = _FieldRow("成员", body, required=True)
        self.cbo_member = ComboBox(body)
        self.cbo_member.setMinimumWidth(160)
        r.ctl.addWidget(self.cbo_member, 1)
        lay.addWidget(r)

        r = _FieldRow("日期", body, required=True)
        self.date_box = DateBox(body, steps=False, picker_cls=ZhDatePicker)
        r.ctl.addWidget(self.date_box, 1)
        lay.addWidget(r)

        r = _FieldRow("工作内容", body, required=True)
        self.edt_title = LineEdit(body)
        self.edt_title.setPlaceholderText("做了什么，一句话讲清")
        r.ctl.addWidget(self.edt_title, 1)
        lay.addWidget(r)

        r = _FieldRow("项目", body)
        self.cbo_project = EditableComboBox(body)
        self.cbo_project.setPlaceholderText("项目（可选）")
        r.ctl.addWidget(self.cbo_project, 1)
        lay.addWidget(r)

        r = _FieldRow("分类 / 状态", body)
        self.cbo_category = ComboBox(body)
        self.cbo_status = ComboBox(body)
        r.ctl.addWidget(self.cbo_category, 1)
        r.ctl.addSpacing(SPACE[1])
        r.ctl.addWidget(self.cbo_status, 1)
        lay.addWidget(r)

        r = _FieldRow("工时(h)", body)
        self.spin_hours = FittedDoubleSpinBox(body, sample="24.0")
        self.spin_hours.setRange(0, 24)
        self.spin_hours.setDecimals(1)
        self.spin_hours.setSingleStep(0.5)
        self.spin_hours.refit(90)
        r.ctl.addWidget(self.spin_hours)
        note = CaptionLabel("步进 0.5，上限 24", body)
        note.setFont(px_font(TYPE_SCALE_PX["sm"]))
        note.setTextColor(*text_color_tier(3))
        r.ctl.addWidget(note)
        r.ctl.addStretch(1)
        lay.addWidget(r)

        r = _FieldRow("完成进度", body)
        self.slider = Slider(body)
        self.slider.setOrientation(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(0)
        r.ctl.addWidget(self.slider, 1)
        self.lbl_pct = QLabel("0%", body)
        self.lbl_pct.setFixedWidth(_PCT_W)
        self.lbl_pct.setAlignment(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_pct.setFont(px_font(TYPE_SCALE_PX["base"],
                                     FONT_WEIGHTS["bold"]))
        self.lbl_pct.setStyleSheet("color: %s;" % accent_press())
        r.ctl.addWidget(self.lbl_pct)
        self.slider.valueChanged.connect(self._on_progress)
        lay.addWidget(r)

        r = _FieldRow("备注", body, top_align=True)
        self.edt_note = LineEdit(body)
        self.edt_note.setPlaceholderText("结果与遗留问题")
        r.ctl.addWidget(self.edt_note, 1)
        lay.addWidget(r)

        root.addWidget(body, 1)

    def _build_foot(self, root):
        root.addWidget(Hairline(self))
        foot = QWidget(self)
        lay = QHBoxLayout(foot)
        lay.setContentsMargins(SPACE[4], SPACE[3], SPACE[4], SPACE[3])
        lay.setSpacing(SPACE[2])
        self.btn_continue = PrimaryPushButton(FluentIcon.SAVE, "保存并继续录入",
                                              foot)
        self.btn_continue.clicked.connect(lambda _=False: self._submit(True))
        lay.addWidget(self.btn_continue)
        lay.addStretch(1)
        self.btn_cancel = PushButton("取消", foot)
        self.btn_cancel.clicked.connect(self.reject)
        lay.addWidget(self.btn_cancel)
        self.btn_save = PrimaryPushButton(FluentIcon.SAVE, "保存", foot)
        self.btn_save.clicked.connect(lambda _=False: self._submit(False))
        lay.addWidget(self.btn_save)
        self.btn_continue.setVisible(self._continuous)
        root.addWidget(foot)

    # 取值与填值

    def _fill_options(self, members, categories, projects):
        self._members = list(members)
        self._categories = list(categories)
        self._projects = list(projects)

        # 新建只给启用中的成员和分类；编辑时保留当前记录正用的那一项，停用后仍能正常显示
        cur_mid = int(self._record.get("member_id") or 0)
        cur_cat = str(self._record.get("category") or "")
        usable_members = [m for m in self._members
                          if m.get("active", 1)
                          or int(m.get("id") or 0) == cur_mid]
        usable_cats = []
        for c in self._categories:
            name = c.get("name") if isinstance(c, dict) else str(c)
            active = c.get("active", True) if isinstance(c, dict) else True
            if active or name == cur_cat:
                usable_cats.append(name)
        if not usable_cats:
            usable_cats = list(CATEGORIES)

        self.cbo_member.clear()
        for m in usable_members:
            self.cbo_member.addItem(m.get("alias") or m.get("name") or "",
                                    userData=int(m.get("id") or 0))
        if not usable_members:
            self.cbo_member.setPlaceholderText("暂无可用成员，请先在成员与分类页添加")

        self.cbo_category.clear()
        self.cbo_category.addItems(usable_cats)
        self.cbo_status.clear()
        self.cbo_status.addItems(list(STATUSES))
        default_status = self.cbo_status.findText(_DEFAULT_STATUS)
        self.cbo_status.setCurrentIndex(max(0, default_status))

        self.cbo_project.clear()
        self.cbo_project.addItems([str(p) for p in self._projects])
        self.cbo_project.setCurrentIndex(-1)
        self.cbo_project.setText("")

    def set_values(self, record: dict):
        rec = record or {}
        mid = rec.get("member_id")
        if mid:
            idx = self.cbo_member.findData(int(mid))
            if idx >= 0:
                self.cbo_member.setCurrentIndex(idx)
        if rec.get("work_date"):
            d = parse_iso(rec["work_date"])
            if d.isValid():
                self.date_box.setDate(d)
        self.edt_title.setText(str(rec.get("title") or ""))
        self.cbo_project.setText(str(rec.get("project") or ""))
        if rec.get("category"):
            i = self.cbo_category.findText(str(rec["category"]))
            if i >= 0:
                self.cbo_category.setCurrentIndex(i)
        if rec.get("status"):
            i = self.cbo_status.findText(str(rec["status"]))
            if i >= 0:
                self.cbo_status.setCurrentIndex(i)
        self.spin_hours.setValue(float(rec.get("hours") or 0))
        # 直接设 slider 会触发 _on_progress 把状态改成已完成，先断开信号再恢复
        self.slider.valueChanged.disconnect(self._on_progress)
        self.slider.setValue(int(rec.get("progress") or 0))
        self.slider.valueChanged.connect(self._on_progress)
        self._on_progress(self.slider.value())
        self.edt_note.setText(str(rec.get("note") or ""))

    def collect(self) -> dict:
        return {
            "id": self._record.get("id"),
            "member_id": self.cbo_member.currentData() or 0,
            "work_date": self.date_box.date().toString("yyyy-MM-dd"),
            "title": self.edt_title.text().strip(),
            "project": self.cbo_project.currentText().strip(),
            "category": self.cbo_category.currentText().strip(),
            "status": self.cbo_status.currentText().strip(),
            "hours": self.spin_hours.value(),
            "progress": self.slider.value(),
            "note": self.edt_note.text().strip(),
        }

    def clear_form(self):
        """连续录入的清场：保留成员、日期、项目、分类，清掉内容、工时和进度。"""
        self.edt_title.clear()
        self.edt_note.clear()
        self.spin_hours.setValue(0)
        self.slider.valueChanged.disconnect(self._on_progress)
        self.slider.setValue(0)
        self.slider.valueChanged.connect(self._on_progress)
        self._on_progress(0)
        i = self.cbo_status.findText(_DEFAULT_STATUS)
        self.cbo_status.setCurrentIndex(max(0, i))
        self.edt_title.setFocus()

    # 模板

    def _refresh_templates(self, select_id: int = 0):
        self._templates = worklog_db.list_templates()
        self.cbo_template.blockSignals(True)
        self.cbo_template.clear()
        self.cbo_template.addItem("不使用模板", userData=0)
        for tpl in self._templates:
            self.cbo_template.addItem(tpl["name"], userData=int(tpl["id"]))
        idx = self.cbo_template.findData(int(select_id)) if select_id else 0
        self.cbo_template.setCurrentIndex(max(0, idx))
        self.cbo_template.blockSignals(False)
        self._sync_template_buttons()

    def _sync_template_buttons(self):
        has_sel = bool(self.cbo_template.currentData() or 0)
        self.btn_tpl_del.setEnabled(has_sel)

    def _selected_template(self):
        tid = int(self.cbo_template.currentData() or 0)
        for tpl in self._templates:
            if int(tpl["id"]) == tid:
                return tpl
        return None

    def _on_template_picked(self, _idx):
        self._sync_template_buttons()
        tpl = self._selected_template()
        if tpl is not None:
            self._apply_template(tpl)

    def _apply_template(self, tpl: dict):
        """把模板内容填进表单，不覆盖日期；模板成员仍在当前候选里时才切换成员。"""
        self.edt_title.setText(str(tpl.get("title") or ""))
        self.cbo_project.setText(str(tpl.get("project") or ""))
        cat = str(tpl.get("category") or "")
        if cat:
            ci = self.cbo_category.findText(cat)
            if ci >= 0:
                self.cbo_category.setCurrentIndex(ci)
        mid = int(tpl.get("member_id") or 0)
        if mid:
            mi = self.cbo_member.findData(mid)
            if mi >= 0:
                self.cbo_member.setCurrentIndex(mi)
        self.spin_hours.setValue(float(tpl.get("hours") or 0))
        self.slider.valueChanged.disconnect(self._on_progress)
        self.slider.setValue(int(tpl.get("progress") or 0))
        self.slider.valueChanged.connect(self._on_progress)
        self._on_progress(self.slider.value())
        status = str(tpl.get("status") or "")
        if status:
            si = self.cbo_status.findText(status)
            if si >= 0:
                self.cbo_status.setCurrentIndex(si)
        self.edt_note.setText(str(tpl.get("note") or ""))

    def _on_save_template(self):
        data = self.collect()
        if not data["title"]:
            show_info_bar("请先填写工作内容，再保存为模板", "warning",
                          parent=self, duration=3000)
            self.edt_title.setFocus()
            return
        dlg = _TemplateNameDialog(initial=data["title"], parent=self)
        if not dlg.exec():
            return
        tpl = {
            "name": dlg.text(),
            "title": data["title"],
            "project": data["project"],
            "category": data["category"],
            "note": data["note"],
            "member_id": data["member_id"],
            "hours": data["hours"],
            "progress": data["progress"],
            "status": data["status"],
        }
        tid = worklog_db.save_template(tpl)
        if not tid:
            show_info_bar("模板保存失败，请检查名称", "error", parent=self,
                          duration=3000)
            return
        self._refresh_templates(select_id=tid)
        show_info_bar("模板已保存", "success", parent=self, duration=2000)

    def _on_delete_template(self):
        tpl = self._selected_template()
        if tpl is None:
            return
        if not MessageBox("删除模板",
                          "确定删除模板「%s」？" % tpl["name"],
                          self).exec():
            return
        if worklog_db.delete_template(tpl["id"]):
            self._refresh_templates()
            show_info_bar("模板已删除", "success", parent=self, duration=2000)
        else:
            show_info_bar("模板删除失败", "warning", parent=self, duration=3000)

    # 校验与落库

    def _on_progress(self, value):
        self.lbl_pct.setText("%d%%" % value)
        # 拖到 100% 自动落已完成，往回拖不反向改状态
        if value >= 100:
            i = self.cbo_status.findText("已完成")
            if i >= 0 and self.cbo_status.currentIndex() != i:
                self.cbo_status.setCurrentIndex(i)

    def validate(self):
        """必填校验，返回缺失项名单；空名单即通过。"""
        missing = []
        if not self.cbo_member.currentData():
            missing.append(("成员", self.cbo_member))
        if not self.date_box.date().isValid():
            missing.append(("日期", self.date_box.picker))
        if not self.edt_title.text().strip():
            missing.append(("工作内容", self.edt_title))
        if missing:
            show_info_bar("请先填写必填项: %s"
                          % "、".join(m[0] for m in missing), "warning",
                          title="无法保存", parent=self, duration=3000)
            missing[0][1].setFocus()
        return [m[0] for m in missing]

    def _submit(self, continue_after: bool):
        if self._busy:
            return
        if self.validate():
            return
        record = self.collect()
        self._busy = True
        for btn in (self.btn_continue, self.btn_cancel, self.btn_save):
            btn.setEnabled(False)
        if record.get("id"):
            func, args = worklog_db.update_record, (record["id"], record)
        else:
            func, args = worklog_db.insert_record, (record,)
        # 保存结果必须经本窗口信号回主线程再动控件，worker 线程里直接回调会在子线程操作 GUI
        self._save_worker = spawn(
            func,
            lambda payload, _c=continue_after:
            self._save_done.emit(payload, _c),
            lambda msg: self._save_failed.emit(msg),
            *args)

    def _on_saved(self, payload, continue_after):
        self._busy = False
        for btn in (self.btn_continue, self.btn_cancel, self.btn_save):
            btn.setEnabled(True)
        if not payload:
            show_info_bar("保存失败，记录可能已被删除", "warning",
                          title="保存失败", parent=self, duration=3500)
            return
        if not continue_after:
            self._notify()
            self.accept()
            return
        show_info_bar("已保存，可继续录入下一条", "success", title="连续录入",
                      parent=self, duration=2500)
        self._notify()
        self.clear_form()

    def _on_save_error(self, msg):
        # 失败也必须复位按钮，否则用户会被永久锁在保存不出去的状态
        self._busy = False
        for btn in (self.btn_continue, self.btn_cancel, self.btn_save):
            btn.setEnabled(True)
        show_info_bar(msg, "error", title="保存失败", parent=self, duration=4000)

    def _notify(self):
        if self._on_saved_cb is None:
            return
        try:
            self._on_saved_cb()
        except Exception:
            LOGGER.exception("工作留痕保存后的回调执行失败")

    def reject(self):
        if self._busy:
            show_info_bar("正在保存，请稍候", "warning", parent=self,
                          duration=2000)
            return
        super().reject()

    def closeEvent(self, event):
        if self._busy:
            event.ignore()
            show_info_bar("正在保存，请稍候", "warning", parent=self,
                          duration=2000)
            return
        super().closeEvent(event)


__all__ = ["EditWorklogDialog"]
