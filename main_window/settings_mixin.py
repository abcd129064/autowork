# -*- coding: utf-8 -*-
"""MainWindow 设置管理 Mixin：配置读写、路径加载、快捷键配置。

拆成 Mixin 是为主窗口类减负；本层只做配置与快捷键编排、不构建界面，
便于在没有窗口的情况下直接对方法做单测。
"""

import os
import json

from PySide6.QtCore import QTimer
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import QLineEdit

from core.app_paths import get_app_dir
from core.secrets import decrypt_settings, encrypt_settings
from core.theme_policy import DEFAULT_THEME_COLOR as _DEFAULT_THEME_COLOR


class SettingsMixin:
    """设置管理相关方法，由 MainWindow 多继承混入。

    依赖宿主提供 self.ui（含 choose_exe 下拉框）与 self._append_log；
    本类不定义它们，因此不能脱离 MainWindow 单独实例化。
    """

    # 默认路径配置，首次运行时自动写入 settings.json
    DEFAULT_PATHS = {
        "exe_dir": r"C:\Users\shen_zhe\Desktop\snooker\bin64",
        "videos_dir": r"C:\Users\shen_zhe\Desktop\videos",
        "cipher_tool": r"C:\Users\shen_zhe\Desktop\videos\AESBase64CipherTool.exe",
        "front_exe": r"C:\Users\shen_zhe\Desktop\snooker\win-unpacked\SnookerNewbvMaster.exe",
        "backend_exe": r"C:\Users\shen_zhe\Desktop\snooker\backend\SnookerServer.exe",
        # NewLog 批量整理路径（设置面板可配置，保存后写入 settings.json）
        "newlog_excel_dir": os.path.expanduser(r"~\Desktop\excel"),
        "newlog_out_dir": os.path.expanduser(r"~\Desktop"),
        # 画质提升用 ffmpeg / ffprobe：默认留空 = 走 PATH（shutil.which）。
        # 不预填某个安装路径：ffmpeg 每台机器装哪儿都不一样，写死一个
        # 不存在的路径反而会让 locate_ffmpeg 判定「填了但文件不存在」而拒绝兜底
        "ffmpeg_path": "",
        "ffprobe_path": "",
    }
    # 默认快捷键配置
    DEFAULT_SHORTCUTS = {
        "shortcut_flush": "F5",
        "shortcut_start": "Space",
        "shortcut_open_dir": "Ctrl+O",
        "shortcut_pause": "P",
        "shortcut_focus_frame": "Ctrl+G",
        "shortcut_start_three": "Ctrl+T",
        "shortcut_open_daily": "Ctrl+L",
        "shortcut_open_config": "Ctrl+,",
        "shortcut_p2p_panel": "F9",
        # 需求21：新面板快捷入口（数字键区分三个面板，无系统占用）
        "shortcut_ledger_panel": "Ctrl+1",     # 跑视频面板
        "shortcut_aftersale_panel": "Ctrl+2",  # 售后面板
        "shortcut_table_panel": "Ctrl+3",      # 运维管理面板
    }
    # 默认主题强调色（单一来源 core.theme_policy，保留类属性供既有引用）
    DEFAULT_THEME_COLOR = _DEFAULT_THEME_COLOR

    @staticmethod
    def _get_app_dir():
        """获取程序所在目录，兼容 PyInstaller 打包后的路径。

        打包后 __file__ 指向临时解包目录，必须走 core.app_paths 统一判定，
        否则 settings.json 会写进临时目录，退出即丢。
        """
        return get_app_dir()

    def _get_settings_path(self):
        """获取配置文件路径，与 main.py / .exe 同目录

        拆分后各域文件位于 config/ 目录；此方法仅为兼容保留，
        新代码请使用 core.app_settings。
        """
        return os.path.join(self._get_app_dir(), "settings.json")

    def _reload_settings_cache(self):
        """从配置门面一次性加载合并视图到内存缓存，敏感字段已透明解密。

        门面异常时保留默认值而不抛出：配置损坏或首次运行都不应阻止
        主窗口启动，宁可先显示默认路径，让用户进设置里改。
        """
        self._settings_cache = dict(self.DEFAULT_PATHS)  # 默认值作为基础
        try:
            from core import app_settings
            self._settings_cache.update(app_settings.get_merged())
        except Exception:
            pass

    def _load_settings(self):
        """返回缓存的配置（不再读磁盘，如需刷新请调用 _reload_settings_cache）"""
        if not hasattr(self, '_settings_cache'):
            self._reload_settings_cache()
        return self._settings_cache

    def _save_settings(self, data):
        """将配置写入配置门面并刷新内存缓存；返回是否全部写入磁盘成功。

        写盘失败（权限/只读/杀毒拦截）必须当场告知用户并返回 False，绝不能
        只更新内存让当前会话看似生效、重启后才丢失。不抛异常，避免开关 lambda
        回调在 Qt 事件循环里冒出未捕获异常。
        """
        failed_keys = []
        try:
            from core import app_settings
            for k, v in data.items():
                if app_settings.set(k, v) is False:
                    failed_keys.append(k)
            self._settings_cache = dict(self.DEFAULT_PATHS)
            self._settings_cache.update(app_settings.get_merged())
        except Exception as e:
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
        """从配置加载路径，并设置实例属性"""
        settings = self._load_settings()
        self.exe_dir = settings.get("exe_dir", self.DEFAULT_PATHS["exe_dir"])
        self.videos_dir = settings.get("videos_dir", self.DEFAULT_PATHS["videos_dir"])
        self.cipher_tool = settings.get("cipher_tool", self.DEFAULT_PATHS["cipher_tool"])
        self.front_exe = settings.get("front_exe", self.DEFAULT_PATHS["front_exe"])
        self.backend_exe = settings.get("backend_exe", self.DEFAULT_PATHS["backend_exe"])
        # 确保首次运行时将默认路径写入配置门面（config/ 目录尚不存在即首启）
        try:
            from core import app_settings
            first_run = not os.path.isdir(app_settings.config_dir())
        except Exception:
            first_run = False
        if first_run:
            self._save_settings(self.DEFAULT_PATHS)

    def _restore_exe_selection(self):
        """从配置文件恢复上次选择的程序"""
        settings = self._load_settings()
        saved_exe = settings.get("last_exe", "")
        if saved_exe:
            for i in range(self.ui.choose_exe.count()):
                if self.ui.choose_exe.itemText(i) == saved_exe:
                    self.ui.choose_exe.setCurrentIndex(i)
                    self._append_log(f"[配置] 已恢复上次程序: {saved_exe}")
                    return

    # ==================== 快捷键 ====================

    def _get_shortcut_settings(self):
        """按字段取快捷键配置，缺失的键回落到默认值。

        逐键 get 而不是整字典 update，是为了让旧配置文件也能拿到
        新增快捷键的默认值，不会因为少一个键就整体失效。
        """
        settings = self._load_settings()
        return {
            "shortcut_flush": settings.get("shortcut_flush", self.DEFAULT_SHORTCUTS["shortcut_flush"]),
            "shortcut_start": settings.get("shortcut_start", self.DEFAULT_SHORTCUTS["shortcut_start"]),
            "shortcut_open_dir": settings.get("shortcut_open_dir", self.DEFAULT_SHORTCUTS["shortcut_open_dir"]),
            "shortcut_pause": settings.get("shortcut_pause", self.DEFAULT_SHORTCUTS["shortcut_pause"]),
            "shortcut_focus_frame": settings.get("shortcut_focus_frame", self.DEFAULT_SHORTCUTS["shortcut_focus_frame"]),
            "shortcut_start_three": settings.get("shortcut_start_three", self.DEFAULT_SHORTCUTS["shortcut_start_three"]),
            "shortcut_open_daily": settings.get("shortcut_open_daily", self.DEFAULT_SHORTCUTS["shortcut_open_daily"]),
            "shortcut_open_config": settings.get("shortcut_open_config", self.DEFAULT_SHORTCUTS["shortcut_open_config"]),
            "shortcut_p2p_panel": settings.get("shortcut_p2p_panel", self.DEFAULT_SHORTCUTS["shortcut_p2p_panel"]),
            "shortcut_ledger_panel": settings.get(
                "shortcut_ledger_panel", self.DEFAULT_SHORTCUTS["shortcut_ledger_panel"]),
            "shortcut_aftersale_panel": settings.get(
                "shortcut_aftersale_panel", self.DEFAULT_SHORTCUTS["shortcut_aftersale_panel"]),
            "shortcut_table_panel": settings.get(
                "shortcut_table_panel", self.DEFAULT_SHORTCUTS["shortcut_table_panel"]),
        }

    def _init_shortcuts(self):
        """绑定全局快捷键，重复调用时先丢弃旧对象再重建。

        旧 QShortcut 只解引用不释放仍挂在窗口上响应按键，会造成
        一次按键触发两次槽函数，因此这里每次都重建 self._shortcuts。
        """
        # 清除旧快捷键引用
        self._shortcuts = []
        sc = self._get_shortcut_settings()
        # 刷新
        s1 = QShortcut(QKeySequence(sc["shortcut_flush"]), self)
        s1.activated.connect(self.on_flush_clicked)
        self._shortcuts.append(s1)
        # 打开目录
        s2 = QShortcut(QKeySequence(sc["shortcut_open_dir"]), self)
        s2.activated.connect(self.on_open_dir_clicked)
        self._shortcuts.append(s2)
        # 空格切换播放/结束
        self._space_shortcut = QShortcut(QKeySequence(sc["shortcut_start"]), self)
        self._space_shortcut.activated.connect(self._on_space_pressed)
        self._shortcuts.append(self._space_shortcut)
        # 暂停/恢复
        s_pause = QShortcut(QKeySequence(sc["shortcut_pause"]), self)
        s_pause.activated.connect(self._on_pause_shortcut)
        self._shortcuts.append(s_pause)
        # 聚焦帧数输入框
        s_frame = QShortcut(QKeySequence(sc["shortcut_focus_frame"]), self)
        s_frame.activated.connect(self._on_focus_frame_shortcut)
        self._shortcuts.append(s_frame)
        # 启动三端
        s_three = QShortcut(QKeySequence(sc["shortcut_start_three"]), self)
        s_three.activated.connect(self.on_start_three_clicked)
        self._shortcuts.append(s_three)
        # 查看 CPP 日志
        s_daily = QShortcut(QKeySequence(sc["shortcut_open_daily"]), self)
        s_daily.activated.connect(self.on_open_daily_clicked)
        self._shortcuts.append(s_daily)
        # 打开配置文件（默认 settings.json，singleShot 避免事件循环冲突；
        # 内层 lambda 包装：否则 _open_config_file 被立即求值返回 None 传给 singleShot）
        s_config = QShortcut(QKeySequence(sc["shortcut_open_config"]), self)
        s_config.activated.connect(
            lambda: QTimer.singleShot(0, lambda: self._open_config_file("settings.json")))
        self._shortcuts.append(s_config)
        # 切换 P2P 远程面板
        s_p2p = QShortcut(QKeySequence(sc["shortcut_p2p_panel"]), self)
        s_p2p.activated.connect(self.ui.p2p_btn.toggle)
        self._shortcuts.append(s_p2p)
        # 需求21：新面板快捷入口（跑视频/售后/运维，打开函数在 UIMixin/主类）
        s_ledger = QShortcut(QKeySequence(sc["shortcut_ledger_panel"]), self)
        s_ledger.activated.connect(self._on_open_ledger)
        self._shortcuts.append(s_ledger)
        s_aftersale = QShortcut(QKeySequence(sc["shortcut_aftersale_panel"]), self)
        s_aftersale.activated.connect(self._on_open_aftersale)
        self._shortcuts.append(s_aftersale)
        s_table = QShortcut(QKeySequence(sc["shortcut_table_panel"]), self)
        s_table.activated.connect(self._on_open_table_panel)
        self._shortcuts.append(s_table)

    def _on_pause_shortcut(self):
        """暂停/恢复快捷键；焦点在输入框时直接忽略。

        全局快捷键先于控件拿到按键，不拦这一下，用户输入帧号时
        敲到 P 就会误暂停采集。
        """
        if isinstance(self.focusWidget(), QLineEdit):
            return
        self._on_pause_clicked()

    def _on_focus_frame_shortcut(self):
        """聚焦帧数输入框并全选，方便直接键入新帧号。

        会切到自定义模式并记住原焦点，回车后由
        _on_frame_input_confirmed 还回去，紧接着按空格仍能播放。
        """
        w = self.focusWidget()
        if w is not self.ui.input_frame:
            self._frame_prev_focus = w
        self.ui.input_frame_custom.setChecked(True)
        self.ui.input_frame.setFocus()
        self.ui.input_frame.selectAll()

    def _on_frame_input_confirmed(self):
        """帧数输入框按回车：恢复焦点到之前的位置，使空格可直接播放"""
        prev = getattr(self, '_frame_prev_focus', None)
        if prev is not None and prev is not self.ui.input_frame and prev.isVisible():
            prev.setFocus()
        else:
            self.ui.input_frame.clearFocus()
        self._frame_prev_focus = None

    def _on_space_pressed(self):
        """空格键切换播放/结束，焦点在输入框时不触发"""
        if self.focusWidget() is self.ui.input_frame:
            return
        self.on_start_clicked()
