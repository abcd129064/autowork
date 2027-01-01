# -*- coding: utf-8 -*-
"""关于页（Watt Toolkit 式）与旧 AboutDialog 的离线回归测试。

隔离约束：
- 不访问真实网络（检查更新仅回调注入桩；外部 URL 打开 monkeypatch 截获）；
- 不写 config/、database/（本地 licenses/ 路径用 tmp_path + monkeypatch get_app_dir）；
- 每个用例结束 stop copy_timer、close + deleteLater 控件并 processEvents，避免离屏析构崩溃。
"""
import io
import os
import re
import tokenize

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QWidget
from qfluentwidgets import (CaptionLabel, Theme, TitleLabel, qconfig,
                            setTheme, setThemeColor)

from core import app_paths
from core.design_tokens import ACCENT_FALLBACK, UI_V2
from main_window.hub_pages import AboutPage
from main_window.ui import about_view as av
from main_window.ui.about_data import (ABOUT_LINKS, ABOUT_OSS_LIBS,
                                       ABOUT_OSS_LICENSES, GITHUB_REPO,
                                       GPLV3_URL)
from main_window.ui.about_dialog import AboutDialog

_FORBIDDEN_SEPARATORS = ("·", "・", "•", "∙")


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(["autowork-about-test"])
    # 模块级改的是进程全局 qconfig：退出时必须还原主题模式与强调色，避免后续测试文件
    # 假定默认浅色（如 test_lean_cell_cache）而被污染。
    orig_mode = qconfig.get(qconfig.themeMode)
    orig_color = QColor(qconfig.get(qconfig.themeColor))
    setTheme(Theme.DARK, save=False)
    setThemeColor(ACCENT_FALLBACK, save=False, lazy=False)
    try:
        yield app
    finally:
        setTheme(orig_mode, save=False)
        setThemeColor(orig_color, save=False, lazy=False)
        app.processEvents()


@pytest.fixture
def page(qapp):
    w = AboutPage()
    w.resize(1360, 900)
    w.show()
    for _ in range(6):
        qapp.processEvents()
    try:
        yield w
    finally:
        w.copy_timer.stop()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def _visible_labels(widget):
    return [lbl for lbl in widget.findChildren(QLabel) if lbl.isVisible()]


def _assert_no_clipping_and_no_overflow(page):
    """多宽度通用断言：滚动体宽度不超视口、可换行标签实际高度装得下全部行。"""
    vp_w = page.scroll_area.viewport().width()
    assert page.body.width() == vp_w, f"body 横向溢出: body={page.body.width()} vp={vp_w}"
    for lbl in _visible_labels(page):
        if lbl.wordWrap() and lbl.width() > 0:
            need = lbl.heightForWidth(lbl.width())
            assert lbl.height() + 2 >= need, (
                f"换行标签纵向截断: {lbl.text()[:20]!r} "
                f"w={lbl.width()} h={lbl.height()} need={need}")


# ==================== 数据与结构契约 ====================

def test_about_page_structure_and_legacy_contract(page):
    assert page.objectName() == "aboutPage"
    assert isinstance(page, av.AboutView)
    assert isinstance(page.on_check_update, type(None))
    assert page.version_text and isinstance(page.version_text, str)
    assert page.version_text in page.version_label.text()
    # 头部与 SettingsHubPage 同源：TitleLabel + 单行 CaptionLabel 副标题，无横幅色块
    assert isinstance(page.title_label, TitleLabel)
    assert isinstance(page.subtitle_label, CaptionLabel)
    assert page.title_label.text() == "关于"
    assert page.subtitle_label.text()
    assert not page.subtitle_label.wordWrap()
    assert page.subtitle_label.lightColor.alpha() == 170
    assert page.subtitle_label.darkColor.alpha() == 170
    assert not page.findChildren(QFrame, "aboutHeroBanner")
    assert not hasattr(page, "hero_banner")
    assert not hasattr(page, "hero_icon_label")

    # 分组标题与 SettingGroup 同源：外置于卡片上方、600 字重、 CaptionLabel
    for title_lbl, card in ((page.links_title, page.links_card),
                            (page.oss_title, page.oss_card)):
        assert isinstance(title_lbl, CaptionLabel)
        assert int(title_lbl.font().weight()) == 600
        assert title_lbl.parentWidget() is card.parentWidget()
        assert title_lbl.y() < card.y()

    assert page.app_name_label.text() == "AutoWork"
    assert "石睿轩" in page.copyright_label.text()
    assert "沈喆" in page.copyright_label.text()
    assert "GPL" in page.license_label.text()
    assert "licenses/" in page.license_label.text()
    assert page.links_title.text() == "链接"
    assert page.oss_title.text() == "开放源代码库"
    assert page.edition_label.text() == "单窗口导航版"

    assert page.btn_check_update.objectName() == "aboutCheckUpdateButton"
    assert page.btn_check_update.text() == "检查更新"
    assert page.btn_check_update.isEnabled()
    assert page.btn_check_update.height() == UI_V2["size"]["control"]
    assert page.update_status.objectName() == "aboutUpdateStatus"
    assert page.update_status.text() == "尚未检查"

    # 卡片 R8、链接按钮 R4 与 32px 控件高均由 UI_V2 token 驱动
    assert page.summary_card.borderRadius == UI_V2["radius"]["card"]
    assert page.links_card.borderRadius == UI_V2["radius"]["card"]
    assert len(page.url_link_buttons) == len(ABOUT_LINKS)
    assert len(page.oss_buttons) == len(ABOUT_OSS_LIBS)
    assert len(page.link_buttons) == len(ABOUT_LINKS) + 2
    for btn in page.link_buttons + page.oss_buttons:
        assert btn.height() == UI_V2["size"]["control"]
        assert btn.property("aboutLink") == "true"
        # 行内按钮宽度必须非零（防 Ignored + 零 stretch 压成 0 宽的回归）
        assert btn.width() > 0
    assert page.btn_license.width() > 0
    assert page.btn_license.url.toString() == GPLV3_URL

    # AGENTS §9.1 与 §9.3：界面文案无中点，tooltip ≤20 字
    texts = [l.text() for l in _visible_labels(page)]
    texts += [b.text() for b in page.findChildren(QPushButton)]
    for text in texts:
        assert not any(ch in text for ch in _FORBIDDEN_SEPARATORS), text
    for btn in page.findChildren(QPushButton):
        tip = btn.toolTip()
        assert len(tip) <= 20, f"tooltip 超长: {tip}"


def test_oss_and_link_tables_are_complete_and_sorted():
    assert any("GPL" in title for title, _ in ABOUT_LINKS)
    assert any("Fluent-Widgets" in title for title, _ in ABOUT_OSS_LIBS)
    assert "PyQt-Fluent-Widgets" not in [t for t, _ in ABOUT_OSS_LIBS]
    titles = [t for t, _ in ABOUT_OSS_LIBS]
    assert len(titles) == len(set(titles)), "开源库名称不得重复"
    assert titles == sorted(titles, key=str.lower)
    assert set(ABOUT_OSS_LICENSES) == set(titles)
    for title, url in ABOUT_LINKS + ABOUT_OSS_LIBS:
        assert url.startswith("https://"), (title, url)
        assert url.startswith("http"), url


def test_version_module_failure_falls_back(monkeypatch, qapp):
    class _BrokenVersion:
        BASE_VERSION = "3.14"

        @property
        def APP_VERSION(self):
            raise RuntimeError("git unavailable")

    monkeypatch.setattr(av, "_version", _BrokenVersion())
    w = AboutPage()
    try:
        assert w.version_text == "3.14.0"
        assert "3.14.0" in w.version_label.text()
        calls = []
        w.on_check_update = lambda: calls.append(1)
        w.btn_check_update.click()
        assert calls == [1]
    finally:
        w.copy_timer.stop()
        w.deleteLater()
        qapp.processEvents()


# ==================== 检查更新状态机 ====================

def test_check_update_state_machine(page):
    calls = []
    page.on_check_update = lambda: calls.append("check")

    page.btn_check_update.click()
    assert calls == ["check"]

    page.set_checking(True)
    assert not page.btn_check_update.isEnabled()
    assert page.update_status.text() == "正在检查更新…"
    page.btn_check_update.click()
    assert calls == ["check"], "禁用期间不应重复触发检查"

    page.set_checking(False)
    assert page.btn_check_update.isEnabled()
    page.show_check_result("已是最新版本 9.9.9", "success")
    assert page.update_status.text() == "已是最新版本 9.9.9"

    # 未注入回调时点击静默无操作
    page.on_check_update = None
    page.btn_check_update.click()


# ==================== 外部链接与本地动作 ====================

def test_all_url_links_open_expected_endpoints(page, monkeypatch):
    opened = []

    def _fake_open(url):
        opened.append(url.toString())
        return True

    monkeypatch.setattr(QDesktopServices, "openUrl", staticmethod(_fake_open))

    # 全量逐个点击，不抽样：每个链接的终点 URL 必须与数据表一一对应
    for btn, (title, expected) in zip(page.url_link_buttons, ABOUT_LINKS):
        opened.clear()
        btn.click()
        assert opened == [expected], f"链接跳转终点不符: {title} -> {opened}"

    lib_urls = dict(ABOUT_OSS_LIBS)
    for btn in page.oss_buttons:
        opened.clear()
        btn.click()
        expected = lib_urls[btn.text()]
        assert opened == [expected], f"开源库终点不符: {btn.text()} -> {opened}"
        # 跳转后页面仍无错误态提示与异常文本
        assert page.update_status.text() != "404"

    opened.clear()
    page.btn_license.click()
    assert opened == [GPLV3_URL]


def test_url_link_get_set_roundtrip_and_invalid_url(page, monkeypatch):
    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        staticmethod(lambda url: opened.append(url.toString()) or True))

    link = av.AboutUrlLink("https://example.com/a", "示例", compact=True)
    try:
        link.setUrl("https://example.com/b")
        assert link.getUrl().toString() == "https://example.com/b"
        assert link.url.toString() == "https://example.com/b"
        link.url = QUrl("https://example.com/c")
        assert link.url.toString() == "https://example.com/c"
        link.click()
        assert opened == ["https://example.com/c"]
    finally:
        link.deleteLater()


def test_local_license_dir_and_repo_fallback(page, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        staticmethod(lambda url: opened.append(url) or True))

    local_dir = tmp_path / "licenses"
    local_dir.mkdir()
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    page.btn_license_dir.click()
    assert len(opened) == 1 and opened[0].isLocalFile()
    assert os.path.normcase(os.path.normpath(opened[0].toLocalFile())) == (
        os.path.normcase(os.path.normpath(str(local_dir))))

    # 目录不存在时回退 GitHub 仓库，不打开无效本地路径
    opened.clear()
    empty_dir = tmp_path / "empty_install"
    empty_dir.mkdir()
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(empty_dir))
    page.btn_license_dir.click()
    assert len(opened) == 1
    assert not opened[0].isLocalFile()
    assert opened[0].toString() == GITHUB_REPO


def test_copy_version_info_feedback_and_signal(page, qapp):
    emitted = []
    prev_clipboard = QApplication.clipboard().text()
    page.versionInfoCopied.connect(emitted.append)
    try:
        returned = page.copy_version_info()
        assert emitted == [returned]
        assert QApplication.clipboard().text() == returned
        assert page.version_text in returned
        for marker in ("Python", "PySide6", "qfluentwidgets"):
            assert marker in returned
        assert page.btn_copy_version.text() == "已复制"
        assert page.copy_timer.isActive()
        assert page.copy_timer.interval() == UI_V2["motion"]["duration_ms"] * 8

        page.copy_timer.stop()
        page._reset_copy_feedback()
        assert page.btn_copy_version.text() == "复制版本信息"

        # 点击真实按钮链路（clicked -> _run_action -> copy_version_info）
        page.btn_copy_version.click()
        assert emitted == [returned, returned]
        assert page.btn_copy_version.text() == "已复制"
    finally:
        page.copy_timer.stop()
        QApplication.clipboard().setText(prev_clipboard)


# ==================== 折叠与响应式布局 ====================

def test_details_collapse_toggle(page):
    assert page.details_widget.isVisible()
    assert page.btn_toggle_details.toolTip() == "收起详情"

    page.btn_toggle_details.click()
    assert not page.details_widget.isVisible()
    assert page.btn_toggle_details.toolTip() == "展开详情"

    page.btn_toggle_details.click()
    assert page.details_widget.isVisible()
    assert page.btn_toggle_details.toolTip() == "收起详情"


def test_responsive_grid_pure_column_rules(qapp):
    holder = QWidget()
    items = [QLabel(str(i), holder) for i in range(5)]
    grid = av._ResponsiveGrid(items, max_cols=4, min_col_width=100, parent=holder)
    try:
        assert grid.columns_for_width(0) == 1
        assert grid.columns_for_width(99) == 1
        assert grid.columns_for_width(100) == 1
        assert grid.columns_for_width(250) == 2
        assert grid.columns_for_width(400) == 4
        assert grid.columns_for_width(9999) == 4

        empty = av._ResponsiveGrid([], max_cols=4, min_col_width=100, parent=holder)
        assert empty.columns_for_width(1000) == 1
        empty.deleteLater()
    finally:
        grid.deleteLater()
        holder.deleteLater()


def test_narrow_widths_reflow_without_clipping_or_overflow(page, qapp):
    widths = (1360, 1100, 900, 640, 480, 640, 900, 1360)
    link_cols = []
    for width in widths:
        page.resize(width, 900)
        for _ in range(6):
            qapp.processEvents()
        _assert_no_clipping_and_no_overflow(page)
        link_cols.append(page.links_grid.current_columns)
        if width >= 1100:
            assert page.links_grid.current_columns == 4
            assert page.oss_grid.current_columns == 3
            assert page._powered_box.isVisible() is False
        if width <= 640:
            assert page.links_grid.current_columns < 4
        if width == 480:
            # 列数由多变少时旧列 stretch 必须清零，否则空列分走宽度
            assert page.links_grid._grid.columnStretch(2) == 0
            assert page.links_grid._grid.columnStretch(3) == 0
    narrow_slice = link_cols[:5]
    assert narrow_slice == sorted(narrow_slice, reverse=True), "缩窄时列数单调不增"
    assert link_cols[4] == 2
    assert page.links_grid.current_columns == 4, "重新拉宽后列数须恢复"
    for col in range(4):
        assert page.links_grid._grid.columnStretch(col) == 1


# ==================== 深浅主题切换与源码规范 ====================

def test_theme_switch_updates_cards_and_links(page, qapp):
    orig_mode = qconfig.get(qconfig.themeMode)
    orig_color = QColor(qconfig.get(qconfig.themeColor))
    try:
        setTheme(Theme.DARK, save=False)
        qapp.processEvents()

        # qfw CardWidget 深浅底同为白色但 alpha 不同（13 vs 170），必须比较含 alpha 的 HexArgb
        dark_card = page.summary_card.backgroundColor.name(QColor.NameFormat.HexArgb)
        dark_link_qss = page.url_link_buttons[0].styleSheet()

        setTheme(Theme.LIGHT, save=False)
        for _ in range(6):
            qapp.processEvents()
        light_card = page.summary_card.backgroundColor.name(QColor.NameFormat.HexArgb)
        light_link_qss = page.url_link_buttons[0].styleSheet()

        assert dark_card != light_card, "切浅色后卡片背景未刷新"
        assert dark_link_qss != light_link_qss, "切浅色后链接配色未刷新"
        assert page.summary_card.borderRadius == UI_V2["radius"]["card"]
        assert page.oss_card.borderRadius == UI_V2["radius"]["card"]
        _assert_no_clipping_and_no_overflow(page)
    finally:
        setTheme(orig_mode, save=False)
        setThemeColor(orig_color, save=False, lazy=False)
        qapp.processEvents()


def test_about_view_source_has_no_hardcoded_hex_or_pixel_literals():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src_path = os.path.join(root, "main_window", "ui", "about_view.py")
    with open(src_path, encoding="utf-8") as fh:
        src = fh.read()
    # 剥离注释后再扫代码与字符串字面量（注释里写设计说明不算样式值硬编码）
    code_only = " ".join(
        tok.string for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type != tokenize.COMMENT)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", code_only), "含硬编码十六进制色值"
    assert not re.search(r"\b\d+(?:\.\d+)?px\b", code_only), "含像素字面量"


# ==================== 旧 AboutDialog 兼容与 re-export ====================

def test_legacy_reexports_and_links_html_escaping():
    from main_window import ui_mixin

    assert ui_mixin.AboutDialog is AboutDialog
    assert ui_mixin.ABOUT_LINKS is ABOUT_LINKS
    assert ui_mixin.ABOUT_OSS_LIBS is ABOUT_OSS_LIBS
    assert ui_mixin.GITHUB_REPO == GITHUB_REPO
    assert AboutDialog._links_html([]) == ""
    html = AboutDialog._links_html([("A<B", "https://example.com/?a=1&b=2"),
                                    ("源码", "https://example.com/c")])
    assert "A&lt;B" in html and "&amp;b=2" in html
    assert "&nbsp;&nbsp;|&nbsp;&nbsp;" in html
    plain = AboutDialog._links_html([("源码", "https://example.com/a"),
                                     ("反馈", "https://example.com/b")])
    assert '<a href="https://example.com/a">源码</a>' in plain
    assert '<a href="https://example.com/b">反馈</a>' in plain
    assert "&nbsp;&nbsp;|&nbsp;&nbsp;" in plain


def test_about_dialog_uses_compact_view_and_fits_host(qapp):
    for host_w, host_h in ((800, 600), (400, 300)):
        host = QWidget()
        host.resize(host_w, host_h)
        host.show()
        dlg = AboutDialog(host)
        try:
            assert not dlg.about_view.header_widget.isHidden()
            assert dlg.about_view.update_widget.isHidden()
            assert dlg.yesButton.text() == "关闭"
            assert dlg.cancelButton.isHidden()
            assert dlg.titleLabel is dlg.about_view.title_label
            assert dlg.widget.width() <= host.width()
            assert dlg.widget.height() <= host.height()

            blob = " ".join(l.text() for l in dlg.findChildren(QLabel))
            for key in ("GPL", "licenses/", "石睿轩"):
                assert key in blob
            assert isinstance(dlg.about_view, AboutPage.__mro__[1])
        finally:
            dlg.about_view.copy_timer.stop()
            dlg.close()
            dlg.deleteLater()
            host.close()
            host.deleteLater()
            qapp.processEvents()


# ==================== 性能与封装边界补充回归 ====================

def test_auto_height_label_caches_repeated_measurements(qapp, monkeypatch):
    constructions = []
    real_probe_label = av.QLabel

    class _CountingProbeLabel(real_probe_label):
        def __init__(self, *args, **kwargs):
            constructions.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(av, "QLabel", _CountingProbeLabel)
    lbl = av._AutoHeightLabel(
        "AutoWork 依据 GNU GPL v3 许可证授权分发，完整对应源码见 GitHub 仓库。")
    try:
        lbl.resize(400, 30)
        lbl.set_wrapped(UI_V2["type"]["body"]["line"])
        constructions.clear()
        # 同一宽度被 heightForWidth 与 sizeHint 反复询问：只允许首趟创建 1 个测量探针
        first = lbl.heightForWidth(400)
        for _ in range(10):
            assert lbl.heightForWidth(400) == first
            _ = lbl.sizeHint()
        assert len(constructions) == 1

        lbl.heightForWidth(250)
        assert len(constructions) == 2, "宽度变化时应重新实测"

        # 文本改变后缓存失效；临时探针不依赖 DeferredDelete 也会及时释放
        lbl.setText(lbl.text() + "新增一段需要换行的补充说明文字")
        lbl.heightForWidth(400)
        assert len(constructions) == 3
        qapp.processEvents()
    finally:
        lbl.deleteLater()
        qapp.processEvents()


def test_standalone_link_buttons_follow_theme_and_pyi_note(qapp):
    assert "打包期" in ABOUT_OSS_LICENSES["PyInstaller"]
    tip_pyi = f"许可证：{ABOUT_OSS_LICENSES['PyInstaller']}"
    assert len(tip_pyi) <= 20

    orig_mode = qconfig.get(qconfig.themeMode)
    orig_color = QColor(qconfig.get(qconfig.themeColor))
    link = av.AboutUrlLink("https://example.com", "独立链接")
    action = av.AboutActionLink("动作", lambda: None)
    try:
        setTheme(Theme.DARK, save=False)
        qapp.processEvents()
        dark_qss = (link.styleSheet(), action.styleSheet())
        setTheme(Theme.LIGHT, save=False)
        qapp.processEvents()
        light_qss = (link.styleSheet(), action.styleSheet())
        assert dark_qss[0] != light_qss[0], "独立 AboutUrlLink 未随主题换色"
        assert dark_qss[1] != light_qss[1], "独立 AboutActionLink 未随主题换色"
    finally:
        setTheme(orig_mode, save=False)
        setThemeColor(orig_color, save=False, lazy=False)
        link.close()
        link.deleteLater()
        action.close()
        action.deleteLater()
        qapp.processEvents()


def test_real_apply_theme_roundtrip_keeps_about_typography_and_link_style(qapp):
    """真实 apply_theme（含用户 11pt 全局字体配置）深浅往返后，字排与链接样式不退化。

    回归背景：apply_stylesheet_once 会按 styleSheetManager 重写 PushButton QSS，裸
    setStyleSheet 的链接会被冲成灰底居中按钮；apply_global_font 会把 TitleLabel 等
    递归压成统一字号。修复后链接走 CustomStyleSheet 通道、字排在 themeChangedFinished 恢复。
    """
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QStackedWidget
    from qfluentwidgets import setFontFamilies
    from main_window.ui import appearance, qss_runtime
    from qfluentwidgets.common.style_sheet import CustomStyleSheet

    orig_mode = qconfig.get(qconfig.themeMode)
    orig_color = QColor(qconfig.get(qconfig.themeColor))
    orig_font = QFont(QApplication.font())
    orig_families = list(qconfig.get(qconfig.fontFamilies))

    class _HostAdapter:
        """内存 settings 宿主适配器，apply_theme 全流程零磁盘写入。"""

        def __init__(self, top_widget, stacked):
            self._top = top_widget
            self.stackedWidget = stacked
            self.settings = {}

        def _load_settings(self):
            return dict(self.settings)

        def _effective_is_dark(self, settings):
            return settings.get("theme_mode") == "dark"

        def _parse_theme_color(self, settings):
            return settings.get("theme_color")

        def _apply_business_qss(self):
            return qss_runtime.apply_business_qss(self)

        def _apply_global_font(self):
            return appearance.apply_global_font(self)

        def _enforce_toolbar_radio_height(self):
            pass

        def _enforce_toolbar_button_height(self):
            pass

        def isVisible(self):
            return self._top.isVisible()

    top = QWidget()
    top.setObjectName("aboutThemeRoundtripHost")
    top.resize(1200, 860)
    stack = QStackedWidget(top)
    stack.setObjectName("stackedWidget")
    from PySide6.QtWidgets import QVBoxLayout
    lay = QVBoxLayout(top)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(stack)
    page = None
    host = _HostAdapter(top, stack)
    accent_hex = QColor(qconfig.get(qconfig.themeColor)).name()

    def _probe():
        link_btns = (page.url_link_buttons
                     + [page.btn_license, page.btn_license_dir, page.btn_copy_version]
                     + page.oss_buttons)
        return {
            "title_px": page.title_label.font().pixelSize(),
            "app_name_px": page.app_name_label.font().pixelSize(),
            "copyright_px": page.copyright_label.font().pixelSize(),
            "desc_px": page.desc_label.font().pixelSize(),
            "link_px": page.url_link_buttons[0].font().pixelSize(),
            "all_links_have_custom_qss": all(
                "aboutLink" in b.styleSheet()
                and "text-align: left" in b.styleSheet()
                and b.property(CustomStyleSheet.LIGHT_QSS_KEY)
                and b.property(CustomStyleSheet.DARK_QSS_KEY)
                for b in link_btns
            ),
            "card_alpha": page.summary_card.backgroundColor.alpha(),
        }

    try:
        host.settings = {"theme_mode": "dark", "theme_color": accent_hex,
                         "font_size": 11, "font_family": orig_font.family()}
        appearance.apply_theme(host)

        # 与主窗口懒加载一致：先跑启动主题，再创建关于页
        page = AboutPage(top)
        stack.addWidget(page)
        stack.setCurrentWidget(page)
        top.show()
        page.show()
        for _ in range(8):
            qapp.processEvents()
        initial_dark = _probe()

        host.settings["theme_mode"] = "light"
        appearance.apply_theme(host)
        for _ in range(8):
            qapp.processEvents()
        light = _probe()

        host.settings["theme_mode"] = "dark"
        appearance.apply_theme(host)
        qss_runtime.reset_qss_compose_trees()
        for _ in range(8):
            qapp.processEvents()
        back_dark = _probe()

        size_keys = ("title_px", "app_name_px", "copyright_px", "desc_px", "link_px")
        assert {k: light[k] for k in size_keys} == {k: initial_dark[k] for k in size_keys}
        assert light["all_links_have_custom_qss"] is True
        assert light["card_alpha"] != initial_dark["card_alpha"], "未真正切到浅色卡片底"
        assert back_dark == initial_dark, (
            f"深浅往返后样式与初始深色不一致: {back_dark} != {initial_dark}")
    finally:
        if page is not None:
            page.copy_timer.stop()
            page.close()
            page.deleteLater()
        top.close()
        top.deleteLater()
        setTheme(orig_mode, save=False)
        setThemeColor(orig_color, save=False, lazy=False)
        QApplication.setFont(orig_font)
        setFontFamilies(orig_families, save=False)
        qapp.processEvents()


def test_link_contrast_meets_wcag_aa_for_light_and_dark(qapp, monkeypatch):
    """链接颜色在浅/深卡片底上对比度均 ≥4.5，且保持主题色色相不变。"""
    from core.design_tokens import ui_color

    # 默认主题色下：浅色加深到 ≥4.5，深色保持在 ≥4.5
    base = QColor(av._qfw_theme_color())
    light_link = av._accessible_link_color(False)
    dark_link = av._accessible_link_color(True)
    light_bg = QColor(ui_color("control", False))
    dark_bg = QColor(ui_color("card", True))
    assert av._contrast_ratio(light_link, light_bg) >= av._MIN_LINK_CONTRAST
    assert av._contrast_ratio(dark_link, dark_bg) >= av._MIN_LINK_CONTRAST
    assert abs(light_link.hueF() - base.hueF()) < 0.03, "浅色加深不应偏移主题色相"

    # 极端亮色（纯黄）在浅色底、极暗紫在深色底同样被自动拉到 ≥4.5
    monkeypatch.setattr(av, "_qfw_theme_color", lambda: QColor.fromHsvF(0.16, 1.0, 1.0))
    assert av._contrast_ratio(av._accessible_link_color(False), light_bg) >= av._MIN_LINK_CONTRAST
    monkeypatch.setattr(av, "_qfw_theme_color", lambda: QColor.fromHsvF(0.75, 1.0, 0.2))
    assert av._contrast_ratio(av._accessible_link_color(True), dark_bg) >= av._MIN_LINK_CONTRAST

    # 实际落到按钮上的 lightCustomQss / darkCustomQss 必须分别包含各自的高对比色值
    monkeypatch.setattr(av, "_qfw_theme_color", lambda: base)
    link = av.AboutUrlLink("https://example.com", "对比测试")
    try:
        from qfluentwidgets.common.style_sheet import CustomStyleSheet
        light_qss = str(link.property(CustomStyleSheet.LIGHT_QSS_KEY))
        dark_qss = str(link.property(CustomStyleSheet.DARK_QSS_KEY))
        assert av._accessible_link_color(False).name() in light_qss
        assert av._accessible_link_color(True).name() in dark_qss
    finally:
        link.deleteLater()
        qapp.processEvents()
