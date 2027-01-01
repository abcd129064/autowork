# -*- coding: utf-8 -*-
"""通用工具函数：网络异常分类、自然排序、Transport 安全关闭、日志目录闭环清理。"""

import importlib.util
import logging
import os
import re
import socket
import subprocess
import threading
import time

# paramiko 导入链约 0.4s，启动期不付：
from core.endpoints import DEFAULT_SERVER_HOST

# 可用性用 find_spec 探测，实际导入推迟到异常分类时
PARAMIKO_AVAILABLE = importlib.util.find_spec("paramiko") is not None


# 网络就绪类错误关键词，匹配时自动重试，认证失败等错误不重试
RETRYABLE_KEYWORDS = ('Error reading SSH protocol banner', 'Server connection dropped')
RETRY_MAX = 5
RETRY_DELAY = 2  # 秒

# 按业务 key 复用的 InfoBar：一次异步操作的多个阶段只保留一条可见提示。值由 bar.closedSignal 自行摘除，不会长期持有已关闭控件
_keyed_bars = {}


def classify_conn_error(e):
    """将网络异常转换为用户可读的中文提示。"""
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
    """自然排序 key：将字符串中的连续数字段按数值比较，非数字段按字符串比较。例如 "23-10" 排在 "193" 前面，而非字典序的 "193" < "23-10"。"""
    return [int(part) if part.isdigit() else part
            for part in re.split(r'(\d+)', s)]


# join 超时后仍在运行的 Transport 线程在这里保活：Transport.close() 会立即把 active 置 False，但后台线程可能尚未退出；若此时释放引用并析构 socket，Windows 上容易触发 0xC0000409
# 判活必须看线程 is_alive()，不能看 close 后恒为 False 的 is_active()
_retired_transports = set()
_retired_lock = threading.Lock()
_RETIRED_MAX = 32


def _transport_thread_alive(transport) -> bool:
    """Transport 后台线程是否还在跑。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        if isinstance(transport, threading.Thread):
            return transport.is_alive()
        return bool(transport.is_active())
    except Exception:
        return False


def _reap_retired_transports():
    """惰性回收已退出的 Transport；关窗时也可显式调用做一次清理。"""
    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
    with _retired_lock:
        for t in list(_retired_transports):
            if not _transport_thread_alive(t):
                _retired_transports.discard(t)


def safe_close_transport(transport, join_timeout=3):
    """安全关闭 paramiko Transport：close → 有限 join → 未退出线程保活回收。"""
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
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        if not _transport_thread_alive(transport):
            return
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with _retired_lock:
            # 集合无序，达到上限仅作异常洪泛下的兜底淘汰；常规路径下一轮即被回收
            while len(_retired_transports) >= _RETIRED_MAX:
                _retired_transports.pop()
            _retired_transports.add(transport)
    except Exception:
        pass


def close_ssh_client(client, join_timeout=0) -> None:
    """幂等关闭 paramiko.SSHClient 及其 Transport，统一两处 close 调用。"""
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
    """把运行中的 QThread 挂进 pending_set 强引用保活，结束后摘除并 deleteLater。"""
    if worker is None:
        return
    if worker.isFinished():
        worker.deleteLater()
        return
    state = {'done': False}

    def _release():
        if state['done']:
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        state['done'] = True
        pending_set.discard(worker)
        worker.deleteLater()

    # 这一段连着处理业务方法调用和信号回调，前后顺序接起来看更清楚
    pending_set.add(worker)
    worker.finished.connect(_release)
    if worker.isFinished():
        _release()


def qobject_alive(obj) -> bool:
    """判断 PySide6 包装对象对应的 C++ 对象是否仍存活。"""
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
    """接管 paramiko.transport 的 stderr 输出，只压住 banner 断连的多行 traceback。"""

    def __init__(self):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(level=logging.WARNING)
        self._tail_budget = 0
        self.setFormatter(logging.Formatter('%(message)s'))

    def emit(self, record):
        import sys
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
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
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            sys.stderr.write(msg + '\n')
            sys.stderr.flush()
        except Exception:
            self.handleError(record)


def install_paramiko_console_filter() -> bool:
    """给 paramiko.transport 挂安静 Handler。"""
    logger = logging.getLogger('paramiko.transport')
    for h in logger.handlers:
        if isinstance(h, _ParamikoQuietBannerHandler):
            return False
    # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
    logger.addHandler(_ParamikoQuietBannerHandler())
    logger.propagate = False  # 阻止 lastResort 再补打一遍堆栈
    return True


def cleanup_log_dir(dir_path, max_files=500, max_age_days=30, suffix='.log'):
    """1) 删除修改时间超过 max_age_days 天的文件。"""
    if not dir_path or not os.path.isdir(dir_path):
        return 0
    removed = 0
    # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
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
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            cutoff = time.time() - max_age_days * 86400
            kept = []
            for mtime, path in entries:
                if mtime < cutoff:
                    # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
                    try:
                        # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
                        os.remove(path)
                        removed += 1
                        continue
                    except OSError:
                        pass
                kept.append((mtime, path))
            entries = kept
        # 2) 超量清理
        if max_files and max_files > 0 and len(entries) > max_files:
            entries.sort(reverse=True)
            for _, path in entries[max_files:]:
                # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
                try:
                    # 连续完成业务方法调用以及数值累计，每一步都在为下一句做铺垫
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def parse_upload_conn_settings(settings: dict) -> tuple:
    """从设置字典解析上传目标 (host, port, remote_dir, username, password)；端口非法回退 22。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    settings = settings or {}
    host = str(settings.get("upload_host") or DEFAULT_SERVER_HOST).strip()
    try:
        port = int(settings.get("upload_port") or 22)
    except (TypeError, ValueError):
        port = 22
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    remote_dir = str(settings.get("upload_remote_dir") or "/lhcos-data/videos").strip()
    username = str(settings.get("upload_user") or "root").strip()
    password = str(settings.get("upload_pass") or "")
    return host, port, remote_dir, username, password


def clip_base_name(fname: str) -> str:
    """截取文件名 'kd' 之前的部分作为基础名，找不到 kd 时去掉扩展名。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    fname = str(fname or "").strip()
    idx = fname.find("kd")
    if idx > 0:
        return fname[:idx]
    return os.path.splitext(fname)[0]


def validate_form_required(form, parent=None, show_fn=None) -> bool:
    """校验表单必填项；缺失时弹提示并聚焦首个缺失控件，返回是否通过。"""
    missing = form.validate()
    if not missing:
        return True
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    fn = show_fn if show_fn is not None else show_info_bar
    fn(f"请先填写必填项: {'、'.join(missing)}", "warning",
       title="无法保存", parent=parent, duration=3000)
    first_error = getattr(form, "first_error", None)
    if first_error is not None:
        first_error.setFocus()
    return False


def show_info_bar(message, message_type="info", title=None, duration=2500,
                  parent=None, bottom_offset=0, key=None, action=None):
    """统一 InfoBar 提示：位置固定 BOTTOM_RIGHT，标题按类型自动映射。"""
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
    # 许多 worker 只把错误交给界面。提示消失后仍可从应用日志查到当时的内容。
    if message_type == 'error':
        source = type(parent).__name__ if parent is not None else 'App'
        logging.getLogger(f'UI.{source}').error('%s：%s', title, message)
    icon = {'success': InfoBarIcon.SUCCESS, 'info': InfoBarIcon.INFORMATION,
            'warning': InfoBarIcon.WARNING,
            'error': InfoBarIcon.ERROR}.get(message_type,
                                            InfoBarIcon.INFORMATION)
    if key is not None:
        bar = _keyed_bars.get(key)
        if bar is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # _adjustText 会拿 self.title/self.content 重设标签，只改 QLabel 会被它覆盖回去，所以属性与标签要一起更新
                bar.title = title
                bar.content = message
                bar.titleLabel.setText(title)
                bar.contentLabel.setText(message)
                # 按当前宽度重新换行；宽度未算出时可能抛算术异常，此时保留上面的直接 setText，不能让提示更新打断业务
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
    # 不能用 InfoBar.success 等 classmethod：其内部创建后立即 show()，滑入动画终值已按贴底坐标定死——必须先建对象、打上 bottomOffset，再 show()
    bar = InfoBar(icon, title, message, orient=Qt.Horizontal,
                  isClosable=True, duration=duration,
                  position=InfoBarPosition.BOTTOM_RIGHT, parent=parent)
    if bottom_offset:
        bar.setProperty("bottomOffset", int(bottom_offset))
    if key is not None:
        # 连续完成中间变量计算以及信号回调，每一步都在为下一句做铺垫
        _keyed_bars[key] = bar
        bar.closedSignal.connect(lambda: _keyed_bars.pop(key, None))
    if action:
        # 撤销/定位这类后续动作挂在提示条上：用户看到提示的几秒内可直接点，不必再去别处找入口；点击后关闭提示条避免残留可重复触发的按钮
        from qfluentwidgets import PushButton
        # 把中间变量计算和界面控件放在一起做，处理完的结果直接给后面用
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

        # 把信号回调和布局和间距放在一起做，处理完的结果直接给后面用
        btn.clicked.connect(_run_action)
        bar.addWidget(btn)
        bar.actionButton = btn
    bar.show()
    return bar


def _patch_bottom_right_offset():
    """让 BottomRightInfoBarManager._pos 识别 InfoBar 的 bottomOffset 属性。"""
    from qfluentwidgets.components.widgets.info_bar import \
        BottomRightInfoBarManager as BRM

    if getattr(BRM._pos, '_bottom_offset_aware', False):
        return
    orig_pos = BRM._pos

    def _pos(self, infoBar, parentSize=None):
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        pt = orig_pos(self, infoBar, parentSize)
        offset = infoBar.property('bottomOffset') or 0
        if offset:
            pt.setY(pt.y() - int(offset))
        return pt

    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    _pos._bottom_offset_aware = True
    BRM._pos = _pos


# 打包版兄弟程序拉起

# 各独立打包应用的产物目录名，主程序/管理面板拉起兄弟 exe 时按此查找同级发布目录
_SIBLING_DIRS = {"aftersale.exe": "AfterSale", "management.exe": "Management"}


def launch_sibling_app(exe_name: str, args: list = None) -> bool:
    """拉起同包分发的独立 exe：当前 exe 同目录。"""
    import sys
    if not getattr(sys, "frozen", False):
        return False
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    app_dir = os.path.dirname(os.path.abspath(sys.executable))
    parent = os.path.dirname(app_dir)
    cands = [os.path.join(app_dir, exe_name)]
    _dir = _SIBLING_DIRS.get(exe_name)
    if _dir:
        cands.append(os.path.join(parent, _dir, exe_name))
    cands.append(os.path.join(parent, exe_name))
    for cand in cands:
        if os.path.isfile(cand):
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                subprocess.Popen([cand] + list(args or []))
                return True
            except Exception:
                return False
    return False
