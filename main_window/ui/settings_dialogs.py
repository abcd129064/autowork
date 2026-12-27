# -*- coding: utf-8 -*-
"""设置对话框与内联外观回调：从 main_window.ui_mixin 下沉：快捷键修改对话框、主题强调色选择/还原，以及设置页外观行的三个内联回调。"""

from PySide6.QtWidgets import QHBoxLayout
from qfluentwidgets import MessageBoxBase, BodyLabel, ColorDialog

from core.theme_policy import DEFAULT_THEME_COLOR

from .shortcut_edit import _ShortcutKeyEdit


def modify_shortcuts(host):
    """弹出快捷键修改对话框。只有点「确定」才写配置：快捷键是全局副作用，边改边生效会在用户还没想好时就顶掉旧键位。"""

    class ShortcutDialog(MessageBoxBase):
        def __init__(self, parent, fields):
            # 连续完成业务方法调用以及界面控件，每一步都在为下一句做铺垫
            super().__init__(parent)
            self.titleLabel = BodyLabel("修改快捷键", self)
            self.viewLayout.addWidget(self.titleLabel)
            self.editors = {}
            for label, key, default in fields:
                # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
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
        # 需求 21：跑视频与售后面板的快捷入口
        ("跑视频面板", "shortcut_ledger_panel", sc["shortcut_ledger_panel"]),
        ("售后面板", "shortcut_aftersale_panel", sc["shortcut_aftersale_panel"]),
        ("运维面板", "shortcut_table_panel", sc["shortcut_table_panel"]),
    ]
    dlg = ShortcutDialog(host, fields)
    dlg.yesButton.setText("确定")
    dlg.cancelButton.setText("取消")
    dlg.widget.setMinimumWidth(340)
    if dlg.exec():
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        new_sc = {k: v.keySequence().toString() for k, v in dlg.editors.items()}
        host._save_settings(new_sc)
        # 保存后必须重新注册：QShortcut 已按旧序列绑定，不重建则新键不生效
        host._init_shortcuts()
        host._append_log(f"[配置] 已更新快捷键: {new_sc}")


def theme_color(host):
    """弹出主题强调色选择对话框：选择后全局即时生效并持久化。"""
    # 局部导入 QColor：其余路径用不到它，放顶层会拖慢设置页的导入
    from PySide6.QtGui import QColor
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    current = QColor(host._theme_color)
    dlg = ColorDialog(current, "选择主题强调色", host)
    if dlg.exec():
        apply_theme_color_set(host, dlg.color.name())


def theme_color_reset(host):
    """还原默认主题强调色：立即应用并持久化。"""
    default = DEFAULT_THEME_COLOR
    # 大小写不敏感比较：用户可能从小写 hex 粘贴，值相同就没必要重复写盘
    if host._theme_color.lower() == default.lower():
        # 把当前结果反馈给用户并记进日志，出了问题好回溯
        host._append_log("[配置] 主题强调色已是默认色，无需还原")
        host._show_info_bar("当前已是默认主题强调色", "info")
        return
    apply_theme_color_set(host, default)


def apply_theme_color_set(host, color):
    """应用主题强调色：持久化 + 原子全局即时生效 + 日志/通知。"""
    # 先更新内存值再落盘：_apply_theme 会读配置拼 QSS，顺序反了会应用旧色
    host._theme_color = color
    host._save_settings({"theme_color": color})
    # 不再单独先调 setThemeColor：
    # _apply_theme 在一次冻结绘制事务内同时应用新强调色与当前主题模式，只刷一次
    host._apply_theme()
    host._append_log(f"[配置] 已更新主题强调色: {color}")
    host._show_info_bar(f"[配置] 已更新主题强调色: {color}")


def set_font_size_inline(host, val):
    """内联字号回调。入参统一 int() 强转：SpinBox 的信号在部分 Qt 版本会带出 float，直接写进配置会让下次启动拼出 "12.0pt" 这类非法 QSS。"""
    # 连续完成业务方法调用以及日志和用户提示，每一步都在为下一句做铺垫
    val = int(val)
    host._save_settings({"font_size": val})
    host._apply_font_size()
    host._append_log(f"[配置] 已更新字号: {val}pt")
    host._show_info_bar(f"[配置] 已更新字号: {val}pt")


def set_font_family_inline(host, family):
    """内联字体回调。"""
    # 空串是合法值，代表「跟随系统默认字体」，不能当非法输入拦掉
    host._save_settings({"font_family": family})
    host._apply_font_family()
    # 空串在日志里显示成「默认」比空白更易读
    label = family if family else "默认"
    host._append_log(f"[配置] 已更新字体: {label}")
    host._show_info_bar(f"[配置] 已更新字体: {label}")


def set_dpi_scale_inline(host, val):
    """内联缩放回调：持久化并提示重启后生效。缩放只在启动时读入并据此重建布局，运行中改值不会重排已有控件，所以必须显式提示重启，避免用户误以为设置没保存而反复点击。"""
    # 把日志和用户提示和中间变量计算放在一起做，处理完的结果直接给后面用
    val = int(val)
    host._save_settings({"dpi_scale": val})
    host._append_log(f"[配置] 已设置缩放: {val}%（重启后生效）")
    host._show_info_bar(f"[配置] 已设置缩放: {val}%,需重启")


class SettingsDialogsMixin:
    """UIMixin 的设置对话框入口：方法体仍转交本模块的函数，入口名保持不变。"""

    # 下面这批入口的实现都在本模块，菜单 Action 按方法名连接；改名或删方法会让菜单项静默失效，Qt 连不上槽是不抛异常的

    def _on_modify_shortcuts(self):
        """弹出快捷键修改对话框。"""
        return modify_shortcuts(self)

    def _on_theme_color(self):
        """弹出主题强调色选择对话框。"""
        return theme_color(self)

    def _on_theme_color_reset(self):
        """还原默认主题强调色。"""
        return theme_color_reset(self)

    def _apply_theme_color_set(self, color):
        """应用主题强调色。"""
        return apply_theme_color_set(self, color)

    def _set_font_size_inline(self, val):
        """内联字号回调。"""
        return set_font_size_inline(self, val)

    def _set_font_family_inline(self, family):
        """内联字体回调。"""
        return set_font_family_inline(self, family)

    def _set_dpi_scale_inline(self, val):
        """内联缩放回调。"""
        return set_dpi_scale_inline(self, val)
