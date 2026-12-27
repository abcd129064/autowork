# -*- coding: utf-8 -*-
"""管理面板解耦回归：游戏控件死导入清理、设备状态页日志跳转不再反查主窗口

背景：8 个管理页模块曾急切导入小游戏控件，实际只有 moyu_page 在用；
FileListPanel 的「在主窗口分析」靠 import 主窗口类并遍历顶层控件找主窗口，
构成 windows → main_window 的反向依赖。现在改成从所在窗口取 focus_log_file，
弹出面板宿主由 HubPopoutWindow 转发给主窗口。
"""
import ast
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# moyu_page 真正使用游戏控件，不在此列；其余管理页都只剩死导入
NO_GAME_IMPORT_FILES = (
    "windows/management/common.py", "windows/management/dialogs.py",
    "windows/management/device_page.py", "windows/management/health_page.py",
    "windows/management/settings_page.py", "windows/management/table_page.py",
    "windows/management/window.py",
)


def _imported_modules(rel_path):
    """模块内全部 Import/ImportFrom 的目标，含函数内的延迟导入"""
    with open(os.path.join(ROOT, rel_path), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            out.append(node.module or "")
        elif isinstance(node, ast.Import):
            out.extend(alias.name for alias in node.names)
    return out


def test_management_pages_no_longer_import_game_widgets():
    """除 moyu_page 外的管理页不得再为游戏控件付导入成本"""
    for rel in NO_GAME_IMPORT_FILES:
        assert "windows.management.moyu_widgets" not in _imported_modules(rel), rel


def test_device_page_no_longer_imports_main_window():
    """日志跳转不再依赖主窗口类：模块任何位置都不 import main_window"""
    mods = _imported_modules("windows/management/device_page.py")
    assert not [m for m in mods
                if m == "main_window" or m.startswith("main_window.")]


@pytest.fixture
def qapp():
    """本仓无全局 conftest qapp，需要构造控件的用例自行依赖。"""
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _prepare_jump(panel, tmp_path, monkeypatch):
    """让 _analyze_in_main_window 一路走到取回调：配置、目录解析、同名日志都就绪"""
    import windows.management.device_page as dp
    fname = "20260724_225031kd-200055-xxx.jpg"
    base = dp.clip_base_name(fname)
    date_str = dp.date_from_base(base)
    log_dir = tmp_path / "dev" / date_str
    log_dir.mkdir(parents=True)
    (log_dir / (base + ".log")).write_text("x", encoding="utf-8")
    monkeypatch.setattr(dp, "_load_settings", lambda: {"videos_dir": str(tmp_path)})
    monkeypatch.setattr(dp, "resolve_device_dir",
                        lambda videos_dir, candidates: ("dev", "", "exact"))
    # panel 是 QWidget：patch 类方法并按实例过滤，避免实例 delattr 损坏 shiboken 字典
    orig_info_raise = type(panel)._info_raise

    def _fake_info_raise(self_):
        if self_ is panel:
            return 0
        return orig_info_raise(self_)

    monkeypatch.setattr(type(panel), "_info_raise", _fake_info_raise)
    panel._row = {"table_id": "t1", "device_code": "c1"}
    return fname, base, date_str


def test_jump_uses_window_handler(qapp, tmp_path, monkeypatch):
    """所在窗口提供 focus_log_file：原样转交设备目录、日期、文件名"""
    from PySide6.QtWidgets import QWidget
    from windows.management.device_page import FileListPanel
    host = QWidget()
    host.focus_log_file = Mock()
    panel = FileListPanel(host)
    fname, base, date_str = _prepare_jump(panel, tmp_path, monkeypatch)
    panel._analyze_in_main_window(fname)
    host.focus_log_file.assert_called_once_with("dev", date_str, base + ".log")


def test_jump_without_handler_keeps_hint(qapp, tmp_path, monkeypatch):
    """所在窗口没有 focus_log_file：提示文案与旧行为一致，不抛异常"""
    from PySide6.QtWidgets import QWidget
    import windows.management.device_page as dp
    from windows.management.device_page import FileListPanel
    panel = FileListPanel(QWidget())
    fname, _, _ = _prepare_jump(panel, tmp_path, monkeypatch)
    shown = []
    monkeypatch.setattr(dp, "show_info_bar", lambda *a, **k: shown.append(a))
    panel._analyze_in_main_window(fname)
    assert shown and shown[0][0] == "主窗口未打开"


def test_popout_window_forwards_focus_log(qapp):
    """弹出面板宿主：HubPopoutWindow 把 focus_log_file 转发给主窗口"""
    from main_window.hub_popout import HubPopoutWindow
    from main_window.pivot_page import PivotPage
    main = SimpleNamespace(focus_log_file=Mock())
    win = HubPopoutWindow(PivotPage, main, "弹出面板")
    try:
        win.focus_log_file("a", "b", "c")
        main.focus_log_file.assert_called_once_with("a", "b", "c")
    finally:
        win.close()
        win.deleteLater()


def test_popout_window_without_main_handler_is_noop(qapp):
    """主窗口没有该接口时静默返回，不抛 AttributeError"""
    from main_window.hub_popout import HubPopoutWindow
    from main_window.pivot_page import PivotPage
    win = HubPopoutWindow(PivotPage, SimpleNamespace(), "弹出面板")
    try:
        win.focus_log_file("a", "b", "c")
    finally:
        win.close()
        win.deleteLater()
