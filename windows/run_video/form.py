# -*- coding: utf-8 -*-
"""跑视频表单：字段与在线模板对齐，分类/类别/球房必填，支持会话预填与编辑回显。"""
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLayout)

from qfluentwidgets import (LineEdit, PlainTextEdit, FluentIcon, ComboBox,
                            EditableComboBox, ZhDatePicker, ToolButton)

from core.design_tokens import UI_V2
from database import ledger_db
from windows.run_video.kind_loader import KindCandidateLoader
from windows.run_video.common import (
    _SectionCard, _field_label, _inline_error, _default_creator, YesNoSegment)

# 与售后录入一致：控件锁固定 token 宽并靠左排，多余宽度留给右侧空白；窄屏仍按 3/2/1 列换位防裁切
_WIDE_3COL_MIN, _WIDE_2COL_MIN = 1048, 704
# 文本类字段 (记录键, 控件名, 是否多行)：collect / set_values / clear_form 共用，消除三段重复逐字段赋值
_TEXT_FIELDS = (("room_name", "room_edit", False), ("video_name", "video_edit", False),
                ("frame", "frame_edit", False), ("description", "desc_edit", True),
                ("remark", "remark_edit", True), ("signer", "signer_edit", False))


def _field_block(title, required, ctl, parent, min_w):
    """标签 + 定宽控件 + 固定 16px 错误槽；左对齐不随窗口拉伸，错误显隐在定高槽内 0 位移。"""
    box = QWidget(parent)
    box.setMinimumWidth(min_w)
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(UI_V2["space"]["2xs"])
    v.addWidget(_field_label(title, required, box), 0, Qt.AlignmentFlag.AlignLeft)
    ctl.setFixedHeight(int(UI_V2["size"]["control"]))
    v.addWidget(ctl, 0, Qt.AlignmentFlag.AlignLeft)
    err = _inline_error("必填项未填写", box)
    slot = QWidget(box)
    sv = QHBoxLayout(slot)
    sv.setContentsMargins(0, 0, 0, 0)
    sv.addWidget(err, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
    line_h = int(UI_V2["type"]["caption"]["line"])
    slot.setFixedHeight(line_h)
    err.setFixedHeight(line_h)
    v.addWidget(slot)
    return box, err


def _textarea_block(title, edit, parent, width):
    edit.setFixedWidth(width)
    edit.setFixedHeight(int(UI_V2["size"]["textarea"]))
    box = QWidget(parent)
    box.setMinimumWidth(width)
    v = QVBoxLayout(box)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(UI_V2["space"]["2xs"])
    v.addWidget(_field_label(title, False, box), 0, Qt.AlignmentFlag.AlignLeft)
    v.addWidget(edit, 0, Qt.AlignmentFlag.AlignLeft)
    return box


def _make_grid():
    g = QGridLayout()
    g.setHorizontalSpacing(UI_V2["space"]["md"])
    g.setVerticalSpacing(UI_V2["space"]["xs"])
    g.setContentsMargins(0, 0, 0, 0)
    return g


class LedgerForm(QWidget):
    """跑视频表单：validate(show_errors=True) 与 collect() 分离以支持实时静默进度。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cand_worker = None
        self.first_error = None
        self._grid_cols = 0
        self._kind_loader = KindCandidateLoader(self)
        self._kind_loader.candidates_ready.connect(self._on_loader_ready)
        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        s = UI_V2["space"]
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(s["xs"])
        root.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        sec1 = _SectionCard("分类与基础信息", self)
        self._sec1_grid = _make_grid()
        sec1.content_layout.addLayout(self._sec1_grid)

        fw, fm, fn = (int(UI_V2["size"][k]) for k in ("field_wide", "field_mid", "field_narrow"))
        self.category_combo = ComboBox(self)
        self.category_combo.addItems(ledger_db.CATEGORIES)
        self.category_combo.setFixedWidth(fw)
        # 分类不可手输：非枚举分类导出按 sheet 分表时找不到目标 sheet
        self.category_combo.currentTextChanged.connect(self._on_category_changed)
        self.kind_combo = EditableComboBox(self)
        self.kind_combo.setFixedWidth(fw)
        for _k, attr, multi in _TEXT_FIELDS:
            edit = PlainTextEdit(self) if multi else LineEdit(self)
            edit.setFixedWidth(fn if attr == "frame_edit" else fm if attr == "signer_edit" else fw)
            setattr(self, attr, edit)
        for attr, ph in (("room_edit", "设备代码或球房"), ("video_edit", "视频或日志名"),
                         ("frame_edit", "400"), ("desc_edit", "问题现象或场景"),
                         ("remark_edit", "补充信息")):
            getattr(self, attr).setPlaceholderText(ph)

        self.date_edit = ZhDatePicker(self)
        self.date_edit.setFixedWidth(int(UI_V2["size"]["date"]))
        self.date_edit.setDate(self._default_date())
        date_row = QWidget(self)
        dlay = QHBoxLayout(date_row)
        dlay.setContentsMargins(0, 0, 0, 0)
        dlay.setSpacing(s["2xs"])
        step_sz = int(UI_V2["size"]["step_btn"])
        dlay.addWidget(self.date_edit)
        self._btn_date_prev = ToolButton(FluentIcon.CARE_LEFT_SOLID, date_row)
        self._btn_date_next = ToolButton(FluentIcon.CARE_RIGHT_SOLID, date_row)
        for btn, delta, tip in ((self._btn_date_prev, -1, "前一天"),
                                (self._btn_date_next, 1, "后一天")):
            btn.setFixedSize(step_sz, int(UI_V2["size"]["control"]))
            btn.setToolTip(tip)
            btn.clicked.connect(lambda _=False, d=delta: self._step_date(d))
            dlay.addWidget(btn)
        dlay.addStretch(1)
        date_w = int(UI_V2["size"]["date"]) + 2 * step_sz + 2 * s["2xs"]

        specs = (("分类", True, self.category_combo, fw), ("类别", True, self.kind_combo, fw),
                 ("球房", True, self.room_edit, fw), ("视频名", False, self.video_edit, fw),
                 ("帧数", False, self.frame_edit, fn), ("日期", False, date_row, date_w))
        blocks = [_field_block(t, req, ctl, sec1, w) for t, req, ctl, w in specs]
        self._sec1_blocks = [b for b, _e in blocks]
        self._err_category, self._err_kind, self._err_room = [b[1] for b in blocks[:3]]
        root.addWidget(sec1)

        sec2 = _SectionCard("描述与备注", self)
        v2 = sec2.content_layout
        self._txt_grid = _make_grid()
        self._txt_blocks = [_textarea_block("描述", self.desc_edit, sec2, fw),
                            _textarea_block("备注", self.remark_edit, sec2, fw)]
        v2.addLayout(self._txt_grid)

        self._seg_grid = _make_grid()
        # 分段开关由内部 SetMinimumSize 约束保持紧凑固定宽（与售后一致不强拉），不随窗口变宽
        self.repro_seg = YesNoSegment("否", sec2)
        self.new_program_seg = YesNoSegment("否", sec2)
        self.signer_edit.setText(_default_creator())
        self._seg_blocks = [_field_block("复现", False, self.repro_seg, sec2, fn)[0],
                            _field_block("新程序", False, self.new_program_seg, sec2, fn)[0],
                            _field_block("署名", False, self.signer_edit, sec2, fm)[0]]
        v2.addLayout(self._seg_grid)
        root.addWidget(sec2)
        self._reflow_fields()
        self._on_category_changed(self.category_combo.currentText())

    @staticmethod
    def _place_grid(grid, blocks, cols):
        # 内容列 stretch=0 保持块最小宽，首个未占用列 stretch=1 吸走余宽；块数少于列数时同样左聚拢
        used_cols = min(cols, len(blocks))
        for i, blk in enumerate(blocks):
            grid.addWidget(blk, i // cols, i % cols)
        for c in range(used_cols + 1):
            grid.setColumnStretch(c, 1 if c == used_cols else 0)

    def _reflow_fields(self):
        w = self.width() or _WIDE_3COL_MIN
        cols = 3 if w >= _WIDE_3COL_MIN else (2 if w >= _WIDE_2COL_MIN else 1)
        if cols != self._grid_cols:
            self._grid_cols = cols
            for grid, blocks in ((self._sec1_grid, self._sec1_blocks),
                                 (self._txt_grid, self._txt_blocks),
                                 (self._seg_grid, self._seg_blocks)):
                self._place_grid(grid, blocks, cols)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reflow_fields()

    def showEvent(self, event):
        super().showEvent(event)
        self.date_edit.setFixedHeight(int(UI_V2["size"]["control"]))  # 防 qfw 压回 30
        self._grid_cols = 0
        self._reflow_fields()

    # 类别候选（线程生命周期归 KindCandidateLoader）

    def _on_category_changed(self, category: str):
        if category:
            self._load_kind_candidates(category)

    def _load_kind_candidates(self, category: str):
        self._kind_loader.load(category)
        self._cand_worker = self._kind_loader.worker

    def _on_loader_ready(self, category: str, cands):
        try:
            self._cand_worker = self._kind_loader.worker
            self._on_kind_candidates(category, cands, self.kind_combo.currentText().strip())
        except RuntimeError:
            pass

    def detach_workers(self):
        self._kind_loader.stop()
        self._cand_worker = None

    def _on_kind_candidates(self, category, cands, keep_text):
        try:
            if self.category_combo.currentText() != category:
                return
            self.kind_combo.clear()
            cands = list(cands or ())
            self.kind_combo.addItems(cands)
            if keep_text:
                self.kind_combo.setText(keep_text)
            try:
                from PySide6.QtWidgets import QCompleter
                self.kind_combo.setCompleter(QCompleter(cands, self.kind_combo))
            except Exception:
                pass  # 补全器在部分 qfw 版本抛 TypeError，不影响提交
        except RuntimeError:
            return

    # 日期 / 校验 / 收集 / 回显

    def _step_date(self, delta_days: int):
        self.date_edit.setDate(self.date_edit.date.addDays(delta_days))

    @staticmethod
    def _default_date() -> QDate:
        try:
            last = QDate.fromString(ledger_db.load_last_occurred(), "yyyy-MM-dd")
        except Exception:
            last = QDate()
        return last if last.isValid() else QDate.currentDate()

    def _required_map(self) -> list:
        return [("分类", not self.category_combo.currentText().strip(), self._err_category, self.category_combo),
                ("类别", not self.kind_combo.currentText().strip(), self._err_kind, self.kind_combo),
                ("球房", not self.room_edit.text().strip(), self._err_room, self.room_edit)]

    def validate(self, show_errors: bool = True) -> list:
        missing = []
        if show_errors:
            self.first_error = None
        for name, bad, err_lbl, ctl in self._required_map():
            if show_errors:
                err_lbl.setVisible(bad)
                if bad and self.first_error is None:
                    self.first_error = ctl
            if bad:
                missing.append(name)
        return missing

    def collect(self) -> dict:
        out = {key: (getattr(self, attr).toPlainText() if multi else getattr(self, attr).text()).strip()
               for key, attr, multi in _TEXT_FIELDS}
        out.update({"category": self.category_combo.currentText().strip(),
                    "kind": self.kind_combo.currentText().strip(),
                    "occurred_at": self.date_edit.date.toString("yyyy-MM-dd"),
                    "repro": self.repro_seg.value().strip(),
                    "new_program": self.new_program_seg.value().strip()})
        return out

    def clear_form(self):
        """保留分类与署名（连续录入同批场景），清空其余并清掉旧错误标红。"""
        self.kind_combo.setText("")
        for key, attr, _multi in _TEXT_FIELDS:
            if key != "signer":
                getattr(self, attr).clear()
        self.date_edit.setDate(self._default_date())
        self.repro_seg.setValue("否")
        self.new_program_seg.setValue("否")
        for _n, _b, err_lbl, _c in self._required_map():
            err_lbl.setVisible(False)
        self.first_error = None

    def prefill(self, ctx: dict):
        for key, attr, _m in _TEXT_FIELDS:
            val = str((ctx or {}).get(key, "") or "").strip()
            if val and key in ("room_name", "video_name", "frame", "signer"):
                getattr(self, attr).setText(val)

    def set_values(self, record: dict):
        record = record or {}
        category = str(record.get("category") or "问题")
        if category in ledger_db.CATEGORIES:
            self.category_combo.setCurrentText(category)
        self.kind_combo.setText(str(record.get("kind") or ""))
        for key, attr, multi in _TEXT_FIELDS:
            val = str(record.get(key) or "")
            if multi:
                getattr(self, attr).setPlainText(val)
            else:
                getattr(self, attr).setText(val)
        qd = QDate.fromString(str(record.get("occurred_at") or "")[:10], "yyyy-MM-dd")
        self.date_edit.setDate(qd if qd.isValid() else QDate.currentDate())
        self.repro_seg.setValue(str(record.get("repro") or ""))
        self.new_program_seg.setValue(str(record.get("new_program") or ""))
