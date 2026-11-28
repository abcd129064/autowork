# -*- coding: utf-8 -*-
"""设置对话框与内联外观回调（G5/G6）。

从 main_window.ui_mixin 下沉：快捷键修改对话框、主题强调色选择/还原，
以及设置页外观行的三个内联回调（字号/字体/缩放）。

所有函数只通过 host 的属性/方法工作，不 import 主窗口；UIMixin 保留同名
薄委托，外部回调与旧属性路径不变。G7/G12 的旧弹窗仍是死代码，未迁入本模块。
"""

from PySide6.QtWidgets import QHBoxLayout
from qfluentwidgets import MessageBoxBase, BodyLabel, ColorDialog, setThemeColor

from core.theme_policy import DEFAULT_THEME_COLOR

from .shortcut_edit import _ShortcutKeyEdit


def modify_shortcuts(host):
    """弹出快捷键修改对话框（Fluent MessageBoxBase）。

    只有点「确定」才写配置：快捷键是全局副作用，边改边生效会在用户还没
    想好时就顶掉旧键位。
    """

    class ShortcutDialog(MessageBoxBase):
        def __init__(self, parent, fields):
            super().__init__(parent)
            self.titleLabel = BodyLabel("修改快捷键", self)
            self.viewLayout.addWidget(self.titleLabel)
            self.editors = {}
            for label, key, default in fields:
                row = QHBoxLayout()
                lbl = BodyLabel(label + ":", self)
                lbl.setFixedWidth(80)
                row.addWidget(lbl)
                edit = _ShortcutKeyEdit(default, self)
                edit.setMinimumWidth(180)
                row.addWidget(edit)
                # 以配置键为索引存编辑器：确定时直接按键取值，不依赖行序
                self.editors[key] = edit
                self.viewLayout.addLayout(row)

    # 字段表集中在这里维护：新增快捷键只加一行，对话框与编辑器索引自动跟上
    sc = host._get_shortcut_settings()
    fields = [
        ("刷新", "shortcut_flush", sc["shortcut_flush"]),
        ("播放/结束", "shortcut_start", sc["shortcut_start"]),
        ("打开目录", "shortcut_open_dir", sc["shortcut_open_dir"]),
        ("暂停/恢复", "shortcut_pause", sc["shortcut_pause"]),
        ("聚焦帧输入", "shortcut_focus_frame", sc["shortcut_focus_frame"]),
        ("启动三端", "shortcut_start_three", sc["shortcut_start_three"]),
        ("查看CPP日志", "shortcut_open_daily", sc["shortcut_open_daily"]),
        ("打开配置", "shortcut_open_config", sc["shortcut_open_config"]),
        ("P2P面板", "shortcut_p2p_panel", sc["shortcut_p2p_panel"]),
        # 需求21：跑视频与售后面板的快捷入口
        ("跑视频面板", "shortcut_ledger_panel", sc["shortcut_ledger_panel"]),
        ("售后面板", "shortcut_aftersale_panel", sc["shortcut_aftersale_panel"]),
        ("运维面板", "shortcut_table_panel", sc["shortcut_table_panel"]),
    ]
    dlg = ShortcutDialog(host, fields)
    dlg.yesButton.setText("确定")
    dlg.cancelButton.setText("取消")
    dlg.widget.setMinimumWidth(340)
    if dlg.exec():
        new_sc = {k: v.keySequence().toString() for k, v in dlg.editors.items()}
        host._save_settings(new_sc)
        # 保存后必须重新注册：QShortcut 已按旧序列绑定，不重建则新键不生效
        host._init_shortcuts()
        host._append_log(f"[配置] 已更新快捷键: {new_sc}")


def theme_color(host):
    """弹出主题强调色选择对话框（Fluent ColorDialog）：选择后全局即时生效并持久化。"""
    # 局部导入 QColor：其余路径用不到它，放顶层会拖慢设置页的导入
    from PySide6.QtGui import QColor
    current = QColor(host._theme_color)
    dlg = ColorDialog(current, "选择主题强调色", host)
    if dlg.exec():
        apply_theme_color_set(host, dlg.color.name())


def theme_color_reset(host):
    """还原默认主题强调色：立即应用并持久化。"""
    default = DEFAULT_THEME_COLOR
    # 大小写不敏感比较：用户可能从小写 hex 粘贴，值相同就没必要重复写盘
    if host._theme_color.lower() == default.lower():
        host._append_log("[配置] 主题强调色已是默认色，无需还原")
        host._show_info_bar("当前已是默认主题强调色", "info")
        return
    apply_theme_color_set(host, default)


def apply_theme_color_set(host, color):
    """应用主题强调色：持久化 + 全局即时生效 + 日志/通知（选色与还原默认共用）。"""
    # 先更新内存值再落盘：_apply_theme 会读 host._theme_color 重新拼 QSS，
    # 顺序反了会短暂应用旧色，日志也会与实际界面不一致
    host._theme_color = color
    host._save_settings({"theme_color": color})
    setThemeColor(color, lazy=True)
    # setThemeColor 只改 Fluent 控件的调色板；全局 QSS 里的强调色是字符串锚点，
    # 必须再跑一次 _apply_theme 重新替换，否则已加载的样式表还是旧色
    host._apply_theme()
    host._append_log(f"[配置] 已更新主题强调色: {color}")
    host._show_info_bar(f"[配置] 已更新主题强调色: {color}")


def set_font_size_inline(host, val):
    """内联字号回调（设置页 SpinBox 直接改动；字号弹窗确定也走此单源逻辑）。

    入参统一 int() 强转：SpinBox 的信号在部分 Qt 版本会带出 float，直接写进
    配置会让下次启动拼出 "12.0pt" 这类非法 QSS。
    """
    val = int(val)
    host._save_settings({"font_size": val})
    host._apply_font_size()
    host._append_log(f"[配置] 已更新字号: {val}pt")
    host._show_info_bar(f"[配置] 已更新字号: {val}pt")


def set_font_family_inline(host, family):
    """内联字体回调（family 传空串 = 恢复默认字体族；字体弹窗确定同源）。"""
    # 空串是合法值，代表「跟随系统默认字体」，不能当非法输入拦掉
    host._save_settings({"font_family": family})
    host._apply_font_family()
    # 空串在日志里显示成「默认」比空白更易读
    label = family if family else "默认"
    host._append_log(f"[配置] 已更新字体: {label}")
    host._show_info_bar(f"[配置] 已更新字体: {label}")


def set_dpi_scale_inline(host, val):
    """内联缩放回调：持久化并提示重启后生效。

    缩放只在启动时读入并据此重建布局，运行中改值不会重排已有控件，所以
    必须显式提示重启，避免用户误以为设置没保存而反复点击。
    """
    val = int(val)
    host._save_settings({"dpi_scale": val})
    host._append_log(f"[配置] 已设置缩放: {val}%（重启后生效）")
    host._show_info_bar(f"[配置] 已设置缩放: {val}%,需重启")


class SettingsDialogsMixin:
    """UIMixin 的设置对话框入口：方法体仍转交本模块的函数，入口名保持不变。

    2026-11-30 由 main_window/ui_mixin.py 下沉，直接调用本模块的同名函数，
    既有测试对模块函数的 monkeypatch 照常生效；跨职责调用仍走 self，
    子 mixin 之间不互相 import。
    """

    # 下面这批入口的实现都在本模块，菜单 Action 按方法名连接；
    # 改名或删方法会让菜单项静默失效，Qt 连不上槽是不抛异常的

    def _on_modify_shortcuts(self):
        """弹出快捷键修改对话框（实现见 ui.settings_dialogs）。"""
        return modify_shortcuts(self)

    def _on_theme_color(self):
        """弹出主题强调色选择对话框（实现见 ui.settings_dialogs）。"""
        return theme_color(self)

    def _on_theme_color_reset(self):
        """还原默认主题强调色（实现见 ui.settings_dialogs）。"""
        return theme_color_reset(self)

    def _apply_theme_color_set(self, color):
        """应用主题强调色（实现见 ui.settings_dialogs）。"""
        return apply_theme_color_set(self, color)

    def _set_font_size_inline(self, val):
        """内联字号回调（实现见 ui.settings_dialogs）。"""
        return set_font_size_inline(self, val)

    def _set_font_family_inline(self, family):
        """内联字体回调（实现见 ui.settings_dialogs）。"""
        return set_font_family_inline(self, family)

    def _set_dpi_scale_inline(self, val):
        """内联缩放回调（实现见 ui.settings_dialogs）。"""
        return set_dpi_scale_inline(self, val)
