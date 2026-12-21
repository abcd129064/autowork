# -*- coding: utf-8 -*-
"""UIMixin 子 mixin 组合的契约测试（重排清单第 4 项，旧 C1）

2026-11-30 起 UIMixin 的 47 个一行委托分到六个子 mixin，UIMixin 只负责组合，
并保留主题判定的四个 staticmethod 与 _release_worker_safe。本文件锁定：
入口名一个不少、MRO 顺序、static 语义不被拆散、子 mixin 不反向依赖 ui_mixin。
"""
import ast
import os
from types import SimpleNamespace

import pytest

from main_window.ui.appearance import AppearanceMixin
from main_window.ui.context_menus import ContextMenuMixin
from main_window.ui.menu_actions import MenuBarMixin
from main_window.ui.navigation import NavigationMixin
from main_window.ui.settings_dialogs import SettingsDialogsMixin
from main_window.ui.status_bar import StatusBarMixin
from main_window.ui_mixin import UIMixin

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 子 mixin 的顺序就是 UIMixin 的基类顺序
SUB_MIXINS = (
    (StatusBarMixin, ("_init_statusbar", "_show_status_message",
                      "_update_status_device", "_update_status_running",
                      "_update_status_idle", "_update_status_paused",
                      "_update_status_logs")),
    (ContextMenuMixin, ("_init_context_menus", "_build_id_list_menu",
                        "_build_log_list_menu", "_build_video_list_menu",
                        "_id_list_context_menu", "_log_list_context_menu",
                        "_local_video_list_context_menu", "_add_file_to_upload",
                        "_on_upload_collect_done")),
    (MenuBarMixin, ("_init_menubar",)),
    (SettingsDialogsMixin, ("_on_modify_shortcuts", "_on_theme_color",
                            "_on_theme_color_reset", "_apply_theme_color_set",
                            "_set_font_size_inline", "_set_font_family_inline",
                            "_set_dpi_scale_inline")),
    (NavigationMixin, ("_panel_entry_popout_enabled", "_on_open_table_panel",
                       "_on_open_aftersale", "_on_open_conn_diag",
                       "_on_open_tool_hub")),
    (AppearanceMixin, ("_apply_theme_color", "_apply_font_size",
                       "_apply_font_family", "_apply_global_font",
                       "_set_widget_font_recursive", "_apply_theme",
                       "_apply_business_qss", "_reset_qss_compose_trees",
                       "_enforce_toolbar_radio_height",
                       "_enforce_toolbar_button_height", "_load_qss",
                       "_init_system_theme_monitor", "_sync_theme_polling",
                       "_poll_system_theme", "_on_theme_selected",
                       "_on_layout_selected", "_apply_layout", "apply_dpi_scale")),
)

# 留在 UIMixin 本类上的方法：主题判定按类名取 UIMixin._system_is_dark，
# 测试直接 patch 它，搬到子 mixin 会让 patch 静默失效
KEPT = {"_release_worker_safe", "_parse_theme_color", "_get_theme_mode",
        "_system_is_dark", "_effective_is_dark"}

STATIC_ENTRIES = (
    ("UIMixin", "_release_worker_safe"), ("UIMixin", "_parse_theme_color"),
    ("UIMixin", "_get_theme_mode"), ("UIMixin", "_system_is_dark"),
    ("UIMixin", "_effective_is_dark"), ("AppearanceMixin", "apply_dpi_scale"),
)


def test_uimixin_mro_is_the_six_sub_mixins_in_order():
    assert tuple(UIMixin.__mro__[1:7]) == tuple(m for m, _ in SUB_MIXINS)


def test_entry_names_moved_to_their_sub_mixins():
    """47 个委托各归各的子 mixin，UIMixin 本类不再直接定义它们"""
    for mixin, names in SUB_MIXINS:
        for name in names:
            assert name in mixin.__dict__, (mixin.__name__, name)
            assert name not in UIMixin.__dict__, name
            assert getattr(UIMixin, name) is not None


def test_uimixin_only_keeps_theme_statics_and_release():
    own = {n for n, v in vars(UIMixin).items()
           if callable(v) or isinstance(v, staticmethod)}
    assert own == KEPT


@pytest.mark.parametrize("owner, name", STATIC_ENTRIES)
def test_staticmethods_survive_the_split(owner, name):
    """staticmethod 不可省：漏了装饰器会多绑一个 self，且只在信号槽里抛错"""
    cls = {"UIMixin": UIMixin, "AppearanceMixin": AppearanceMixin}[owner]
    assert isinstance(cls.__dict__[name], staticmethod), (owner, name)


def test_main_window_top_mixin_order_unchanged():
    """MainWindow 五个顶层 mixin 的相对顺序不动：Settings / Process / Remote / UIMixin / Update"""
    from main_window.main_window import MainWindow
    from main_window.process_mixin import ProcessMixin
    from main_window.settings_mixin import SettingsMixin
    from main_window.update_mixin import UpdateMixin
    from windows.remote_session.remote_mixin import RemoteMixin
    tops = [SettingsMixin, ProcessMixin, RemoteMixin, UIMixin, UpdateMixin]
    order = [c for c in MainWindow.__mro__ if c in tops]
    assert order == tops
    # 子 mixin 紧跟在 UIMixin 之后、其余顶层 mixin 之前进 MRO
    mro = MainWindow.__mro__
    start, end = mro.index(UIMixin), mro.index(UpdateMixin)
    assert set(mro[start + 1:end]) == {m for m, _ in SUB_MIXINS}


def test_sub_mixins_do_not_import_ui_mixin():
    """子 mixin 之间、子 mixin 对 ui_mixin 都不 import，组合关系只写在 UIMixin 一处"""
    for mod in ("status_bar", "context_menus", "menu_actions",
                "settings_dialogs", "navigation", "appearance"):
        path = os.path.join(ROOT, "main_window", "ui", mod + ".py")
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target = node.module or ""
                assert "ui_mixin" not in target, (mod, node.lineno)


def test_patch_system_is_dark_still_takes_effect(monkeypatch):
    """既有测试靠 patch UIMixin._system_is_dark 注入深浅色，拆分后必须继续生效"""
    monkeypatch.setattr(UIMixin, "_system_is_dark", staticmethod(lambda: True))
    assert UIMixin._effective_is_dark({"theme_mode": "auto"}) is True
    monkeypatch.setattr(UIMixin, "_system_is_dark", staticmethod(lambda: False))
    assert UIMixin._effective_is_dark({"theme_mode": "auto"}) is False


def test_delegate_still_reaches_its_module_function(monkeypatch):
    """委托链路不变：UIMixin 入口 → 子 mixin → main_window/ui 模块函数"""
    import main_window.ui.status_bar as sb
    seen = []
    monkeypatch.setattr(sb, "show_status_message",
                        lambda host, msg, timeout: seen.append((msg, timeout)))
    host = SimpleNamespace()
    UIMixin._show_status_message(host, "hi", 3)
    assert seen == [("hi", 3)]
