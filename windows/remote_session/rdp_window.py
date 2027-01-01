# -*- coding: utf-8 -*-
"""远程桌面窗口：跨进程 SetParent 需要先 AttachThreadInput 附加线程输入队列。"""

import sys
import time
import ctypes
import subprocess

from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget
from PySide6.QtCore import QTimer, Qt, QProcess
from PySide6.QtGui import QGuiApplication
from qfluentwidgets import CaptionLabel, BodyLabel, PushButton

from core.conn_logger import conn_logger
from core.theme_qss import apply_window_qss

if sys.platform == 'win32':
    from win_api.windows_api import (
        _user32, _k32, _SetParent_err,
        find_rdp_window_by_pid, find_rdp_session_window, find_mstsc_pids,
        get_window_class_name, GWL_STYLE, WS_CAPTION, WS_THICKFRAME,
        RDP_SESSION_CLASSES, _enum_windows_of_pid,
    )


class RDPPanel(QWidget):
    """远程桌面面板：通过 cmdkey 静默注册 RDP 凭据。"""

    # 进程退出后，连续多少轮找不到窗口才判定会话结束
    _DEAD_ROUNDS = 8

    def __init__(self, host, port, username, password, server_name='', log_callback=None, parent=None):
        # 把传入的连接地址和账号凭据保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._server_name = server_name
        self._log = log_callback or (lambda msg: None)
        self._mstsc_proc = None
        self._embedded_hwnd = None
        self._watch_timer = None
        self._dead_count = 0          # 连续“无窗口”轮次
        self._cred_removed = False
        self._session_ended = False
        self._closing = False
        # 看门狗窗口查找缓存：PID 未变且句柄仍有效时复用，避免每轮 EnumWindows
        self._cached_hwnd = None
        self._cached_pid = None
        # mstsc 启动控制：必须等容器获得有效尺寸后才启动，才能把容器尺寸作为远程分辨率传给 mstsc
        self._rdp_started = False
        self._reconnecting = False    # 重连进行中标志
        self._init_ui()
        QTimer.singleShot(100, self._try_start_rdp)
        # 兑底：若容器尺寸一直未就绪，延迟后用屏幕工作区的 80% 作为默认分辨率启动，避免永远不启动
        QTimer.singleShot(3000, self._fallback_start_rdp)
    
    @property
    def tab_title(self) -> str:
        """返回适合标签页显示的标题。"""
        if hasattr(self, '_server_name') and self._server_name:
            return f"RDP - {self._server_name}"
        return f"RDP - {self._host}:{self._port}"

    def _init_ui(self):
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # 嵌入容器
        self._container = QWidget()
        self._container.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        layout.addWidget(self._container, 1)
        # 底部状态栏
        self._status_label = CaptionLabel('正在启动远程桌面...', self)
        self._status_label.setFixedHeight(24)
        self._status_label.setStyleSheet('padding: 2px 8px;')
        layout.addWidget(self._status_label)
        # 会话结束覆盖层，默认隐藏
        self._reconnect_overlay = QWidget(self)
        self._reconnect_overlay.hide()
        ol = QVBoxLayout(self._reconnect_overlay)
        ol.setContentsMargins(0, 0, 0, 0)
        ol.setSpacing(8)
        ol.addStretch(1)
        self._overlay_hint = BodyLabel('远程会话已结束', self._reconnect_overlay)
        self._overlay_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ol.addWidget(self._overlay_hint, 0, Qt.AlignmentFlag.AlignCenter)
        self._reconnect_btn = PushButton('重新连接', self._reconnect_overlay)
        self._reconnect_btn.setFixedSize(140, 36)
        self._reconnect_btn.clicked.connect(self._reconnect)
        ol.addWidget(self._reconnect_btn, 0, Qt.AlignmentFlag.AlignCenter)
        ol.addStretch(1)

    # 连接流程
    def showEvent(self, event):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        super().showEvent(event)
        self._try_start_rdp()

    def _try_start_rdp(self):
        """容器获得有效尺寸后启动 mstsc。启动时机过晚/过早都不行：必须在面板已布局、容器宽高已知时启动，才能把容器尺寸作为远程分辨率传给 mstsc。"""
        if self._rdp_started or self._session_ended or self._closing:
            return
        w, h = self._container.width(), self._container.height()
        # 布局没完成时容器宽高可能是 0 或极小值，用 200 阈值挡掉，否则拿无效分辨率启动 mstsc 会得到畸形会话画面
        if w < 200 or h < 200:
            return  # 尺寸无效，等下一次 resizeEvent/showEvent 再试
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._rdp_started = True
        self._start_rdp(w, h)

    def _fallback_start_rdp(self):
        """兑底启动：容器尺寸迟迟未就绪时，用屏幕工作区 80% 作为分辨率。"""
        if self._rdp_started or self._session_ended or self._closing:
            return
        # 拿不到屏幕工作区时的保底分辨率，防止永远不启动
        w, h = 1280, 800
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                area = screen.availableGeometry()
                w, h = int(area.width() * 0.8), int(area.height() * 0.8)
        except Exception:
            pass
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._rdp_started = True
        self._log(f'[RDP] 容器尺寸未就绪，使用默认分辨率 {w}x{h} 启动')
        self._start_rdp(w, h)

    def _start_rdp(self, width, height):
        """注册凭据并启动 mstsc.exe，然后启动看门狗。分辨率通过命令行 /w /h 参数传递。必须等 cmdkey 注册完成后再启动 mstsc，否则会弹密码框。"""
        self._pending_size = (width, height)
        # 1. cmdkey 异步注册凭据
        self._run_cmdkey_async(
            [f'/generic:TERMSRV/{self._host}',
             f'/user:{self._username}', f'/pass:{self._password}'],
            callback=self._on_cred_registered
        )

    def _on_cred_registered(self, exit_code, _stdout, stderr):
        """cmdkey 注册完成回调：启动 mstsc 并开启看门狗。"""
        if exit_code != 0:
            conn_logger.error('RDP', f'注册凭据失败，退出码 {exit_code}',
                              host=self._host, port=self._port, error_type='CredentialError')
            self._log(f'[RDP] 注册凭据失败 (exit={exit_code}): {stderr.strip()}')
        # 凭据没写进去 mstsc 会弹密码框破坏免交互，但仍继续尝试直连，避免面板卡死 2. 凭据已注册，命令行直连 + /w /h 指定远程分辨率
        w, h = getattr(self, '_pending_size', (1280, 800))
        cmd = ['mstsc', f'/v:{self._host}:{self._port}', f'/w:{w}', f'/h:{h}']
        try:
            self._mstsc_proc = subprocess.Popen(cmd)
        except Exception as e:
            # 先把业务方法调用准备好，再接着处理显示文案，几步连着做完
            conn_logger.exception('RDP', '启动 mstsc.exe 失败', exc=e,
                                  host=self._host, port=self._port)
            self._status_label.setText(f'启动远程桌面失败: {e}')
            return
        # 先把日志和用户提示准备好，再接着处理显示文案，几步连着做完
        conn_logger.info('RDP', f'已启动 mstsc: {self._host}:{self._port}',
                         host=self._host, port=self._port, user=self._username)
        self._status_label.setText(f'正在连接 {self._host}:{self._port} ...')
        # 3. 启动持续看门狗
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._watchdog)
        self._watch_timer.start(800)

    def _run_cmdkey_async(self, args, callback=None):
        """异步执行 cmdkey 命令。"""
        proc = QProcess(self)
        if callback:
            proc.finished.connect(
                lambda code, status: callback(
                    code,
                    proc.readAllStandardOutput().data().decode(errors='replace'),
                    proc.readAllStandardError().data().decode(errors='replace')))
        proc.start('cmdkey', args)

    # 看门狗
    def _watchdog(self):
        """持续监控：保持嵌入状态，窗口丢失时自动重新查找并嵌入。"""
        if self._session_ended:
            return
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 情况 1：已有嵌入窗口且有效
            if self._embedded_hwnd:
                if _user32.IsWindow(self._embedded_hwnd):
                    # 若嵌入的不是真正的会话容器，尝试查找真正的会话窗口并替换嵌入
                    cls = get_window_class_name(self._embedded_hwnd)
                    if cls not in RDP_SESSION_CLASSES:
                        better = self._find_session_window_strict()
                        if better and better != self._embedded_hwnd:
                            # 连续完成日志和用户提示以及实例字段赋值，每一步都在为下一句做铺垫
                            self._log(f'[RDP] 找到真正的会话窗口，'
                                      f'替换误嵌入的 {cls!r} 窗口')
                            self._embedded_hwnd = None
                            self._embed_window(better)
                            return
                    # 嵌入窗口还活着就把死亡计数清零，防误判会话结束
                    self._dead_count = 0
                    return
                # 嵌入窗口已经失效
                self._log('[RDP] 嵌入窗口失效，重新查找...')
                self._embedded_hwnd = None
    
            # 情况 2：无有效嵌入窗口 → 查找并嵌入
            hwnd = self._find_mstsc_window()
            if hwnd:
                # 构造时把运行字段存到 self 上，整个对象生命周期都能用
                self._dead_count = 0
                self._embed_window(hwnd)
            else:
                # 找不到窗口：若进程已退出则累计“死亡轮次”
                proc_dead = (self._mstsc_proc is None or
                             self._mstsc_proc.poll() is not None)
                if proc_dead:
                    self._dead_count += 1
                    # 连续 8 轮都找不到窗口才判死，防 mstsc 重建窗口的空窗期被误判
                    if self._dead_count >= self._DEAD_ROUNDS:
                        code = self._mstsc_proc.returncode if self._mstsc_proc is not None else None
                        if code and not self._closing:
                            conn_logger.error('RDP', f'远程桌面异常退出，退出码 {code}',
                                              host=self._host, port=self._port, error_type='ProcessExit')
                        self._end_session('远程桌面已断开')
                else:
                    # 进程活着但找不到可嵌入窗口 → 输出诊断信息帮助定位 Win11 25H2 上的真实会话窗口类名
                    self._log(f'[RDP] 未找到可嵌入窗口，'
                              f'mstsc 进程: {find_mstsc_pids()}')
        except Exception:
            pass

    def _find_mstsc_window(self):
        """多通道查找 mstsc 会话窗口：缓存策略：若上次找到的句柄仍有效且对应 PID 未变，直接复用，跳过昂贵的 EnumWindows 遍历。"""
        # 缓存检查：句柄有效 + PID 未变 → 直接复用
        if (self._cached_hwnd and self._cached_pid is not None
                and _user32.IsWindow(self._cached_hwnd)):
            # 坑：ctypes.wintypes 不会随 import ctypes 自动导入，这里若抛 AttributeError 会被看门狗外层 except 吞掉，缓存机制直接废掉
            current_pid = ctypes.wintypes.DWORD()
            _user32.GetWindowThreadProcessId(self._cached_hwnd, ctypes.byref(current_pid))
            if current_pid.value == self._cached_pid:
                return self._cached_hwnd
            # PID 变了，缓存失效
            self._cached_hwnd = None
            self._cached_pid = None

        # 通道 1：按启动进程 PID 查找
        if self._mstsc_proc is not None and self._mstsc_proc.poll() is None:
            hwnd = find_rdp_window_by_pid(self._mstsc_proc.pid, log=self._log)
            if hwnd:
                self._update_cache(hwnd)
                return hwnd
        # 通道 2：查找所有 mstsc.exe 进程
        for pid in find_mstsc_pids():
            if self._mstsc_proc is not None and pid == self._mstsc_proc.pid:
                continue  # 已在通道 1 查过
            hwnd = find_rdp_window_by_pid(pid, log=self._log)
            if hwnd:
                self._update_cache(hwnd)
                return hwnd
        # 通道 3：全局兑底
        hwnd = find_rdp_session_window(log=self._log)
        if hwnd:
            self._update_cache(hwnd)
        return hwnd

    def _find_session_window_strict(self):
        """严格查找真正的会话窗口。用于替换误嵌入的非会话窗口：查找前失效缓存，只返回 TscShellContainerClass 等已知会话容器。"""
        self._cached_hwnd = None
        self._cached_pid = None
        pids = []
        if self._mstsc_proc is not None and self._mstsc_proc.poll() is None:
            pids.append(self._mstsc_proc.pid)
        pids.extend(p for p in find_mstsc_pids() if p not in pids)
        for pid in pids:
            for w in _enum_windows_of_pid(pid):
                if w['class'] in RDP_SESSION_CLASSES:
                    self._update_cache(w['hwnd'])
                    return w['hwnd']
        return None

    def _update_cache(self, hwnd):
        """更新看门狗窗口查找缓存。"""
        # 同样依赖 ctypes.wintypes，缺导入时这里抛异常会让缓存永不生效
        pid = ctypes.wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        self._cached_hwnd = hwnd
        self._cached_pid = pid.value

    # 嵌入
    def _embed_window(self, hwnd):
        """将 mstsc 窗口嵌入容器。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not _user32.IsWindow(hwnd):
                return
            container_hwnd = int(self._container.winId())

            # 去除标题栏和边框，远程桌面画面填满容器
            style = _user32.GetWindowLongW(hwnd, GWL_STYLE)
            style &= ~(WS_CAPTION | WS_THICKFRAME)
            _user32.SetWindowLongW(hwnd, GWL_STYLE, style)

            # 跨进程嵌入关键步骤：附加目标窗口线程的输入队列到当前线程，否则 SetParent 可能被 Windows 拒绝或嵌入后不渲染不附加就 SetParent 还会丢键盘焦点：远程画面收不到按键，必须先附加
            remote_tid = _user32.GetWindowThreadProcessId(hwnd, None)
            local_tid = _k32.GetCurrentThreadId()
            attached = False
            if remote_tid and remote_tid != local_tid:
                attached = bool(_user32.AttachThreadInput(local_tid, remote_tid, True))

            # SetParent 返回旧父窗口句柄，失败返回 NULL
            old_parent = _SetParent_err(hwnd, container_hwnd)
            # 紧跟着取错误码：user32_err 实例开了 use_last_error，晚了会被后续调用冲掉
            err = ctypes.get_last_error()

            if attached:
                # 一直附加输入队列会让两边焦点纠缠，键盘输入异常，所以嵌入完必须解除嵌入完成后解除线程附加
                _user32.AttachThreadInput(local_tid, remote_tid, False)

            if not old_parent and err:
                self._log(f'[RDP] SetParent 失败 (error={err})，下轮重试')
                return

            self._embedded_hwnd = hwnd
            # 嵌入成功：若处于重连流程，移除“会话结束”覆盖层
            if self._reconnecting:
                # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
                self._reconnecting = False
                self._reconnect_overlay.hide()
            # 把业务方法调用和显示文案放在一起做，处理完的结果直接给后面用
            self._resize_embedded()
            self._status_label.setText(f'已连接: {self._host}:{self._port}')
            self._log(f"[RDP] 远程桌面已嵌入: {self._host}:{self._port} "
                      f"(class={get_window_class_name(hwnd)})")
            # 嵌入成功说明凭据已用完，立刻删掉防明文密码长期驻留 Windows 凭据管理器删除临时凭据
            if not self._cred_removed:
                # 先把业务方法调用准备好，再接着处理实例字段赋值，几步连着做完
                self._remove_cred()
                self._cred_removed = True
        except Exception as e:
            # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
            conn_logger.exception('RDP', '嵌入窗口失败', exc=e,
                                  host=self._host, port=self._port)
            self._embedded_hwnd = None

    def _end_session(self, message):
        """会话结束：停止看门狗，更新状态，显示重连覆盖层。看门狗已停止，不会在重连期间误报；重连时 _start_rdp 会重启看门狗。"""
        self._session_ended = True
        if self._watch_timer is not None:
            self._watch_timer.stop()
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._embedded_hwnd = None
        self._status_label.setText(message)
        self._log(f'[RDP] {message}')
        # 关闭窗口路径不显示重连按钮
        if not self._closing:
            self._overlay_hint.setText(message)
            # 覆盖容器区域
            if self._reconnect_overlay.geometry() != self._container.geometry():
                self._reconnect_overlay.setGeometry(self._container.geometry())
            # 这一段连着处理控件状态和业务方法调用，前后顺序接起来看更清楚
            self._reconnect_overlay.show()
            self._reconnect_overlay.raise_()

    # 重连
    def _reconnect(self):
        """点击重连：清理旧状态，复用 _start_rdp 完整路径重新建连。"""
        if self._closing or self._reconnecting:
            return
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        self._reconnecting = True
        self._reconnect_overlay.hide()
        self._session_ended = False
        self._dead_count = 0
        self._embedded_hwnd = None
        # 清理看门狗窗口查找缓存
        self._cached_hwnd = None
        self._cached_pid = None
        # 清理旧 mstsc 进程引用
        if self._mstsc_proc is not None:
            try:
                if self._mstsc_proc.poll() is None:
                    # 连续完成生命周期状态以及业务方法调用，每一步都在为下一句做铺垫
                    self._mstsc_proc.terminate()
                    self._mstsc_proc.wait(timeout=2)
            except Exception:
                pass
            self._mstsc_proc = None
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._cred_removed = False
        self._status_label.setText('正在重新连接...')
        self._log('[RDP] 用户请求重新连接')
        # 优先复用容器当前尺寸
        w, h = self._container.width(), self._container.height()
        if w < 200 or h < 200:
            w, h = getattr(self, '_pending_size', (0, 0))
        if w < 200 or h < 200:
            w, h = 1280, 800
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                screen = QGuiApplication.primaryScreen()
                if screen is not None:
                    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                    area = screen.availableGeometry()
                    w, h = int(area.width() * 0.8), int(area.height() * 0.8)
            except Exception:
                pass
        self._start_rdp(w, h)

    # 尺寸同步
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._reconnect_overlay is not None:
            self._reconnect_overlay.setGeometry(self._container.geometry())
        self._resize_embedded()
        # 若因容器尺寸未就绪而尚未启动 mstsc，此处补触发
        self._try_start_rdp()

    def _resize_embedded(self):
        if not self._embedded_hwnd:
            return
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not _user32.IsWindow(self._embedded_hwnd):
                self._embedded_hwnd = None
                return
            if self._container.width() > 0 and self._container.height() > 0:
                _user32.MoveWindow(self._embedded_hwnd, 0, 0,
                                   self._container.width(), self._container.height(), True)
        except Exception:
            self._embedded_hwnd = None

    # 清理
    def _remove_cred(self):
        """异步删除 cmdkey 注册的临时 RDP 凭据。"""
        self._run_cmdkey_async([f'/delete:TERMSRV/{self._host}'])

    def shutdown(self):
        """安全关闭：停止看门狗、摘除嵌入窗口、终止 mstsc 进程。由容器或 QDialog.closeEvent 调用。可重复调用，幂等安全。"""
        if self._closing:
            return
        self._closing = True
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            self._reconnect_overlay.hide()
            if self._watch_timer is not None and self._watch_timer.isActive():
                self._watch_timer.stop()
            # 这一段连着处理中间变量计算和实例字段赋值，前后顺序接起来看更清楚
            hwnd = self._embedded_hwnd
            self._embedded_hwnd = None
            # 1. 先把嵌入窗口从容器摘除
            if hwnd:
                try:
                    if _user32.IsWindow(hwnd):
                        _user32.SetParent(hwnd, None)
                except Exception:
                    pass
            # 2. 终止 mstsc 进程
            if self._mstsc_proc is not None and self._mstsc_proc.poll() is None:
                try:
                    self._mstsc_proc.terminate()
                except Exception:
                    pass
                try:
                    self._mstsc_proc.wait(timeout=3)
                except Exception:
                    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                    try:
                        # 把生命周期状态和业务方法调用放在一起做，处理完的结果直接给后面用
                        self._mstsc_proc.kill()
                        self._mstsc_proc.wait(timeout=2)
                    except Exception:
                        pass
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._mstsc_proc = None
            self._remove_cred()
        except Exception:
            pass


class RDPWindow(QDialog):
    """远程桌面独立窗口。"""

    def __init__(self, host, port, username, password, server_name='', log_callback=None, parent=None):
        # 连续完成业务方法调用以及布局和间距，每一步都在为下一句做铺垫
        super().__init__(parent)
        apply_window_qss(self)
        title = f"远程桌面 - {server_name} ({host}:{port})" if server_name else f"远程桌面 - {host}:{port}"
        self.setWindowTitle(title)
        self.resize(1280, 800)
        self._panel = RDPPanel(
            host, port, username, password,
            server_name=server_name,
            log_callback=log_callback, parent=self
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._panel)

    def closeEvent(self, event):
        # 把生命周期状态和业务方法调用放在一起做，处理完的结果直接给后面用
        self._panel.shutdown()
        super().closeEvent(event)
