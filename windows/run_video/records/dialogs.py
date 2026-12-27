# -*- coding: utf-8 -*-
"""跑视频记录页的编辑/连续录入新增弹窗与署名统计弹窗。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidgetItem

from qfluentwidgets import TableWidget, TitleLabel, CaptionLabel, MessageBoxBase

from core.design_tokens import UI_V2
from core.utils import show_info_bar, validate_form_required
from database import ledger_db
from windows.run_video.save_controller import FormSaveController
from windows.run_video.form import LedgerForm
from windows.hub_widgets import wrap_dialog_form_in_scroll

__all__ = ["EditLedgerDialog", "SignerStatsDialog"]

_FORM_VIEW_W = 840    # 弹窗内表单视口最小宽（4 倍数，外壳再加 20px 滚动余量）
_STATS_TBL_H = 260    # 统计表固定高（4 倍数，防行数变化时弹窗高度跳动）


class EditLedgerDialog(MessageBoxBase):
    """跑视频编辑/新增弹窗：编辑只回传 collected，连续新增异步落库不关窗。"""

    def __init__(self, record: dict, parent=None, continuous: bool = False,
                 on_saved=None):
        super().__init__(parent)
        self._record = record
        self._is_new = not record.get("id")
        self._continuous = bool(continuous) and self._is_new
        self._busy = False
        self._validated_ok = False
        self._on_saved_cb = on_saved
        self._save_worker = None
        self._save_ctrl = FormSaveController(self)
        self._save_ctrl.succeeded.connect(self._on_saved)
        self._save_ctrl.failed.connect(self._on_save_error)
        self.finished.connect(lambda _r: self._save_ctrl.detach())

        title = "新增跑视频记录" if self._is_new else "编辑跑视频记录"
        self.setWindowTitle(title)
        self.form = LedgerForm(self)
        self.form.set_values(record)
        # 表单装滚动区：矮窗口不压扁控件，底部按钮固定可见；最小视口高让两卡默认即见
        scroll = wrap_dialog_form_in_scroll(self, self.form, min_view_w=_FORM_VIEW_W)
        scroll.setMinimumHeight(480)
        # qfw 默认两个按钮各 stretch=1 拉成半宽长条：保留左右相对顺序，改靠右紧凑 120px 宽
        self.buttonLayout.insertStretch(0, 1)
        self.yesButton.setFixedWidth(120)
        self.cancelButton.setFixedWidth(120)
        self.viewLayout.insertWidget(0, TitleLabel(title, self))
        self.yesButton.setText("保存并继续" if self._continuous else "保存")
        self.cancelButton.setText("完成" if self._continuous else "取消")
        # 接 clicked 而非重写 accept：基类在 accept 前才调 validate，clicked 槽读到的已是校验结果
        self.yesButton.clicked.connect(self._on_yes)
        self.widget.setMinimumWidth(max(int(UI_V2["size"]["dialog_min_w"]), 880))

    def _on_yes(self):
        if not self._validated_ok:
            return
        if self._continuous:
            self._submit_continue()
            return
        self.collected = self.form.collect()

    def _submit_continue(self):
        if self._busy:
            return
        # 冻结快照进线程，防异步回调读到后续清空的表单内容
        if not self._save_ctrl.submit(self.form.collect()):
            return
        self._save_worker = self._save_ctrl.worker
        self._busy = True
        self.yesButton.setEnabled(False)
        self.yesButton.setText("保存中…")

    def _restore_yes_btn(self):
        self._save_worker = None
        self._busy = False
        self.yesButton.setEnabled(True)
        self.yesButton.setText("保存并继续" if self._continuous else "保存")

    def _on_saved(self, rec_id, occurred_at=None):
        self._restore_yes_btn()
        if occurred_at:
            ledger_db.save_last_occurred(str(occurred_at))
        self.form.clear_form()
        show_info_bar(f"已新增跑视频记录（编号 {rec_id}），可继续录入",
                      "success", title="连续录入",
                      parent=self, duration=2500)
        if self._on_saved_cb is not None:
            try:
                self._on_saved_cb()
            except Exception:
                pass  # 列表刷新异常不能回溯已成功落库的数据

    def _on_save_error(self, msg):
        self._restore_yes_btn()
        show_info_bar(msg, "error", title="保存失败",
                      parent=self, duration=4000)

    def validate(self) -> bool:
        """必填校验；连续录入通过也不直接关窗，返回 False 交由 _on_yes 落库。"""
        ok = validate_form_required(self.form, self, show_fn=show_info_bar)
        self._validated_ok = ok
        return ok and not self._continuous

    def exec(self):
        self.collected = None
        self._validated_ok = False
        self.yesButton.setText("保存并继续" if self._continuous else "保存")
        return super().exec()

    def detach_workers(self):
        self._save_ctrl.detach()
        self._save_worker = None
        if callable(getattr(self.form, "detach_workers", None)):
            self.form.detach_workers()


class SignerStatsDialog(MessageBoxBase):
    """署名统计弹窗：按署名汇总四分类计数，数字右对齐等宽，空数据显示提示文本。"""

    def __init__(self, stats: list, parent=None):
        super().__init__(parent)
        rows = list(stats or [])
        self.titleLabel = TitleLabel("署名统计", self)
        self.contentLabel = CaptionLabel(
            "各署名的四分类计数与总和（与在线模板计数表同口径）", self)
        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.contentLabel)

        table = TableWidget(self)
        table.setColumnCount(6)
        table.setHorizontalHeaderLabels(
            ["署名", "问题", "未复现", "精度", "使用", "总和"])
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(
            int(UI_V2["size"]["control"]))  # 32
        table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        # 表头高度由 QHeaderView 自身保证，0 行也能正常显示表头，不再塞假空行
        table.setRowCount(len(rows))
        for r, s in enumerate(rows):
            vals = [s.get("signer", ""),
                    s.get("问题", 0), s.get("未复现", 0),
                    s.get("精度", 0), s.get("使用", 0), s.get("total", 0)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                it.setTextAlignment(
                    Qt.AlignmentFlag.AlignCenter if c == 0
                    else Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, it)
        table.setFixedHeight(_STATS_TBL_H)
        self.viewLayout.addWidget(table)

        self.empty_label = CaptionLabel("暂无署名统计数据", self)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.empty_label.setVisible(not rows)
        self.viewLayout.addWidget(self.empty_label)

        self.yesButton.setText("关闭")
        self.cancelButton.hide()
        self.buttonLayout.insertStretch(0, 1)
        self.yesButton.setFixedWidth(120)
        self.widget.setMinimumWidth(max(int(UI_V2["size"]["dialog_min_w"]), 608))
