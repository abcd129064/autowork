# -*- coding: utf-8 -*-
"""MainWindow UI Mixin：状态栏、右键菜单、菜单栏、主题/字体/布局、设置对话框。"""

from core import theme_policy, ui_scale

# UI 资产已迁进 main_window/ui/，这里只做名字 re-export：主窗口与测试都按 main_window.ui_mixin.X 取符号，删掉就得全仓改调用点
from .ui import (appearance, context_menus, menu_actions, navigation,  # noqa: F401
                 settings_dialogs, status_bar, qss_runtime)
from .ui.about_dialog import (ABOUT_LINKS, ABOUT_OSS_LIBS,
    GITHUB_REPO, AboutDialog)
from .ui.acrylic_menu import (_ensure_menu_fit, _patch_acrylic_exec,
    _VisibleAcrylicView, VisibleAcrylicMenu)
from .ui.appearance import AppearanceMixin
from .ui.context_menus import ContextMenuMixin
from .ui.menu_actions import MenuBarMixin
from .ui.navigation import NavigationMixin
from .ui.settings_dialogs import SettingsDialogsMixin
from .ui.shortcut_edit import _ShortcutKeyEdit
from .ui.status_bar import StatusBarMixin
from .ui.newlog_dialog import NewLogDialog


def __getattr__(name):
    # APP_VERSION 惰性 re-export：顶层 from-import 会在导入期触发 git 子进程；旧调用点按名取值时才计算，兼容不变
    if name == "APP_VERSION":
        from .ui import about_dialog
        return about_dialog.APP_VERSION
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class UIMixin(StatusBarMixin, ContextMenuMixin, MenuBarMixin,
              SettingsDialogsMixin, NavigationMixin, AppearanceMixin):
    """主窗口的 UI 能力装配层：状态栏、右键菜单、菜单栏、主题、字体、布局。"""

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    ui: 'Ui_MainWindow'
    videos_dir: str

    # 端口占用

    # staticmethod 不可省：调用点全是 win._release_worker_safe(w)，漏了装饰器就会多绑一个 self 进去，抛 TypeError 且发生在信号槽里

    @staticmethod
    def _release_worker_safe(worker):
        """安全释放 QThread：线程仍在运行时交由 finished → deleteLater 延迟销毁。"""
        try:
            if worker.isRunning():
                worker.finished.connect(lambda w=worker: w.deleteLater())
            else:
                worker.deleteLater()
        except RuntimeError:
            pass

    # 主题判定

    @staticmethod
    def _parse_theme_color(settings):
        """把 settings 里的强调色解析成可用颜色，兼容旧键 highlight_color。纯函数且是 staticmethod：不依赖控件就能单测；旧键兼容只在 core 里判一次，避免主窗口再判一遍而两处规则慢慢漂移。"""
        return theme_policy.parse_theme_color(settings)

    @staticmethod
    def _get_theme_mode(settings):
        """获取主题模式。"""
        return theme_policy.theme_mode(settings)

    @staticmethod
    def _system_is_dark():
        """检测 Windows 系统当前是否为深色主题。"""
        return theme_policy.system_is_dark()

    @staticmethod
    def _effective_is_dark(settings):
        """算出当前实际生效的深色状态，跟随系统时才探测系统值。刻意经 UIMixin._system_is_dark 转一手而不是直传 theme_policy 的函数：测试靠 patch 这个方法注入深浅色，绕过去那批用例就失效了。"""
        return theme_policy.effective_is_dark(settings, UIMixin._system_is_dark)
