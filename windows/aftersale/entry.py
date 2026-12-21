# -*- coding: utf-8 -*-
"""售后填写录入页：页头周期指示 + 三段表单 + 随内容操作条。

从 windows/aftersale_panel.py 拆出时逻辑未改动，拆分只为让单文件
不继续膨胀；记录列表与统计在兄弟模块，本模块只管录入。
"""

import os
from datetime import datetime, timedelta

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLabel, QListWidget,
    QListWidgetItem, QFileDialog, QComboBox as _QComboBox, QApplication,
    QDialog, QPushButton as _QPushButton, QGridLayout)
from PySide6.QtCore import Qt, QTimer, QThread, QPointF, QDate, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    PrimaryPushButton, ToolButton, FluentIcon, RoundMenu, Action,
    LineEdit, PlainTextEdit, BodyLabel, CaptionLabel, TitleLabel,
    ScrollArea, CardWidget, MessageBox, MessageBoxBase, CheckBox,
    FluentWindow, NavigationItemPosition, MenuAnimationType,
    setCustomStyleSheet, qconfig, isDarkTheme, ZhDatePicker, RadioButton,
    SpinBox, SegmentedWidget, ProgressBar, FlowLayout)

from core.design_tokens import (SEMANTIC, lighten, darken,
    UI_V2, ui_color, ui_hover_colors, ui_qss)

UI = UI_V2  # 本模块内简写，避免每行重复字典下标
from core.flow_widgets import FlowToolbarScrollArea
from core.perf import is_acrylic_enabled
from core.theme_qss import current_accent_hex
from core.utils import show_info_bar
from database import aftersale_db, table_db
from workers.aftersale_worker import AftersaleDBWorker
from windows.mysql_sync_card import MysqlSyncCard

from windows.aftersale.common import *  # noqa: F401,F403
from windows.aftersale.form import AftersaleForm

# ==================== 板块一：填写录入页 ====================

class EntryPage(QWidget):
    """填写录入页：表单 + 必填进度 + 随内容滚动的操作条。

    页头标题已移除，周期指示芯片并入底部操作条；表单按自身高度排布、
    不随窗口拉伸，避免大面积留白把操作条推到屏幕外。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._save_worker = None
        self._cand_worker = None
        # 草稿自动保存：输入停顿 400ms 后落盘，hideEvent 时强制落盘；
        # _draft_loading 在程序化回填/清空期间屏蔽自动保存，避免把默认值当草稿
        self._draft_timer = QTimer(self)
        self._draft_timer.setInterval(400)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.timeout.connect(self._save_draft_now)
        self._draft_loading = False
        self._draft_checked = False
        self._draft_baseline = {}
        self._init_ui()
        # 默认态快照（含预设自动选中的类型/地区/响应时间）：草稿判断只比较
        # 与默认态的差异，不把预设值当作用户输入
        self._draft_baseline = self.form.collect(remember_people=False)
        self._wire_draft_autosave()

    def _init_ui(self):
        # 外边距与记录页一致（左右 20），标题不贴边
        root = QVBoxLayout(self)
        root.setContentsMargins(
            UI["space"]["lg"], UI["space"]["md"],
            UI["space"]["lg"], UI["space"]["md"])
        root.setSpacing(UI["space"]["lg"])

        # 周期指示芯片（2026-09-07 从页头移到底部操作条、与必填进度同行：
        # 页头左侧标题早已删除，原行只剩右侧一个小芯片、单独占一行浪费
        # 垂直空间）
        self._cycle_chip = CaptionLabel(self)
        self._cycle_chip.setStyleSheet(
            "background: %s; color: %s; border-radius: %dpx;"
            " padding: %dpx %dpx; %s" % (
                _hex_rgba(SEMANTIC["info"], 18), SEMANTIC["info"],
                UI["size"]["chip"] // 2, UI["space"]["2xs"],
                UI["space"]["sm"], ui_qss("caption")))

        # 表单滚动区：内容按自身高度排布，不拉伸铺满整页；
        # 操作条随内容放在最后一栏控件下方（与修改前一致）。草稿恢复保持
        # 静默：上次内容直接回填到表单，顶部不挂提示条（下方「清空」即出口，
        # 用户明确要求删除草稿长条）
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }")
        view = QWidget()
        view.setStyleSheet("QWidget { background: transparent; }")
        scroll.setWidget(view)
        layout = QVBoxLayout(view)
        layout.setContentsMargins(
            0, UI["space"]["2xs"], 0, UI["space"]["2xs"])
        layout.setSpacing(UI["space"]["sm"])
        self.form = AftersaleForm(view)
        layout.addWidget(self.form)

        # 操作条：必填进度 + 清空/提交（表单末栏下方，右对齐）
        bar = QHBoxLayout()
        bar.setSpacing(UI["space"]["sm"])
        self._prog = ProgressBar(view)
        _total_required = len(self.form._required_map())  # 必填项数随表单联动
        self._prog.setRange(0, _total_required)
        self._prog.setValue(0)
        # 进度条只做视觉提示，具体缺项由右侧文案点名，避免条内文字被截断
        self._prog.setTextVisible(False)
        # 固定宽度，避免「还差 N 项」文案变长时把右侧按钮挤得跳动
        self._prog.setFixedWidth(UI["size"]["progress"])
        bar.addWidget(self._prog)
        self._prog_text = CaptionLabel("必填项 0/%d 已填写" % _total_required, view)
        bar.addWidget(self._prog_text)
        # 周期指示芯片（本周期 mm/dd - mm/dd）：
        # 与必填进度同行（2026-09-07 上移页头取消，减少单独一行）
        bar.addWidget(self._cycle_chip)
        bar.addStretch(1)
        self._btn_clear = PushButton(FluentIcon.DELETE, "清空", view)
        self._btn_clear.setToolTip("清空表单全部内容")
        self._btn_clear.setFixedHeight(UI["size"]["control"])
        self._btn_clear.clicked.connect(self._on_clear)
        bar.addWidget(self._btn_clear)
        self._btn_submit = PrimaryPushButton(FluentIcon.ACCEPT, "提交记录", view)
        self._btn_submit.setToolTip("校验必填项后写入数据库")
        self._btn_submit.setFixedHeight(UI["size"]["control"])
        self._btn_submit.clicked.connect(self._on_submit)
        bar.addWidget(self._btn_submit)
        layout.addLayout(bar)
        # 剩余高度由 stretch 吸收，表单保持固定排版不随窗口拉伸
        layout.addStretch(1)
        root.addWidget(scroll, 1)
        self._scroll = scroll

        # 必填进度联动：任一必填控件变化即重算
        # （需求13：region/problem 已为 EditableComboBox（LineEdit 子类），
        # 手输触发 textChanged；currentIndexChanged 保留。
        # 桌号 2026-08 改为选填，不再联动进度）
        f = self.form
        for sig in (f.type_combo.currentTextChanged,
                    f.room_edit.textChanged,
                    f.region_combo.textChanged,
                    f.region_combo.currentIndexChanged,
                    f.problem_combo.textChanged,
                    f.problem_combo.currentIndexChanged):
            try:
                sig.connect(self._update_required_progress)
            except Exception:
                pass

    def showEvent(self, event):
        """每次进入页面都刷新候选与周期芯片，首次进入时恢复本地草稿。

        周期设置可能在别的页面改过，候选值也会随他人录入增长，
        缓存起来反而会让下拉框变旧。
        """
        super().showEvent(event)
        self._restore_draft_if_any()
        self._refresh_candidates()
        self._refresh_cycle_chip()

    def hideEvent(self, event):
        """切页/关窗前把未落盘的草稿立即写盘（400ms 防抖可能还没到点）。"""
        if self._draft_timer.isActive():
            self._draft_timer.stop()
            self._save_draft_now()
        super().hideEvent(event)

    # ---------- 草稿自动保存与恢复 ----------

    def _wire_draft_autosave(self):
        """把表单各输入信号接到草稿防抖保存（任一字段改动都触发）"""
        f = self.form
        sigs = (
            f.type_combo.currentTextChanged,
            f.occurred_picker.dateChanged,
            f.creator_edit.textChanged,
            f.room_edit.textChanged,
            f.table_no_edit.textChanged,
            f.region_combo.currentTextChanged,
            f.problem_combo.currentTextChanged,
            f.cause_edit.textChanged,
            f.solution_edit.textChanged,
            f.resolved_combo.currentItemChanged,
            f.is_initiative_combo.currentItemChanged,
            f.is_our_problem_combo.currentItemChanged,
            f.is_important_check.stateChanged,
            f.resolver_combo.currentTextChanged,
            f.response_combo.currentTextChanged,
        )
        for sig in sigs:
            try:
                sig.connect(self._schedule_draft_save)
            except Exception:
                pass

    def _schedule_draft_save(self, *_a):
        if self._draft_loading:
            return
        self._draft_timer.start()

    # 参与草稿差异比较的字段：不比较填写人（默认取上次记忆，非用户输入）
    _DRAFT_KEYS = ("issue_type", "occurred_at", "table_no", "room_name",
                   "region", "problem", "cause", "resolved", "is_initiative",
                   "is_our_problem", "is_important", "solution", "resolver",
                   "response_time", "snk_code")

    def _form_has_content(self, d: dict) -> bool:
        """判断表单快照相对默认态是否有用户输入。

        默认态里预设控件会自动选中首项（类型/地区/响应时间），不能按
        「字段非空」判断，只能与构造时记录的默认快照逐字段比较。
        """
        base = getattr(self, "_draft_baseline", None) or {}
        for k in self._DRAFT_KEYS:
            if str(d.get(k) or "") != str(base.get(k) or ""):
                return True
        return False

    def _save_draft_now(self):
        """把当前表单写入本地草稿；空表单则清除草稿"""
        if self._draft_loading:
            return
        try:
            snap = self.form.collect(remember_people=False)
            if self._form_has_content(snap):
                aftersale_db.save_entry_draft(snap)
            else:
                aftersale_db.clear_entry_draft()
        except Exception:
            pass

    def _restore_draft_if_any(self):
        """首次进入页面时恢复本地草稿（只尝试一次，已有内容不覆盖）"""
        if self._draft_checked:
            return
        self._draft_checked = True
        try:
            draft = aftersale_db.load_entry_draft()
        except Exception:
            draft = {}
        if not draft:
            return
        try:
            cur = self.form.collect(remember_people=False)
        except Exception:
            cur = {}
        if self._form_has_content(cur):
            return
        self._draft_loading = True
        try:
            self.form.set_values(draft)
        finally:
            self._draft_loading = False
        self._draft_timer.stop()
        self._update_required_progress()

    def _refresh_cycle_chip(self):
        """刷新本周期起止日期，周期设置改动后由 showEvent 重算。

        数据库未初始化或周期设置缺失时保留「按发生时间自动归属」的
        兜底文案，录入页不应因为读不到周期就显示空白。
        """
        try:
            start = datetime.strptime(
                aftersale_db.current_cycle_start(), "%Y/%m/%d")
            end = start + timedelta(
                days=aftersale_db.cycle_span_days() - 1)
            self._cycle_chip.setText("本周期 %s - %s" % (
                start.strftime("%m/%d"), end.strftime("%m/%d")))
        except Exception:
            self._cycle_chip.setText("周期未设置")

    def _update_required_progress(self, *_a):
        """实时刷新必填进度；填齐转绿，缺项用琥珀色逐个点名。

        文案直接列出缺哪几项，用户不用在长表单里逐栏找红框；
        颜色与进度条 chunk 同步，扫一眼就能判断能否提交。
        """
        total = len(self.form._required_map())
        bad = [name for name, is_bad, _l, _c in self.form._required_map()
               if is_bad]
        done = total - len(bad)
        self._prog.setValue(done)
        # chunk 颜色必须整段重设样式表，只改文字颜色不会影响填充色
        if not bad:
            self._prog_text.setText("必填项 %d/%d 已填齐" % (total, total))
            self._prog_text.setStyleSheet("color: %s;" % SEMANTIC["success"])
            self._prog.setStyleSheet(
                "QProgressBar { background: %s; border: none;"
                " border-radius: %dpx; } QProgressBar::chunk {"
                " background: %s; border-radius: %dpx; }" % (
                    _hex_rgba(SEMANTIC["success"], 18),
                    UI["radius"]["control"], SEMANTIC["success"],
                    UI["radius"]["control"]))
        else:
            self._prog_text.setText("还差 %d 项：%s" % (
                len(bad), "、".join(bad)))
            self._prog_text.setStyleSheet("color: %s;" % SEMANTIC["warning"])
            self._prog.setStyleSheet(
                "QProgressBar { background: %s; border: none;"
                " border-radius: %dpx; } QProgressBar::chunk {"
                " background: %s; border-radius: %dpx; }" % (
                    _hex_rgba(SEMANTIC["warning"], 18),
                    UI["radius"]["control"], SEMANTIC["warning"],
                    UI["radius"]["control"]))

    def _on_clear(self):
        """清空表单：有内容时先确认，清空同时丢弃本地草稿"""
        self._draft_timer.stop()
        try:
            has_content = self._form_has_content(
                self.form.collect(remember_people=False))
        except Exception:
            has_content = True
        if has_content:
            box = MessageBox("清空表单",
                             "确定清空表单全部内容吗？此操作不可撤销。",
                             self.window())
            box.yesButton.setText("清空")
            box.cancelButton.setText("取消")
            if not box.exec():
                return
        self._draft_loading = True
        try:
            self.form.clear_form()
            self._draft_baseline = self.form.collect(remember_people=False)
        finally:
            self._draft_loading = False
        aftersale_db.clear_entry_draft()
        self._update_required_progress()

    def _refresh_candidates(self):
        """刷新问题/解决人/地区候选值，进页面时后台拉取。

        走工作线程而不是直接查库，避免大表扫描卡住 UI；失败时静默，
        候选缺失只影响下拉建议，不阻断手工录入。
        """
        self._cand_worker = AftersaleDBWorker(aftersale_db.get_field_candidates)
        self._cand_worker.result_ready.connect(self.form.load_candidates)
        self._cand_worker.error.connect(lambda _m: None)
        self._cand_worker.start()

    def _on_submit(self):
        """校验必填后后台写库，成功再清表单。

        校验失败时滚动到首个错误控件并聚焦，长表单里用户才知道
        该改哪里；写库期间禁用按钮，防止连点产生重复记录。
        """
        missing = self.form.validate()
        if missing:
            show_info_bar(f"请先填写必填项: {'、'.join(missing)}", "warning",
                          title="无法提交", parent=self, duration=3000)
            if self.form.first_error is not None:
                self.form.first_error.setFocus()
                self._scroll.ensureWidgetVisible(
                    self.form.first_error, 0, 90)
            return
        # 上一笔仍在写库时直接吞掉点击，避免并发写入同一份表单快照
        if self._save_worker and self._save_worker.isRunning():
            return
        self._btn_submit.setEnabled(False)
        # 按钮同时换文案：只置灰的话网络慢时用户分不清是「已提交」还是
        # 「点了没反应」，容易重复操作或直接关窗
        self._btn_submit.setText("提交中…")
        record = self.form.collect()
        self._save_worker = AftersaleDBWorker(aftersale_db.insert_record, record)
        # 提交成功才记住本次发生日期（「记住上次发生日期」开关控制，
        # 2026-09-16 需求：下一条默认沿用上一条的发生日期而非当日）
        self._save_worker.result_ready.connect(
            lambda _rid, occ=record.get("occurred_at"): self._on_saved(
                _rid, occ))
        self._save_worker.error.connect(self._on_save_error)
        self._save_worker.start()

    def _on_saved(self, rec_id, occurred_at=None):
        """写库成功回调：恢复按钮、记住发生日期、清表单并通知记录页。

        发生日期只在开关打开时由表单带出；没有值就不覆盖上次记录，
        否则「沿用上一条日期」的默认值会被一次空值抹掉。
        """
        self._btn_submit.setEnabled(True)
        self._btn_submit.setText("提交记录")
        if occurred_at:
            aftersale_db.save_last_occurred(str(occurred_at))
        # 清表单期间屏蔽草稿自动保存，并把本地草稿一并清掉
        self._draft_timer.stop()
        self._draft_loading = True
        try:
            self.form.clear_form()
            self._draft_baseline = self.form.collect(remember_people=False)
        finally:
            self._draft_loading = False
        try:
            aftersale_db.clear_entry_draft()
        except Exception:
            pass
        self._update_required_progress()
        show_info_bar(f"售后记录已提交（编号 {rec_id}），可继续录入", "success",
                      title="提交成功", parent=self, duration=2500)
        # 通知窗口刷新记录页（若已构建）
        win = self.window()
        page = getattr(win, "records_page", None)
        if page is not None:
            page.refresh_async()

    def _on_save_error(self, msg):
        """写库失败回调：恢复提交按钮并保留表单内容。

        不清表单是为了让用户改完就能重试，错误信息由 InfoBar 展示。
        """
        self._btn_submit.setEnabled(True)
        self._btn_submit.setText("提交记录")
        show_info_bar(msg, "error", title="提交失败", parent=self, duration=4000)
