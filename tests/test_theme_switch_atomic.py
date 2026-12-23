# -*- coding: utf-8 -*-
"""主题深浅切换的原子性与性能路径回归（离屏，纯内存宿主，不碰 config/database）。

锁定的不变量：
1. 切换完成后所有注册控件（含不可见页）立即持有目标主题 QSS，不残留 dirty-qss；
2. StyleSheetCompose 保持扁平，不再随切换次数嵌套膨胀；
3. 已经处于目标状态时重复 _apply_theme 不产生新的 setStyleSheet 写入；
4. 背景色过渡动画不在目标呈现后继续跑 120ms 中间色；
5. 强调色修改只走一次 _apply_theme 且 QSS 内的青色锚点替换为新强调色；
6. 设置行的 _IconLabel 监听 themeChanged 即时换明暗图标，不必等下次 showEvent。
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QAbstractAnimation
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout

from qfluentwidgets import (FluentWindow, FluentIcon, Theme, qconfig, setTheme,
                            ComboBox, TitleLabel, CaptionLabel, PushButton,
                            LineEdit)
from qfluentwidgets.common.style_sheet import styleSheetManager, StyleSheetCompose, CustomStyleSheet

from main_window.ui import appearance, qss_runtime
from main_window.ui.settings_dialogs import apply_theme_color_set
from main_window.setting_cards import SettingRow, _IconLabel


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def clean_qconfig(qapp):
    """快照并恢复 qconfig 全局主题/强调色，避免用例间污染。"""
    orig_mode = qconfig.themeMode.value
    orig_theme = qconfig.theme
    orig_color = QColor(qconfig.get(qconfig.themeColor))
    yield
    # 恢复配置枚举（不调用 updateStyleSheet 全量重刷，避免把测试残留算进下一次）
    qconfig.themeMode.value = orig_mode
    qconfig._theme = orig_theme
    qconfig.themeColor.value = orig_color
    for w in list(styleSheetManager.widgets):
        try:
            w.setProperty("dirty-qss", False)
        except RuntimeError:
            pass


class _Host(FluentWindow):
    """模拟 MainWindow 的最小外观宿主：配置只存内存 dict。"""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("AtomicThemeTestHost")
        self.resize(900, 700)
        self._settings = {
            "theme_mode": "dark", "theme_color": "#00BCD4",
            "font_family": "", "font_size": None, "classic_layout": True,
        }
        self._theme_color = "#00BCD4"
        self.ui = type("UI", (), {})()

        # 隐藏页（后加、切走后保持不可见，检验隐藏控件也立即换肤）
        self.hidden_page = QWidget()
        self.hidden_page.setObjectName("hidden_page")
        hl = QVBoxLayout(self.hidden_page)
        self.hidden_combo = ComboBox(self.hidden_page)
        self.hidden_combo.addItem("深色")
        self.hidden_label = TitleLabel("隐藏页标题", self.hidden_page)
        hl.addWidget(self.hidden_combo)
        hl.addWidget(self.hidden_label)
        self.addSubInterface(self.hidden_page, FluentIcon.HOME, "隐藏页")

        # 当前可见的外观页
        self.visible_page = QWidget()
        self.visible_page.setObjectName("visible_page")
        vl = QVBoxLayout(self.visible_page)
        self.title = TitleLabel("设置", self.visible_page)
        self.caption = CaptionLabel("副标题", self.visible_page)
        self.caption.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
        self.card = SettingRow(FluentIcon.SYNC, "主题模式", "切换浅色、深色",
                               ComboBox(self.visible_page))
        self.line_edit = LineEdit(self.visible_page)
        self.btn = PushButton("更改…", self.visible_page)
        vl.addWidget(self.title)
        vl.addWidget(self.caption)
        vl.addWidget(self.card)
        vl.addWidget(self.line_edit)
        vl.addWidget(self.btn)
        self.addSubInterface(self.visible_page, FluentIcon.SETTING, "外观")
        self.stackedWidget.setCurrentWidget(self.visible_page)
        # 再切回 visible_page，保证 hidden_page.visibleRegion 为空
        self.stackedWidget.setCurrentWidget(self.visible_page)

    def _load_settings(self):
        return self._settings

    def _save_settings(self, d):
        self._settings.update(d)

    def _get_theme_mode(self, s):
        return s.get("theme_mode", "auto")

    @staticmethod
    def _parse_theme_color(s):
        return s.get("theme_color", "#00BCD4")

    def _effective_is_dark(self, s):
        m = s.get("theme_mode", "auto")
        if m == "dark":
            return True
        if m == "light":
            return False
        return False

    def _apply_business_qss(self):
        return qss_runtime.apply_business_qss(self)

    def _reset_qss_compose_trees(self):
        return qss_runtime.reset_qss_compose_trees()

    def _enforce_toolbar_radio_height(self):
        pass

    def _enforce_toolbar_button_height(self):
        pass

    def _apply_global_font(self):
        return appearance.apply_global_font(self)

    def _apply_theme(self):
        return appearance.apply_theme(self)

    def _append_log(self, msg):
        pass

    def _show_info_bar(self, msg, kind="info"):
        pass


def _iter_tree_sources(widget):
    if isinstance(widget, StyleSheetCompose):
        for s in widget.sources:
            yield from _iter_tree_sources(s)
    else:
        yield widget


def _assert_tree_flat_and_consistent(theme):
    dark = (theme == Theme.DARK)
    for w, src in list(styleSheetManager.widgets.items()):
        assert isinstance(src, StyleSheetCompose)
        for s in src.sources:
            assert not isinstance(s, StyleSheetCompose), "Compose 仍存在嵌套"
        assert not w.property("dirty-qss"), f"{w} 残留 dirty-qss"
        ss = w.styleSheet()
        if "FluentLabelBase" in ss and "color: white" in ss:
            assert dark, "浅色目标下仍有白色 label QSS"


def test_switch_dark_light_is_immediate_flat_and_idempotent(clean_qconfig, qapp):
    setTheme(Theme.DARK, save=False)
    host = _Host()
    host.show()
    for _ in range(8):
        qapp.processEvents()

    try:
        host._apply_theme()
        for _ in range(5):
            qapp.processEvents()
        _assert_tree_flat_and_consistent(Theme.DARK)

        # 1. 切到浅色
        host._settings["theme_mode"] = "light"
        host._apply_theme()
        assert qconfig.theme == Theme.LIGHT
        assert qconfig.themeMode.value == Theme.LIGHT
        # 不做 processEvents 也必须已经就位（可见 + 隐藏控件同批下发）
        _assert_tree_flat_and_consistent(Theme.LIGHT)
        assert "color: black" in host.hidden_label.styleSheet()
        assert "background-color: rgba(255, 255, 255, 0.7)" in host.hidden_combo.styleSheet()
        # 背景过渡动画不得处于 Running 状态
        assert host.card.backgroundColorAni.state() == QAbstractAnimation.Stopped

        # 2. 幂等：已是浅色再 apply_theme，setStyleSheet 写入次数应为 0
        writes = []
        orig_set = QWidget.setStyleSheet
        counted_widgets = set(styleSheetManager.widgets)

        def counting_set(self, text):
            if self in counted_widgets:
                writes.append(self)
            return orig_set(self, text)

        monkeypatch_context = pytest.MonkeyPatch()
        monkeypatch_context.setattr(QWidget, "setStyleSheet", counting_set)
        try:
            host._apply_theme()
        finally:
            monkeypatch_context.undo()
        assert writes == [], f"幂等切换仍产生了 {len(writes)} 次 setStyleSheet 写入"

        # 3. 切回深色同样立即就位
        host._settings["theme_mode"] = "dark"
        host._apply_theme()
        assert qconfig.theme == Theme.DARK
        _assert_tree_flat_and_consistent(Theme.DARK)
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_on_theme_selected_persists_mode_and_stops_polling(clean_qconfig, qapp):
    from main_window.ui import appearance as ap
    setTheme(Theme.LIGHT, save=False)
    host = _Host()
    host._settings["theme_mode"] = "light"
    host._init_theme_called = 0
    orig_apply = host._apply_theme
    host._apply_theme = lambda: (setattr(host, "_init_theme_called", host._init_theme_called + 1), orig_apply())[1]
    polled = []
    host._sync_theme_polling = lambda: polled.append(1)
    host._append_log = lambda msg: None
    dark_act = object()
    host._act_theme_dark = dark_act
    host._act_theme_light = object()
    try:
        ap.on_theme_selected(host, dark_act)
        assert host._settings["theme_mode"] == "dark"
        assert host._init_theme_called == 1
        assert polled == [1]
        assert qconfig.theme == Theme.DARK
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_accent_color_set_updates_custom_business_qss_once(clean_qconfig, qapp):
    setTheme(Theme.DARK, save=False)
    host = _Host()
    host.show()
    try:
        host._apply_theme()
        # 业务 QSS 内含 #00BCD4 锚点（substitute_accent 替换为当前主题色）
        qss_runtime.load_qss("light")
        apply_theme_color_set(host, "#ff5500")
        assert str(qconfig.get(qconfig.themeColor).name()).lower() == "#ff5500"
        # 强调色锚点已写进 stackedWidget 的 lightCustomQss / darkCustomQss
        lq = host.stackedWidget.property(CustomStyleSheet.LIGHT_QSS_KEY) or ""
        dq = host.stackedWidget.property(CustomStyleSheet.DARK_QSS_KEY) or ""
        assert "#ff5500" in lq.lower()
        assert "#ff5500" in dq.lower()
        assert host._settings["theme_color"] == "#ff5500"
        # 主题模式偏好不受改强调色影响
        assert host._settings["theme_mode"] == "dark"
        assert qconfig.theme == Theme.DARK
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_icon_label_repaints_on_theme_changed_without_show(clean_qconfig, qapp):
    setTheme(Theme.DARK, save=False)
    icon_label = _IconLabel(FluentIcon.HOME)
    try:
        icon_label.show()
        qapp.processEvents()
        dark_img = icon_label._label.pixmap().toImage()
        setTheme(Theme.LIGHT, save=False)  # 发 themeChanged，不触发 hide/show
        qapp.processEvents()
        light_img = icon_label._label.pixmap().toImage()
        assert not dark_img.isNull() and not light_img.isNull()
        assert dark_img != light_img, "themeChanged 后图标明暗 pixmap 未更新"
    finally:
        icon_label.close()
        icon_label.deleteLater()
