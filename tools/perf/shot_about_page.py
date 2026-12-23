"""关于页（Watt Toolkit 式）亮/暗双主题与窄窗口离屏截图。

用法：python tools/perf/shot_about_page.py
产物：tools/_scratch/shots/about_<dark|light|narrow>*.png（已 gitignore）

只构造 AboutPage（不建 MainWindow、不连数据库、不发网络请求），并在独立宿主上
画页面底色，便于核对卡片层级、多列网格对齐与中英文渲染。
"""
import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# ---- Qt 内联引导：固定 PySide6 自带 DLL 与插件路径（docs/Qt内联引导说明.md）----
import importlib.util  # noqa: E402

_spec = importlib.util.find_spec("PySide6")
_locs = list(getattr(_spec, "submodule_search_locations", None) or [])
_handles = []
if _locs:
    _pkg = _locs[0]
    for _d in (_pkg, os.path.dirname(_pkg),
               os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")):
        if os.path.isdir(_d):
            try:
                _handles.append(os.add_dll_directory(_d))
            except OSError:
                pass
    os.environ["QT_PLUGIN_PATH"] = os.path.join(_pkg, "plugins")
    os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH",
                          os.path.join(_pkg, "plugins", "platforms"))

from PySide6.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase  # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402
from qfluentwidgets import Theme, setTheme, setThemeColor, setFontFamilies  # noqa: E402

from core.design_tokens import ACCENT_FALLBACK, ui_color  # noqa: E402
from main_window.hub_pages import AboutPage  # noqa: E402

OUT_DIR = os.path.join(ROOT, "tools", "_scratch", "shots")


def _load_cjk_font(app: QApplication) -> str:
    """offscreen 环境常缺系统中文字体，显式加载随包分发的思源黑体避免方框字。"""
    font_path = os.path.join(ROOT, "resource", "SourceHanSansCN-Regular.ttf")
    fid = QFontDatabase.addApplicationFont(font_path)
    families = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
    if families:
        family = families[0]
        setFontFamilies([family], save=False)
        font = QFont(family)
        font.setPixelSize(14)
        app.setFont(font)
        return family
    return ""


def _render(host_app: QApplication, name: str, theme, width: int, height: int) -> list:
    setTheme(theme, lazy=True)
    setThemeColor(ACCENT_FALLBACK, lazy=True)
    dark = theme == Theme.DARK

    host = QWidget()
    host.setObjectName("aboutShotHost")
    host.setStyleSheet(
        f"QWidget#aboutShotHost {{ background-color: {ui_color('page', dark)}; }}")
    host.resize(width, height)

    page = AboutPage(host)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(page)
    host.show()
    for _ in range(8):
        host_app.processEvents()

    paths = []
    viewport_path = os.path.join(OUT_DIR, f"about_{name}.png")
    host.grab().save(viewport_path)
    paths.append(viewport_path)

    # 把宿主撑到内容完整高度再 grab：比直接 body.grab() 可靠（子控件无透明底伪影）
    full_h = max(height, int(page.body.sizeHint().height()))
    host.resize(width, full_h)
    for _ in range(6):
        host_app.processEvents()
    body_path = os.path.join(OUT_DIR, f"about_{name}_full.png")
    host.grab().save(body_path)
    paths.append(body_path)

    # 折叠态也留一张，确认概要卡折叠交互与布局回缩
    host.resize(width, height)
    page.btn_toggle_details.click()
    for _ in range(4):
        host_app.processEvents()
    if name in ("dark", "light"):
        collapsed_path = os.path.join(OUT_DIR, f"about_{name}_collapsed.png")
        host.grab().save(collapsed_path)
        paths.append(collapsed_path)

    host.close()
    page.deleteLater()
    host.deleteLater()
    host_app.processEvents()
    return paths


def _render_dialog(app: QApplication) -> str:
    """旧 AboutDialog（紧凑复用 AboutView）留一张深色冒烟图，确认弹窗内可滚动。"""
    from main_window.ui.about_dialog import AboutDialog

    setTheme(Theme.DARK, lazy=True)
    setThemeColor(ACCENT_FALLBACK, lazy=True)
    host = QWidget()
    host.resize(1000, 680)
    host.show()
    dlg = AboutDialog(host)
    dlg.show()
    # MaskDialogBase.showEvent 带 200ms 透明度淡入，processEvents 不推进真实时钟，须真等动画完成
    loop = QEventLoop()
    QTimer.singleShot(320, loop.quit)
    loop.exec()
    app.processEvents()
    path = os.path.join(OUT_DIR, "about_dialog_dark.png")
    # MessageBoxBase 是独立顶层遮罩窗口（含半透明 windowMask 与居中卡片），需直接 grab dlg
    dlg.grab().save(path)
    dlg.close()
    dlg.deleteLater()
    host.close()
    host.deleteLater()
    app.processEvents()
    return path


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    family = _load_cjk_font(app)
    print("字体:", family or "系统默认")

    saved = []
    saved += _render(app, "dark", Theme.DARK, 1360, 900)
    saved += _render(app, "light", Theme.LIGHT, 1360, 900)
    saved += _render(app, "narrow", Theme.DARK, 640, 860)
    saved.append(_render_dialog(app))

    for path in saved:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            print("截图缺失或为空:", path)
            return 1
        print("已保存:", path)
    return 0


if __name__ == "__main__":
    rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # 离屏退出避免 qfw 遗留定时器在析构期触发 fastfail
    os._exit(rc)
