# -*- coding: utf-8 -*-
"""通用工具函数：网络异常分类、自然排序、Transport 安全关闭、日志目录闭环清理"""

import importlib.util
import logging
import os
import re
import socket
import subprocess
import threading
import time

# paramiko 导入链约 0.4s（transport→invoke→mock），启动期不付：
# 可用性用 find_spec 探测（不执行模块），实际导入推迟到异常分类时。
PARAMIKO_AVAILABLE = importlib.util.find_spec("paramiko") is not None


# 网络就绪类错误关键词，匹配时自动重试，认证失败等错误不重试
RETRYABLE_KEYWORDS = ('Error reading SSH protocol banner', 'Server connection dropped')
RETRY_MAX = 5
RETRY_DELAY = 2  # 秒

# 按业务 key 复用的 InfoBar：一次异步操作的多个阶段只保留一条可见提示。
# 值由 bar.closedSignal 自行摘除，不会长期持有已关闭控件。
_keyed_bars = {}


def classify_conn_error(e):
    """将网络异常转换为用户可读的中文提示（不含敏感信息）"""
    msg = str(e)
    if isinstance(e, socket.timeout) or 'timed out' in msg or 'timeout' in msg.lower():
        return '连接超时，请检查目标地址/端口是否可达'
    if isinstance(e, ConnectionRefusedError) or 'refused' in msg.lower():
        return '连接被拒绝，目标端口未开放或服务未启动'
    if isinstance(e, OSError) and getattr(e, 'winerror', None) == 10065:
        return '主机不可达，请检查网络连通性'
    if isinstance(e, OSError) and getattr(e, 'winerror', None) == 10060:
        return '连接超时（主机无响应），请检查防火墙或网络'
    # 按需导入：只有真拿到 SSH 异常才付 paramiko 的导入成本
    if PARAMIKO_AVAILABLE:
        import paramiko
    if PARAMIKO_AVAILABLE and isinstance(e, paramiko.AuthenticationException):
        return '认证失败，请检查用户名和密码'
    if PARAMIKO_AVAILABLE and isinstance(e, paramiko.BadHostKeyException):
        return '主机密钥不匹配，可能遭受中间人攻击或服务器已重装'
    if PARAMIKO_AVAILABLE and isinstance(e, paramiko.SSHException):
        return f'SSH 协议错误: {msg}'
    if isinstance(e, EOFError):
        return '远端意外关闭连接（SSH 服务可能未就绪）'
    if isinstance(e, InterruptedError):
        return '操作已取消'
    if isinstance(e, PermissionError):
        return f'权限不足: {msg}'
    if isinstance(e, FileNotFoundError):
        return f'文件或路径不存在: {msg}'
    return msg


def natural_sort_key(s):
    """自然排序 key：将字符串中的连续数字段按数值比较，非数字段按字符串比较。
    例如 "23-10" 排在 "193" 前面（23 < 193），而非字典序的 "193" < "23-10"。"""
    return [int(part) if part.isdigit() else part
            for part in re.split(r'(\d+)', s)]


# join 超时后仍在运行的 Transport 线程在这里保活：Transport.close() 会立即把
# active 置 False，但后台线程可能尚未退出；若此时释放引用并析构 socket，Windows
# 上容易触发 0xC0000409。判活必须看线程 is_alive()，不能看 close 后恒为 False 的 is_active()。
_retired_transports = set()
_retired_lock = threading.Lock()
_RETIRED_MAX = 32


def _transport_thread_alive(transport) -> bool:
    """Transport 后台线程是否还在跑（测试替身非 Thread 时回退 is_active()）。"""
    try:
        if isinstance(transport, threading.Thread):
            return transport.is_alive()
        return bool(transport.is_active())
    except Exception:
        return False


def _reap_retired_transports():
    """惰性回收已退出的 Transport；关窗时也可显式调用做一次清理。"""
    with _retired_lock:
        for t in list(_retired_transports):
            if not _transport_thread_alive(t):
                _retired_transports.discard(t)


def safe_close_transport(transport, join_timeout=3):
    """安全关闭 paramiko Transport：close → 有限 join → 未退出线程保活回收。

    close() 只是通知后台线程停止，join 超时说明线程尚未退出，需要靠
    _retired_transports 持有强引用直到线程真正结束。GUI 线程调用请传
    join_timeout=0（不在事件循环里干等网络线程），由保活机制兜底清理。
    """
    _reap_retired_transports()
    if transport is None:
        return
    try:
        transport.close()
    except Exception:
        pass
    if join_timeout and join_timeout > 0:
        try:
            transport.join(join_timeout)
        except Exception:
            pass
    try:
        if not _transport_thread_alive(transport):
            return
        with _retired_lock:
            # 集合无序，达到上限仅作异常洪泛下的兜底淘汰；常规路径下一轮即被回收。
            while len(_retired_transports) >= _RETIRED_MAX:
                _retired_transports.pop()
            _retired_transports.add(transport)
    except Exception:
        pass


def close_ssh_client(client, join_timeout=0) -> None:
    """幂等关闭 paramiko.SSHClient 及其 Transport，统一两处 close 调用。

    顺序与 safe_close_transport 对齐：先关 Transport 并做有界 join（或仅保活），
    再调 client.close()（内部对已关闭 Transport 是空操作）。任何异常都不外抛。
    """
    if client is None:
        return
    try:
        transport = client.get_transport()
    except Exception:
        transport = None
    safe_close_transport(transport, join_timeout=join_timeout)
    try:
        client.close()
    except Exception:
        pass


def release_qthread(worker, pending_set) -> None:
    """把运行中的 QThread 挂进 pending_set 强引用保活，结束后摘除并 deleteLater。

    finished 是一次性信号：调用时线程若已结束，后连的回调永远不会触发，
    因此先按 isFinished() 分流、连接后再复核一次，消除「检查后立刻结束」
    竞态导致的永久滞留或提前析构（QThread: Destroyed while running → 0xC0000409）。
    纯鸭子类型实现，不在本模块引入 Qt 依赖。
    """
    if worker is None:
        return
    if worker.isFinished():
        worker.deleteLater()
        return
    state = {'done': False}

    def _release():
        if state['done']:
            return
        state['done'] = True
        pending_set.discard(worker)
        worker.deleteLater()

    pending_set.add(worker)
    worker.finished.connect(_release)
    if worker.isFinished():
        _release()


def qobject_alive(obj) -> bool:
    """判断 PySide6 包装对象对应的 C++ 对象是否仍存活（deleteLater 后安全返回 False）。

    顶层不 import Qt：shiboken6 惰性导入；纯 Python 测试替身没有 shiboken 包装时返回 True，
    交回调用方自身的异常保护处理，避免 Mock 测试误判为已销毁。
    """
    if obj is None:
        return False
    try:
        from shiboken6 import isValid
    except ImportError:
        return True
    try:
        return bool(isValid(obj))
    except Exception:
        return False


def qthread_running(w) -> bool:
    """安全判断 QThread 是否在运行：C++ 已销毁时返回 False，绝不抛 RuntimeError。"""
    if w is None or not qobject_alive(w):
        return False
    try:
        return bool(w.isRunning())
    except (RuntimeError, AttributeError):
        return False


class _ParamikoQuietBannerHandler(logging.Handler):
    """接管 paramiko.transport 的 stderr 输出，只压住 banner 断连的多行 traceback。

    paramiko 把每次 banner 读取失败（含取消/关闭 socket 的 WinError 10038、远端未发
    banner 直接断 TCP 的 EOF）拆成多行 record 打 ERROR，无人接管时走 Python lastResort
    刷屏。真实的连接结果已由 worker 捕获后经 conn_logger 和 InfoBar 反馈给用户，
    因此这里只抑制 banner 异常行及紧随其后的堆栈行，其余日志原样输出。
    """

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self._tail_budget = 0
        self.setFormatter(logging.Formatter('%(message)s'))

    def emit(self, record):
        import sys
        try:
            msg = self.format(record)
            # Handler.handle 调用 emit 时持有 handler 锁，多线程下状态修改串行安全
            if self._tail_budget > 0:
                self._tail_budget -= 1
                if msg.startswith((' ', 'Traceback', 'paramiko.', 'EOFError', 'OSError',
                                   'TimeoutError', 'ConnectionError', 'socket.')):
                    return
                self._tail_budget = 0  # 不像堆栈行立即停止抑制，不误吞正常日志
            if 'Error reading SSH protocol banner' in msg:
                self._tail_budget = 20  # 覆盖后续 util.tb_strings() 拆行发出的堆栈
                return
            sys.stderr.write(msg + '\n')
            sys.stderr.flush()
        except Exception:
            self.handleError(record)


def install_paramiko_console_filter() -> bool:
    """给 paramiko.transport 挂安静 Handler（纯 stdlib logging 操作，不触发 paramiko 导入）。"""
    logger = logging.getLogger('paramiko.transport')
    for h in logger.handlers:
        if isinstance(h, _ParamikoQuietBannerHandler):
            return False
    logger.addHandler(_ParamikoQuietBannerHandler())
    logger.propagate = False  # 阻止 lastResort 再补打一遍堆栈
    return True


def cleanup_log_dir(dir_path, max_files=500, max_age_days=30, suffix='.log'):
    """日志目录闭环清理，防止无限增长占满磁盘：
    1) 删除修改时间超过 max_age_days 天的文件（<=0 时不按龄清理）
    2) 剩余文件数仍超过 max_files 时，从最旧开始删除直到不超限（<=0 时不限数量）

    仅处理指定后缀的普通文件；任何失败静默降级，绝不影响主流程。
    返回实际删除的文件数。
    """
    if not dir_path or not os.path.isdir(dir_path):
        return 0
    removed = 0
    try:
        suffix = (suffix or '').lower()
        entries = []
        for name in os.listdir(dir_path):
            if suffix and not name.lower().endswith(suffix):
                continue
            path = os.path.join(dir_path, name)
            if not os.path.isfile(path):
                continue
            try:
                entries.append((os.path.getmtime(path), path))
            except OSError:
                continue
        # 1) 超龄清理
        if max_age_days and max_age_days > 0:
            cutoff = time.time() - max_age_days * 86400
            kept = []
            for mtime, path in entries:
                if mtime < cutoff:
                    try:
                        os.remove(path)
                        removed += 1
                        continue
                    except OSError:
                        pass
                kept.append((mtime, path))
            entries = kept
        # 2) 超量清理（按修改时间新→旧排序，保留最新的 max_files 个）
        if max_files and max_files > 0 and len(entries) > max_files:
            entries.sort(reverse=True)
            for _, path in entries[max_files:]:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def show_info_bar(message, message_type="info", title=None, duration=2500,
                  parent=None, bottom_offset=0, key=None, action=None):
    """统一 InfoBar 提示：位置固定 BOTTOM_RIGHT，标题按类型自动映射。

    参数与主窗口 _show_info_bar 一致（message/message_type/title/duration），
    额外提供 parent（默认取当前活动窗口兜底）；返回 InfoBar 实例，
    便于调用方追加 Action/Widget（如「打开文件夹」按钮）。

    action：可选 (文案, 回调)，在提示条右侧挂一个可点按钮（如「撤销」）。
    点击后先执行回调再关闭提示条；只在新建提示条时生效。

    key：同一次业务操作的多个阶段（受理 → 成功/失败）传同一个 key，后续
    调用会**就地更新已有那一条**而不是再叠一条。异步链路常常连续发好几条
    状态，不合并就会在右下角堆成一串重复提示。复用时沿用首次调用的
    duration（InfoBar 的自动关闭定时器在 showEvent 里一次性排定，无法重置），
    所以进度类提示的首条要给足覆盖整个等待期的时长。

    bottom_offset：在默认贴底位置基础上再向上抬升的像素数（2026-09-23 需求：
    设备状态页文件面板底部有迁移按钮行，贴底提示会遮挡按钮）。做法是给该条
    InfoBar 打 bottomOffset 动态属性 + 对 BottomRightInfoBarManager._pos 装一次
    识别该属性的补丁——manager 的滑入/重排/resize 定位全部经 _pos 计算，因此
    提示从屏幕右缘直接滑到抬升后的坐标，全程不经过贴底位置，无遮挡闪现；
    未设属性的其他 InfoBar 不受影响（manager 为子类级单例，补丁只改算法）。
    """
    # 延迟导入：core 层不硬依赖 UI 库，worker 等非 GUI 上下文也可安全引用
    from PySide6.QtCore import Qt
    from qfluentwidgets import InfoBar, InfoBarPosition
    from qfluentwidgets.components.widgets.info_bar import InfoBarIcon
    if parent is None:
        from PySide6.QtWidgets import QApplication
        parent = QApplication.activeWindow()
    if title is None:
        title = {'success': '成功', 'info': '提示',
                 'warning': '警告', 'error': '错误'}.get(message_type, '提示')
    icon = {'success': InfoBarIcon.SUCCESS, 'info': InfoBarIcon.INFORMATION,
            'warning': InfoBarIcon.WARNING,
            'error': InfoBarIcon.ERROR}.get(message_type,
                                            InfoBarIcon.INFORMATION)
    if key is not None:
        bar = _keyed_bars.get(key)
        if bar is not None:
            try:
                # _adjustText 会拿 self.title/self.content 重设标签，只改
                # QLabel 会被它覆盖回去，所以属性与标签要一起更新。
                bar.title = title
                bar.content = message
                bar.titleLabel.setText(title)
                bar.contentLabel.setText(message)
                # 按当前宽度重新换行；宽度未算出时可能抛算术异常，
                # 此时保留上面的直接 setText，不能让提示更新打断业务。
                try:
                    bar._adjustText()
                except Exception:
                    pass
                return bar
            except RuntimeError:
                # C++ 对象已被用户手动关闭/父窗口销毁，登记失效，走新建
                _keyed_bars.pop(key, None)
    if bottom_offset:
        _patch_bottom_right_offset()
    # 不能用 InfoBar.success 等 classmethod：其内部创建后立即 show()，滑入动画
    # 终值已按贴底坐标定死——必须先建对象、打上 bottomOffset，再 show()
    bar = InfoBar(icon, title, message, orient=Qt.Horizontal,
                  isClosable=True, duration=duration,
                  position=InfoBarPosition.BOTTOM_RIGHT, parent=parent)
    if bottom_offset:
        bar.setProperty("bottomOffset", int(bottom_offset))
    if key is not None:
        _keyed_bars[key] = bar
        bar.closedSignal.connect(lambda: _keyed_bars.pop(key, None))
    if action:
        # 撤销/定位这类后续动作挂在提示条上：用户看到提示的几秒内可直接点，
        # 不必再去别处找入口；点击后关闭提示条避免残留可重复触发的按钮
        from qfluentwidgets import PushButton
        act_text, callback = action
        btn = PushButton(str(act_text), bar)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)

        def _run_action(_checked=False, cb=callback, b=bar):
            try:
                cb()
            finally:
                try:
                    b.close()
                except RuntimeError:
                    pass

        btn.clicked.connect(_run_action)
        bar.addWidget(btn)
        bar.actionButton = btn
    bar.show()
    return bar


def _patch_bottom_right_offset():
    """让 BottomRightInfoBarManager._pos 识别 InfoBar 的 bottomOffset 属性（幂等）

    manager 的滑入动画（_slideStartPos/_createSlideAni 终值）、多条重排
    （_updateDropAni）、父容器 resize 复位（eventFilter）都以 _pos 为唯一
    坐标来源，补丁一处即全链路生效；仅对带属性的条生效，零副作用。
    """
    from qfluentwidgets.components.widgets.info_bar import \
        BottomRightInfoBarManager as BRM

    if getattr(BRM._pos, '_bottom_offset_aware', False):
        return
    orig_pos = BRM._pos

    def _pos(self, infoBar, parentSize=None):
        pt = orig_pos(self, infoBar, parentSize)
        offset = infoBar.property('bottomOffset') or 0
        if offset:
            pt.setY(pt.y() - int(offset))
        return pt

    _pos._bottom_offset_aware = True
    BRM._pos = _pos


# ==================== 打包版兄弟程序拉起 ====================

# 各独立打包应用的产物目录名（与 spec 的 COLLECT name 对应），
# 主程序/管理面板拉起兄弟 exe 时按此查找同级发布目录
_SIBLING_DIRS = {"aftersale.exe": "AfterSale", "management.exe": "Management"}


def launch_sibling_app(exe_name: str, args: list = None) -> bool:
    """拉起同包分发的独立 exe（如 aftersale.exe / management.exe）

    查找顺序（仅打包环境）：
    1. 当前 exe 同目录（用户把兄弟程序放在一起时）
    2. 同级发布目录（dist/AutoWork 旁 dist/AfterSale、dist/Management）
    3. 当前 exe 所在目录的父目录直接放同名 exe

    找到则异步启动并返回 True；开发环境或未找到返回 False，
    调用方应回退为内嵌打开，保证两种形态（独立进程/内嵌）都可用。
    """
    import sys
    if not getattr(sys, "frozen", False):
        return False
    app_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent = os.path.dirname(app_dir)
    cands = [os.path.join(app_dir, exe_name)]
    _dir = _SIBLING_DIRS.get(exe_name)
    if _dir:
        cands.append(os.path.join(parent, _dir, exe_name))
    cands.append(os.path.join(parent, exe_name))
    for cand in cands:
        if os.path.isfile(cand):
            try:
                subprocess.Popen([cand] + list(args or []))
                return True
            except Exception:
                return False
    return False
