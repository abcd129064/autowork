# -*- coding: utf-8 -*-
"""主窗口快捷键作用域、冲突校验与裸键焦点让行规则。

Qt 6 的 QShortcutMap 对两个同时匹配的同键快捷键会判为歧义，activated 和 activatedAmbiguously 都不会落到正常槽上，
所以 Ctrl+F / Esc 这类全局候选键只允许一个 QShortcut 存在，其余作用域靠 context 与焦点位置区分。
"""

from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QLineEdit,
    QPlainTextEdit, QTextEdit,
)


@dataclass(frozen=True)
class ShortcutSpec:
    """单条可配置快捷键：配置键、界面标签、默认键位、生效作用域（workbench 或 window）。"""

    key: str
    label: str
    default: str
    scope: str


SCOPE_WORKBENCH = "workbench"
SCOPE_WINDOW = "window"

SHORTCUT_GROUP_LABELS = {
    SCOPE_WORKBENCH: "工作台",
    SCOPE_WINDOW: "主窗口",
}

# 新增可配置快捷键只在这里加一行：默认值合并、设置读取、QShortcut 注册、修改对话框自动跟随
SHORTCUT_SPECS = (
    ShortcutSpec("shortcut_flush", "刷新", "F5", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_start", "播放结束", "Space", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_open_dir", "打开目录", "Ctrl+O", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_pause", "暂停恢复", "P", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_focus_frame", "聚焦帧号", "Ctrl+G", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_start_three", "启动三端", "Ctrl+T", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_open_daily", "CPP日志", "Ctrl+L", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_p2p_panel", "P2P面板", "F9", SCOPE_WORKBENCH),
    ShortcutSpec("shortcut_ledger_panel", "跑视频", "Ctrl+1", SCOPE_WINDOW),
    ShortcutSpec("shortcut_aftersale_panel", "售后", "Ctrl+2", SCOPE_WINDOW),
    ShortcutSpec("shortcut_table_panel", "运维管理", "Ctrl+3", SCOPE_WINDOW),
    ShortcutSpec("shortcut_open_config", "打开配置", "Ctrl+,", SCOPE_WINDOW),
)

SHORTCUT_DEFAULTS = {s.key: s.default for s in SHORTCUT_SPECS}
SHORTCUT_SPEC_MAP = {s.key: s for s in SHORTCUT_SPECS}

# 主窗口自己的查找快捷键占用了 Ctrl+F：任何作用域的 QShortcut 若也用 Ctrl+F，焦点在工作台时都会与查找快捷键同时命中而变成歧义
RESERVED_SHORTCUTS = (("Ctrl+F", "与查找快捷键冲突"),)

_NO_CMD_MODS = int(Qt.KeyboardModifier.ControlModifier.value) | int(Qt.KeyboardModifier.AltModifier.value)
_ALL_MODS = _NO_CMD_MODS | int(Qt.KeyboardModifier.ShiftModifier.value) | int(Qt.KeyboardModifier.MetaModifier.value)


def _as_int(v):
    return int(getattr(v, "value", v))


def _norm_mods(key: int, mods: int) -> int:
    if key == _as_int(Qt.Key.Key_Enter):
        key = _as_int(Qt.Key.Key_Return)
    return (int(mods) & _ALL_MODS) | key


def canonical_key(seq) -> int:
    """把配置文本或 QKeySequence 归一成可比较的整数；空序列返回 0，小键盘回车并入主回车。"""
    ks = seq if isinstance(seq, QKeySequence) else QKeySequence(str(seq or ""))
    if ks.isEmpty():
        return 0
    kc = ks[0]
    return _norm_mods(_as_int(kc.key()), int(kc.keyboardModifiers().value))


def _is_function_key(key: int) -> bool:
    return _as_int(Qt.Key.Key_F1) <= key <= _as_int(Qt.Key.Key_F35)


def validate_shortcuts(mapping, specs=SHORTCUT_SPECS) -> dict:
    """校验快捷键映射，返回 {配置键: 错误说明}；空字典表示可保存。

    空字符串表示停用该项，允许保存。裸 Esc/Tab/回车/退格/删除、窗口作用域的不带修饰普通键、Ctrl+F 与互相重复的组合都会拦下。
    """
    errors = {}
    seen = {}
    reserved = {canonical_key(r): msg for r, msg in RESERVED_SHORTCUTS}
    unsafe_bare = {
        _as_int(Qt.Key.Key_Escape), _as_int(Qt.Key.Key_Tab), _as_int(Qt.Key.Key_Backtab),
        _as_int(Qt.Key.Key_Return), _as_int(Qt.Key.Key_Enter), _as_int(Qt.Key.Key_Backspace),
        _as_int(Qt.Key.Key_Delete),
    }

    for spec in specs:
        text = str(mapping.get(spec.key) or "").strip()
        if not text:
            continue
        seq = QKeySequence(text)
        kc = seq[0] if not seq.isEmpty() else None
        key = _as_int(kc.key()) if kc is not None else _as_int(Qt.Key.Key_unknown)
        if key in (0, _as_int(Qt.Key.Key_unknown)):
            errors[spec.key] = "按键无效，请重新录入"
            continue
        mods = int(kc.keyboardModifiers().value)
        has_cmd = bool(mods & _NO_CMD_MODS)
        ck = canonical_key(seq)

        if ck in reserved:
            errors[spec.key] = reserved[ck]
        elif not has_cmd and key in unsafe_bare:
            errors[spec.key] = "该键请搭配 Ctrl 或 Alt"
        elif spec.scope == SCOPE_WINDOW and not has_cmd and not _is_function_key(key):
            errors[spec.key] = "该快捷键请带 Ctrl 或 Alt"

        prev_key = seen.get(ck)
        if prev_key is not None:
            other_label = SHORTCUT_SPEC_MAP.get(prev_key, spec).label
            errors[spec.key] = f"与「{other_label}」重复"
            if prev_key not in errors:
                errors[prev_key] = f"与「{spec.label}」重复"
        else:
            seen[ck] = spec.key
    return errors


def should_yield_bare_key(key, widget) -> bool:
    """裸工作台快捷键在特定焦点控件上应让位给控件自身处理。"""
    if widget is None:
        return False
    key = _as_int(key)
    try:
        # 输入控件内允许 F1-F12（如 F5 刷新），字母与空格必须留给打字
        if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return not _is_function_key(key)
        # 按钮、勾选框保留空格与回车原生触发，避免想点暂停却变成启停播放
        if isinstance(widget, QAbstractButton):
            return key in (_as_int(Qt.Key.Key_Space), _as_int(Qt.Key.Key_Return), _as_int(Qt.Key.Key_Enter))
        # 下拉框保留空格展开与首字母跳项
        if isinstance(widget, QComboBox) and not widget.isEditable():
            return (key == _as_int(Qt.Key.Key_Space)
                    or _as_int(Qt.Key.Key_A) <= key <= _as_int(Qt.Key.Key_Z)
                    or _as_int(Qt.Key.Key_0) <= key <= _as_int(Qt.Key.Key_9))
    except RuntimeError:
        return False
    return False


class BareWorkbenchKeyFilter(QObject):
    """在 ShortcutOverride 阶段把部分裸键还给焦点控件。

    QShortcut 一旦命中就会吞掉 KeyPress，仅在槽函数里 return 会让按钮上的空格既按不动按钮也不播放，因此必须在匹配前让行。
    """

    def __init__(self, host, parent=None):
        super().__init__(parent if parent is not None else host)
        self._host = host
        self._bare_keys = set()

    def set_bare_keys(self, keys) -> None:
        self._bare_keys = set(keys)

    def clear(self) -> None:
        self._bare_keys.clear()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.ShortcutOverride or not self._bare_keys:
            return False
        try:
            home = getattr(self._host, "homeInterface", None)
            if home is None or not home.isVisible():
                return False
            if watched is not home and not home.isAncestorOf(watched):
                return False
            if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
                return False
            key = _as_int(event.key())
            combined = _norm_mods(key, int(event.modifiers().value))
            if combined in self._bare_keys and should_yield_bare_key(key, watched):
                event.accept()
                return True
        except RuntimeError:
            return False
        return False


class SearchShortcutWatcher(QObject):
    """监听搜索框显隐、焦点切换与页面切换，驱动宿主按需启停 Esc 快捷键。"""

    def __init__(self, host, watched_widgets, stacked_widget, callback):
        super().__init__(host)
        self._cb = callback
        self._stack = stacked_widget
        self._widgets = [w for w in watched_widgets if w is not None]
        for w in self._widgets:
            w.installEventFilter(self)
        if self._stack is not None and hasattr(self._stack, "currentChanged"):
            self._stack.currentChanged.connect(self._on_trigger)
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_trigger)

    def dispose(self):
        self._cb = None
        for w in self._widgets:
            try:
                w.removeEventFilter(self)
            except RuntimeError:
                pass
        self._widgets = []
        try:
            if self._stack is not None:
                self._stack.currentChanged.disconnect(self._on_trigger)
        except (RuntimeError, TypeError):
            pass
        app = QApplication.instance()
        if app is not None:
            try:
                app.focusChanged.disconnect(self._on_trigger)
            except (RuntimeError, TypeError):
                pass

    def _on_trigger(self, *_args):
        if self._cb is not None:
            self._cb()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide) and self._cb is not None:
            self._cb()
        return False
