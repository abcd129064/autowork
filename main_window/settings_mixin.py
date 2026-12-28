# -*- coding: utf-8 -*-
"""MainWindow 设置管理 Mixin：配置读写、路径加载、快捷键配置。拆成 Mixin 是为主窗口类减负；本层只做配置与快捷键编排、不构建界面，便于在没有窗口的情况下直接对方法做单测。"""

import os
import json

from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit,
)

from core.app_paths import get_app_dir
from core.secrets import decrypt_settings, encrypt_settings
from core.theme_policy import DEFAULT_THEME_COLOR as _DEFAULT_THEME_COLOR
from main_window.shortcut_policy import (
    BareWorkbenchKeyFilter, SCOPE_WORKBENCH, SHORTCUT_DEFAULTS, SHORTCUT_SPECS,
    canonical_key, validate_shortcuts,
)


class SettingsMixin:
    """设置管理相关方法，由 MainWindow 多继承混入。依赖宿主提供 self.ui 与 self._append_log；本类不定义它们，因此不能脱离 MainWindow 单独实例化。"""

    # 默认路径配置，首次运行时自动写入 settings.json
    DEFAULT_PATHS = {
        "exe_dir": r"C:\Users\shen_zhe\Desktop\snooker\bin64",
        "videos_dir": r"C:\Users\shen_zhe\Desktop\videos",
        "cipher_tool": r"C:\Users\shen_zhe\Desktop\videos\AESBase64CipherTool.exe",
        "front_exe": r"C:\Users\shen_zhe\Desktop\snooker\win-unpacked\SnookerNewbvMaster.exe",
        "backend_exe": r"C:\Users\shen_zhe\Desktop\snooker\backend\SnookerServer.exe",
        # NewLog 批量整理路径
        "newlog_excel_dir": os.path.expanduser(r"~\Desktop\excel"),
        "newlog_out_dir": os.path.expanduser(r"~\Desktop"),
        # 画质提升用 ffmpeg / ffprobe：默认留空 = 走 PATH。不预填某个安装路径：ffmpeg 每台机器装哪儿都不一样，写死一个不存在的路径反而会让 locate_ffmpeg 判定「填了但文件不存在」而拒绝兜底
        "ffmpeg_path": "",
        "ffprobe_path": "",
    }
    # 默认快捷键配置：唯一来源在 main_window.shortcut_policy.SHORTCUT_SPECS
    DEFAULT_SHORTCUTS = dict(SHORTCUT_DEFAULTS)
    # 默认主题强调色
    DEFAULT_THEME_COLOR = _DEFAULT_THEME_COLOR

    @staticmethod
    def _get_app_dir():
        """获取程序所在目录，兼容 PyInstaller 打包后的路径。打包后 __file__ 指向临时解包目录，必须走 core.app_paths 统一判定，否则 settings.json 会写进临时目录，退出即丢。"""
        return get_app_dir()

    def _get_settings_path(self):
        """获取配置文件路径，与 main.py / .exe 同目录。拆分后各域文件位于 config/ 目录；此方法仅为兼容保留，新代码请使用 core.app_settings。"""
        return os.path.join(self._get_app_dir(), "settings.json")

    def _reload_settings_cache(self):
        """从配置门面一次性加载合并视图到内存缓存，敏感字段已透明解密。门面异常时保留默认值而不抛出：配置损坏或首次运行都不应阻止主窗口启动，宁可先显示默认路径，让用户进设置里改。"""
        self._settings_cache = dict(self.DEFAULT_PATHS)  # 默认值作为基础
        try:
            from core import app_settings
            self._settings_cache.update(app_settings.get_merged())
        except Exception:
            pass

    def _load_settings(self):
        """返回缓存的配置。"""
        if not hasattr(self, '_settings_cache'):
            self._reload_settings_cache()
        return self._settings_cache

    def _save_settings(self, data):
        """将配置写入配置门面并刷新内存缓存；返回是否全部写入磁盘成功。写盘失败必须当场告知用户并返回 False，绝不能只更新内存让当前会话看似生效、重启后才丢失。不抛异常，避免开关 lambda 回调在 Qt 事件循环里冒出未捕获异常。"""
        failed_keys = []
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core import app_settings
            for k, v in data.items():
                if app_settings.set(k, v) is False:
                    failed_keys.append(k)
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._settings_cache = dict(self.DEFAULT_PATHS)
            self._settings_cache.update(app_settings.get_merged())
        except Exception as e:
            # 先把中间变量计算准备好，再接着处理日志和用户提示，几步连着做完
            failed_keys = list(data.keys())
            self._append_log(f"[警告] 保存配置异常: {e}")
        if failed_keys:
            msg = (f"配置写入磁盘失败（{', '.join(failed_keys[:3])}"
                   f"{'等' if len(failed_keys) > 3 else ''}），重启后会丢失！"
                   f"请检查安装目录权限、文件只读属性或杀毒软件拦截")
            try:
                self._append_log(f"[配置] {msg}")
            except Exception:
                pass
            try:
                self._show_info_bar(msg, "error")
            except Exception:
                pass
            return False
        return True

    def _load_paths(self):
        """从配置加载路径，并设置实例属性。"""
        # 先把文件路径和连接地址收进实例字段，后面的方法直接读这些成员
        settings = self._load_settings()
        self.exe_dir = settings.get("exe_dir", self.DEFAULT_PATHS["exe_dir"])
        self.videos_dir = settings.get("videos_dir", self.DEFAULT_PATHS["videos_dir"])
        self.cipher_tool = settings.get("cipher_tool", self.DEFAULT_PATHS["cipher_tool"])
        self.front_exe = settings.get("front_exe", self.DEFAULT_PATHS["front_exe"])
        self.backend_exe = settings.get("backend_exe", self.DEFAULT_PATHS["backend_exe"])
        # 确保首次运行时将默认路径写入配置门面
        try:
            from core import app_settings
            first_run = not os.path.isdir(app_settings.config_dir())
        except Exception:
            first_run = False
        if first_run:
            self._save_settings(self.DEFAULT_PATHS)

    def _restore_exe_selection(self):
        """从配置文件恢复上次选择的程序。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        settings = self._load_settings()
        saved_exe = settings.get("last_exe", "")
        if saved_exe:
            for i in range(self.ui.choose_exe.count()):
                if self.ui.choose_exe.itemText(i) == saved_exe:
                    # 先把控件状态准备好，再接着处理日志和用户提示，几步连着做完
                    self.ui.choose_exe.setCurrentIndex(i)
                    self._append_log(f"[配置] 已恢复上次程序: {saved_exe}")
                    return

    # 快捷键

    def _get_shortcut_settings(self):
        """读取快捷键配置；旧配置缺某项时回落到该项默认值，空串保留为「停用该项」。"""
        settings = self._load_settings()
        result = {}
        for spec in SHORTCUT_SPECS:
            val = settings.get(spec.key, spec.default)
            result[spec.key] = spec.default if val is None else str(val)
        return result

    def _dispose_shortcuts(self):
        """停用并销毁已注册的 QShortcut；仅清 Python 列表会留下 Qt 父子树持有的旧对象继续抢键。"""
        old = list(getattr(self, "_shortcuts", None) or [])
        if isinstance(self, QObject):
            for child in self.findChildren(QShortcut):
                if child.property("aw_shortcut_managed") and child not in old:
                    old.append(child)
        for sc in old:
            try:
                sc.setEnabled(False)
                sc.deleteLater()
            except RuntimeError:
                pass
        self._shortcuts = []
        self._space_shortcut = None

    def _cleanup_shortcut_hooks(self):
        """窗口关闭时摘除应用级快捷键过滤器和快捷键对象，避免关窗后残留回调。"""
        self._dispose_shortcuts()
        flt = getattr(self, "_bare_key_filter", None)
        if flt is not None:
            flt.clear()
            self._bare_key_filter = None
        watcher = getattr(self, "_search_shortcut_watcher", None)
        if watcher is not None:
            watcher.dispose()
            self._search_shortcut_watcher = None

    def _init_shortcuts(self):
        """按作用域注册快捷键：工作台动作限定在 homeInterface 子树，面板跳转与打开配置限定在主窗口内。

        空键位表示停用；冲突或非法配置跳过并记日志，避免手改配置造成同键歧义后所有绑定一起失效。
        """
        self._dispose_shortcuts()
        sc = self._get_shortcut_settings()
        handler_names = {
            "shortcut_flush": "on_flush_clicked",
            "shortcut_start": "_on_space_pressed",
            "shortcut_open_dir": "on_open_dir_clicked",
            "shortcut_pause": "_on_pause_shortcut",
            "shortcut_focus_frame": "_on_focus_frame_shortcut",
            "shortcut_start_three": "on_start_three_clicked",
            "shortcut_open_daily": "on_open_daily_clicked",
            "shortcut_ledger_panel": "_on_open_ledger",
            "shortcut_aftersale_panel": "_on_open_aftersale",
            "shortcut_table_panel": "_on_open_table_panel",
        }
        invalid = validate_shortcuts(sc)
        # Ctrl+F 固定留给主窗口查找快捷键，配置项撞上会互相顶成歧义
        seen_keys = {canonical_key("Ctrl+F")}
        bare_keys = set()
        home = getattr(self, "homeInterface", None)
        is_qobj = isinstance(self, QObject)

        for spec in SHORTCUT_SPECS:
            seq = QKeySequence(sc.get(spec.key) or "")
            if seq.isEmpty():
                continue
            ck = canonical_key(seq)
            if spec.key in invalid or ck in seen_keys:
                try:
                    self._append_log(
                        f"[快捷键] 已跳过冲突或无效配置: {spec.label} ({seq.toString()})")
                except Exception:
                    pass
                continue
            seen_keys.add(ck)

            if spec.key == "shortcut_open_config":
                slot = lambda: QTimer.singleShot(
                    0, lambda: self._open_config_file("settings.json"))
            elif spec.key == "shortcut_p2p_panel":
                slot = self.ui.p2p_btn.toggle
            else:
                slot = getattr(self, handler_names[spec.key])

            use_home = spec.scope == SCOPE_WORKBENCH and home is not None and is_qobj
            parent_w = home if use_home else self
            ctx = (Qt.ShortcutContext.WidgetWithChildrenShortcut if use_home
                   else Qt.ShortcutContext.WindowShortcut)
            sc_obj = QShortcut(seq, parent_w)
            sc_obj.setContext(ctx)
            sc_obj.setProperty("aw_shortcut_managed", True)
            sc_obj.activated.connect(slot)
            self._shortcuts.append(sc_obj)
            if spec.key == "shortcut_start":
                self._space_shortcut = sc_obj
            if use_home and int(seq[0].keyboardModifiers().value) == 0:
                bare_keys.add(ck)

        app = QApplication.instance()
        flt = getattr(self, "_bare_key_filter", None)
        if app is not None and is_qobj and bare_keys:
            if flt is None:
                flt = BareWorkbenchKeyFilter(self)
                self._bare_key_filter = flt
                app.installEventFilter(flt)
            flt.set_bare_keys(bare_keys)
        elif flt is not None:
            flt.set_bare_keys(set())

    def _workbench_shortcut_allowed(self):
        """工作台快捷键只允许在 MainWindow 当前页为工作台、且无模态框或弹出菜单时生效。"""
        home = getattr(self, "homeInterface", None)
        stack = getattr(self, "stackedWidget", None)
        try:
            if home is not None and stack is not None and stack.currentWidget() is not home:
                return False
            if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
                return False
        except RuntimeError:
            return False
        return True

    def _on_pause_shortcut(self):
        """暂停/恢复快捷键；焦点在输入类控件或下拉框时让位，避免输入字母误挂起识别进程。"""
        if not self._workbench_shortcut_allowed():
            return
        if isinstance(QApplication.focusWidget(),
                      (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QComboBox)):
            return
        self._on_pause_clicked()

    def _on_focus_frame_shortcut(self):
        """聚焦帧数输入框并全选，方便直接键入新帧号；回车后由 _on_frame_input_confirmed 还原焦点。"""
        if not self._workbench_shortcut_allowed():
            return
        w = QApplication.focusWidget()
        if w is not self.ui.input_frame:
            self._frame_prev_focus = w
        self.ui.input_frame_custom.setChecked(True)
        self.ui.input_frame.setFocus()
        self.ui.input_frame.selectAll()

    def _on_frame_input_confirmed(self):
        """帧数输入框按回车：恢复焦点到之前的位置，使空格可直接播放。"""
        prev = getattr(self, '_frame_prev_focus', None)
        if prev is not None and prev is not self.ui.input_frame and prev.isVisible():
            prev.setFocus()
        else:
            self.ui.input_frame.clearFocus()
        self._frame_prev_focus = None

    def _on_space_pressed(self):
        """空格切换播放/结束：仅在工作台生效，焦点在输入框、按钮或下拉框上时不触发。"""
        if not self._workbench_shortcut_allowed():
            return
        w = QApplication.focusWidget()
        if w is self.ui.input_frame or isinstance(w, (QLineEdit, QComboBox)):
            return
        self.on_start_clicked()
