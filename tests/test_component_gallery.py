# -*- coding: utf-8 -*-
"""一级页面「组件画廊」
覆盖：一级导航注册与同级相邻、ManagementHub / ManagementPanelWindow 旧入口移除、
弹窗 nav_icons 一致性与默认启动页入口、目录元数据与文案契约、搜索与类别过滤、
图标墙过滤复制、内存态设置卡零写盘、自定义控件与操作列链接真实鼠标点击、令牌自检。
"""
import os
import shutil
import sqlite3
import types

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(app, ms=80):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    app.processEvents()


def _theme_snapshot():
    from PySide6.QtGui import QColor
    from qfluentwidgets import qconfig
    return (qconfig.get(qconfig.themeMode), QColor(qconfig.get(qconfig.themeColor)))


def _restore_theme(snap):
    from qfluentwidgets import setTheme, setThemeColor
    setTheme(snap[0], save=False)
    setThemeColor(snap[1], save=False, lazy=False)


def _copy_sqlite(src, dst):
    shutil.copyfile(src, dst)
    wal_src = src + "-wal"
    if os.path.exists(wal_src) and os.path.getsize(wal_src) > 0:
        shutil.copyfile(wal_src, dst + "-wal")
    d = sqlite3.connect(dst)
    try:
        d.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        d.commit()
    finally:
        d.close()


@pytest.fixture(scope="module")
def isolated_main_window(qapp, tmp_path_factory):
    """隔离 MainWindow：先确保 QApplication 存在，配置、镜像与 SQLite 全部指向临时目录。"""
    import sys
    from core import app_paths, app_settings
    from database import backend, table_db

    app = QApplication.instance() or QApplication(sys.argv[:1])
    tmp = str(tmp_path_factory.mktemp("gallery_main_iso"))
    os.makedirs(os.path.join(tmp, "config"), exist_ok=True)
    for f in os.listdir(os.path.join(ROOT, "config")):
        if f.endswith(".json"):
            shutil.copy2(os.path.join(ROOT, "config", f),
                         os.path.join(tmp, "config", f))
    _copy_sqlite(os.path.join(ROOT, "database", "tables.db"),
                 os.path.join(tmp, "tables.db"))

    orig_app_dir = app_paths.get_app_dir
    orig_db_path = table_db.DB_PATH
    orig_mysql_flag = backend.is_mysql_test_mode
    cache_backup = dict(app_settings._cache)
    theme_snap = _theme_snapshot()

    app_paths.get_app_dir = lambda: tmp
    table_db.DB_PATH = os.path.join(tmp, "tables.db")
    backend.is_mysql_test_mode = lambda: False
    app_settings._cache.clear()
    app_settings.set("startup_default_page", "homeInterface")

    from main_window import MainWindow
    w = MainWindow()
    w.resize(1500, 900)
    w.show()
    app = QApplication.instance()
    for _ in range(8):
        app.processEvents()
    _pump(app, 120)
    if w.stackedWidget.currentWidget() is not w.homeInterface:
        w.switchTo(w.homeInterface)
        _pump(app, 120)

    try:
        yield w
    finally:
        stop = getattr(w, "_hub_warmup_stop", None)
        if stop is not None:
            stop.set()
        try:
            from core.frps_admin import get_frps_client
            get_frps_client().stop()
        except Exception:
            pass
        for hub in list(getattr(w, "_hub_built", {}).values()):
            if hub is not None:
                try:
                    hub.detach_workers()
                except Exception:
                    pass
        from PySide6.QtCore import QThread
        for t in w.findChildren(QThread):
            t.requestInterruption()
        for t in w.findChildren(QThread):
            t.wait(1200)
        try:
            w.close()
            app.processEvents()
            w.deleteLater()
            app.processEvents()
        except Exception:
            pass
        app_paths.get_app_dir = orig_app_dir
        table_db.DB_PATH = orig_db_path
        backend.is_mysql_test_mode = orig_mysql_flag
        app_settings._cache.clear()
        app_settings._cache.update(cache_backup)
        _restore_theme(theme_snap)
        app.processEvents()


# ==================== 一级导航、入口与旧页清理 ====================

def test_gallery_top_level_sibling_and_lazy_open(isolated_main_window):
    from windows.component_gallery import ComponentGalleryHub

    w = isolated_main_window
    app = QApplication.instance()
    items = w.navigationInterface.panel.items
    assert "managementHub" in items and "componentGalleryHub" in items
    keys = list(items.keys())
    assert keys.index("componentGalleryHub") == keys.index("managementHub") + 1
    assert w.navigationInterface.widget("managementHub").text() == "运维管理"
    assert w.navigationInterface.widget("componentGalleryHub").text() == "组件画廊"

    top_nav = w.navigationInterface.panel.topLayout
    top_widgets = [top_nav.itemAt(i).widget() for i in range(top_nav.count())
                   if top_nav.itemAt(i).widget() is not None]
    assert items["managementHub"].widget in top_widgets
    assert items["componentGalleryHub"].widget in top_widgets

    w.navigationInterface.widget("componentGalleryHub").click()
    _pump(app, 320)
    container = w._hub_containers["componentGalleryHub"]
    assert w.stackedWidget.currentWidget() is container
    assert isinstance(w.component_gallery_hub, ComponentGalleryHub)
    hub = w.component_gallery_hub
    assert hub.objectName() == "componentGalleryHub"
    # 首次进入只构建当前显示的「样式与令牌」页签，其余三个页签保持未装配
    assert hub.tokens_page.built is True
    assert hub.icon_page.built is False
    assert hub.qfw_page.built is False
    assert hub.custom_page.built is False


def test_management_hub_drops_test_page_and_keeps_business(isolated_main_window):
    w = isolated_main_window
    hub = w.management_hub
    labels = [t for _p, t, _ic in hub._page_meta]
    assert labels == ["球桌管理", "球房管理", "安装清单", "设备状态", "设备健康度", "小游戏"]
    assert "组件测试" not in labels
    assert not hasattr(hub, "test_page")
    assert [p.objectName() for p in hub.pages()] == [
        "tablePage", "roomPage", "installPage", "devicePage", "healthPage", "gamePage"]
    # 跨页联动访问器不受影响
    assert w.table_page is hub.table_page
    assert w.device_page is hub.device_page
    assert w.health_page is hub.health_page

    # 旧独立 FluentWindow 源码也不再挂 TestPage / 组件测试
    src = open(os.path.join(ROOT, "windows", "management", "window.py"),
               encoding="utf-8").read()
    assert "TestPage" not in src and "组件测试" not in src and "test_page" not in src


def test_management_panel_window_ast_nav_without_test_page():
    # 用 AST 校验旧独立窗口的导航注册，避免在单测里另起一套带常驻定时器的 FluentWindow
    import ast
    path = os.path.join(ROOT, "windows", "management", "window.py")
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())

    registered = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "addSubInterface" and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Attribute):
                registered.append(arg.attr)

    assert set(registered) == {"table_page", "room_page", "install_page", "device_page",
                               "health_page", "settings_page", "game_page"}
    assert "test_page" not in registered


def test_gallery_popout_nav_icons_match_and_reuse(isolated_main_window):
    w = isolated_main_window
    app = QApplication.instance()
    hub = w.component_gallery_hub
    pop = w.open_hub_popout(hub)
    assert pop is not None
    try:
        assert pop.windowTitle() == "组件画廊"
        # nav_icons 键集覆盖全部子页时弹窗走左侧子导航形态
        assert pop.stackedWidget.count() == 4
        texts = {it.widget.text() for it in pop.navigationInterface.panel.items.values()}
        assert texts == {"样式与令牌", "图标库", "qfw 组件", "自定义控件"}
        assert w.open_hub_popout(hub) is pop
    finally:
        pop.close()
        pop.deleteLater()
        app.processEvents()


def test_startup_default_page_supports_gallery(isolated_main_window):
    from qfluentwidgets import ComboBox
    from main_window.hub_pages import SettingsHubPage

    w = isolated_main_window
    app = QApplication.instance()
    old_val = w._load_settings().get("startup_default_page", "homeInterface")

    host_w = QWidget()
    try:
        fake_self = types.SimpleNamespace(_win=w)
        grp = SettingsHubPage._group_startup(fake_self, host_w)
        cb = grp.findChild(ComboBox)
        assert cb is not None
        data = [cb.itemData(i) for i in range(cb.count())]
        labels = [cb.itemText(i) for i in range(cb.count())]
        assert "componentGalleryHub" in data
        assert "组件画廊" in labels
        grp.deleteLater()

        w._settings_cache["startup_default_page"] = "componentGalleryHub"
        w._apply_startup_default_page()
        _pump(app, 260)
        assert w.stackedWidget.currentWidget() is w._hub_containers["componentGalleryHub"]
    finally:
        w._settings_cache["startup_default_page"] = old_val
        host_w.close()
        host_w.deleteLater()
        app.processEvents()


def test_programmatic_entry_open_component_gallery(isolated_main_window):
    from main_window.ui.navigation import open_component_gallery, NavigationMixin

    w = isolated_main_window
    hub = w.component_gallery_hub
    called = []
    host = types.SimpleNamespace(
        component_gallery_hub=hub,
        switchTo=lambda target: called.append(target))
    open_component_gallery(host)
    assert called == [hub]
    NavigationMixin._on_open_component_gallery(host)
    assert called == [hub, hub]


# ==================== 画廊内容、过滤与交互契约 ====================

def test_catalog_contracts_and_text_rules(qapp):
    from windows.component_gallery.qfw_catalog import build_qfw_groups
    from windows.component_gallery.custom_catalog import build_custom_groups

    q_groups = build_qfw_groups()
    c_groups = build_custom_groups()
    assert len(q_groups) == 13
    q_count = sum(len(g["entries"]) for g in q_groups)
    c_count = sum(len(g["entries"]) for g in c_groups)
    assert q_count >= 115 and c_count >= 25

    for g in q_groups + c_groups:
        assert g["title"] and g["key"]
        for bad in ("·", "•", "——"):
            assert bad not in g["title"] and bad not in g.get("desc", "")
        for spec in g["entries"]:
            assert spec["name"] and spec["source"]
            assert 8 <= len(spec["desc"]) <= 44, (spec["name"], len(spec["desc"]))
            assert callable(spec["factory"])
            for bad in ("·", "•", "——"):
                assert bad not in spec["desc"] and bad not in spec["name"]

    q_specs = {s["name"]: s for g in q_groups for s in g["entries"]}
    assert not q_specs["PushButton"]["show_desc"]
    assert q_specs["MessageBoxBase"]["show_desc"]

    custom_names = {s["name"] for g in c_groups for s in g["entries"]}
    for required in ("FittedSpinBox", "FittedDoubleSpinBox", "SettingRow",
                     "SettingGroup", "YesNoSegment", "TagPill", "RateRing",
                     "LeanTableDelegate", "install_ops_links", "TableSkeleton", "RecordTable", "metric_labels",
                     "TaskFeedback", "FlowToolbarScrollArea", "PivotPage"):
        assert required in custom_names, required


def test_catalog_search_category_and_empty_state(qapp):
    from windows.component_gallery.cards import CatalogTab
    from windows.component_gallery.custom_catalog import build_custom_groups

    tab = CatalogTab(build_custom_groups())
    try:
        total = len(tab.cards)
        assert tab._refilter() == total
        assert tab.count_label.text() == f"共 {total} 项组件"

        n = tab.set_filter("TableSkeleton")
        assert n == 1
        visible_cards = [c for c in tab.cards if not c.isHidden()]
        assert [c.entry_name for c in visible_cards] == ["TableSkeleton"]

        n_cat = tab.set_filter("", category="c_input")
        assert n_cat == 5
        shown_groups = [s for s in tab._sections if not s["widget"].isHidden()]
        assert len(shown_groups) == 1 and shown_groups[0]["group"]["key"] == "c_input"

        assert tab.set_filter("绝不存在的关键词xyz") == 0
        assert not tab.empty_label.isHidden()
        assert all(s["widget"].isHidden() for s in tab._sections)

        assert tab.set_filter() == total
        assert tab.empty_label.isHidden()
    finally:
        tab.close()
        tab.deleteLater()
        qapp.processEvents()


def test_gallery_previews_fit_when_hidden_tab_resizes(qapp):
    from windows.component_gallery.cards import CatalogTab
    from windows.component_gallery.qfw_catalog import build_qfw_groups

    # 日期选择器的月份列随字体变宽，图标则没有默认尺寸。两者都要在换列后完整显示。
    groups = [g for g in build_qfw_groups() if g["key"] in {"display", "datetime"}]
    tab = CatalogTab(groups)
    try:
        for width in (1300, 940, 1080):
            tab.hide()
            tab.resize(width, 600)
            tab.show()
            _pump(qapp)
            for card in tab.cards:
                assert card.parentWidget().rect().contains(card.geometry()), card.entry_name
                preview = card.preview_widget
                assert not preview.size().isEmpty(), card.entry_name
                assert preview.parentWidget().rect().contains(preview.geometry()), card.entry_name
    finally:
        tab.close()
        tab.deleteLater()
        qapp.processEvents()


def test_icon_wall_filter_and_clipboard_copy(qapp):
    from qfluentwidgets import FluentIcon
    from windows.component_gallery.qfw_catalog import build_icon_page

    page = build_icon_page()
    try:
        total = len(FluentIcon.__members__)
        assert len(page.icon_cards) == total
        page.icon_search.setText("COPY")
        qapp.processEvents()
        expected = sum(1 for _c, n in page.icon_cards if "COPY" in n.upper())
        assert expected > 0
        visible = sum(1 for c, _n in page.icon_cards if not c.isHidden())
        assert visible == expected
        assert f"匹配 {expected} / {total} 个图标" in page.icon_count_label.text()

        card, name = next((c, n) for c, n in page.icon_cards if "COPY" in n.upper())
        QTest.keyClick(card, Qt.Key_Space)
        assert QApplication.clipboard().text() == f"FluentIcon.{name}"
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_setting_card_demos_never_touch_disk(qapp, monkeypatch):
    from qfluentwidgets import qconfig
    from windows.component_gallery.qfw_catalog import _windows_group

    def _boom(*a, **k):
        raise AssertionError("演示设置卡不允许调用 qconfig.save 写盘")

    monkeypatch.setattr(type(qconfig), "save", _boom)
    group = _windows_group()
    by_name = {}
    for spec in group["entries"]:
        w = spec["factory"](None)
        by_name.setdefault(spec["name"], []).append(w)

    try:
        sw = by_name["SwitchSettingCard"][0]
        sw.switchButton.setChecked(False)
        assert sw.switchButton.isChecked() is False
        assert sw.switchButton.label.text() == "关"
        sw.switchButton.setChecked(True)
        assert sw.switchButton.label.text() == "开"

        combo = by_name["ComboBoxSettingCard"][0]
        combo.comboBox.setCurrentIndex(1)
        assert combo.comboBox.currentIndex() == 1

        opts = by_name["OptionsSettingCard"][0]
        btn = opts.buttonGroup.buttons()[1]
        btn.click()
        assert opts.choiceLabel.text() == btn.text()

        rng = by_name["RangeSettingCard"][0]
        rng.slider.setValue(42)
        assert "42" in rng.valueLabel.text()
    finally:
        for ws in by_name.values():
            for w in ws:
                w.close()
                w.deleteLater()
        qapp.processEvents()


def _find_spec(name):
    from windows.component_gallery.custom_catalog import build_custom_groups
    for g in build_custom_groups():
        for s in g["entries"]:
            if s["name"] == name:
                return s
    raise AssertionError(f"未找到目录项 {name}")


def test_custom_widgets_and_ops_link_real_click(qapp):
    from qfluentwidgets import FluentIcon

    # YesNoSegment 值读写
    yn = _find_spec("YesNoSegment")["factory"](None)
    yn.setValue("是")
    assert yn.value() == "是"
    yn.setValue("非法值")
    assert yn.value() == "否"
    yn.deleteLater()

    # TaskFeedback 状态流
    fb_box = _find_spec("TaskFeedback")["factory"](None)
    tf = fb_box._demo_feedback
    tf.begin("测试导出")
    tf.update_progress(50, 100)
    assert tf.busy is True and tf.progress.value() == 50
    tf.finish("完成", "success")
    assert tf.busy is False
    fb_box.deleteLater()

    # TableSkeleton 在途与结束切换
    sk_box = _find_spec("TableSkeleton")["factory"](None)
    sk = sk_box._demo_skeleton
    assert sk.isHidden()
    sk_box._start_query()
    assert sk._pending is True and sk_box._demo_timer.isActive()
    sk_box._demo_timer.stop()
    sk.end()
    assert sk._pending is False and sk.isHidden()
    sk_box.deleteLater()

    # 操作列文字链接：真实鼠标点击视口命中「详情」回调
    link_box = _find_spec("install_ops_links")["factory"](None)
    host = QWidget()
    from PySide6.QtWidgets import QVBoxLayout
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(link_box)
    host.resize(520, 280)
    host.show()
    qapp.processEvents()
    try:
        t = link_box._demo_table
        status = link_box._demo_status
        initial = status.text()
        rect = t.visualRect(t.model().index(0, 3))
        assert rect.width() > 100
        pos = QPoint(rect.left() + 24, rect.center().y())
        QTest.mouseClick(t.viewport(), Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, pos)
        qapp.processEvents()
        assert status.text() != initial and "详情" in status.text(), status.text()
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_setting_row_previews_fit_without_text_clipping(qapp):
    from windows.component_gallery.cards import ComponentCard
    from windows.component_gallery.custom_catalog import build_custom_groups

    cards = []
    for g in build_custom_groups():
        if g["key"] != "c_settings":
            continue
        for spec in g["entries"]:
            c = ComponentCard(spec)
            cards.append(c)
            w = c.preview_widget
            if w.minimumHeight() > 0:
                assert w.height() >= w.minimumHeight()
            assert c.height() >= 160
    for c in cards:
        c.deleteLater()
    qapp.processEvents()


def test_gallery_package_lives_in_windows_layer_and_shim_identity(qapp):
    import importlib
    import windows.setting_cards as ws
    import main_window.setting_cards as ms

    hub_mod = importlib.import_module("windows.component_gallery")
    assert hub_mod.ComponentGalleryHub.__module__.startswith("windows.component_gallery")
    assert ms.SettingRow is ws.SettingRow
    assert ms.SettingGroup is ws.SettingGroup
    assert ms.SubRow is ws.SubRow
    assert ms._IconLabel is ws._IconLabel
    assert not os.path.exists(os.path.join(ROOT, "main_window", "component_gallery"))


def test_design_tokens_and_styles_page(qapp):
    from PySide6.QtWidgets import QLabel
    from qfluentwidgets import CardWidget, Theme, setTheme
    from core.design_tokens import ui_self_check
    from windows.component_gallery.styles_tab import build_styles_page

    from qfluentwidgets import qconfig
    assert list(ui_self_check()) == []
    old_theme = qconfig.get(qconfig.themeMode)
    page = build_styles_page()
    try:
        assert page.style_container is not None
        lay = page.style_container.layout()
        card_items = [lay.itemAt(i).widget() for i in range(lay.count())
                      if isinstance(lay.itemAt(i).widget(), CardWidget)]
        assert len(card_items) == 7

        setTheme(Theme.DARK, save=False, lazy=False)
        qapp.processEvents()
        texts = [lb.text() for lb in page.findChildren(QLabel)]
        assert "当前主题：深色模式" in texts

        setTheme(Theme.LIGHT, save=False, lazy=False)
        qapp.processEvents()
        texts = [lb.text() for lb in page.findChildren(QLabel)]
        assert "当前主题：浅色模式" in texts
    finally:
        setTheme(old_theme, save=False, lazy=False)
        page.close()
        page.deleteLater()
        qapp.processEvents()
