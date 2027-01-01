# -*- coding: utf-8 -*-
"""主题深浅切换的原子性与性能路径回归（离屏，纯内存宿主，不碰 config/database）。

锁定的不变量：
1. 普通宿主同步下发全部控件，主窗口的隐藏模块最迟在显示时完成，不残留 dirty-qss；
2. StyleSheetCompose 保持扁平，不再随切换次数嵌套膨胀；
3. 已经处于目标状态时重复 _apply_theme 不产生新的 setStyleSheet 写入；
4. 背景色过渡动画不在目标呈现后继续跑 120ms 中间色；
5. 强调色修改只走一次 _apply_theme 且 QSS 内的青色锚点替换为新强调色；
6. 设置行的 _IconLabel 监听 themeChanged 即时换明暗图标，不必等下次 showEvent。
"""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QAbstractAnimation
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QLabel, QStackedWidget, QWidget, QVBoxLayout

from qfluentwidgets import (FluentWindow, FluentIcon, Theme, qconfig, setTheme,
                            ComboBox, TitleLabel, CaptionLabel, PushButton,
                            LineEdit)
from qfluentwidgets.common.style_sheet import styleSheetManager, StyleSheetCompose, CustomStyleSheet

from core.design_tokens import ui_color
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


def test_log_preview_and_output_follow_theme_without_losing_text(clean_qconfig, qapp):
    from main_window.tool_hub import SingleVideoWork
    from windows.tools.video_enhance_hub import _ImagePane

    # 工具页常在主题已经生效后才创建，首次显示前就要用对颜色。
    setTheme(Theme.LIGHT, save=False)
    page = SingleVideoWork(SimpleNamespace(_load_settings=dict))
    pane = _ImagePane("预览", page)
    page.append_line("frame=120")
    try:
        for theme in (Theme.LIGHT, Theme.DARK, Theme.LIGHT):
            if qconfig.theme != theme:
                qconfig.set(qconfig.themeMode, theme, save=False)
                qss_runtime.apply_stylesheet_once(theme)

            # 直接检查 Qt 解析后的配色，避免样式表里有规则却被覆盖。
            dark = theme == Theme.DARK
            background = QColor(ui_color("control", dark))
            for view in (page.log_preview, page.log_view):
                view.ensurePolished()
                assert view.isReadOnly()
                assert view.palette().base().color() == background
                assert view.palette().text().color() == QColor(ui_color("body", dark))
                assert view.palette().placeholderText().color() == QColor(ui_color("secondary", dark))
            pane.view.ensurePolished()
            assert pane.view.palette().window().color() == background
            assert page.log_view.toPlainText() == "frame=120"
            assert page.log_preview.placeholderText()

        # 将分隔条拖到底，输出框仍须完整落在卡片里。
        splitter = page.splitter
        splitter.resize(splitter.minimumSizeHint())
        splitter.setSizes([splitter.height(), 0])
        card = page.log_view.parentWidget()
        card.layout().activate()
        assert card.contentsRect().contains(page.log_view.geometry())
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_live_theme_keeps_record_selection_and_recolors_controls(clean_qconfig, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListWidget, QTableWidget, QTableWidgetItem
    from core.design_tokens import ROW_HIGHLIGHT, text_color
    from core.theme_qss import bind_table_theme, highlight_cell, set_cell_tone
    from windows.hub_widgets import style_batch_bar, style_candidate_list
    from windows.run_video.records.view_parts import RecordsStatePanel

    setTheme(Theme.DARK, save=False)
    panel = RecordsStatePanel()
    candidates = QListWidget(panel)
    style_candidate_list(candidates)
    bar = QWidget(panel)
    bar.setObjectName("batchBar")
    style_batch_bar(bar)

    # 高亮行排序后移到另一行，切换主题不能重建表格或发出业务编辑信号。
    table = QTableWidget(2, 1, panel)
    bind_table_theme(table)
    marked = QTableWidgetItem("B")
    marked.setCheckState(Qt.CheckState.Checked)
    highlight_cell(marked)
    set_cell_tone(marked, "danger")
    table.setItem(0, 0, marked)
    table.setItem(1, 0, QTableWidgetItem("A"))
    table.sortItems(0, Qt.SortOrder.AscendingOrder)
    table.setCurrentItem(marked)
    changes = []
    table.itemChanged.connect(changes.append)
    try:
        for theme in (Theme.DARK, Theme.LIGHT, Theme.DARK):
            qconfig.set(qconfig.themeMode, theme, save=False)
            qss_runtime.apply_stylesheet_once(theme)
            dark = theme == Theme.DARK
            panel.ensurePolished()
            qapp.processEvents()
            assert panel.palette().window().color() == QColor(ui_color("card", dark))
            assert bar.palette().window().color() == QColor(ui_color("control", dark))
            assert candidates.palette().base().color() == QColor(ui_color("control", dark))
            assert table.currentItem() is marked and marked.row() == 1
            assert marked.checkState() == Qt.CheckState.Checked
            assert marked.foreground().color() == QColor(text_color("danger", dark))
            assert marked.background().color() == QColor(*ROW_HIGHLIGHT[dark])
            assert not changes
    finally:
        panel.deleteLater()
        qapp.processEvents()


def test_camera_and_reader_theme_changes_keep_content(clean_qconfig, qapp, monkeypatch):
    from core.design_tokens import text_color
    from windows.camera.encode_page import EncodePage
    from windows.management import moyu_widgets as reader

    monkeypatch.setattr(reader, "load_moyu_state", lambda: {})
    monkeypatch.setattr(reader, "save_moyu_state", lambda *_: None)
    setTheme(Theme.LIGHT, save=False)
    page = EncodePage()
    page._set_pv_state("异常", "warning")
    book = reader.MoyuReaderWidget(page)
    book._raw_text = "第一章\n" * 100
    book._apply_font()
    # 离屏控件没有显示事件，先让文档排版生成实际滚动范围。
    book._browser.document().setTextWidth(book._browser.viewport().width())
    cursor = book._browser.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(3, cursor.MoveMode.KeepAnchor)
    book._browser.setTextCursor(cursor)
    book._browser.verticalScrollBar().setValue(200)
    try:
        for theme in (Theme.LIGHT, Theme.DARK, Theme.LIGHT):
            qconfig.set(qconfig.themeMode, theme, save=False)
            qss_runtime.apply_stylesheet_once(theme)
            dark = theme == Theme.DARK
            page.ensurePolished()
            qapp.processEvents()
            assert page._lb_pv_info.palette().windowText().color() == QColor(ui_color("body", dark))
            assert text_color("warning", dark) in page._lb_pv_info.text()
            assert book._browser.textCursor().selectedText() == "第一章"
            assert book._browser.verticalScrollBar().value() == 200
            palette = reader._reader_palette(False, dark)
            assert book._browser.palette().base().color() == QColor(palette["bg"])

        # 用户主动选了纸张配色后，系统主题不再影响正文。
        book._chk_paper.setChecked(True)
        paper = book._browser.palette().base().color()
        assert paper == QColor(reader._reader_palette(True, False)["bg"])
        setTheme(Theme.DARK, save=False)
        assert book._browser.palette().base().color() == paper
    finally:
        page.deleteLater()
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


@pytest.fixture
def paged_host(clean_qconfig, qapp):
    """主窗口先挂业务样式，再按需加入模块。"""
    if not hasattr(QStackedWidget, "widgetAdded"):
        pytest.skip("当前 Qt 走整栈刷新")
    setTheme(Theme.LIGHT, save=False)
    host = _Host()
    host.homeInterface = host.hidden_page
    host._settings["theme_mode"] = "light"
    host._apply_theme()
    host.show()
    qapp.processEvents()
    try:
        yield host
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_appearance_preview_follows_change_and_reset_immediately(paged_host, monkeypatch, mode):
    from core.theme_policy import DEFAULT_THEME_COLOR
    from main_window.hub_pages import SettingsHubPage
    from main_window.ui import settings_dialogs

    # 只构建外观分组，按钮沿用真实的保存和换色流程。
    host = paged_host
    host._settings.update(theme_mode=mode, font_size=11)
    host._apply_theme()
    host._act_theme_auto = host._act_theme_light = host._act_theme_dark = None
    host._set_font_size_inline = lambda value: None
    host._on_theme_color = lambda: settings_dialogs.theme_color(host)
    host._on_theme_color_reset = lambda: settings_dialogs.theme_color_reset(host)
    page = SimpleNamespace(_win=host)
    group = SettingsHubPage._group_appearance(page, host.visible_page)
    host.visible_page.layout().addWidget(group)
    QStackedWidget.setCurrentWidget(host.stackedWidget.view, host.visible_page)
    buttons = {btn.text(): btn for btn in group.findChildren(PushButton)}
    chip = page._color_chip
    chip.ensurePolished()
    assert chip.palette().window().color() == QColor(DEFAULT_THEME_COLOR)

    # 按钮回调返回时就检查色块，不能依赖下一轮事件循环或重新显示页面。
    dialog = SimpleNamespace(color=QColor("#186746"), exec=lambda: True)
    monkeypatch.setattr(settings_dialogs, "ColorDialog", lambda *args: dialog)
    buttons["更改…"].click()
    assert chip.palette().window().color() == dialog.color

    # 取消选择应保留上次确认的颜色，还原默认则立即回到配置默认值。
    confirmed = dialog.color
    dialog.color = QColor(DEFAULT_THEME_COLOR)
    dialog.exec = lambda: False
    buttons["更改…"].click()
    assert chip.palette().window().color() == confirmed
    buttons["还原默认"].click()
    assert chip.palette().window().color() == QColor(DEFAULT_THEME_COLOR)


def _module(host):
    # 模块内再嵌套一个独立页签，模拟跨模块跳转。
    root = QWidget()
    root.setObjectName("module")
    host.addSubInterface(root, FluentIcon.LIBRARY, "模块")
    stack = QStackedWidget(root)
    QVBoxLayout(root).addWidget(stack)
    for _ in range(2):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(TitleLabel("标题", page))
        layout.addWidget(QLabel("原生标签", page))
        stack.addWidget(page)
    return root, stack


def test_hidden_hub_and_tab_flush_before_first_paint(paged_host):
    host = paged_host
    root, stack = _module(host)
    first, second = (stack.widget(i).layout().itemAt(0).widget() for i in range(2))
    native = stack.widget(0).layout().itemAt(1).widget()
    native.ensurePolished()
    light_color = native.palette().windowText().color()
    original = host.stackedWidget.styleSheet(), root.styleSheet()
    host._settings["theme_mode"] = "dark"
    host._apply_theme()

    # 容器保持原来的样式表，工作台和当前页同步更新。隐藏页不借 Paint 补刷。
    assert (host.stackedWidget.styleSheet(), root.styleSheet()) == original
    assert "color: white" in host.hidden_label.styleSheet()
    assert "color: white" in host.title.styleSheet()
    assert "color: black" in first.styleSheet()
    assert not first.property("dirty-qss")
    QStackedWidget.setCurrentWidget(host.stackedWidget.view, root)
    assert "color: white" in first.styleSheet()
    assert native.palette().windowText().color() != light_color
    assert "color: black" in second.styleSheet()
    stack.setCurrentIndex(1)
    assert "color: white" in second.styleSheet()


def test_hidden_home_keeps_toolbar_height(paged_host):
    from core.design_tokens import UI_V2

    host = paged_host
    host.ui.start = PushButton("播放", host.homeInterface)
    host.homeInterface.layout().addWidget(host.ui.start)
    host._enforce_toolbar_button_height = lambda: qss_runtime.enforce_toolbar_button_height(host.ui)
    host._settings["theme_mode"] = "dark"
    host._apply_theme()
    pages = host._page_styles
    assert host.homeInterface not in pages.pending
    while pages.pending:
        pages._drain()
    QStackedWidget.setCurrentWidget(host.stackedWidget.view, host.homeInterface)
    assert host.ui.start.height() == UI_V2["size"]["control"]


def test_interrupted_theme_discards_queued_styles(paged_host):
    host = paged_host
    root, stack = _module(host)
    pages = host._page_styles
    first, second = (stack.widget(i).layout().itemAt(0).widget() for i in range(2))
    host._settings["theme_mode"] = "dark"
    host._apply_theme()
    assert pages.timer.isActive()
    host._settings["theme_mode"] = "light"
    host._apply_theme()
    while pages.pending:
        pages._drain()
    assert not pages.timer.isActive()
    assert "color: black" in first.styleSheet() and "color: black" in second.styleSheet()

    # 等待期间页面自行更新样式，旧任务不能覆盖应用侧的新规则。
    host._settings.update(theme_mode="dark", theme_color="#ff5500")
    host._apply_theme()
    updated = "QLabel { color: green; }"
    second.setStyleSheet(updated)
    while pages.pending:
        pages._drain()
    assert second.styleSheet() == updated
    assert "color: white" in first.styleSheet()
    assert "#ff5500" in root.styleSheet().lower()
