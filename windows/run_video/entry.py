# -*- coding: utf-8 -*-
"""跑视频填写录入页：表单 + 必填进度 + 固定在滚动区外的提交操作条。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLayout

from qfluentwidgets import (ScrollArea, CaptionLabel,
                            ProgressBar, PushButton, PrimaryPushButton,
                            FluentIcon)

from core.design_tokens import SEMANTIC, UI_V2
from core.utils import show_info_bar
from database import ledger_db

from windows.run_video.common import _hex_rgba
from windows.run_video.form import LedgerForm
from windows.run_video.save_controller import FormSaveController


def _progress_qss(color_key: str) -> str:
    c = SEMANTIC[color_key]
    r = UI_V2["radius"]["control"]  # R4 token 圆角
    return ("QProgressBar { background: %s; border: none; border-radius: %dpx; }"
            " QProgressBar::chunk { background: %s; border-radius: %dpx; }" % (
                _hex_rgba(c, 18), r, c, r))


class EntryPage(QWidget):
    """填写录入页：表单控件定宽靠左、窄屏换位并在滚动区内滚动，底部进度与提交条固定在滚动区外。"""

    saved = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._save_worker = None  # 兼容旧探针的只读视图，真实归属 _save_ctrl
        self._save_ctrl = FormSaveController(self)
        self._save_ctrl.succeeded.connect(self._on_saved)
        self._save_ctrl.failed.connect(self._on_save_error)
        self._prog_ok_qss = _progress_qss("success")
        self._prog_warn_qss = _progress_qss("warning")
        self._init_ui()

    def _init_ui(self):
        s = UI_V2["space"]
        root = QVBoxLayout(self)
        root.setContentsMargins(s["lg"], s["md"], s["lg"], s["md"])  # 24,16
        root.setSpacing(s["sm"])  # 12

        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        # 定宽字段先按 3/2/1 列换位；极窄窗口由横向滚动兜底不裁控件
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        view = QWidget()
        view.setStyleSheet("QWidget { background: transparent; }")
        scroll.setWidget(view)
        layout = QVBoxLayout(view)
        layout.setContentsMargins(0, s["2xs"], 0, s["2xs"])
        layout.setSpacing(s["sm"])
        layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.form = LedgerForm(view)
        layout.addWidget(self.form)
        layout.addStretch(1)
        root.addWidget(scroll, 1)
        self._scroll = scroll

        # 固定底部操作条（在 scroll 外，矮窗口下提交按钮也不被推进滚动区底部）
        bar = QHBoxLayout()
        bar.setSpacing(s["sm"])
        self._prog = ProgressBar(self)
        self._prog.setRange(0, 3)
        self._prog.setValue(0)
        self._prog.setTextVisible(False)
        self._prog.setFixedWidth(int(UI_V2["size"]["progress"]))  # 72
        bar.addWidget(self._prog)
        self._prog_text = CaptionLabel("必填项 0/3 已填写", self)
        bar.addWidget(self._prog_text)
        bar.addStretch(1)

        h = int(UI_V2["size"]["control"])  # 32
        min_w = int(UI_V2["size"]["button_min_w"])  # 88
        self._btn_clear = PushButton(FluentIcon.DELETE, "清空", self)
        self._btn_clear.setToolTip("清空表单内容")
        self._btn_clear.setFixedHeight(h)
        self._btn_clear.setMinimumWidth(min_w)
        self._btn_clear.clicked.connect(self._on_clear)
        bar.addWidget(self._btn_clear)
        self._btn_submit = PrimaryPushButton(FluentIcon.ACCEPT, "提交记录", self)
        self._btn_submit.setToolTip("写入数据库")
        self._btn_submit.setFixedHeight(h)
        # 锁固定宽容纳「提交记录/提交中…」，切文案时左侧「清空」按钮不动
        self._btn_submit.setFixedWidth(max(min_w, self._btn_submit.sizeHint().width()))
        self._btn_submit.clicked.connect(self._on_submit)
        bar.addWidget(self._btn_submit)
        root.addLayout(bar)

        # currentTextChanged 同时覆盖手输与程序 setText，单信号即可不重算两次
        f = self.form
        f.kind_combo.currentTextChanged.connect(self._update_required_progress)
        f.room_edit.textChanged.connect(self._update_required_progress)
        f.category_combo.currentTextChanged.connect(self._update_required_progress)
        self._update_required_progress()

    def _update_required_progress(self, *_a):
        """静默校验必填进度：不标红，填齐转绿、缺项琥珀色逐个点名。"""
        bad = self.form.validate(show_errors=False)
        done = 3 - len(bad)
        self._prog.setValue(done)
        if not bad:
            self._prog_text.setText("必填项 3/3 已填齐")
            self._prog_text.setStyleSheet("color: %s;" % SEMANTIC["success"])
            self._prog.setStyleSheet(self._prog_ok_qss)
        else:
            self._prog_text.setText("还差 %d 项：%s" % (len(bad), "、".join(bad)))
            self._prog_text.setStyleSheet("color: %s;" % SEMANTIC["warning"])
            self._prog.setStyleSheet(self._prog_warn_qss)

    def _on_clear(self):
        self.form.clear_form()
        self._update_required_progress()

    def _on_submit(self):
        """校验通过后后台写库；校验失败聚焦首个错误项并滚动可见。"""
        missing = self.form.validate()
        if missing:
            show_info_bar(f"请先填写必填项: {'、'.join(missing)}", "warning",
                          title="无法提交", parent=self, duration=3000)
            if self.form.first_error is not None:
                self.form.first_error.setFocus()
                self._scroll.ensureWidgetVisible(self.form.first_error, 0, 90)
            return
        if self._save_ctrl.submit(self.form.collect()):
            self._save_worker = self._save_ctrl.worker
            self._btn_submit.setEnabled(False)
            self._btn_submit.setText("提交中…")

    def _restore_submit_btn(self):
        self._save_worker = None
        self._btn_submit.setEnabled(True)
        self._btn_submit.setText("提交记录")

    def _on_saved(self, _new_id, occurred_at=None):
        self._restore_submit_btn()
        if occurred_at:
            ledger_db.save_last_occurred(str(occurred_at))
        show_info_bar("已提交跑视频记录，记录列表已同步", "success",
                      title="提交成功", parent=self, duration=3000)
        self.form.clear_form()
        self._update_required_progress()
        self.saved.emit()

    def _on_save_error(self, msg):
        self._restore_submit_btn()
        show_info_bar(msg, "error", title="提交失败",
                      parent=self, duration=4000)

    def prefill(self, ctx: dict):
        self.form.prefill(ctx)
        self._update_required_progress()

    def detach_workers(self):
        """切页/关窗：中断写库与表单候选查询并摘信号，防回调已销毁控件。"""
        self._save_ctrl.detach()
        self._save_worker = None
        if callable(getattr(self.form, "detach_workers", None)):
            self.form.detach_workers()
