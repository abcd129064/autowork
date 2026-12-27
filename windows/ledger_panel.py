# -*- coding: utf-8 -*-
"""跑视频面板：common.py / form.py / entry.py / records.py / settings.py / window.py。"""

# Qt 运行时引导
# 场景：conda base 激活后，PATH 会注入 conda 自带的 Qt DLL，它们与 PySide6 自带的 Qt 二进制冲突，导致 Qt 平台插件加载失败。必须在 import PySide6 之前用 os.add_dll_directory 固定 PySide6 自身的 Qt 搜索路径，并让其使用自带的插件目录
import os as _os
import importlib.util as _qt_iu
_qt_handles = []
try:
    _qt_spec = _qt_iu.find_spec('PySide6')
    if _qt_spec is not None:
        _qt_locs = list(getattr(_qt_spec, 'submodule_search_locations', None) or [])
        if _qt_locs:
            _qt_pkg = _qt_locs[0]
            for _d in (_qt_pkg, _os.path.dirname(_qt_pkg),
                       _os.path.join(_os.environ.get('SystemRoot', r'C:\Windows'), 'System32')):
                if _os.path.isdir(_d):
                    try:
                        _qt_handles.append(_os.add_dll_directory(_d))
                    except OSError:
                        pass
            _os.environ['QT_PLUGIN_PATH'] = _os.path.join(_qt_pkg, 'plugins')
            _os.environ.setdefault('QT_QPA_PLATFORM_PLUGIN_PATH',
                                   _os.path.join(_qt_pkg, 'plugins', 'platforms'))
except Exception:
    pass

from windows.run_video import *  # noqa: F401,F403
from windows.run_video import __all__ as _ledger_all
__all__ = list(_ledger_all)


if __name__ == "__main__":
    import sys
    import core.acrylic_patch  # noqa: F401  (亚克力副作用补丁，独立调试时需先加载)
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import setTheme, setThemeColor, Theme
    from core.design_tokens import ACCENT_FALLBACK

    def _debug_theme():
        """读取配置门面主题配置。"""
        try:
            from core import app_settings
            cfg = app_settings.get_merged()
            return (Theme.DARK if cfg.get("dark_theme") else Theme.LIGHT,
                    cfg.get("theme_color", ACCENT_FALLBACK))
        except Exception:
            return Theme.LIGHT, "#00BCD4"

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    theme, color = _debug_theme()
    setTheme(theme)
    setThemeColor(color, lazy=True)
    win = LedgerPanelWindow()
    win.show()
    sys.exit(app.exec())
