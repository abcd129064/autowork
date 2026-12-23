"""冒烟：离屏构造关于页与关于弹窗，校验 GPL 文案、链接、开源库与更新按钮在位。

背景：AGENTS.md §5.1 记录解释器依赖分裂；脚本自带 PySide6 DLL 内联引导。
用法：QT_QPA_PLATFORM=offscreen C:\\Users\\shen_zhe\\miniconda3\\python.exe tools/smoke/smoke_about_license.py
产物：stdout，退出码 0=通过
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# 内联引导：把 PySide6 自带 Qt 目录加入 DLL 搜索路径
import importlib.util

_handles = []
_spec = importlib.util.find_spec("PySide6")
_locs = list(getattr(_spec, "submodule_search_locations", None) or [])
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

from PySide6.QtWidgets import QApplication, QFrame, QLabel, QWidget  # noqa: E402
from main_window.ui_mixin import (AboutDialog,  # noqa: E402
                                  ABOUT_LINKS, ABOUT_OSS_LIBS)
from main_window.hub_pages import AboutPage  # noqa: E402


def main() -> int:
    app = QApplication.instance() or QApplication(list(sys.argv[:1]))
    # MessageBoxBase 构造函数里会读 parent.width()，不能传 None
    host = QWidget()
    host.resize(900, 650)
    host.show()

    rc = 0

    dlg = AboutDialog(host)
    blob = " ".join(l.text() for l in dlg.findChildren(QLabel))
    for key in ("GPL", "licenses/", "石睿轩"):
        if key not in blob:
            print(f"弹窗缺失: {key}")
            rc = 1
    if "PyQt-Fluent-Widgets" in [t for t, _ in ABOUT_OSS_LIBS]:
        print("残留旧库名 PyQt-Fluent-Widgets")
        rc = 1
    if not any("GPL" in t for t, _ in ABOUT_LINKS):
        print("链接区缺许可证条目")
        rc = 1
    print("链接区:", [t for t, _ in ABOUT_LINKS])
    print("开源库区:", [t for t, _ in ABOUT_OSS_LIBS])
    print("弹窗底部文本:", blob[-160:])

    # 底部导航真实 AboutPage：头部同设置页、链接与开源库分组在位、更新链路可用
    page = AboutPage()
    page.resize(1100, 850)
    page.show()
    for _ in range(6):
        app.processEvents()
    page_blob = " ".join(l.text() for l in page.findChildren(QLabel))
    for key in ("GPL", "licenses/", "石睿轩", "链接", "开放源代码库", "关于"):
        if key not in page_blob:
            print(f"关于页缺失: {key}")
            rc = 1
    if page.findChildren(QFrame, "aboutHeroBanner"):
        print("关于页仍残留横幅色块（应为设置页同款纯文字头部）")
        rc = 1
    if page.body.width() != page.scroll_area.viewport().width():
        print(f"关于页横向溢出: body={page.body.width()} vp={page.scroll_area.viewport().width()}")
        rc = 1
    if not (page.btn_license_dir.width() > 0 and page.btn_license.width() > 0):
        print("许可证链接/目录按钮宽度为 0")
        rc = 1

    calls = []
    page.on_check_update = lambda: calls.append(1)
    page.btn_check_update.click()
    page.set_checking(True)
    disabled_ok = not page.btn_check_update.isEnabled() and page.update_status.text() == "正在检查更新…"
    page.btn_check_update.click()
    page.set_checking(False)
    page.show_check_result("已是最新版本 0.0.0", "success")
    if calls != [1] or not disabled_ok or page.update_status.text() != "已是最新版本 0.0.0":
        print(f"检查更新状态机异常: calls={calls} disabled_ok={disabled_ok} status={page.update_status.text()}")
        rc = 1

    page.copy_timer.stop()
    page.close()
    page.deleteLater()
    dlg.about_view.copy_timer.stop()
    dlg.close()
    dlg.deleteLater()
    host.close()
    host.deleteLater()
    app.processEvents()

    print("PASS" if rc == 0 else "FAIL")
    sys.stdout.flush()
    sys.stderr.flush()
    return rc


if __name__ == "__main__":
    # 离屏退出不走遗留定时器/句柄析构，避免已知 fastfail 噪声影响退出码
    os._exit(main())
