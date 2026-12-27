# -*- coding: utf-8 -*-
"""SSH 面板 Xshell 手感增强的离屏视觉与布局冒烟（注册真实字体，可截图验收）。

背景：Qt 的 offscreen 平台默认找不到系统字体目录，直接 grab() 出来全是豆腐块。
本脚本先用 QFontDatabase.addApplicationFont 显式加载 simsun.ttc（含 NSimSun/SimSun）
与 msyh.ttc（Microsoft YaHei），再把带 ANSI 颜色的仿真 bash 会话、Ctrl+F 搜索高亮、
亮色配色、窄窗口与全屏沉浸模式渲染成 PNG，并断言控件几何互不重叠/裁切。

运行（全依赖解释器，仓库根执行）：
    QT_QPA_PLATFORM=offscreen <python> tools/smoke/smoke_ssh_xshell_visual.py

截图默认输出到 tools/_scratch/xshell_visual/（不入库）。
退出码：0 全部通过 / 1 存在失败断言。
"""

import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QKeyEvent, QColor
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget
from PySide6.QtCore import QEvent

from core import app_settings

_failures = []


def check(ok: bool, label: str):
    tag = "[通过]" if ok else "[失败]"
    print(f"  {tag} {label}")
    if not ok:
        _failures.append(label)


def _pump(qapp, ms=80):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.004)


class _FakeSession:
    def __init__(self):
        self.sent = []

    def send(self, d):
        self.sent.append(d)

    def set_encoding(self, e):
        return e

    def resize(self, c, r):
        pass

    def take_output(self):
        return ""

    def stop(self, join_timeout=0.0):
        pass


def _seed_terminal_stream():
    """仿真一段有颜色、中文、宽表格与错误日志的 bash 输出。"""
    lines = [
        "\x1b]7;file://srv/opt/snooker\x07",
        "\x1b[32mroot@srv\x1b[0m:\x1b[34m/opt/snooker\x1b[0m$ ls -la\r\n",
        "total 68\r\n",
        "drwxr-xr-x  5 root root 4096 Dec 27 10:12 \x1b[1;34m.\x1b[0m\r\n",
        "drwxr-xr-x  4 root root 4096 Dec 26 18:40 \x1b[1;34m..\x1b[0m\r\n",
        "-rw-r--r--  1 root root  312 Dec 26 09:00 config.yaml\r\n",
        "-rwxr-xr-x  1 root root 18240 Dec 26 09:00 \x1b[1;32msnooker_agent\x1b[0m\r\n",
        "-rw-r--r--  1 root root  852 Dec 27 10:10 \x1b[36m运行日志说明.txt\x1b[0m\r\n",
        "\x1b[32mroot@srv\x1b[0m:\x1b[34m/opt/snooker\x1b[0m$ journalctl -u snooker -n 8 --no-pager\r\n",
        "Dec 27 10:12:01 srv snooker[1842]: INFO  worker pool ready (8 threads)\r\n",
        "Dec 27 10:12:03 srv snooker[1842]: WARNING reconnect attempt 1 to 10.0.0.8\r\n",
        "Dec 27 10:12:04 srv snooker[1842]: \x1b[31merror\x1b[0m dial tcp 10.0.0.8:443: i/o timeout\r\n",
        "Dec 27 10:12:05 srv snooker[1842]: \x1b[31mERROR\x1b[0m upload chunk failed, retry in 2s\r\n",
        "Dec 27 10:12:06 srv snooker[1842]: \x1b[31merror\x1b[0m checksum mismatch: /data/v001.mp4\r\n",
        "Dec 27 10:12:08 srv snooker[1842]: INFO  recovered from transient error (3 errors total)\r\n",
        "文档: https://example.com/docs/troubleshoot?id=snk-1, 查看详情。\r\n",
        "\x1b[32mroot@srv\x1b[0m:\x1b[34m/opt/snooker\x1b[0m$ ",
    ]
    return "".join(lines)


def main() -> int:
    qapp = QApplication.instance() or QApplication(sys.argv[:1])
    for fp in ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/msyh.ttc"):
        if os.path.exists(fp):
            QFontDatabase.addApplicationFont(fp)

    import core.acrylic_patch  # noqa: F401  qfluentwidgets 前置补丁
    from windows.remote_session import ssh_terminal as st

    out_dir = os.path.join(ROOT, "tools", "_scratch", "xshell_visual")
    os.makedirs(out_dir, exist_ok=True)

    # 隔离配置与目录：全程内存字典 + _scratch，绝不写真实 config/ 或 logs/
    store = {}
    orig = (app_settings.get_merged, app_settings.get, app_settings.set,
            st.get_app_dir, st.SSHTerminalPanel._connect_ssh)
    app_settings.get_merged = lambda: dict(store)
    app_settings.get = lambda k, d=None: store.get(k, d)
    app_settings.set = lambda k, v: store.__setitem__(k, v)
    st.get_app_dir = lambda: os.path.join(ROOT, "tools", "_scratch", "xshell_visual", "appdir")
    st.SSHTerminalPanel._connect_ssh = lambda self: None

    holder = QWidget()
    holder.resize(1120, 720)
    lay = QVBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)

    panel = st.SSHTerminalPanel("10.0.0.8", 22, "root", "pw", server_name="snk_1")
    lay.addWidget(panel)
    panel._shell_session = _FakeSession()
    panel._client = SimpleNamespace()
    panel._channel = SimpleNamespace(closed=False)
    panel._disconnected = False
    panel._terminal.set_input_enabled(True)
    panel._set_health("green", "已连接")
    panel._forensic_btn.setEnabled(True)
    panel._reconnect_bar.hide()
    # 关掉光标闪烁保证截图相位恒定（实心亮块）
    panel._terminal.set_blink_enabled(False)

    try:
        holder.show()
        _pump(qapp, 120)
        panel._terminal.write_output(_seed_terminal_stream())
        panel._terminal._render()
        panel._terminal.scroll_to_bottom()
        panel._terminal.setFocus()
        _pump(qapp, 80)

        print("## 场景 1：默认深色配色 + 快捷命令栏 + 底部工具栏")
        shot1 = os.path.join(out_dir, "01_default_dark.png")
        holder.grab().save(shot1)
        t = panel._terminal
        check(t.palette_name == "深色经典", "默认配色仍是深色经典")
        check(t._cursor_overlay_rect() is not None, "Overlay 光标矩形存在（不含在 HTML 文本里）")
        check(not panel._quick_cmd_bar.isHidden(), "快捷命令栏默认可见")
        check(not panel._bottom_bar_widget.isHidden(), "原底部工具栏完整可见")
        qbar_bottom = panel._quick_cmd_bar.geometry().bottom()
        first_btn_top = panel._cmd_menu_btn.geometry().top()
        check(qbar_bottom < first_btn_top,
              f"快捷命令栏与底部按钮行纵向不重叠（qbar bottom={qbar_bottom} < btn top={first_btn_top}）")

        print("## 场景 2：Ctrl+F 搜索高亮（当前亮黄/其它暗金 + 计数与回绕）")
        t.open_search()
        n = t.search("error")
        _pump(qapp, 80)
        shot2 = os.path.join(out_dir, "02_search_bar.png")
        holder.grab().save(shot2)
        check(t.search_bar_visible, "搜索条可见")
        check(n >= 4, f"搜到回滚与屏幕中的大小写混合命中: n={n}")
        sb_rect = t._search_bar.geometry()
        check(sb_rect.right() <= t.width() and sb_rect.top() >= 0,
              f"搜索条浮在视口内部不越界: {sb_rect}")
        cur_es = [es for es in t.extraSelections()]
        check(0 < len(cur_es) <= 200, f"ExtraSelection 高亮数量受控: {len(cur_es)}")

        t.close_search()
        _pump(qapp, 30)
        check(not t.search_bar_visible and len(t.extraSelections()) == 0, "关闭搜索后高亮清空")

        print("## 场景 3：切换亮色经典配色（含已有 SGR 颜色即时映射）")
        t.set_palette("亮色经典", emit=False)
        _pump(qapp, 60)
        shot3 = os.path.join(out_dir, "03_light_palette.png")
        holder.grab().save(shot3)
        check(t._bg == "#fbfbfd", "亮色经典背景生效")
        # 再切回深色，作为全屏基准
        t.set_palette("Solarized Dark", emit=False)
        _pump(qapp, 50)
        shot3b = os.path.join(out_dir, "03b_solarized_dark.png")
        holder.grab().save(shot3b)

        print("## 场景 4：窄窗口（760px）布局检查")
        t.set_palette("深色经典", emit=False)
        holder.resize(760, 560)
        _pump(qapp, 100)
        shot4 = os.path.join(out_dir, "04_narrow_760.png")
        holder.grab().save(shot4)
        check(qbar_bottom != panel._cmd_menu_btn.geometry().top()
              and panel._quick_cmd_bar.geometry().bottom() < panel._cmd_menu_btn.geometry().top(),
              "窄窗口下快捷命令栏与底部按钮行仍不重叠")
        check(panel._quick_cmd_edit.width() >= 140,
              f"窄窗口下快捷输入框仍有可用宽度: {panel._quick_cmd_edit.width()}")

        print("## 场景 5：RemoteSessionWindow 内的 F11 沉浸全屏与 Esc 恢复")
        from windows.remote_session.remote_session_window import RemoteSessionWindow
        holder.close()
        rw = RemoteSessionWindow()
        # 替换 holder 中的面板宿主：直接用 rw 承载新面板避免 QObject 跨父重设警告
        rw_holder_panel = st.SSHTerminalPanel("10.0.0.8", 22, "root", "pw", server_name="snk_fs")
        rw_holder_panel._shell_session = _FakeSession()
        rw_holder_panel._client = SimpleNamespace()
        rw_holder_panel._channel = SimpleNamespace(closed=False)
        rw_holder_panel._disconnected = False
        rw_holder_panel._terminal.set_input_enabled(True)
        rw_holder_panel._terminal.set_blink_enabled(False)
        rw_holder_panel._set_health("green", "已连接")
        rw_holder_panel._forensic_btn.setEnabled(True)
        rw_holder_panel._terminal.write_output(_seed_terminal_stream())
        rw_holder_panel._terminal._render()
        rw.add_session(rw_holder_panel, title="SSH - snk_fs")
        rw.show()
        _pump(qapp, 120)
        try:
            rw_holder_panel._toggle_fullscreen()
            _pump(qapp, 100)
            check(rw._terminal_immersive is True, "会话窗口进入沉浸态")
            check(rw.titleBar.isHidden() and rw._tab_widget.tabBar.isHidden(),
                  "全屏下标题栏与标签栏隐藏")
            check(rw_holder_panel._bottom_bar_widget.isHidden(), "全屏下面板底部工具栏隐藏")
            shot5 = os.path.join(out_dir, "05_immersive_fullscreen.png")
            rw.grab().save(shot5)

            # Esc 退出全屏
            ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier, "")
            rw_holder_panel._terminal.keyPressEvent(ev)
            _pump(qapp, 100)
            check(not rw._terminal_immersive, "Esc 退出沉浸态")
            check(rw.titleBar.isVisible() and rw._tab_widget.tabBar.isVisible(),
                  "退出全屏后标题栏与标签栏恢复")
            check(not rw_holder_panel._bottom_bar_widget.isHidden(), "退出全屏后底部工具栏恢复")
        finally:
            rw.close()
            rw.deleteLater()
            _pump(qapp, 80)

        holder.deleteLater()
    finally:
        (app_settings.get_merged, app_settings.get, app_settings.set,
         st.get_app_dir, st.SSHTerminalPanel._connect_ssh) = orig
        _pump(qapp, 50)

    print(f"\n截图目录: {out_dir}")
    if _failures:
        print(f"结论：失败 {len(_failures)} 项 -> {_failures}")
        return 1
    print("结论：全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
