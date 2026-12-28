# -*- coding: utf-8 -*-
"""设置对话框与内联外观回调：从 main_window.ui_mixin 下沉：快捷键修改对话框、主题强调色选择/还原，以及设置页外观行的三个内联回调。"""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout
from qfluentwidgets import MessageBoxBase, BodyLabel, CaptionLabel, ColorDialog, PushButton

from core.design_tokens import SEMANTIC
from core.theme_policy import DEFAULT_THEME_COLOR
from main_window.shortcut_policy import (
    SHORTCUT_DEFAULTS, SHORTCUT_GROUP_LABELS, SHORTCUT_SPECS, validate_shortcuts,
)

from .shortcut_edit import _ShortcutKeyEdit


def modify_shortcuts(host):
    """弹出快捷键修改对话框。只有点「确定」且通过冲突校验才写配置并重建快捷键。"""

    class ShortcutDialog(MessageBoxBase):
        def __init__(self, parent, current_sc):
            super().__init__(parent)
            self.titleLabel = BodyLabel("修改快捷键", self)
            self.viewLayout.addWidget(self.titleLabel)
            self.viewLayout.setSpacing(8)
            self.editors = {}

            for scope in ("workbench", "window"):
                group_lbl = BodyLabel(SHORTCUT_GROUP_LABELS[scope], self)
                group_lbl.setStyleSheet("font-weight: 600;")
                self.viewLayout.addWidget(group_lbl)
                for spec in SHORTCUT_SPECS:
                    if spec.scope != scope:
                        continue
                    row = QHBoxLayout()
                    lbl = BodyLabel(spec.label + "：", self)
                    lbl.setFixedWidth(80)
                    row.addWidget(lbl)
                    edit = _ShortcutKeyEdit(current_sc.get(spec.key, spec.default), self)
                    edit.setFixedHeight(32)
                    edit.setMinimumWidth(180)
                    row.addWidget(edit)
                    self.editors[spec.key] = edit
                    self.viewLayout.addLayout(row)

            self.errorLabel = CaptionLabel("", self)
            self.errorLabel.setStyleSheet(f"color: {SEMANTIC['danger']};")
            self.errorLabel.setWordWrap(True)
            self.errorLabel.setVisible(False)
            self.viewLayout.addWidget(self.errorLabel)

            self.resetButton = PushButton("恢复默认", self.buttonGroup)
            self.resetButton.clicked.connect(self._reset_defaults)
            self.buttonLayout.insertWidget(0, self.resetButton, 1, Qt.AlignVCenter)

            for edit in self.editors.values():
                edit.textChanged.connect(self._clear_error)

        def _clear_error(self, *_args):
            self.errorLabel.setText("")
            self.errorLabel.setVisible(False)

        def _reset_defaults(self):
            for key, default in SHORTCUT_DEFAULTS.items():
                self.editors[key].setSequence(default)
            self._clear_error()

        def validate(self):
            new_sc = {k: ed.keySequence().toString() for k, ed in self.editors.items()}
            errs = validate_shortcuts(new_sc)
            if not errs:
                self._clear_error()
                return True
            for spec in SHORTCUT_SPECS:
                if spec.key in errs:
                    self.errorLabel.setText(f"{spec.label}：{errs[spec.key]}")
                    self.errorLabel.setVisible(True)
                    self.editors[spec.key].setFocus()
                    self.editors[spec.key].selectAll()
                    break
            return False

    sc = host._get_shortcut_settings()
    dlg = ShortcutDialog(host, sc)
    dlg.yesButton.setText("确定")
    dlg.cancelButton.setText("取消")
    dlg.widget.setMinimumWidth(360)
    if dlg.exec():
        new_sc = {k: v.keySequence().toString() for k, v in dlg.editors.items()}
        errs = validate_shortcuts(new_sc)
        if errs:
            # 双保险：即使外部绕过对话框 validate 强行走完 exec，也不能把歧义键写进配置
            first_err = next(
                (f"{s.label}：{errs[s.key]}" for s in SHORTCUT_SPECS if s.key in errs),
                next(iter(errs.values()), "键位冲突"))
            host._append_log(f"[快捷键] 配置未保存，存在键位冲突: {errs}")
            if hasattr(host, "_show_info_bar"):
                host._show_info_bar(first_err, "warning")
            return
        host._save_settings(new_sc)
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
