# -*- coding: utf-8 -*-
"""页签 6 番茄钟：专注计时、循环设置与专注完成后的留痕写入。"""
from __future__ import annotations

from datetime import date

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout,
                               QVBoxLayout, QWidget)

from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox,
                            EditableComboBox, FluentIcon, LineEdit,
                            PrimaryPushButton, PushButton, StrongBodyLabel)

from core import app_settings
from core.design_tokens import (DEFAULT_GAP, FONT_WEIGHTS, SPACE,
                                TYPE_SCALE_PX)
from core.spin_fit_patch import FittedSpinBox
from core.system_notify import DEFAULT_MSECS, notify_system
from core.utils import show_info_bar
from database import worklog_db
from windows.worklog.common import (CardBox, WorklogPage, color_hex, px_font,
                                    tabular, text_color_tier, tier_color,
                                    track_hex)
from windows.worklog.controller import WorklogController
from windows.worklog.pomodoro.engine import (DEFAULT_SETTINGS, PHASE_FOCUS,
                                             PHASE_LABELS, PomodoroEngine,
                                             format_clock, load_day_stats)

_PREFS_STORE = "worklog_pomodoro_settings"
_TODAY_STORE = "worklog_pomodoro_stats"

_FORM_LABEL_W = 72
_DIAL_SIZE = 236


class _PomodoroDial(QWidget):
    """圆环进度盘：外圈进度环，中心依次是阶段名、剩余时间和轮次。"""

    _RING = 10

    def __init__(self, parent=None):
        super().__init__(parent)
        self._time_text = "25:00"
        self._phase_text = PHASE_LABELS[PHASE_FOCUS]
        self._round_text = ""
        self._progress = 0.0
        self._color_key = "accent"
        self.setFixedSize(_DIAL_SIZE, _DIAL_SIZE)
        from qfluentwidgets import qconfig
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def set_state(self, time_text, progress, phase_text, round_text,
                  color_key="accent"):
        self._time_text = str(time_text)
        self._phase_text = str(phase_text)
        self._round_text = str(round_text)
        self._progress = min(1.0, max(0.0, float(progress)))
        self._color_key = color_key
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        half = self._RING / 2.0
        rect = QRectF(half + 2, half + 2, self.width() - self._RING - 4,
                      self.height() - self._RING - 4)
        pen = QPen(QColor(track_hex()), self._RING)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)
        if self._progress > 0:
            pen.setColor(QColor(color_hex(self._color_key)))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawArc(rect, 90 * 16, -int(round(self._progress * 360 * 16)))

        p.setPen(tier_color(2))
        p.setFont(px_font(TYPE_SCALE_PX["base"], FONT_WEIGHTS["semibold"]))
        p.drawText(QRectF(0, 44, self.width(), 20), Qt.AlignmentFlag.AlignCenter,
                   self._phase_text)
        p.setPen(tier_color(1))
        p.setFont(tabular(px_font(46, FONT_WEIGHTS["bold"])))
        p.drawText(QRectF(0, 68, self.width(), 62), Qt.AlignmentFlag.AlignCenter,
                   self._time_text)
        p.setPen(tier_color(3))
        p.setFont(px_font(TYPE_SCALE_PX["sm"]))
        p.drawText(QRectF(0, 142, self.width(), 18), Qt.AlignmentFlag.AlignCenter,
                   self._round_text)


class PomodoroPage(WorklogPage):
    """番茄钟页：计时状态在页面内维护，切走页签仍继续走表。"""

    data_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctl = WorklogController(self)
        self._engine = PomodoroEngine(app_settings.get(_PREFS_STORE) or {})
        self._settings = dict(self._engine.settings)
        self._stats = load_day_stats(app_settings.get(_TODAY_STORE),
                                     date.today().isoformat())
        self._loaded_once = False
        self._syncing = False

        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._on_tick)

        self._build_ui()
        self._apply_settings()
        self._connect()
        self._refresh_ui()

    # 布局

    def _label(self, text, parent):
        lbl = BodyLabel(text, parent)
        lbl.setFont(px_font(TYPE_SCALE_PX["base"]))
        lbl.setTextColor(*text_color_tier(1))
        lbl.setFixedWidth(_FORM_LABEL_W)
        return lbl

    def _build_ui(self):
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(DEFAULT_GAP)
        self.lay.addLayout(row)

        left = CardBox(parent=self)
        left.setMinimumWidth(320)
        self._dial = _PomodoroDial(left)
        left.lay.addWidget(self._dial, 0, Qt.AlignmentFlag.AlignHCenter)
        btns = QHBoxLayout()
        btns.setContentsMargins(0, 0, 0, 0)
        btns.setSpacing(SPACE[2])
        self.btn_toggle = PrimaryPushButton(FluentIcon.PLAY, "开始", left)
        self.btn_reset = PushButton(FluentIcon.SYNC, "重置", left)
        self.btn_skip = PushButton(FluentIcon.SKIP_FORWARD, "跳过", left)
        for btn in (self.btn_toggle, self.btn_reset, self.btn_skip):
            btn.setMinimumWidth(88)
            btns.addWidget(btn)
        left.lay.addLayout(btns)
        self._lbl_stats = CaptionLabel("", left)
        self._lbl_stats.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self._lbl_stats.setTextColor(*text_color_tier(3))
        self._lbl_stats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        left.lay.addWidget(self._lbl_stats)
        left.lay.addStretch(1)
        row.addWidget(left, 0)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(DEFAULT_GAP)
        right_col.addWidget(self._build_task_card())
        right_col.addWidget(self._build_settings_card())
        right_col.addStretch(1)
        row.addLayout(right_col, 1)

    def _build_task_card(self):
        card = CardBox(parent=self)
        title = StrongBodyLabel("本次专注", card)
        title.setFont(px_font(TYPE_SCALE_PX["md"], FONT_WEIGHTS["semibold"]))
        card.lay.addWidget(title)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(SPACE[3])
        grid.setVerticalSpacing(SPACE[3])
        grid.setColumnStretch(1, 1)

        self.cbo_member = ComboBox(card)
        self.cbo_member.setMinimumWidth(160)
        self.edt_title = LineEdit(card)
        self.edt_title.setPlaceholderText("专注的任务内容")
        self.cbo_project = EditableComboBox(card)
        self.cbo_project.setPlaceholderText("项目（可选）")
        self.cbo_category = ComboBox(card)
        self.cbo_category.setMinimumWidth(160)

        widgets = (("成员", self.cbo_member), ("任务内容", self.edt_title),
                   ("项目", self.cbo_project), ("分类", self.cbo_category))
        for i, (label, widget) in enumerate(widgets):
            grid.addWidget(self._label(label, card), i, 0)
            grid.addWidget(widget, i, 1)
        card.lay.addLayout(grid)

        self.chk_log = CheckBox("完成后自动写入留痕记录", card)
        self.chk_log.setFont(px_font(TYPE_SCALE_PX["sm"]))
        card.lay.addWidget(self.chk_log)
        hint = CaptionLabel("每次专注完成写入一条记录，工时按专注分钟折算", card)
        hint.setFont(px_font(TYPE_SCALE_PX["xs"]))
        hint.setTextColor(*text_color_tier(3))
        card.lay.addWidget(hint)
        return card

    def _build_settings_card(self):
        card = CardBox(parent=self)
        title = StrongBodyLabel("计时设置", card)
        title.setFont(px_font(TYPE_SCALE_PX["md"], FONT_WEIGHTS["semibold"]))
        card.lay.addWidget(title)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(SPACE[3])
        grid.setVerticalSpacing(SPACE[3])

        grid.setHorizontalSpacing(SPACE[2])
        specs = (("focus_min", "专注", 180, "180"),
                 ("short_min", "短休息", 60, "60"),
                 ("long_min", "长休息", 120, "120"),
                 ("rounds", "长休间隔", 12, "12"))
        self._spins = {}
        for i, (key, label, high, sample) in enumerate(specs):
            spin = FittedSpinBox(card, sample=sample)
            spin.setRange(1, high)
            spin.valueChanged.connect(self._setting_changed)
            self._spins[key] = spin
            setattr(self, "spin_" + key.replace("_min", "")
                    if key != "rounds" else "spin_rounds", spin)
            r, c = divmod(i, 2)
            base = c * 4
            grid.addWidget(self._label(label, card), r, base)
            grid.addWidget(spin, r, base + 1)
            unit_text = "轮" if key == "rounds" else "分钟"
            unit = CaptionLabel(unit_text, card)
            unit.setFont(px_font(TYPE_SCALE_PX["xs"]))
            unit.setTextColor(*text_color_tier(3))
            grid.addWidget(unit, r, base + 2)
        grid.setColumnMinimumWidth(3, SPACE[4])
        grid.setColumnStretch(7, 1)
        card.lay.addLayout(grid)

        self.chk_auto_next = CheckBox("阶段结束后自动开始下一阶段", card)
        self.chk_auto_next.setFont(px_font(TYPE_SCALE_PX["sm"]))
        card.lay.addWidget(self.chk_auto_next)
        self.chk_notify = CheckBox("阶段结束时发送 Windows 系统通知", card)
        self.chk_notify.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self.chk_notify.setToolTip(
            "系统通知不可用时自动退回任务栏闪烁；点击通知可切回主窗口")
        card.lay.addWidget(self.chk_notify)
        return card

    def _connect(self):
        self.btn_toggle.clicked.connect(lambda _=False: self._on_toggle())
        self.btn_reset.clicked.connect(lambda _=False: self._on_reset())
        self.btn_skip.clicked.connect(lambda _=False: self._on_skip())
        self.chk_log.stateChanged.connect(self._setting_changed)
        self.chk_auto_next.stateChanged.connect(self._setting_changed)
        self.chk_notify.stateChanged.connect(self._setting_changed)
        self._ctl.options_ready.connect(self._on_options)
        self._ctl.options_failed.connect(
            lambda msg: show_info_bar(msg, "error", title="候选加载失败",
                                      parent=self, duration=4000))
        self._ctl.mutation_done.connect(self._on_mutation_done)
        self._ctl.mutation_failed.connect(
            lambda tag, msg: show_info_bar(msg, "error", title="写入留痕失败",
                                           parent=self, duration=4000))

    def _apply_settings(self):
        self._syncing = True
        try:
            for key, spin in self._spins.items():
                spin.setValue(int(self._settings.get(key, DEFAULT_SETTINGS[key])))
            self.chk_log.setChecked(bool(self._settings.get("auto_log", True)))
            self.chk_auto_next.setChecked(
                bool(self._settings.get("auto_next", False)))
            self.chk_notify.setChecked(bool(self._settings.get("notify", True)))
        finally:
            self._syncing = False

    def _setting_changed(self, *_args):
        if self._syncing:
            return
        new = {
            "focus_min": self._spins["focus_min"].value(),
            "short_min": self._spins["short_min"].value(),
            "long_min": self._spins["long_min"].value(),
            "rounds": self._spins["rounds"].value(),
            "auto_log": self.chk_log.isChecked(),
            "auto_next": self.chk_auto_next.isChecked(),
            "notify": self.chk_notify.isChecked(),
        }
        self._settings = self._engine.update_settings(new)
        app_settings.set(_PREFS_STORE, dict(self._settings))
        self._refresh_ui()

    # 取数与计时

    def showEvent(self, event):
        super().showEvent(event)
        self._stats = load_day_stats(app_settings.get(_TODAY_STORE),
                                     date.today().isoformat())
        if not self._loaded_once:
            self._loaded_once = True
            self._ctl.fetch_options()
        self._refresh_ui()

    def on_data_changed(self):
        self._ctl.fetch_options()

    def on_options_changed(self):
        self._ctl.fetch_options()

    def detach_workers(self):
        # 暂停而非丢弃状态，弹出窗关闭后再打开时剩余时长仍在
        if self._engine.running:
            self._engine.pause()
        self._timer.stop()
        self._ctl.stop_all()
        self._refresh_ui()

    def _on_options(self, data):
        data = data or {}
        members = [m for m in (data.get("members") or [])
                   if m.get("active", 1)]
        cats = [c for c in (data.get("categories") or [])
                if c.get("active", True)]
        projects = data.get("projects") or []

        keep_mid = self.cbo_member.currentData()
        self.cbo_member.blockSignals(True)
        self.cbo_member.clear()
        self.cbo_member.addItem("请选择成员", userData=0)
        for m in members:
            self.cbo_member.addItem(m.get("alias") or m.get("name") or "",
                                    userData=int(m.get("id") or 0))
        idx = self.cbo_member.findData(keep_mid)
        self.cbo_member.setCurrentIndex(idx if idx >= 0 else (1 if members else 0))
        self.cbo_member.blockSignals(False)

        keep_cat = self.cbo_category.currentText()
        self.cbo_category.blockSignals(True)
        self.cbo_category.clear()
        for c in cats:
            self.cbo_category.addItem(c.get("name") if isinstance(c, dict)
                                      else str(c))
        if keep_cat:
            ci = self.cbo_category.findText(keep_cat)
            if ci >= 0:
                self.cbo_category.setCurrentIndex(ci)
        self.cbo_category.blockSignals(False)

        keep_project = self.cbo_project.currentText()
        self.cbo_project.blockSignals(True)
        self.cbo_project.clear()
        self.cbo_project.addItems([str(p) for p in projects])
        self.cbo_project.setCurrentIndex(-1)
        self.cbo_project.setText(keep_project)
        self.cbo_project.blockSignals(False)

    def _on_toggle(self):
        self._engine.toggle()
        if self._engine.running:
            self._timer.start()
        else:
            self._timer.stop()
        self._refresh_ui()

    def _on_reset(self):
        self._timer.stop()
        self._engine.reset()
        self._refresh_ui()

    def _on_skip(self):
        self._timer.stop()
        self._engine.skip()
        self._refresh_ui()

    def _on_tick(self):
        if not self._engine.running:
            self._timer.stop()
            return
        event = self._engine.tick()
        if event is None:
            self._refresh_ui()
            return
        self._finish_phase(event)

    def _finish_phase(self, event):
        self._timer.stop()
        focus_done = bool(event.get("focus_done"))
        next_phase = event.get("next_phase") or self._engine.phase
        minutes = int(event.get("minutes") or self._settings["focus_min"])
        if focus_done:
            self._record_focus(minutes)
            show_info_bar("专注完成，休息一下", "success", title="番茄钟",
                          parent=self.window(), duration=4000)
        else:
            show_info_bar("休息结束，开始下一轮专注", "success", title="番茄钟",
                          parent=self.window(), duration=4000)
        sent = False
        if self._settings.get("notify", True):
            title, body = self._notify_text(focus_done, minutes, next_phase)
            sent = notify_system(title, body, msecs=DEFAULT_MSECS,
                                 on_click=self._on_notification_click)
        if not sent:
            QApplication.alert(self.window())
        # 自动开始下一阶段时立刻重新起表，否则停在下一阶段等用户手动开始
        if self._settings.get("auto_next"):
            self._engine.start()
            self._timer.start()
        self._refresh_ui()

    def _notify_text(self, focus_done, minutes, next_phase):
        """系统通知标题与正文：专注完成带上任务名与下一阶段时长。"""
        next_label = PHASE_LABELS.get(next_phase, "")
        next_min = max(1, self._engine.duration(next_phase) // 60)
        if not focus_done:
            return "番茄钟 · 休息结束", "休息结束，开始下一轮专注"
        task = self.edt_title.text().strip()
        if self._settings.get("auto_next"):
            tail = "已自动开始%s %d 分钟" % (next_label, next_min)
        else:
            tail = "%s %d 分钟，休息一下" % (next_label, next_min)
        if task:
            body = "「%s」专注 %d 分钟完成，%s" % (task, minutes, tail)
        else:
            body = "本轮专注 %d 分钟完成，%s" % (minutes, tail)
        return "番茄钟 · 专注完成", body

    def _on_notification_click(self):
        win = self.window()
        if win is None:
            return
        try:
            if win.isMinimized():
                win.showNormal()
            win.raise_()
            win.activateWindow()
            QApplication.alert(win, 0)
        except RuntimeError:
            pass

    def _record_focus(self, minutes):
        today = date.today().isoformat()
        stats = load_day_stats(app_settings.get(_TODAY_STORE), today)
        stats["sessions"] += 1
        stats["minutes"] += int(minutes)
        app_settings.set(_TODAY_STORE, stats)
        self._stats = stats
        if not self.chk_log.isChecked():
            return
        member_id = self.cbo_member.currentData() or 0
        title = self.edt_title.text().strip()
        # 自动写入需要成员和任务内容，缺一项只提示不写记录，当日统计已经累计
        if not member_id or not title:
            show_info_bar("未选择成员或未填写任务内容，本次专注未写入留痕",
                          "warning", parent=self.window(), duration=3500)
            return
        record = {
            "work_date": today,
            "member_id": member_id,
            "title": title,
            "project": self.cbo_project.currentText().strip(),
            "category": self.cbo_category.currentText().strip(),
            "hours": round(minutes / 60.0, 2),
            "progress": 0,
            "status": "进行中",
            "note": "番茄钟专注 %d 分钟" % int(minutes),
        }
        self._ctl.mutate("pomodoro_log", worklog_db.insert_record, record)

    def _on_mutation_done(self, tag, payload):
        if tag != "pomodoro_log":
            return
        if payload:
            show_info_bar("已写入一条留痕记录", "success",
                          parent=self.window(), duration=2500)
            self.data_changed.emit()
        else:
            show_info_bar("写入留痕失败，请检查成员与任务内容", "warning",
                          parent=self.window(), duration=3000)

    def _refresh_ui(self):
        eng = self._engine
        rounds = int(self._settings.get("rounds", 4))
        if eng.phase == PHASE_FOCUS:
            round_text = "第 %d / %d 轮" % (min(eng.cycle_done + 1, rounds), rounds)
            color_key = "accent"
        else:
            round_text = "本轮已完成 %d 个专注" % eng.cycle_done
            color_key = "success"
        self._dial.set_state(format_clock(eng.remaining()), eng.progress(),
                             PHASE_LABELS.get(eng.phase, ""), round_text,
                             color_key)
        if eng.running:
            self.btn_toggle.setText("暂停")
            self.btn_toggle.setIcon(FluentIcon.PAUSE)
        else:
            self.btn_toggle.setText("开始")
            self.btn_toggle.setIcon(FluentIcon.PLAY)
        self._lbl_stats.setText(
            "今日已完成 %d 个番茄，专注 %d 分钟"
            % (self._stats.get("sessions", 0), self._stats.get("minutes", 0)))


__all__ = ["PomodoroPage"]
