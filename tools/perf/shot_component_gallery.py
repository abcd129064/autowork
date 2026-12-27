"""组件画廊与调整后的运维管理页亮/暗主题离屏截图。

用法：python tools/perf/shot_component_gallery.py
产物：tools/_scratch/shots/gallery_*.png（已 gitignore）

隔离约定：app_dir 指向临时目录、SQLite 复制到临时文件并 checkpoint、MySQL 关闭、
主题切换显式 save=False、离屏加载随包思源黑体避免 CJK 方框字，不碰真实 config/ 与 database/。
"""
import os
import sys

os.environ["QT_QPA_PLATFORM"] = "offscreen"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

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

import shutil  # noqa: E402
import sqlite3  # noqa: E402
import tempfile  # noqa: E402

from PySide6.QtCore import QEventLoop, QThread, QTimer  # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from qfluentwidgets import Theme, setTheme, setThemeColor, setFontFamilies  # noqa: E402

OUT_DIR = os.path.join(ROOT, "tools", "_scratch", "shots")


def _pump(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QApplication.processEvents()


def _setup_isolation():
    tmp = tempfile.mkdtemp(prefix="gallery_shot_")
    os.makedirs(os.path.join(tmp, "config"), exist_ok=True)
    for f in os.listdir(os.path.join(ROOT, "config")):
        if f.endswith(".json"):
            shutil.copy2(os.path.join(ROOT, "config", f),
                         os.path.join(tmp, "config", f))
    dst = os.path.join(tmp, "tables.db")
    src = os.path.join(ROOT, "database", "tables.db")
    shutil.copyfile(src, dst)
    if os.path.exists(src + "-wal") and os.path.getsize(src + "-wal") > 0:
        shutil.copyfile(src + "-wal", dst + "-wal")
    conn = sqlite3.connect(dst)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.commit()
    conn.close()

    import core.app_paths as app_paths
    import core.app_settings as app_settings
    from database import backend, table_db

    app_paths.get_app_dir = lambda: tmp
    table_db.DB_PATH = dst
    backend.is_mysql_test_mode = lambda: False
    app_settings._cache.clear()
    app_settings.set("startup_default_page", "homeInterface")


def _load_cjk_font(app):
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


def _save(widget, name):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    pm = widget.grab()
    ok = pm.save(path)
    print(f"{'OK' if ok else 'FAIL'} {name} ({pm.width()}x{pm.height()})", flush=True)
    return path


def main():
    app = QApplication(sys.argv[:1])
    _load_cjk_font(app)
    setTheme(Theme.LIGHT, save=False, lazy=False)
    setThemeColor("#00BCD4", save=False, lazy=False)
    _setup_isolation()
    from core.switch_cn_patch import patch_switch_cn_text
    patch_switch_cn_text()

    from main_window import MainWindow
    w = MainWindow()
    w.resize(1500, 900)
    # 离屏平台没有 DWM 云母壁纸，关掉 Mica 让窗口铺纯色底，避免 grab 透明像素干扰配色
    w.setMicaEffectEnabled(False)
    w.show()
    w.navigationInterface.expand()
    _pump(600)
    if w.stackedWidget.currentWidget() is not w.homeInterface:
        w.switchTo(w.homeInterface)
        _pump(300)

    # 1. 亮色：一级导航切到组件画廊（左侧可见与运维管理同级相邻）
    w.navigationInterface.widget("componentGalleryHub").click()
    _pump(500)
    hub = w.component_gallery_hub
    _save(w, "gallery_light_tokens.png")

    hub.switchTo(hub.icon_page)
    _pump(350)
    _save(w, "gallery_light_icons.png")

    hub.switchTo(hub.qfw_page)
    qfw_tab = hub.qfw_page.ensure_built()
    _pump(350)
    _save(w, "gallery_light_qfw.png")

    qfw_tab.set_filter("", category="buttons")
    _pump(250)
    _save(w, "gallery_light_qfw_buttons.png")

    qfw_tab.set_filter("", category="windows")
    _pump(300)
    _save(w, "gallery_light_qfw_windows.png")
    qfw_tab.set_filter("", None)

    hub.switchTo(hub.custom_page)
    custom_tab = hub.custom_page.ensure_built()
    _pump(350)
    _save(w, "gallery_light_custom.png")

    custom_tab.set_filter("", category="c_table")
    _pump(300)
    _save(w, "gallery_light_custom_tables.png")

    custom_tab.set_filter("", category="c_container")
    _pump(300)
    _save(w, "gallery_light_custom_toolbar.png")

    custom_tab.set_filter("", category="c_feedback")
    _pump(300)
    _save(w, "gallery_light_custom_feedback.png")
    custom_tab.set_filter("", None)

    # 2. 弹出为独立窗口（左侧子导航形态）
    pop = w.open_hub_popout(hub)
    if pop is not None:
        pop.setMicaEffectEnabled(False)
        pop.resize(1280, 820)
        pop.show()
        pop.navigationInterface.expand()
        _pump(500)
        _save(pop, "gallery_popout_light.png")
        pop.close()
        pop.deleteLater()
        _pump(200)

    # 3. 运维管理：组件测试已移除，五个业务页签与左侧一级导航共存
    w.navigationInterface.widget("managementHub").click()
    _pump(500)
    mgmt = w.management_hub
    mgmt.switchTo(mgmt.table_page)
    w.navigationInterface.expand()
    _pump(350)
    _save(w, "management_after_light.png")

    # 4. 深色主题下核对画廊样式与自定义控件
    w.switchTo(w._hub_containers["componentGalleryHub"])
    _pump(400)
    setTheme(Theme.DARK, save=False, lazy=False)
    w.setMicaEffectEnabled(False)
    _pump(600)
    hub.switchTo(hub.tokens_page)
    _pump(300)
    _save(w, "gallery_dark_tokens.png")

    hub.switchTo(hub.qfw_page)
    _pump(300)
    _save(w, "gallery_dark_qfw.png")

    hub.switchTo(hub.custom_page)
    custom_tab.set_filter("", category="c_table")
    _pump(350)
    _save(w, "gallery_dark_custom_tables.png")

    custom_tab.set_filter("", category="c_settings")
    _pump(300)
    _save(w, "gallery_dark_custom_settings.png")

    # 恢复浅色并干净清理
    setTheme(Theme.LIGHT, save=False, lazy=False)
    _pump(300)
    stop = getattr(w, "_hub_warmup_stop", None)
    if stop is not None:
        stop.set()
    try:
        from core.frps_admin import get_frps_client
        get_frps_client().stop()
    except Exception:
        pass
    for h in list(getattr(w, "_hub_built", {}).values()):
        if h is not None:
            try:
                h.detach_workers()
            except Exception:
                pass
    for t in w.findChildren(QThread):
        t.requestInterruption()
    for t in w.findChildren(QThread):
        t.wait(1000)
    w.close()
    w.deleteLater()
    app.processEvents()
    print("DONE shots ->", OUT_DIR, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
