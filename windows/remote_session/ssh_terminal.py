# -*- coding: utf-8 -*-
"""SSH 终端：``windows.remote_session.forensic_report.ForensicWorker``：复用同一 client 的独立 channel 取证。"""

import os
import shlex
import shutil
import subprocess
import time
import weakref

from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QWidget, QFrame,
                              QLabel, QListWidget)
from PySide6.QtGui import QAction
from PySide6.QtCore import QTimer, Qt, Signal, QEvent
from qfluentwidgets import (PushButton, PrimaryPushButton, DropDownPushButton,
                            TransparentToolButton, LineEdit, FluentIcon, MessageBox,
                            RoundMenu, BodyLabel, ComboBox, CheckBox)

from core.app_paths import get_app_dir
from core.conn_logger import conn_logger
from core.ssh_session import SSHShellSession
from core.theme_qss import apply_window_qss
from core.utils import (close_ssh_client, cleanup_log_dir, release_qthread,
                        show_info_bar, qobject_alive, qthread_running)
from workers.network_workers import SSHConnectWorker, SSHShellOpenWorker
from windows.remote_session.ansi_terminal import ANSITerminalWidget
from windows.remote_session.forensic_report import ForensicWorker, get_forensic_dir
from windows.remote_session.session_log import (
    ANSI_RE as _ANSI_RE, strip_ansi as _strip_ansi,  # noqa: F401  兼容旧模块级别名
    CommandLineTracker, SessionLogRecorder,
)

# 模块级强引用集合：防止运行中的 QThread Python 包装被 GC 触发 qFatal abort
_pending_workers: set = set()
# 活着的 SSH 面板弱引用集合：供「多会话广播」查找其它可写会话，弱引用不阻碍析构
_LIVE_SSH_PANELS = weakref.WeakSet()

# 终端字符编码下拉项 (显示名, Python codec 名)，默认 UTF-8
_ENCODING_OPTIONS = [
    ("UTF-8", "utf-8"), ("GBK", "gbk"), ("GB2312", "gb2312"), ("Big5", "big5"),
    ("Shift-JIS", "shift_jis"), ("EUC-KR", "euc_kr"), ("Latin-1", "iso8859-1"),
]
# 自动重连退避秒数，默认关闭
_AUTO_RECONNECT_DELAYS = (3, 6, 12, 24, 30, 30, 30, 30)


def _safe_release_worker(w):
    """保活运行中的 worker 直到线程退出。"""
    release_qthread(w, _pending_workers)


DEFAULT_SSH_COMMANDS = ["top", "df -h", "journalctl -n 50"]

_FORENSIC_BTN_TIP = (
    "点击按钮主体＝常规诊断取证：后台运行预置诊断命令组"
    "（含 dmesg/journalctl/syslog 系统错误日志）并汇总会话/连接日志、设备状态，"
    "调用 AI 大模型分析生成故障取证报告"
    "（厂商可在设置面板「AI 分析」页配置，仅连接建立后可用；运行中点击可取消）。\n"
    "展开下拉箭头可选「死机/异常停止取证」：针对设备刚被重启的场景，"
    "采集启动/关机历史、上次 boot 日志戛然而止检测、非正常关机脏标记、"
    "OOM/MCE/内核死锁记录等，本地规则引擎先给初步结论再交 AI 根因分析。"
)

_HEALTH_COLORS = {'green': '#4CAF50', 'orange': '#FF9800',
                  'red': '#F44336', 'gray': 'gray'}
_CWD_TIP_UNKNOWN = (
    '远端工作目录未知：远端 shell 未上报 OSC 7\n'
    'bash 可在 ~/.bashrc 里加：'
    'PROMPT_COMMAND=\'printf "\\033]7;file://%s%s\\033\\\\" "$HOSTNAME" "$PWD"\'')


def _load_settings() -> dict:
    """读配置门面合并视图；配置损坏或只读时退化为空字典，不拖垮终端面板初始化。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        return app_settings.get_merged()
    except Exception:
        return {}


def _save_settings(data: dict):
    """按键逐个经配置门面合并写入。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        for k, v in data.items():
            app_settings.set(k, v)
    except Exception:
        pass


def get_session_log_dir() -> str:
    """SSH 会话日志目录 {app_dir}/logs/ssh_sessions。"""
    return os.path.join(get_app_dir(), "logs", "ssh_sessions")


class SSHTerminalPanel(QWidget):
    """SSH 终端面板：可嵌入标签页容器，也可被独立窗口包装使用。所有资源统一在 ``shutdown()`` 收口。"""

    # reader/session 输出与断线的 Qt 信号入口
    _output_signal = Signal(str)
    _link_lost_signal = Signal()
    # 后台 I/O 会话的合并唤醒与关闭事件，携带代次 gen 防止旧会话干扰新连接
    _shell_ready = Signal(int)
    _shell_closed = Signal(int, str)
    # 请求上层在远端当前目录打开 SFTP 标签
    open_sftp_here = Signal(str)

    def __init__(self, host, port, username, password, log_callback=None, parent=None,
                 server_name='', start_dir=''):
        # 把传入的连接地址和账号凭据保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._server_name = server_name
        self._start_dir = str(start_dir or '').strip()
        self._last_cwd = self._start_dir
        self._log = log_callback or (lambda msg: None)

        self._client = None
        self._channel = None
        self._shell_session = None
        self._connect_worker = None
        self._shell_worker = None
        self._conn_seq = 0               # 建连代次：每次连接/重连/关闭递增，丢弃过期回调
        self._closing = False
        self._opening_pty_size = None

        # 会话日志记录器；_session_path 供取证读取会话日志尾部
        self._session_log = SessionLogRecorder(
            get_session_log_dir(), log_fn=lambda m: conn_logger.info('SSH', m))
        self._session_path = None
        self._cmd_tracker = CommandLineTracker()

        # PTY 尺寸变化去抖：拖动窗口时合并成一次下发，避免远端反复整屏重排
        self._pty_timer = QTimer(self)
        self._pty_timer.setSingleShot(True)
        self._pty_timer.setInterval(120)
        self._pty_timer.timeout.connect(self._apply_pty_size)
        self._pending_pty_size = None
        self._pty_size_sent = None

        self._disconnected = False
        self._reconnecting = False
        self._auto_run = False
        self._forensic_worker = None
        self._forensic_mode = "取证中"
        self._last_health_color = 'gray'

        # Xshell 手感增强：编码、快捷命令栏、广播、自动重连、全屏与本地偏好
        st_cfg = _load_settings()
        self._encoding_label = 'UTF-8'
        self._encoding_codec = 'utf-8'
        self._auto_reconnect = bool(st_cfg.get('ssh_auto_reconnect', False))
        self._auto_reconnect_attempts = 0
        self._auto_reconnect_at = 0.0
        self._quick_bar_visible = bool(st_cfg.get('ssh_quick_bar_visible', True))
        saved_hist = st_cfg.get('ssh_quick_cmd_history', [])
        self._quick_cmd_history = ([str(c) for c in saved_hist if isinstance(c, str)][-50:]
                                   if isinstance(saved_hist, list) else [])
        self._quick_cmd_history_pos = len(self._quick_cmd_history)
        self._fullscreen_active = False
        self._auto_reconnect_timer = QTimer(self)
        self._auto_reconnect_timer.setInterval(500)
        self._auto_reconnect_timer.timeout.connect(self._auto_reconnect_tick)

        # 先把业务方法调用准备好，再接着处理信号回调，几步连着做完
        self._init_ui()
        _LIVE_SSH_PANELS.add(self)
        self._refresh_cwd_label()
        self._output_signal.connect(self._on_shell_output)
        self._link_lost_signal.connect(self._on_link_lost)
        self._shell_ready.connect(self._drain_shell_output, Qt.QueuedConnection)
        self._shell_closed.connect(self._on_shell_closed, Qt.QueuedConnection)
        QTimer.singleShot(100, self._connect_ssh)

    def focusNextPrevChild(self, next_: bool) -> bool:
        """吃掉 Qt 的 Tab 焦点导航，保证 Tab 只作为终端补全输入。"""
        return False

    @property
    def tab_title(self) -> str:
        """标签标题始终带 host:port，服务器名作前缀便于区分同机多标签。"""
        if getattr(self, '_server_name', ''):
            return f"SSH - {self._server_name}（{self._host}:{self._port}）"
        return f"SSH - {self._host}:{self._port}"

    def _target_desc(self) -> str:
        """日志/确认弹窗用的目标描述。"""
        if getattr(self, '_server_name', ''):
            return self._server_name
        return f"{self._host}:{self._port}"

    def busy_state(self):
        """(busy, 描述)：只有后台取证算 busy，交互式 shell 关标签即正常关闭。"""
        w = self._forensic_worker
        if qthread_running(w):
            return True, '取证任务运行中'
        return False, ''

    @property
    def is_connected(self) -> bool:
        """只读连通探针：不主动发网络探测包，连接中、断开、关闭中都返回 False。"""
        return bool(not self._disconnected and not self._closing
                    and self._client is not None and self._channel is not None)

    @property
    def remote_path(self) -> str:
        """当前远端工作目录：实时 OSC 7 → 最近上报值 → 起始目录。"""
        live = ''
        try:
            live = self._terminal.cwd
        except RuntimeError:
            live = ''
        return live or self._last_cwd or self._start_dir

    # 远端工作目录

    def _on_cwd_changed(self, path):
        """缓存远端上报的 cwd 并刷新状态条。"""
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._last_cwd = str(path or '')
        self._refresh_cwd_label()

    def _display_cwd(self) -> str:
        """把 home 缩写成 ~。"""
        cwd = self.remote_path
        if not cwd:
            return ''
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        user = str(getattr(self, '_username', '') or '')
        home = '/root' if user == 'root' else (f'/home/{user}' if user else '')
        if home and (cwd == home or cwd.startswith(home + '/')):
            return '~' + cwd[len(home):]
        return cwd

    def _refresh_cwd_label(self):
        """刷新 cwd chip 文案/提示与跳转按钮可用性。"""
        cwd = self.remote_path
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            disp = self._display_cwd()
            if self._lbl_cwd.text() != disp:
                self._lbl_cwd.setText(disp)
            tip = (f'远端工作目录：{cwd}（点右侧文件夹在 SFTP 中打开）' if cwd
                   else _CWD_TIP_UNKNOWN)
            if self._lbl_cwd.toolTip() != tip:
                self._lbl_cwd.setToolTip(tip)
            enabled = bool(cwd)
            if self._btn_sftp_here.isEnabled() != enabled:
                self._btn_sftp_here.setEnabled(enabled)
        except (AttributeError, RuntimeError):
            pass

    def _open_sftp_here(self):
        """发信号请上层在同一目标的当前远端目录打开 SFTP 标签。"""
        cwd = self.remote_path
        if not cwd:
            return
        # 把日志和用户提示和结果通知放在一起做，处理完的结果直接给后面用
        self._log(f"[SSH] 在 SFTP 中打开: {cwd}")
        self.open_sftp_here.emit(cwd)

    def _open_sftp_any(self):
        """工具条「SFTP 打开」入口：有已知目录带过去，没上报就传空串让上层用默认路径。"""
        # 先把中间变量计算准备好，再接着处理日志和用户提示，几步连着做完
        cwd = self.remote_path or ''
        self._log(f"[SSH] 打开 SFTP: {cwd or '默认目录'}")
        self.open_sftp_here.emit(cwd)

    def change_directory(self, path: str):
        """供会话复用时切目录：会话可写就发 cd，同时更新本地缓存目录供下次跳 SFTP 用。"""
        target = str(path or '').strip()
        if not target or not self._can_send_input():
            return
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._on_key_input(f"cd {shlex.quote(target)}\r")
        self._last_cwd = target
        self._refresh_cwd_label()

    # UI 构建

    def _init_ui(self):
        """三段式布局：断线通知条 + 终端控件 + 单行工具条。"""
        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 2, 2, 2)
        layout.setSpacing(4)

        # 这一段连着处理布局和间距和界面控件，前后顺序接起来看更清楚
        self._reconnect_bar = QFrame(self)
        self._reconnect_bar.setStyleSheet(
            "QFrame { background-color: rgba(255, 152, 0, 0.15);"
            " border: 1px solid #ff9800; border-radius: 4px; }"
        )
        bar_layout = QHBoxLayout(self._reconnect_bar)
        bar_layout.setContentsMargins(8, 2, 8, 2)
        bar_layout.setSpacing(4)
        self._reconnect_label = QLabel("连接已断开")
        bar_layout.addWidget(self._reconnect_label)
        bar_layout.addStretch()
        self._reconnect_btn = PrimaryPushButton("重新连接")
        self._reconnect_btn.setFocusPolicy(Qt.NoFocus)
        self._reconnect_btn.setFixedWidth(96)
        self._reconnect_btn.clicked.connect(self._reconnect_clicked)
        bar_layout.addWidget(self._reconnect_btn)
        self._reconnect_bar.hide()
        layout.addWidget(self._reconnect_bar)

        # 连续完成信号回调以及实例字段赋值，每一步都在为下一句做铺垫
        self._terminal = ANSITerminalWidget(self)
        self._terminal.key_input.connect(self._on_key_input)
        self._terminal.grid_resized.connect(self._on_grid_resized)
        self._terminal.cwd_changed.connect(self._on_cwd_changed)
        layout.addWidget(self._terminal, stretch=1)
        self._apply_initial_term_prefs()

        # 底部区域独立成容器：全屏时整体隐藏，快捷命令栏叠在原按钮行上方不挤压原按钮
        self._bottom_bar_widget = QWidget(self)
        bottom_lay = QVBoxLayout(self._bottom_bar_widget)
        bottom_lay.setContentsMargins(0, 0, 0, 0)
        bottom_lay.setSpacing(4)

        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        self._quick_cmd_bar = QFrame(self._bottom_bar_widget)
        qbar_lay = QHBoxLayout(self._quick_cmd_bar)
        qbar_lay.setContentsMargins(2, 0, 2, 0)
        qbar_lay.setSpacing(6)

        # 把显示文案和界面控件放在一起做，处理完的结果直接给后面用
        self._quick_cmd_edit = LineEdit(self._quick_cmd_bar)
        self._quick_cmd_edit.setPlaceholderText('输入命令')
        self._quick_cmd_edit.setToolTip('回车执行，Shift+Enter 上屏')
        self._quick_cmd_edit.setClearButtonEnabled(True)
        # 键盘统一走 eventFilter，避免同时接 returnPressed 导致回车执行两次
        self._quick_cmd_edit.installEventFilter(self)
        qbar_lay.addWidget(self._quick_cmd_edit, stretch=1)

        # 这一段连着处理界面控件和显示文案，前后顺序接起来看更清楚
        self._broadcast_check = CheckBox('多会话广播', self._quick_cmd_bar)
        self._broadcast_check.setToolTip('命令同步发到其它会话')
        self._broadcast_check.setFocusPolicy(Qt.NoFocus)
        qbar_lay.addWidget(self._broadcast_check)

        # 连续完成业务方法调用以及界面控件，每一步都在为下一句做铺垫
        self._encoding_combo = ComboBox(self._quick_cmd_bar)
        self._encoding_combo.setToolTip('终端字符编码')
        self._encoding_combo.setFixedWidth(96)
        self._encoding_combo.setFocusPolicy(Qt.NoFocus)
        self._encoding_combo.addItems([label for label, _ in _ENCODING_OPTIONS])
        self._encoding_combo.currentIndexChanged.connect(self._on_encoding_combo_changed)
        # 下拉框 NoFocus 时 Qt 仍响应悬停滚轮，必须拦截防止滚终端视野误切编码
        self._encoding_combo.installEventFilter(self)
        qbar_lay.addWidget(self._encoding_combo)

        # 先把布局和间距准备好，再接着处理界面控件，几步连着做完
        self._quick_cmd_btn = PrimaryPushButton('发送', self._quick_cmd_bar)
        self._quick_cmd_btn.setFixedWidth(56)
        self._quick_cmd_btn.setFocusPolicy(Qt.NoFocus)
        self._quick_cmd_btn.clicked.connect(
            lambda checked=False: self._send_quick_command())
        qbar_lay.addWidget(self._quick_cmd_btn)
        bottom_lay.addWidget(self._quick_cmd_bar)

        # 初始编码在 connect 信号之后应用，用 notify=False 确保启动不写配置不刷提示
        initial_enc = _load_settings().get('ssh_terminal_encoding', 'utf-8')
        init_label = next((lab for lab, codec in _ENCODING_OPTIONS
                           if codec == str(initial_enc).lower()), 'UTF-8')
        self._apply_encoding(init_label, notify=False)
        self._quick_cmd_bar.setVisible(self._quick_bar_visible)

        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(4)

        # 把界面控件和业务方法调用放在一起做，处理完的结果直接给后面用
        self._cmd_menu_btn = DropDownPushButton("常用命令")
        self._cmd_menu_btn.setFocusPolicy(Qt.NoFocus)
        btn_layout.addWidget(self._cmd_menu_btn)

        # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
        self._manage_cmd_btn = TransparentToolButton(FluentIcon.EDIT, self)
        self._manage_cmd_btn.setToolTip("管理常用命令（增删，保存到 settings.json）")
        self._manage_cmd_btn.setFocusPolicy(Qt.NoFocus)
        self._manage_cmd_btn.clicked.connect(self._manage_commands)
        btn_layout.addWidget(self._manage_cmd_btn)
        btn_layout.addStretch()

        # 先把界面控件准备好，再接着处理样式外观，几步连着做完
        self._lbl_cwd = BodyLabel('')
        self._lbl_cwd.setStyleSheet('color: gray;')
        self._lbl_cwd.setToolTip('远端工作目录（shell 通过 OSC 7 上报）')
        btn_layout.addWidget(self._lbl_cwd)

        # 把界面控件和业务方法调用放在一起做，处理完的结果直接给后面用
        self._btn_sftp_here = TransparentToolButton(FluentIcon.FOLDER, self)
        self._btn_sftp_here.setFocusPolicy(Qt.NoFocus)
        self._btn_sftp_here.setToolTip('在 SFTP 中打开此目录')
        self._btn_sftp_here.setEnabled(False)
        self._btn_sftp_here.clicked.connect(self._open_sftp_here)
        btn_layout.addWidget(self._btn_sftp_here)

        # DropDown 主体做常规取证，下拉选死机取证
        self._forensic_btn = DropDownPushButton("一键取证")
        self._forensic_btn.setFocusPolicy(Qt.NoFocus)
        self._forensic_btn.setToolTip(_FORENSIC_BTN_TIP)
        self._forensic_btn.setEnabled(False)
        self._forensic_btn.clicked.connect(
            lambda: self._start_forensic(crash_mode=False))
        forensic_menu = RoundMenu("取证模式", self)
        act_normal = QAction("常规诊断取证", forensic_menu)
        act_normal.triggered.connect(
            lambda checked=False: self._start_forensic(crash_mode=False))
        forensic_menu.addAction(act_normal)
        act_crash = QAction("死机/异常停止取证", forensic_menu)
        act_crash.triggered.connect(
            lambda checked=False: self._start_forensic(crash_mode=True))
        forensic_menu.addAction(act_crash)
        self._forensic_btn.setMenu(forensic_menu)
        btn_layout.addWidget(self._forensic_btn)

        # 连续完成界面控件以及业务方法调用，每一步都在为下一句做铺垫
        self._session_dir_btn = PushButton("会话记录")
        self._session_dir_btn.setFocusPolicy(Qt.NoFocus)
        self._session_dir_btn.setToolTip("在资源管理器中打开会话日志目录")
        self._session_dir_btn.clicked.connect(self._open_session_dir)
        btn_layout.addWidget(self._session_dir_btn)

        # 把界面控件和业务方法调用放在一起做，处理完的结果直接给后面用
        self._forensic_dir_btn = PushButton("取证记录")
        self._forensic_dir_btn.setFocusPolicy(Qt.NoFocus)
        self._forensic_dir_btn.setToolTip("在资源管理器中打开取证报告目录（logs/forensic）")
        self._forensic_dir_btn.clicked.connect(self._open_forensic_dir)
        btn_layout.addWidget(self._forensic_dir_btn)

        # 带文字的常驻 SFTP 入口：旁边的小图标按钮依赖 OSC 7 才亮，很多 shell 不上报
        self._btn_open_sftp = PushButton(FluentIcon.FOLDER, "SFTP 打开", self)
        self._btn_open_sftp.setFocusPolicy(Qt.NoFocus)
        self._btn_open_sftp.setToolTip("在 SFTP 中打开当前远端目录（未上报目录时打开默认路径）")
        self._btn_open_sftp.clicked.connect(self._open_sftp_any)
        btn_layout.addWidget(self._btn_open_sftp)

        # 把界面控件和业务方法调用放在一起做，处理完的结果直接给后面用
        self._cmd_btn = PushButton("CMD 打开")
        self._cmd_btn.setFocusPolicy(Qt.NoFocus)
        self._cmd_btn.clicked.connect(self._open_in_cmd)
        btn_layout.addWidget(self._cmd_btn)

        # 先把界面控件准备好，再接着处理业务方法调用，几步连着做完
        self._xshell_btn = PushButton("Xshell 打开")
        self._xshell_btn.setFocusPolicy(Qt.NoFocus)
        self._xshell_btn.clicked.connect(self._open_in_xshell)
        btn_layout.addWidget(self._xshell_btn)

        # 先把界面控件准备好，再接着处理样式外观，几步连着做完
        self._lbl_health = BodyLabel('●')
        self._lbl_health.setStyleSheet('color: gray; font-size: 14px;')
        self._lbl_health.setToolTip('连接状态: 未连接')
        btn_layout.addWidget(self._lbl_health)
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(5000)
        self._health_timer.timeout.connect(self._on_health_tick)
        self._health_timer.start()

        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        bottom_lay.addLayout(btn_layout)
        layout.addWidget(self._bottom_bar_widget)
        self._rebuild_cmd_menu()

    # 连接与重连编排

    def _connect_ssh(self):
        """用 worker 线程异步建连；失败由 _on_connect_error 统一处理。"""
        if self._closing:
            return
        # 连续完成业务方法调用以及信号回调，每一步都在为下一句做铺垫
        self._cleanup_connect_worker()
        self._conn_seq += 1
        self._terminal.write_output(f"正在连接 {self._host}:{self._port} ...\r\n")
        worker = SSHConnectWorker(self._host, self._port, self._username, self._password)
        worker.connected.connect(self._on_connected)
        worker.error.connect(self._on_connect_error)
        self._connect_worker = worker
        worker.start()

    def _on_connected(self, client):
        """SSHClient 建连成功 → 在 worker 线程异步 invoke_shell 开交互式 PTY。"""
        sender = self.sender()
        # 迟到信号双保险：面板已关闭或不是当前 connect worker 时，收到的 client 就地关掉
        if self._closing or (sender is not None and sender is not self._connect_worker):
            close_ssh_client(client, join_timeout=0)
            return
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._client = client
        self._cleanup_connect_worker()
        self._reconnecting = True
        self._set_health('gray', '连接中...')
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
            self._terminal.sync_grid(force=True)
            cols, rows = self._terminal.grid_size()
            self._opening_pty_size = (cols, rows)
            w = SSHShellOpenWorker(client, cols, rows)
            w.opened.connect(self._on_shell_opened)
            w.error.connect(self._on_shell_open_error)
            self._shell_worker = w
            _safe_release_worker(w)
            w.start()
        except Exception as e:
            self._on_shell_open_error(str(e))

    def _on_shell_opened(self, channel):
        """PTY 创建成功 → 启动后台 I/O 会话并开放终端输入。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        w = self.sender()
        is_current = (not self._closing and self._client is not None
                      and (w is None or w is self._shell_worker))
        if not is_current:
            # 迟到的 channel：就地关闭，防孤儿会话泄漏
            try:
                channel.close()
            except Exception:
                pass
            if w is not None and w is self._shell_worker:
                self._shell_worker = None
            return
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._shell_worker = None
        self._channel = channel
        self._pty_size_sent = self._opening_pty_size
        self._opening_pty_size = None
        self._pty_timer.stop()
        self._pending_pty_size = None

        # 这一段连着处理中间变量计算和实例字段赋值，前后顺序接起来看更清楚
        gen = self._conn_seq
        session = SSHShellSession(
            channel,
            on_ready=lambda g=gen: self._shell_ready.emit(g),
            on_closed=lambda reason, g=gen: self._shell_closed.emit(g, reason),
            encoding=self._encoding_codec,
        )
        self._shell_session = session
        session.start()

        self._terminal.set_input_enabled(True)
        if self.isVisible():
            self._terminal.setFocus()
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._disconnected = False
        self._reconnecting = False
        self._auto_reconnect_timer.stop()
        self._auto_reconnect_attempts = 0
        self._cmd_tracker.reset()
        self._reconnect_btn.setEnabled(True)
        self._reconnect_btn.setText("重新连接")
        self._reconnect_bar.hide()
        self._forensic_btn.setText("一键取证")
        self._forensic_btn.setToolTip(_FORENSIC_BTN_TIP)
        self._forensic_btn.setEnabled(True)
        self._open_session_log()
        self._log(f"[SSH] 已连接: {self._target_desc()}")
        self._set_health('green', '已连接')

        if self._start_dir:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            cmd = f"cd {shlex.quote(self._start_dir)}\r"
            self._feed_session_input(cmd)
            session.send(cmd)

    def _on_shell_open_error(self, error):
        """invoke_shell 失败→ 转断线态给重连入口。"""
        self._shell_worker = None
        if self._closing:
            return
        # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._terminal.write_output(f"[错误] 创建交互式 Shell 失败: {error}\r\n")
        conn_logger.error('SSH', f'创建交互式 Shell 失败: {error}',
                          host=self._host, port=self._port, user=self._username)
        self._close_client_nonblocking()
        self._reconnecting = False
        self._disconnected = False
        self._on_link_lost()
        self._reconnect_label.setText("连接异常")
        self._reconnect_bar.show()

    def _on_connect_error(self, error):
        """SSH 连接失败 → 显示重连条。"""
        self._cleanup_connect_worker()
        if self._closing:
            return
        # 把业务方法调用和控件状态放在一起做，处理完的结果直接给后面用
        self._terminal.write_output(f"[连接失败] {error}\r\n")
        self._log(f"[SSH] 连接失败: {self._target_desc()} - {error}")
        self._reconnecting = False
        self._disconnected = True
        self._forensic_btn.setEnabled(False)
        self._reconnect_label.setText("连接失败")
        self._reconnect_btn.setEnabled(True)
        self._reconnect_btn.setText("重新连接")
        self._reconnect_bar.show()
        self._set_health('red', '连接失败')
        self._schedule_auto_reconnect()
        # 用固定 key 复用同一条 InfoBar：自动重连/反复失败只在原地更新内容，不叠一屏提示
        try:
            show_info_bar(str(error)[:160], 'error', title='SSH 连接失败',
                          duration=5000, parent=self,
                          key=f'ssh_conn_err_{id(self)}')
        except RuntimeError:
            pass

    def _reconnect_clicked(self):
        """手动重连入口：取消待触发的自动重连倒计时并重置退避次数。"""
        # 连续完成生命周期状态以及实例字段赋值，每一步都在为下一句做铺垫
        self._auto_reconnect_timer.stop()
        self._auto_reconnect_attempts = 0
        self._begin_reconnect()

    def _begin_reconnect(self):
        """执行一次重连：先拆旧会话再复用首次建连流程，_reconnecting 做连点闸门。"""
        if self._reconnecting or self._closing:
            return
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        self._reconnecting = True
        self._reconnect_btn.setEnabled(False)
        self._reconnect_btn.setText("重连中...")
        self._terminal.set_input_enabled(False)
        self._log(f"[SSH] 正在重新连接: {self._target_desc()}")
        self._set_health('gray', '连接中...')
        self._cleanup_dead_connection()
        self._connect_ssh()

    def _on_link_lost(self):
        """断线单点收口：冲掉剩余输出、关日志、停输入、亮重连条。"""
        if self._disconnected or self._closing:
            return
        # 把后台会话缓冲里尚未投递的尾巴先画出来，再断输入与写日志收尾
        session = self._shell_session
        if session is not None:
            rest = session.take_output()
            if rest:
                self._write_terminal_and_log(rest)
        # 连续完成业务方法调用以及控件状态，每一步都在为下一句做铺垫
        self._disconnected = True
        self._reconnecting = False
        self._close_session_log("断开")
        self._terminal.set_input_enabled(False)
        self._forensic_btn.setEnabled(False)
        self._reconnect_label.setText("连接已断开")
        self._reconnect_btn.setEnabled(True)
        self._reconnect_btn.setText("重新连接")
        self._reconnect_bar.show()
        self._log(f"[SSH] 连接已断开: {self._target_desc()}")
        self._set_health('red', '连接已断开')
        self._schedule_auto_reconnect()

    def _cleanup_connect_worker(self):
        """非阻塞释放 connect worker：先断信号与 abort，再按运行状态保活/销毁。"""
        w, self._connect_worker = self._connect_worker, None
        if w is None:
            return
        try:
            w.connected.disconnect()
        except (TypeError, RuntimeError, AttributeError):
            pass
        try:
            w.error.disconnect()
        except (TypeError, RuntimeError, AttributeError):
            pass
        if qthread_running(w):
            if hasattr(w, 'abort'):
                w.abort()
            _safe_release_worker(w)
        elif qobject_alive(w):
            w.deleteLater()

    def _cleanup_shell_worker(self):
        """清理进行中的 invoke_shell worker；迟到结果由 worker 的 _abort 自行关闭。"""
        w, self._shell_worker = self._shell_worker, None
        if w is None:
            return
        try:
            w.opened.disconnect()
        except (TypeError, RuntimeError, AttributeError):
            pass
        try:
            w.error.disconnect()
        except (TypeError, RuntimeError, AttributeError):
            pass
        if qthread_running(w):
            if hasattr(w, 'abort'):
                w.abort()
            _safe_release_worker(w)
        elif qobject_alive(w):
            w.deleteLater()

    def _close_client_nonblocking(self):
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        c, self._client = self._client, None
        close_ssh_client(c, join_timeout=0)

    def _cleanup_dead_connection(self):
        """按「停 I/O 会话 → 关 channel → 非阻塞关 Transport/client」拆连接，不卡 GUI。"""
        # 连续完成数值累计以及中间变量计算，每一步都在为下一句做铺垫
        self._conn_seq += 1
        session, self._shell_session = self._shell_session, None
        if session is not None:
            session.stop(join_timeout=0.3)
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        self._cleanup_shell_worker()
        ch, self._channel = self._channel, None
        if ch is not None and session is None:
            try:
                ch.close()
            except Exception:
                pass
        self._close_client_nonblocking()

    # 交互式 Shell I/O ─

    def _drain_shell_output(self, gen: int):
        """GUI 槽：整批取走当前会话积压输出，一次喂给终端与日志记录器。"""
        if self._closing or gen != self._conn_seq:
            return
        session = self._shell_session
        if session is None:
            return
        text = session.take_output()
        if text:
            self._write_terminal_and_log(text)

    def _on_shell_closed(self, gen: int, reason: str):
        """后台会话结束回调：只响应匹配当前代次且非主动关闭的事件。"""
        if self._closing or gen != self._conn_seq or self._disconnected:
            return
        # 远端正常结束 shell 也会发 EOF，单独留痕，避免算作传输错误。
        target = dict(host=self._host, port=self._port, user=self._username)
        if reason == 'eof':
            conn_logger.info('SSH', '远端结束会话，收到 EOF', **target)
        else:
            detail = getattr(self._shell_session, 'last_error', '') or reason
            conn_logger.error('SSH', '连接异常断开', error_type='ConnectionLost',
                              detail=detail, **target)
        marker = "\r\n[连接已断开]\r\n" if reason == 'eof' else "\r\n[连接异常断开]\r\n"
        self._write_terminal_and_log(marker)
        self._on_link_lost()

    def _on_shell_output(self, text: str):
        """兼容入口：外部直接 emit 时也走统一终端+日志写入。"""
        if self._closing:
            return
        self._write_terminal_and_log(text)

    def _write_terminal_and_log(self, text: str):
        """把文本同时写入终端控件与后台日志记录器。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._terminal.write_output(text)
        self._session_log.write_output(text, self._terminal.alt_screen)

    def _on_key_input(self, data: str):
        """键盘输入先喂日志重组器，再交给后台会话发送队列。"""
        self._feed_session_input(data)
        if self._closing:
            return
        session = self._shell_session
        if session is not None:
            session.send(data)
            return
        # 兜底：无会话包装但 channel 尚在时直发
        ch = self._channel
        if ch is not None and not ch.closed:
            try:
                ch.send(data)
            except Exception:
                pass

    def _on_grid_resized(self, cols: int, rows: int):
        """网格尺寸变化 → 120ms 去抖后下发 PTY resize。"""
        self._pending_pty_size = (cols, rows)
        if not self._pty_timer.isActive():
            self._pty_timer.start()

    def _apply_pty_size(self):
        """去抖到期后通过会话队列下发尺寸。"""
        size = self._pending_pty_size
        if size is None or self._closing or size == self._pty_size_sent:
            return
        session = self._shell_session
        if session is not None:
            # 先把业务方法调用准备好，再接着处理实例字段赋值，几步连着做完
            session.resize(size[0], size[1])
            self._pty_size_sent = size
            return
        ch = self._channel
        if ch is not None and not ch.closed:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
                ch.resize_pty(width=size[0], height=size[1])
                self._pty_size_sent = size
            except Exception:
                pass

    # 会话记录器

    def _open_session_log(self):
        """开启本次连接的会话录像文件；清理历史日志也在后台写入线程执行。"""
        self._close_session_log()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            settings = _load_settings()
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                max_age = int(settings.get("ssh_session_log_retention_days", 30))
                max_files = int(settings.get("ssh_session_log_max_files", 500))
            except (TypeError, ValueError):
                max_age, max_files = 30, 500
            # 构造时把运行字段和文件路径存到 self 上，整个对象生命周期都能用
            self._session_log.retention_days = max_age
            self._session_log.max_files = max_files
            target = f"{self._username}@{self._host}:{self._port}"
            if self._server_name:
                target += f" ({self._server_name})"
            self._session_path = self._session_log.open_session(
                self._server_name or self._host, target, cleanup=True)
        except Exception as e:
            # 把传入的文件路径保存到成员属性里，后续方法不用再问外面要
            self._session_path = None
            conn_logger.exception('SSH', '创建会话日志文件失败', exc=e,
                                  host=self._host, port=self._port)

    @staticmethod
    def _cleanup_session_logs(session_dir: str):
        """按设置清理历史会话日志。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            settings = _load_settings()
            max_age = int(settings.get("ssh_session_log_retention_days", 30))
            max_files = int(settings.get("ssh_session_log_max_files", 500))
            removed = cleanup_log_dir(session_dir, max_files=max_files,
                                      max_age_days=max_age, suffix='.log')
            if removed:
                conn_logger.info('SSH', f'会话日志闭环清理: 删除 {removed} 个历史文件')
        except Exception:
            pass

    def _write_session(self, text: str):
        """兼容入口：直接投递一段输出到后台录像记录器。"""
        self._session_log.write_output(text, self._terminal.alt_screen)

    def _close_session_log(self, reason: str = "结束"):
        """幂等关闭录像文件。"""
        # 把生命周期状态和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._session_log.close(reason)
        self._session_path = None

    def _feed_session_input(self, data: str):
        """重组上行键流中的已完成命令行并送入录像。"""
        for line in self._cmd_tracker.feed(data):
            self._session_log.write_command(line)

    def _open_session_dir(self):
        """在资源管理器中打开会话日志目录。"""
        path = get_session_log_dir()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            os.makedirs(path, exist_ok=True)
            subprocess.Popen(['explorer', path])
        except Exception as e:
            self._log(f"[SSH] 打开会话日志目录失败: {e}")

    # 连接状态指示灯

    def _on_health_tick(self):
        """5s 定时回调：只在标签可见时刷新指示灯，后台标签零无效样式刷新。"""
        if self.isVisible():
            self._update_conn_health()

    def showEvent(self, event):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().showEvent(event)
        self._update_conn_health()

    def _update_conn_health(self):
        """只读本地状态刷新状态灯：断线优先判红。"""
        if self._closing:
            return
        if self._disconnected:
            self._set_health('red', '连接已断开')
            return
        active = False
        if self._client is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                t = self._client.get_transport()
                active = bool(t is not None and t.is_active())
            except Exception:
                active = False
        if active and self._channel is not None and not self._channel.closed:
            self._set_health('green', '已连接')
        elif self._client is not None and active:
            self._set_health('gray', '连接中...')
        elif self._client is None and self._reconnect_bar.isVisible():
            self._set_health('red', '连接已断开')
        else:
            self._set_health('gray', '连接中...')

    def _set_health(self, color, text):
        """设置状态灯颜色与提示；颜色未变时不重复 setStyleSheet 触发样式重算。"""
        tip = f'连接状态: {text}'
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if color != self._last_health_color:
                # 先把中间变量计算准备好，再接着处理样式外观，几步连着做完
                c = _HEALTH_COLORS.get(color, "gray")
                self._lbl_health.setStyleSheet(f'color: {c}; font-size: 14px;')
                self._last_health_color = color
            if self._lbl_health.toolTip() != tip:
                self._lbl_health.setToolTip(tip)
        except Exception:
            pass

    # 一键取证

    def _start_forensic(self, crash_mode: bool = False):
        """启动后台取证；运行中再次点击主体按钮 = 取消。"""
        if (self._closing or self._disconnected or self._client is None
                or self._channel is None or self._channel.closed):
            return
        w = self._forensic_worker
        if qthread_running(w):
            # 先把业务方法调用准备好，再接着处理控件状态，几步连着做完
            w.cancel()
            self._forensic_btn.setEnabled(False)
            self._forensic_btn.setText("正在取消...")
            self._log(f"[SSH] 已请求取消取证: {self._target_desc()}")
            return
        # 这一段连着处理信号回调和实例字段赋值，前后顺序接起来看更清楚
        self._forensic_btn.setEnabled(True)
        self._forensic_mode = "死机取证" if crash_mode else "取证中"
        self._forensic_btn.setText(f"{self._forensic_mode}...")
        self._forensic_btn.setToolTip("点击取消取证")
        mode_tag = "死机取证" if crash_mode else "取证"
        self._log(f"[SSH] {mode_tag}开始: {self._target_desc()}")
        worker = ForensicWorker(
            self._client, self._host, self._port, self._username,
            server_name=self._server_name, session_log_path=self._session_path,
            crash_mode=crash_mode)
        worker.progress.connect(self._on_forensic_progress)
        worker.report_ready.connect(self._on_forensic_done)
        worker.failed.connect(self._on_forensic_failed)
        worker.cancelled.connect(self._on_forensic_cancelled)
        self._forensic_worker = worker
        _safe_release_worker(worker)
        worker.start()

    def _on_forensic_progress(self, idx: int, total: int, title: str):
        if self._closing:
            return
        self._forensic_btn.setText(f"{self._forensic_mode} {idx}/{total}")

    def _on_forensic_cancelled(self):
        if self._closing:
            return
        # 把当前结果反馈给用户并记进日志，出了问题好回溯
        self._restore_forensic_btn()
        self._log(f"[SSH] 取证已取消（未生成报告）: {self._target_desc()}")
        show_info_bar("取证已取消，未生成报告", "warning",
                      title="一键取证", parent=self, duration=4000)

    def _on_forensic_done(self, path: str):
        if self._closing:
            return
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        self._restore_forensic_btn()
        self._log(f"[SSH] 取证完成，报告: {path}")
        bar = show_info_bar(f"报告已生成：{os.path.basename(path)}", "success",
                            title="取证完成", parent=self, duration=6000)
        act = QAction("打开报告文件", bar)
        act.triggered.connect(lambda checked=False, p=path: self._reveal_forensic_report(p))
        bar.addAction(act)

    def _on_forensic_failed(self, msg: str):
        if self._closing:
            return
        # 连续完成日志和用户提示以及业务方法调用，每一步都在为下一句做铺垫
        self._restore_forensic_btn()
        first_line = str(msg or "未知错误").splitlines()[0] if msg else "未知错误"
        self._log(f"[SSH] 取证失败: {first_line}")
        show_info_bar(first_line, "error", title="取证失败", parent=self, duration=5000)

    def _restore_forensic_btn(self):
        # 这一段连着处理显示文案和中间变量计算，前后顺序接起来看更清楚
        self._forensic_btn.setText("一键取证")
        self._forensic_btn.setToolTip(_FORENSIC_BTN_TIP)
        connected = (self._client is not None and not self._disconnected
                     and not self._closing)
        self._forensic_btn.setEnabled(connected)

    def _open_forensic_dir(self):
        """在资源管理器中打开取证报告目录。"""
        path = get_forensic_dir()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            os.makedirs(path, exist_ok=True)
            subprocess.Popen(['explorer', path])
        except Exception as e:
            self._log(f"[SSH] 打开取证报告目录失败: {e}")

    def _reveal_forensic_report(self, path: str):
        """在资源管理器中定位并选中报告文件。"""
        try:
            subprocess.Popen(['explorer', f'/select,{path}'])
        except Exception as e:
            self._log(f"[SSH] 打开报告文件失败: {e}")

    # 常用命令条

    def _get_commands(self) -> list:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        settings = _load_settings()
        commands = settings.get("ssh_commands")
        if not isinstance(commands, list) or not commands:
            commands = list(DEFAULT_SSH_COMMANDS)
        return commands

    def _rebuild_cmd_menu(self):
        """用配置里的命令列表整棵替换下拉菜单。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        commands = self._get_commands()
        self._auto_run = bool(_load_settings().get("ssh_cmd_auto_run", False))
        menu = RoundMenu("常用命令", self)
        for cmd in commands:
            # 把中间变量计算和信号回调放在一起做，处理完的结果直接给后面用
            act = QAction(str(cmd), menu)
            act.triggered.connect(lambda checked=False, c=str(cmd): self._send_command(c))
            menu.addAction(act)
        # 先把业务方法调用准备好，再接着处理信号回调，几步连着做完
        menu.addSeparator()
        self._auto_run_act = QAction("发送后自动执行（追加回车）", menu)
        self._auto_run_act.setCheckable(True)
        self._auto_run_act.setChecked(self._auto_run)
        self._auto_run_act.toggled.connect(self._toggle_auto_run)
        menu.addAction(self._auto_run_act)
        manage_act = QAction("管理命令...", menu)
        manage_act.triggered.connect(self._manage_commands)
        menu.addAction(manage_act)
        self._cmd_menu_btn.setMenu(menu)

    def _send_command(self, cmd: str):
        """把常用命令当作键盘输入发送。"""
        if self._channel is None or self._channel.closed or self._disconnected:
            self._terminal.write_output("[提示] 未连接，无法发送命令\r\n")
            return
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        payload = cmd + ('\r' if self._auto_run else '')
        self._on_key_input(payload)
        self._terminal.setFocus()

    def _toggle_auto_run(self, checked: bool):
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._auto_run = checked
        _save_settings({"ssh_cmd_auto_run": checked})

    def _manage_commands(self):
        """命令增删对话框：只有 Accepted 才写配置并重建菜单。"""
        dlg = SshCommandEditDialog(self._get_commands(), self)
        if dlg.exec() == QDialog.Accepted:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            _save_settings({"ssh_commands": dlg.commands()})
            self._rebuild_cmd_menu()

    # 外部客户端

    def _open_in_cmd(self):
        """用系统 OpenSSH 在独立 CMD 窗口打开同一目标。"""
        if not shutil.which('ssh'):
            # 连续完成中间变量计算以及显示文案，每一步都在为下一句做铺垫
            w = MessageBox(
                "未找到 SSH 客户端",
                "系统中未安装 OpenSSH 客户端。\n"
                "请在 Windows 设置 > 应用 > 可选功能 中安装 OpenSSH 客户端。",
                self
            )
            w.yesButton.setText("确定")
            w.cancelButton.hide()
            w.exec()
            return
        cmd = f'ssh -p {self._port} {self._username}@{self._host}'
        try:
            subprocess.Popen(['cmd', '/k', cmd], creationflags=subprocess.CREATE_NEW_CONSOLE)
        except Exception as e:
            conn_logger.exception('SSH', '启动 CMD 终端失败', exc=e,
                                  host=self._host, port=self._port)

    def _open_in_xshell(self):
        """用 Xshell 拉起同一目标。"""
        xshell_path = shutil.which('xshell') or shutil.which('Xshell')
        if not xshell_path:
            self._log("[SSH] 未找到 Xshell，请确认已安装并加入系统 PATH")
            return
        xshell_url = f'ssh://{self._username}:{self._password}@{self._host}:{self._port}'
        try:
            subprocess.Popen([xshell_path, '-url', xshell_url])
        except Exception as e:
            self._log(f"[SSH] 启动 Xshell 失败: {e}")

    # 快捷命令栏 / 广播 / 编码切换

    def _can_send_input(self) -> bool:
        """当前是否有可写会话且未断开/关闭。"""
        if self._closing or self._disconnected:
            return False
        if self._shell_session is not None:
            return True
        ch = self._channel
        return ch is not None and not ch.closed

    def eventFilter(self, obj, event):
        """快捷命令输入框按键与编码下拉框悬停滚轮拦截。"""
        if (obj is getattr(self, '_encoding_combo', None)
                and event.type() == QEvent.Type.Wheel):
            event.ignore()
            return True
        edit = getattr(self, '_quick_cmd_edit', None)
        if edit is not None and obj is edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key_Return, Qt.Key_Enter):
                # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
                execute = not bool(event.modifiers() & Qt.ShiftModifier)
                self._send_quick_command(execute=execute)
                return True
            if key == Qt.Key_Up:
                self._quick_history_step(-1)
                return True
            if key == Qt.Key_Down:
                self._quick_history_step(1)
                return True
        return super().eventFilter(obj, event)

    def _quick_history_step(self, delta: int):
        if not self._quick_cmd_history:
            return
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        pos = self._quick_cmd_history_pos + delta
        pos = max(0, min(len(self._quick_cmd_history), pos))
        self._quick_cmd_history_pos = pos
        if pos == len(self._quick_cmd_history):
            self._quick_cmd_edit.clear()
        else:
            self._quick_cmd_edit.setText(self._quick_cmd_history[pos])

    def _send_quick_command(self, text: str | None = None, *, execute: bool = True) -> bool:
        """把快捷命令栏文本发往远端，勾选广播时同步发其它会话。走 ``_on_key_input`` 与手敲键盘同一条路径，因此命令行录像、字符编码、会话队列背压等行为完全一致。返回是否成功投递。"""
        if text is None:
            text = self._quick_cmd_edit.text()
        text = str(text).rstrip('\r\n')
        if not text and not execute:
            return False
        if not self._can_send_input():
            self._terminal.write_output("[提示] 未连接，无法发送命令\r\n")
            return False

        if text:
            if not self._quick_cmd_history or self._quick_cmd_history[-1] != text:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                self._quick_cmd_history.append(text)
                self._quick_cmd_history = self._quick_cmd_history[-50:]
                _save_settings({'ssh_quick_cmd_history': list(self._quick_cmd_history)})
            self._quick_cmd_history_pos = len(self._quick_cmd_history)

        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        payload = text + ('\r' if execute else '')
        self._on_key_input(payload)

        if self._broadcast_check.isChecked():
            targets = [p for p in list(_LIVE_SSH_PANELS)
                       if p is not self and not p._closing and p.is_connected]
            for p in targets:
                try:
                    p._on_key_input(payload)
                except RuntimeError:
                    continue
            if targets:
                self._log(f"[SSH] 广播命令到 {len(targets)} 个其它会话: {text[:60]}")

        # 先把控件状态准备好，再接着处理实例字段赋值，几步连着做完
        self._quick_cmd_edit.clear()
        self._quick_cmd_history_pos = len(self._quick_cmd_history)
        self._terminal.setFocus()
        return True

    def _on_encoding_combo_changed(self, index: int):
        self._apply_encoding(int(index), notify=True)

    def _apply_encoding(self, index_or_label, *, notify: bool = True):
        """切换会话上下行字符编码，重建会话增量解码器。"""
        label = None
        codec = None
        if isinstance(index_or_label, int):
            if 0 <= index_or_label < len(_ENCODING_OPTIONS):
                label, codec = _ENCODING_OPTIONS[index_or_label]
        else:
            s = str(index_or_label)
            for lab, c in _ENCODING_OPTIONS:
                if s == lab or s.lower() == c:
                    label, codec = lab, c
                    break
        if label is None:
            label, codec = 'UTF-8', 'utf-8'
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._encoding_label = label
        self._encoding_codec = codec

        for i, (lab, _) in enumerate(_ENCODING_OPTIONS):
            if lab == label:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                self._encoding_combo.blockSignals(True)
                self._encoding_combo.setCurrentIndex(i)
                self._encoding_combo.blockSignals(False)
                break

        session = self._shell_session
        if session is not None:
            try:
                session.set_encoding(codec)
            except Exception as e:
                conn_logger.error('SSH', f'切换终端编码失败: {e}',
                                  host=self._host, port=self._port)
        if notify:
            _save_settings({'ssh_terminal_encoding': codec})
            if session is not None:
                # 只写本地终端提示，不写 _session_log，避免伪造远端输出污染会话日志
                self._terminal.write_output(f"\r\n[编码已切换为 {label}]\r\n")

    # 偏好持久化、右键扩展与全屏

    def _apply_initial_term_prefs(self):
        """启动时静默恢复字体/配色/鼠标偏好并接持久化信号。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        s = _load_settings()
        t = self._terminal
        try:
            pt = int(s.get('ssh_terminal_font_size', 10))
        except (TypeError, ValueError):
            pt = 10
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        fam = str(s.get('ssh_terminal_font_family', '') or '')
        t.set_font_config(fam, pt, emit=False)
        t.set_palette(str(s.get('ssh_terminal_palette', '') or '深色经典'), emit=False)
        t.copy_on_select = bool(s.get('ssh_copy_on_select', False))
        t.right_click_paste = bool(s.get('ssh_right_click_paste', False))
        t.set_blink_enabled(bool(s.get('ssh_cursor_blink', True)))

        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._prefs_save_timer = QTimer(self)
        self._prefs_save_timer.setSingleShot(True)
        self._prefs_save_timer.setInterval(300)
        self._font_prefs_pending = None
        self._prefs_save_timer.timeout.connect(self._flush_font_prefs)

        # 把这组控件的事件信号一次性绑好，处理逻辑都放在各自的函数里
        t.font_prefs_changed.connect(self._on_font_prefs_changed)
        t.palette_changed.connect(self._on_palette_changed)
        t.term_prefs_changed.connect(self._on_term_prefs_changed)
        t.fullscreen_requested.connect(self._toggle_fullscreen)
        t.context_menu_populate.connect(self._extend_terminal_menu)

    def _on_font_prefs_changed(self, family: str, pt: int):
        # Ctrl+滚轮一次滚动会连发多档缩放，合并 300ms 只写一次配置避免刷盘卡顿
        self._font_prefs_pending = (family, int(pt))
        self._prefs_save_timer.start()

    def _flush_font_prefs(self):
        if self._font_prefs_pending is None:
            return
        # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
        family, pt = self._font_prefs_pending
        self._font_prefs_pending = None
        _save_settings({'ssh_terminal_font_family': family,
                        'ssh_terminal_font_size': int(pt)})

    def _on_palette_changed(self, name: str):
        _save_settings({'ssh_terminal_palette': name})

    def _on_term_prefs_changed(self, d: dict):
        _save_settings({
            'ssh_copy_on_select': bool(d.get('copy_on_select', False)),
            'ssh_right_click_paste': bool(d.get('right_click_paste', False)),
            'ssh_cursor_blink': bool(d.get('cursor_blink', True)),
        })

    def _extend_terminal_menu(self, menu):
        """给终端右键菜单追加会话级入口。"""
        # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
        menu.addSeparator()
        act_sftp = menu.addAction('SFTP 打开目录')
        act_sftp.setEnabled(bool(self.remote_path))
        act_sftp.triggered.connect(lambda checked=False: self._open_sftp_here())

        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        act_auto = menu.addAction('断线自动重连')
        act_auto.setCheckable(True)
        act_auto.setChecked(self._auto_reconnect)
        act_auto.toggled.connect(self._on_auto_reconnect_toggled)

        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        act_qbar = menu.addAction('快捷命令栏')
        act_qbar.setCheckable(True)
        act_qbar.setChecked(self._quick_bar_visible)
        act_qbar.toggled.connect(self._on_quick_bar_toggled)

    def _on_auto_reconnect_toggled(self, on: bool):
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._auto_reconnect = bool(on)
        _save_settings({'ssh_auto_reconnect': self._auto_reconnect})
        if not self._auto_reconnect:
            # 把生命周期状态和实例字段赋值放在一起做，处理完的结果直接给后面用
            self._auto_reconnect_timer.stop()
            self._auto_reconnect_attempts = 0
            if self._disconnected and not self._reconnecting:
                self._reconnect_label.setText('连接已断开')
        elif self._disconnected and not self._closing:
            # 这一段连着处理控件状态和业务方法调用，前后顺序接起来看更清楚
            self._reconnect_bar.show()
            self._schedule_auto_reconnect()

    def _on_quick_bar_toggled(self, on: bool):
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._quick_bar_visible = bool(on)
        _save_settings({'ssh_quick_bar_visible': self._quick_bar_visible})
        self._quick_cmd_bar.setVisible(self._quick_bar_visible and not self._fullscreen_active)

    def _toggle_fullscreen(self):
        self._set_fullscreen(not self._fullscreen_active)

    def _set_fullscreen(self, active: bool):
        """面板级全屏：隐藏底部工具栏与快捷栏；在会话窗口内联动隐藏标签栏并全屏。"""
        active = bool(active)
        if active == self._fullscreen_active:
            return
        # 把控件状态和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._fullscreen_active = active
        self._terminal.set_fullscreen_state(active)
        self._bottom_bar_widget.setVisible(not active)
        self._quick_cmd_bar.setVisible(self._quick_bar_visible and not active)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            win = self.window()
            if win is not None and hasattr(win, 'set_terminal_immersive'):
                win.set_terminal_immersive(active)
            elif isinstance(win, SSHTerminalWindow):
                if active:
                    win.showFullScreen()
                else:
                    win.showNormal()
        except RuntimeError:
            pass
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._terminal.setFocus()
        self._terminal._update_cursor_overlay()

    # 断线自动重连

    def _schedule_auto_reconnect(self):
        if self._closing or not self._auto_reconnect or not self._disconnected:
            return
        max_n = len(_AUTO_RECONNECT_DELAYS)
        if self._auto_reconnect_attempts >= max_n:
            # 先把生命周期状态准备好，再接着处理显示文案，几步连着做完
            self._auto_reconnect_timer.stop()
            self._reconnect_label.setText('多次重连未成功，请手动重连')
            return
        # 这一段连着处理中间变量计算和数值累计，前后顺序接起来看更清楚
        delay = _AUTO_RECONNECT_DELAYS[self._auto_reconnect_attempts]
        self._auto_reconnect_attempts += 1
        self._auto_reconnect_at = time.monotonic() + delay
        self._update_auto_reconnect_label()
        self._auto_reconnect_timer.start()

    def _update_auto_reconnect_label(self):
        # 这一段连着处理中间变量计算和显示文案，前后顺序接起来看更清楚
        rem = max(0, int(round(self._auto_reconnect_at - time.monotonic())))
        self._reconnect_label.setText(
            f'连接已断开，{rem} 秒后自动重连，第 {self._auto_reconnect_attempts} 次')

    def _auto_reconnect_tick(self):
        if self._closing or not self._auto_reconnect or not self._disconnected:
            self._auto_reconnect_timer.stop()
            return
        if time.monotonic() >= self._auto_reconnect_at:
            self._auto_reconnect_fire()
        else:
            self._update_auto_reconnect_label()

    def _auto_reconnect_fire(self):
        """倒计时到期触发一次自动重连；不在倒计时状态时调用为安全空操作。"""
        if self._closing or not self._auto_reconnect:
            self._auto_reconnect_timer.stop()
            return
        self._auto_reconnect_timer.stop()
        if not self._disconnected or self._reconnecting:
            return
        self._begin_reconnect()

    # 生命周期

    def shutdown(self):
        """释放面板持有的全部会话与后台任务。先置 _closing 并递增代次，再断开内部信号连接、停定时器、停 I/O 会话、非阻塞关闭 Transport，最后关闭后台录像文件。"""
        if self._closing:
            return
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._closing = True
        self._conn_seq += 1
        self._auto_reconnect_timer.stop()
        if hasattr(self, '_prefs_save_timer'):
            # 这一段连着处理生命周期状态和业务方法调用，前后顺序接起来看更清楚
            self._prefs_save_timer.stop()
            self._flush_font_prefs()
        # 连续完成生命周期状态以及实例字段赋值，每一步都在为下一句做铺垫
        _LIVE_SSH_PANELS.discard(self)
        self._pty_timer.stop()
        self._health_timer.stop()
        self._pending_pty_size = None
        self._pty_size_sent = None
        for sig in (self._shell_ready, self._shell_closed):
            try:
                sig.disconnect()
            except (TypeError, RuntimeError):
                pass
        try:
            self._terminal.set_input_enabled(False)
        except RuntimeError:
            pass
        self._cleanup_dead_connection()

        fw, self._forensic_worker = self._forensic_worker, None
        if fw is not None:
            for sig in (fw.progress, fw.report_ready, fw.failed, fw.cancelled):
                try:
                    sig.disconnect()
                except (TypeError, RuntimeError):
                    pass
            if qthread_running(fw) and hasattr(fw, 'cancel'):
                try:
                    fw.cancel()
                except Exception:
                    pass

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._cleanup_connect_worker()
        self._close_session_log("关闭")


class SshCommandEditDialog(QDialog):
    """常用命令的新增/删除对话框，确认后由调用方写回配置。"""

    def __init__(self, commands, parent=None):
        # 连续完成业务方法调用以及显示文案，每一步都在为下一句做铺垫
        super().__init__(parent)
        self.setWindowTitle("管理常用命令")
        self.resize(420, 360)
        self._commands = [str(c) for c in commands]

        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._list = QListWidget(self)
        self._list.addItems(self._commands)
        layout.addWidget(self._list, stretch=1)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        add_row = QHBoxLayout()
        self._edit = LineEdit(self)
        self._edit.setPlaceholderText("输入新命令，如 systemctl status snooker")
        self._edit.returnPressed.connect(self._add)
        add_row.addWidget(self._edit, stretch=1)
        add_btn = PushButton("添加")
        add_btn.clicked.connect(self._add)
        add_row.addWidget(add_btn)
        layout.addLayout(add_row)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        op_row = QHBoxLayout()
        del_btn = PushButton("删除选中")
        del_btn.clicked.connect(self._remove)
        op_row.addWidget(del_btn)
        op_row.addStretch()
        save_btn = PrimaryPushButton("保存")
        save_btn.clicked.connect(self.accept)
        op_row.addWidget(save_btn)
        layout.addLayout(op_row)

    def _add(self):
        text = self._edit.text().strip()
        if not text:
            return
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._commands.append(text)
        self._list.addItem(text)
        self._edit.clear()
        self._edit.setFocus()

    def _remove(self):
        row = self._list.currentRow()
        if row >= 0:
            self._list.takeItem(row)
            del self._commands[row]

    def commands(self):
        """返回命令列表副本，保持用户排定的顺序。"""
        return list(self._commands)


class SSHTerminalWindow(QDialog):
    """把终端面板包成独立窗口的兼容外壳。"""

    def __init__(self, host, port, username, password, log_callback=None, parent=None,
                 start_dir=''):
        # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
        super().__init__(parent)
        apply_window_qss(self)
        self.setWindowTitle(f"SSH 终端 - {host}:{port}")
        self.resize(900, 560)
        self._panel = SSHTerminalPanel(
            host, port, username, password,
            log_callback=log_callback, parent=self, start_dir=start_dir
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._panel)
        # 独立窗口壳不在会话标签容器里，得自己把 SFTP 跳转信号接到会话管理器
        self._panel.open_sftp_here.connect(self._open_sftp_for_panel)

    def _open_sftp_for_panel(self, cwd: str):
        """独立窗口壳接到 SFTP 请求时，经全局会话管理器打开同目标 SFTP 会话。"""
        from core.frp_remote import get_session_manager
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        p = self._panel
        get_session_manager().open_panel_session(
            "sftp", p._host, p._port, p._username, p._password,
            server_name=p._server_name, default_remote_path=cwd or None,
        )

    def focusNextPrevChild(self, next_: bool) -> bool:
        # 独立窗口同样把 Tab 留给终端补全
        return False

    def closeEvent(self, event):
        # 先把生命周期状态准备好，再接着处理业务方法调用，几步连着做完
        self._panel.shutdown()
        super().closeEvent(event)
