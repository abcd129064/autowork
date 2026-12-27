# -*- coding: utf-8 -*-
"""跑视频设置卡片与历史独立窗口设置页（主链路设置项在统一设置页）。"""
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from qfluentwidgets import (ScrollArea, CardWidget, BodyLabel, CaptionLabel,
                            LineEdit, PushButton, FluentIcon, SwitchButton,
                            ComboBox)

from core.design_tokens import UI_V2
from core.perf import (get_table_smooth, set_table_smooth,
                       get_animation, set_animation)
from core.utils import show_info_bar
from database import ledger_db
from windows.mysql_sync_card import (MysqlSyncCard, _load_settings,
                                     _save_settings)


def _card_vbox(card):
    v = QVBoxLayout(card)
    s = UI_V2["space"]
    v.setContentsMargins(s["md"], s["sm"], s["md"], s["sm"])  # 16, 12
    v.setSpacing(s["xs"])
    return v


def _switch_row(parent, text, checked, on_toggled, tooltip=""):
    row = QHBoxLayout()
    row.setSpacing(UI_V2["space"]["xs"])
    lbl = BodyLabel(text, parent)
    if tooltip:
        lbl.setToolTip(tooltip)
    row.addWidget(lbl, 1)
    sw = SwitchButton(parent)
    sw.setOnText("开")
    sw.setOffText("关")
    sw.setChecked(bool(checked))  # 先回显再连信号，初始化赋值不写盘
    sw.checkedChanged.connect(on_toggled)
    row.addWidget(sw)
    return row, sw


def _set_switch_blocked(sw, checked: bool):
    sw.blockSignals(True)
    sw.setChecked(bool(checked))
    sw.blockSignals(False)


class SignerSettingsCard(CardWidget):
    """默认署名卡片：给跑视频与售后表单的「署名」栏提供预填值。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        vbox = _card_vbox(self)
        vbox.addWidget(BodyLabel("默认署名", self))
        vbox.addWidget(CaptionLabel(
            "录入页署名的预填值\n与批量整理的筛选署名共用同一配置", self))
        row = QHBoxLayout()
        row.setSpacing(UI_V2["space"]["xs"])
        self.sign_edit = LineEdit(self)
        self.sign_edit.setPlaceholderText("如：沈喆")
        self.sign_edit.setFixedWidth(int(UI_V2["size"]["resolver"]))  # 220（4 倍数）
        self.sign_edit.setFixedHeight(int(UI_V2["size"]["control"]))
        row.addWidget(self.sign_edit)
        self._btn_save = PushButton(FluentIcon.SAVE, "保存", self)
        self._btn_save.setToolTip("保存默认署名")
        self._btn_save.setFixedHeight(int(UI_V2["size"]["control"]))
        self._btn_save.clicked.connect(self._on_save)
        row.addWidget(self._btn_save)
        row.addStretch(1)
        vbox.addLayout(row)

    def load(self):
        self.sign_edit.setText(
            str(_load_settings().get("newlog_target_name", "") or ""))

    def _on_save(self):
        ok = _save_settings({"newlog_target_name": self.sign_edit.text().strip()})
        if ok is False:
            show_info_bar("写入磁盘失败：请检查配置目录权限或只读属性，本次修改重启后会丢失",
                          "error", title="保存失败", parent=self, duration=6000)
            return
        show_info_bar("默认署名已保存，填写录入页将自动预填",
                      "success", title="默认署名", parent=self, duration=3000)


class AutoRefreshCard(CardWidget):
    """自动刷新卡片：开关 + 间隔下拉，写 ledger_db 配置并发 changed 信号。"""

    changed = Signal()
    _INTERVALS = (("15 秒", 15), ("30 秒", 30),
                  ("1 分钟", 60), ("5 分钟", 300))

    def __init__(self, parent=None):
        super().__init__(parent)
        vbox = _card_vbox(self)
        vbox.addWidget(BodyLabel("自动刷新", self))
        vbox.addWidget(CaptionLabel("数据变化时自动刷新，不打断当前浏览", self))
        row_sw, self.sw_enabled = _switch_row(
            self, "自动刷新记录", ledger_db.auto_refresh_enabled(), self._on_toggle)
        vbox.addLayout(row_sw)

        row_iv = QHBoxLayout()
        row_iv.setSpacing(UI_V2["space"]["xs"])
        row_iv.addWidget(BodyLabel("刷新间隔", self), 1)
        self.combo_interval = ComboBox(self)
        self.combo_interval.setFixedHeight(int(UI_V2["size"]["control"]))
        for label, _v in self._INTERVALS:
            self.combo_interval.addItem(label)
        self.combo_interval.setCurrentIndex(self._interval_index())
        self.combo_interval.setFixedWidth(int(UI_V2["size"]["field_narrow"]))
        self.combo_interval.currentIndexChanged.connect(self._on_interval)
        row_iv.addWidget(self.combo_interval)
        vbox.addLayout(row_iv)

    def _interval_index(self) -> int:
        cur = ledger_db.auto_refresh_interval()
        return next((i for i, (_l, v) in enumerate(self._INTERVALS) if v == cur), 1)

    def load(self):
        _set_switch_blocked(self.sw_enabled, ledger_db.auto_refresh_enabled())
        self.combo_interval.blockSignals(True)
        self.combo_interval.setCurrentIndex(self._interval_index())
        self.combo_interval.blockSignals(False)

    def _on_toggle(self, checked):
        ledger_db.set_auto_refresh(bool(checked))
        self.changed.emit()

    def _on_interval(self, index):
        if 0 <= index < len(self._INTERVALS):
            ledger_db.set_auto_refresh_interval(self._INTERVALS[index][1])
            self.changed.emit()


class SettingsPage(QWidget):
    """历史独立窗口设置页（导出类保留兼容）：默认署名、自动刷新、性能开关与数据库卡片。"""

    table_smooth_changed = Signal(bool)
    auto_refresh_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        content = QWidget(self)
        cl = QVBoxLayout(content)
        s = UI_V2["space"]
        cl.setContentsMargins(s["lg"], s["md"], s["lg"], s["md"])
        cl.setSpacing(s["sm"])

        self.signer_card = SignerSettingsCard(content)
        self.signer_card.load()
        cl.addWidget(self.signer_card)

        self.auto_refresh_card = AutoRefreshCard(content)
        self.auto_refresh_card.changed.connect(self.auto_refresh_changed.emit)
        cl.addWidget(self.auto_refresh_card)

        self._perf_card = self._make_perf_card(content)
        cl.addWidget(self._perf_card)

        self.mysql_card = MysqlSyncCard(content, sync_scope="run_video")
        self.mysql_card.load()
        cl.addWidget(self.mysql_card)
        cl.addStretch(1)

        scroll = ScrollArea(self)
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        root.addWidget(scroll)

    def showEvent(self, event):
        super().showEvent(event)
        self.signer_card.load()
        self.mysql_card.load()
        self.auto_refresh_card.load()
        _set_switch_blocked(self.sw_table_smooth, get_table_smooth("video"))
        _set_switch_blocked(self.sw_animation, get_animation("video"))

    def _make_perf_card(self, parent):
        card = CardWidget(parent)
        vbox = _card_vbox(card)
        vbox.addWidget(BodyLabel("性能", card))
        vbox.addWidget(CaptionLabel("仅影响跑视频面板的菜单动画与记录列表滚动表现", card))
        row_ani, self.sw_animation = _switch_row(
            card, "菜单弹出动画", get_animation("video"),
            self._on_animation_toggled, "关闭后菜单直接弹出无过渡")
        vbox.addLayout(row_ani)
        row_sm, self.sw_table_smooth = _switch_row(
            card, "表格平滑滚动", get_table_smooth("video"),
            self._on_table_smooth_toggled, "关闭后原生滚动更快")
        vbox.addLayout(row_sm)
        return card

    def _on_animation_toggled(self, checked):
        set_animation("video", checked)

    def _on_table_smooth_toggled(self, checked):
        set_table_smooth("video", checked)
        self.table_smooth_changed.emit(checked)
