# -*- coding: utf-8 -*-
"""网络后台工作线程：TCP/SFTP/SSH 连接与操作。

本模块的类全部是 QThread 子类，界面层只管 new 出来 start()、连信号收结果。
paramiko 是同步阻塞库，一次 connect 可能卡十几秒，放进主线程会让窗口假死，
所以任何耗时可能超过 100ms 的远端操作都应该在这里开线程，而不是在主线程里直接调。
信号命名刻意避开 QThread 自带的 finished，否则同名会覆盖内置信号并导致崩溃。

Transport 与通道的职责边界：
- paramiko.SSHClient / paramiko.Transport 本身支持多线程开 channel（内部有锁与
  发送队列），但同一个 paramiko.SFTPClient 是严格一问一答、非线程安全的。
- 因此 SFTP 任务共享面板 Transport 时，**每个任务各自 from_transport 开独立
  SFTPClient（独立 channel）**，只 close 自己的 sftp，绝不 close 共享 Transport。
- 未传 transport（或共享 Transport 已失效）时回退为任务自建临时 Transport，
  保持单独 new 一个 worker 直接 run() 的既有调用方式完全可用。
"""

import contextlib
import os
import stat
import time
import threading
from datetime import datetime

from PySide6.QtCore import QThread, Signal

# paramiko 不在顶层导入：导入链约 0.4s，会经 remote_mixin 压在启动关键
# 路径上。各 worker 在 run/_do_connect 内按需导入（都在工作线程里付成本）。

from core.conn_logger import conn_logger
from core.ssh_session import exec_command_capture
from core.transfer_verify import (
    DIRECTION_DOWNLOAD, DIRECTION_UPLOAD, TransferSizeMismatch, check_transfer_size,
)
from core.utils import (
    classify_conn_error, safe_close_transport, close_ssh_client,
    RETRYABLE_KEYWORDS, RETRY_MAX, RETRY_DELAY, install_paramiko_console_filter,
)

# 惰性导入 paramiko 时 logger 已存在，提前挂好安静 Handler 不引入 paramiko 本体
install_paramiko_console_filter()


# ─── 共享连接/校验辅助（纯函数，惰性导入 paramiko） ───────────────────────

def _new_ssh_client():
    """新建带 AutoAddPolicy 的 SSHClient（内网自有设备，免交互确认 host key）。"""
    import paramiko
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    return client


def _connect_ssh_client(client, host, port, username, password) -> None:
    """执行 SSHClient.connect 并开启 30s 保活，超时口径与历史连接一致。"""
    client.connect(host, port=port, username=username, password=password,
                   timeout=10, banner_timeout=15, auth_timeout=15)
    transport = client.get_transport()
    if transport is not None:
        try:
            transport.set_keepalive(30)
        except Exception:
            pass


def _connect_transport(transport, host, port, username, password, keepalive=30) -> None:
    """在已创建的 paramiko.Transport 上完成认证并配置超时/保活。

    分开「new Transport」与「connect」两步，是为了让 worker 能在 connect 阻塞期间
    就持有 transport 引用，用户点取消时能立刻关闭底层 socket 中断阻塞。
    """
    transport.banner_timeout = 15
    transport.auth_timeout = 15
    transport.connect(username=username, password=password)
    if keepalive:
        try:
            transport.set_keepalive(keepalive)
        except Exception:
            pass  # 测试替身可能没有 set_keepalive，不影响连接本身


def _transport_usable(t) -> bool:
    """Transport 非空且仍处于 active 状态（探活异常按不可用处理）。"""
    if t is None:
        return False
    try:
        return bool(t.is_active())
    except Exception:
        return False


def _set_sftp_timeout(sftp, seconds: float) -> None:
    """给 SFTP 子通道设超时，绝不改共享 Transport 底层 socket 的超时。

    paramiko 的 Transport 读循环依赖 socket 保持 0.1s 超时间隔来检查关闭与
    keepalive；历史上有人改 transport.sock.settimeout(30) 防 listdir 卡死，
    结果永久破坏了 Transport 的轮询节拍。超时应当设在 channel 层。
    """
    try:
        getter = getattr(sftp, 'get_channel', None)
        chan = getter() if callable(getter) else getattr(sftp, 'sock', None)
        if chan is not None and hasattr(chan, 'settimeout'):
            chan.settimeout(seconds)
    except Exception:
        pass


def _local_size_of(path) -> int:
    """本地文件字节数；读不到返回 -1（调用方按跳过校验处理）。"""
    try:
        return int(os.path.getsize(path))
    except (OSError, TypeError, ValueError):
        return -1


def _remote_size_of(sftp, path) -> int:
    """远端文件字节数；stat 失败返回 -1（与「大小不一致」区分开）。"""
    try:
        return int(sftp.stat(path).st_size)
    except Exception:
        return -1


def _summarize_errors(errors) -> str:
    """目录部分失败摘要：最多列前 5 条，其余折叠计数，避免弹框被几百条错误撑爆。"""
    summary = '; '.join(errors[:5])
    if len(errors) > 5:
        summary += f'（另有 {len(errors) - 5} 个错误未列出）'
    return summary


def _emit_dir_result(worker, errors, total_files: int, ok_prefix: str, fail_prefix: str) -> None:
    """按部分失败/全部成功分发目录传输结果信号，文案格式保持兼容。"""
    if errors:
        worker.error.emit(f"{fail_prefix}: {_summarize_errors(errors)}")
    else:
        worker.success.emit(f"{ok_prefix} ({total_files} 个文件)")


class TCPWorker(QThread):
    """TCP 连接工作线程：连上后跑 hostname && whoami 验证凭据可用性。

    只做一次连通性探测、不保留 client，适合「测试连接」这类一次性动作；
    需要长期复用的连接用 SFTPConnectWorker / SSHConnectWorker。
    """
    # 注意：不能命名为 finished，会遮蔽 QThread 内置 finished 信号导致崩溃
    result_ready = Signal(str)
    error = Signal(str)

    def __init__(self, host, port, username, password):
        super().__init__()
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self._client = None

    def run(self):
        """连接并执行 hostname/whoami 验证，结果经 result_ready 回传并在 finally 关闭。"""
        try:
            conn_logger.info('SSH', '开始连接', host=self.host, port=self.port, user=self.username)
            client = _new_ssh_client()
            self._client = client
            _connect_ssh_client(client, self.host, self.port, self.username, self.password)
            out, _err = exec_command_capture(client, "hostname && whoami", timeout=30)
            result = out.strip()
            conn_logger.info('SSH', f'连接验证成功: {result}', host=self.host, port=self.port, user=self.username)
            self.result_ready.emit(result)
        except Exception as e:
            conn_logger.exception('SSH', f'连接失败: {classify_conn_error(e)}', exc=e,
                                  host=self.host, port=self.port, user=self.username)
            self.error.emit(classify_conn_error(e))
        finally:
            self.close()

    def close(self):
        """安全关闭 transport/client，幂等且不向外抛异常（供外部主动断开复用）。"""
        client, self._client = self._client, None
        close_ssh_client(client, join_timeout=2)


class SFTPListWorker(QThread):
    """异步 SFTP 列目录工作线程：在既有 transport 上开独立 sftp 子通道。

    transport 是外部传入的共享连接，这里只借它开 channel、绝不 close，
    也绝不修改它的 socket 超时，否则会影响同会话里的其它 channel。
    """
    result = Signal(str, list)
    error = Signal(str)

    def __init__(self, transport, remote_path):
        super().__init__()
        self.transport = transport
        self.remote_path = remote_path

    def run(self):
        """用 listdir_attr 单次往返取回属性列表；坏条目字段降级为空而不是整表失败。"""
        sftp = None
        try:
            import paramiko
            sftp = paramiko.SFTPClient.from_transport(self.transport)
            # channel 超时兜底假死链路，防止 worker 永不退出（30s 覆盖大目录慢速响应）
            _set_sftp_timeout(sftp, 30)
            entries = []
            for attr in sftp.listdir_attr(self.remote_path):
                try:
                    is_dir = stat.S_ISDIR(attr.st_mode) if attr.st_mode else False
                    size = attr.st_size if attr.st_size else 0
                    mtime = datetime.fromtimestamp(attr.st_mtime).strftime('%Y-%m-%d %H:%M') if attr.st_mtime else ''
                    perm = stat.filemode(attr.st_mode) if attr.st_mode else ''
                except Exception:
                    is_dir, size, mtime, perm = False, 0, '', ''
                entries.append({
                    'name': attr.filename, 'is_dir': is_dir,
                    'size': size, 'mtime': mtime, 'perm': perm
                })
            self.result.emit(self.remote_path, entries)
        except Exception as e:
            conn_logger.exception('SFTP', f'列目录失败: {self.remote_path}', exc=e)
            self.error.emit(classify_conn_error(e))
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass


class _BaseSFTPWorker(QThread):
    """SFTP 文件/目录任务公共基类：暂停/取消控制、进度节流、SFTP 会话借用与归还。

    transport 参数既可直接传 Transport 对象，也可传返回 Transport 的 callable：
    callable 在 worker 真正 run() 时才求值，排队几分钟的任务启动时能拿到面板
    重连后的新 Transport，而不是构造时已经关闭的旧 Transport。
    """

    success = Signal(str)
    error = Signal(str)
    progress = Signal(int, int)  # (transferred_bytes, total_bytes)

    def __init__(self, conn_params, operation, verify_size=True, transport=None):
        super().__init__()
        self.conn_params = conn_params  # (host, port, username, password)
        self.operation = operation
        self.verify_size = verify_size
        self._transport_src = transport
        self._owned_transport = None
        self._connecting = False
        # set=运行, clear=暂停；用 Event.wait 挂起线程不空转 CPU
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stop_flag = False
        self._last_progress_emit = 0.0

    def pause(self):
        """暂停传输，在进度回调或文件边界阻塞等待恢复。"""
        self._pause_event.clear()

    def resume(self):
        """恢复已暂停的传输。"""
        self._pause_event.set()

    def stop(self):
        """取消传输：置停止标志、解除暂停阻塞；若还在建连则顺手断开底层 socket 加速退出。"""
        self._stop_flag = True
        self._pause_event.set()
        if self._connecting and self._owned_transport is not None:
            try:
                sock = self._owned_transport.sock
                if sock is not None:
                    sock.close()
            except Exception:
                pass

    def _check_pause_stop(self):
        """文件边界检查点：停止抛 InterruptedError，暂停阻塞直到 resume/stop。"""
        if self._stop_flag:
            raise InterruptedError('传输已取消')
        self._pause_event.wait()

    def _progress_cb(self, transferred, total):
        """paramiko 块回调：先查取消、再等暂停，最后按 100ms 节流发进度信号。

        大文件按 32KB 一块回调，100MB 会产生三千多次信号；不节流会把 Qt 事件队列
        刷满。首次与最后一次（到达 total）必定发射，进度条首尾不滞后。
        """
        if self._stop_flag:
            raise InterruptedError('传输已取消')
        self._pause_event.wait()
        now = time.monotonic()
        if (transferred == 0 or transferred >= total
                or now - self._last_progress_emit >= 0.1):
            self._last_progress_emit = now
            self.progress.emit(transferred, total)

    def _local_size(self):
        """本地文件字节数；取不到返回 -1。"""
        return _local_size_of(self.local_path)

    @staticmethod
    def _remote_size(sftp, path):
        """远端文件字节数；stat 失败返回 -1。"""
        return _remote_size_of(sftp, path)

    def _resolve_borrowed_transport(self):
        """解析外部传入的共享 Transport；不可用时返回 None（触发临时自建）。"""
        src = self._transport_src
        try:
            t = src() if callable(src) else src
        except Exception:
            return None
        return t if _transport_usable(t) else None

    @contextlib.contextmanager
    def _sftp_session(self, idle_timeout=60):
        """获取本次任务专用的 sftp 句柄，退出时只关自己开的资源。

        借用面板 Transport 时只 sftp.close()（关本任务的子通道）；自建 Transport
        时才负责关整个 Transport。这样多任务并发互不影响，也避免误杀同面板其它连接。
        """
        import paramiko
        transport = self._resolve_borrowed_transport()
        borrowed = transport is not None
        if not borrowed:
            host, port, username, password = self.conn_params
            self._connecting = True
            try:
                import paramiko as _pm
                transport = _pm.Transport((host, port))
                self._owned_transport = transport
                _connect_transport(transport, host, port, username, password, keepalive=30)
            except Exception:
                safe_close_transport(transport, join_timeout=1)
                self._owned_transport = None
                raise
            finally:
                self._connecting = False
        sftp = None
        try:
            sftp = paramiko.SFTPClient.from_transport(transport)
            _set_sftp_timeout(sftp, idle_timeout)
            yield sftp
        finally:
            if sftp is not None:
                try:
                    sftp.close()
                except Exception:
                    pass
            if not borrowed:
                t, self._owned_transport = self._owned_transport, None
                safe_close_transport(t if t is not None else transport, join_timeout=2)


class SFTPOperationWorker(_BaseSFTPWorker):
    """异步 SFTP 单任务工作线程：上传/下载/删除/建目录/重命名，带进度与暂停。

    优先借用外部共享 transport（独立 sftp channel），未提供或已断开时自建临时连接，
    用完只释放自己的 channel / 自建连接，绝不影响同面板的其它会话。
    """

    def __init__(self, conn_params, operation, local_path='', remote_path='', file_size=0,
                 verify_size=True, transport=None):
        super().__init__(conn_params, operation, verify_size=verify_size, transport=transport)
        self.local_path = local_path
        self.remote_path = remote_path
        self.file_size = file_size

    def _verify_upload(self, sftp, expected):
        """上传后核对远端 stat 大小 == 传输前本地大小，不一致抛错判失败。

        基准取传输前的本地大小，而不是传完再读一次：传的过程中本地文件可能被改，
        用传后的大小当基准会把一次正常的传输判成失败。
        """
        if not self.verify_size:
            return
        name = os.path.basename(self.local_path)
        if expected < 0:
            conn_logger.info('SFTP', '跳过上传大小校验：读不到本地文件大小',
                             host=self.conn_params[0], port=self.conn_params[1])
            return
        actual = self._remote_size(sftp, self.remote_path)
        if actual < 0:
            raise TransferSizeMismatch.unreadable(name, expected,
                                                 direction=DIRECTION_UPLOAD)
        check_transfer_size(expected, actual, name, direction=DIRECTION_UPLOAD)

    def _verify_download(self, sftp):
        """下载后核对本地大小 == 远端现场 stat 大小，不一致抛错判失败。"""
        if not self.verify_size:
            return
        name = os.path.basename(self.remote_path)
        expected = self._remote_size(sftp, self.remote_path)
        actual = self._local_size()
        if expected < 0:
            # get() 内部本身就 stat 远端取大小，这里 stat 不到说明文件已被移走/权限变更
            raise TransferSizeMismatch.unreadable(name, self.file_size or 0,
                                                  direction=DIRECTION_DOWNLOAD,
                                                  side="远端")
        if actual < 0:
            raise TransferSizeMismatch.unreadable(name, expected,
                                                  direction=DIRECTION_DOWNLOAD,
                                                  side="本地")
        check_transfer_size(expected, actual, name, direction=DIRECTION_DOWNLOAD)

    def _dispatch_op(self, sftp) -> None:
        """按 operation 执行具体 SFTP 动作并发 success；校验在 success 之前。"""
        op = self.operation
        if op == 'upload':
            expected = self._local_size()
            sftp.put(self.local_path, self.remote_path, callback=self._progress_cb)
            self._verify_upload(sftp, expected)
            self.success.emit(f"已上传: {os.path.basename(self.local_path)}")
        elif op == 'download':
            sftp.get(self.remote_path, self.local_path, callback=self._progress_cb)
            self._verify_download(sftp)
            self.success.emit(f"已下载: {os.path.basename(self.remote_path)}")
        elif op == 'delete':
            sftp.remove(self.remote_path)
            self.success.emit(f"已删除: {os.path.basename(self.remote_path)}")
        elif op == 'rmdir':
            sftp.rmdir(self.remote_path)
            self.success.emit(f"已删除目录: {os.path.basename(self.remote_path)}")
        elif op == 'mkdir':
            sftp.mkdir(self.remote_path)
            self.success.emit(f"已创建目录: {os.path.basename(self.remote_path)}")
        elif op == 'rename':
            # local_path 复用为 old_path；posix_rename 是原子覆盖，旧版 OpenSSH 不支持时回退
            try:
                sftp.posix_rename(self.local_path, self.remote_path)
            except (AttributeError, IOError):
                sftp.rename(self.local_path, self.remote_path)
            self.success.emit(f"已重命名: {os.path.basename(self.local_path)} -> {os.path.basename(self.remote_path)}")
        elif op == 'create_file':
            with sftp.open(self.remote_path, 'w'):
                pass
            self.success.emit(f"已创建文件: {os.path.basename(self.remote_path)}")

    def run(self):
        """打开独立 SFTP 会话执行任务；取消只记日志不发 error，避免关标签弹失败提示。"""
        host, port, _user, _pw = self.conn_params
        try:
            with self._sftp_session() as sftp:
                self._dispatch_op(sftp)
        except InterruptedError:
            conn_logger.info('SFTP', f'操作取消: {self.operation}', host=host, port=port)
        except Exception as e:
            if self._stop_flag:
                # stop() 后底层 channel 被远端/网络断开而抛异常也按取消处理
                conn_logger.info('SFTP', f'操作取消: {self.operation}', host=host, port=port)
                return
            conn_logger.exception('SFTP', f'操作失败 [{self.operation}]', exc=e,
                                  host=host, port=port, user=self.conn_params[2])
            self.error.emit(classify_conn_error(e))


class SFTPDirTransferWorker(_BaseSFTPWorker):
    """异步 SFTP 目录递归传输工作线程（上传整个目录/下载整个目录）。"""

    def __init__(self, conn_params, operation, local_dir='', remote_dir='', dir_name='',
                 verify_size=True, transport=None):
        super().__init__(conn_params, operation, verify_size=verify_size, transport=transport)
        self.local_dir = local_dir
        self.remote_dir = remote_dir
        self.dir_name = dir_name

    def run(self):
        """打开独立 SFTP 会话按 operation 分发；逐文件失败内部汇总为部分失败。"""
        host, port = self.conn_params[0], self.conn_params[1]
        try:
            with self._sftp_session() as sftp:
                if self.operation == 'upload_dir':
                    self._upload_dir(sftp)
                elif self.operation == 'download_dir':
                    self._download_dir(sftp)
        except InterruptedError:
            conn_logger.info('SFTP', f'目录传输取消: {self.dir_name}', host=host, port=port)
        except Exception as e:
            if self._stop_flag:
                conn_logger.info('SFTP', f'目录传输取消: {self.dir_name}', host=host, port=port)
                return
            conn_logger.exception('SFTP', f'目录传输失败 [{self.dir_name}]', exc=e,
                                  host=host, port=port, user=self.conn_params[2])
            self.error.emit(f"目录传输失败 [{self.dir_name}]: {classify_conn_error(e)}")

    def _upload_dir(self, sftp):
        """单次 os.walk 收集文件与目录清单后先建目录再逐文件上传。

        先列全清单是为了拿到稳定进度分母；暂停/取消检查点放在文件边界，
        避免半截文件长期留在远端且续传并不认它。
        """
        total_size = 0
        file_list = []  # [(local_file_path, rel_posix_path), ...]
        dir_list = []   # [rel_posix_dir_path, ...]
        base_remote = self.remote_dir.rstrip('/')
        for root, dirs, files in os.walk(self.local_dir):
            for dname in dirs:
                rel_dir = os.path.relpath(os.path.join(root, dname), self.local_dir)
                dir_list.append(rel_dir.replace('\\', '/'))
            for fname in files:
                fpath = os.path.join(root, fname)
                rel = os.path.relpath(fpath, self.local_dir).replace('\\', '/')
                try:
                    total_size += os.path.getsize(fpath)
                except OSError:
                    pass
                file_list.append((fpath, rel))

        self._mkdir_p_remote(sftp, self.remote_dir)
        for rel_dir in dir_list:
            self._mkdir_p_remote(sftp, f'{base_remote}/{rel_dir}')

        transferred = 0
        errors = []
        for fpath, rel in file_list:
            self._check_pause_stop()  # 放在内层 try 外：InterruptedError 不能被记成单文件失败
            remote_file = f'{base_remote}/{rel}'
            try:
                file_size = os.path.getsize(fpath)
                sftp.put(fpath, remote_file)
                self._verify_dir_file(sftp, remote_file, file_size, rel,
                                      direction=DIRECTION_UPLOAD)
                transferred += file_size
            except TransferSizeMismatch as e:
                errors.append(str(e))
            except PermissionError as e:
                errors.append(f"权限不足: {rel} ({e})")
            except OSError as e:
                errors.append(f"文件占用/不可读: {rel} ({e})")
            except Exception as e:
                errors.append(f"传输失败: {rel} ({e})")
            self.progress.emit(transferred, total_size)

        _emit_dir_result(self, errors, len(file_list),
                         f"已上传目录: {self.dir_name}",
                         f"目录上传部分失败 [{self.dir_name}]")

    def _download_dir(self, sftp):
        """先收全远端文件清单与总大小，再逐文件下载到本地对应子目录。"""
        file_list = []  # [(remote_file_path, rel_path, size), ...]
        self._collect_remote_files(sftp, self.remote_dir, '', file_list)
        total_size = sum(sz for _, _, sz in file_list)

        try:
            os.makedirs(self.local_dir, exist_ok=True)
        except OSError as e:
            self.error.emit(f"无法创建本地目录 [{self.local_dir}]: {e}")
            return

        transferred = 0
        errors = []
        for remote_file, rel, sz in file_list:
            self._check_pause_stop()
            local_file = os.path.join(self.local_dir, rel.replace('/', os.sep))
            try:
                os.makedirs(os.path.dirname(local_file), exist_ok=True)
                sftp.get(remote_file, local_file)
                self._verify_dir_file(sftp, remote_file, _local_size_of(local_file), rel,
                                      direction=DIRECTION_DOWNLOAD)
                transferred += sz
            except TransferSizeMismatch as e:
                errors.append(str(e))
            except PermissionError as e:
                errors.append(f"权限不足: {rel} ({e})")
            except OSError as e:
                errors.append(f"目标不可写/路径不存在: {rel} ({e})")
            except Exception as e:
                errors.append(f"传输失败: {rel} ({e})")
            self.progress.emit(transferred, total_size)

        _emit_dir_result(self, errors, len(file_list),
                         f"已下载目录: {self.dir_name}",
                         f"目录下载部分失败 [{self.dir_name}]")

    @staticmethod
    def _remote_stat_size(sftp, path):
        """远端文件字节数；stat 失败返回 -1（与 SFTPOperationWorker 共用实现）。"""
        return _remote_size_of(sftp, path)

    def _verify_dir_file(self, sftp, remote_file, local_size, rel, *, direction):
        """目录逐文件大小校验；local_size<0 或远端 stat 不到时跳过校验。"""
        if not self.verify_size:
            return
        remote_size = self._remote_stat_size(sftp, remote_file)
        if remote_size < 0 or int(local_size) < 0:
            conn_logger.info('SFTP', f'跳过大小校验: {rel}',
                             host=self.conn_params[0], port=self.conn_params[1])
            return
        if direction == DIRECTION_UPLOAD:
            check_transfer_size(local_size, remote_size, rel, direction=direction)
        else:
            check_transfer_size(remote_size, local_size, rel, direction=direction)

    def _collect_remote_files(self, sftp, remote_base, rel_prefix, file_list):
        """递归收集远端文件清单 (远端全路径, 相对路径, 大小)；无权限子目录跳过。"""
        try:
            entries = sftp.listdir_attr(remote_base)
        except Exception:
            return
        for attr in entries:
            name = attr.filename
            full_path = remote_base.rstrip('/') + '/' + name
            rel_path = (rel_prefix + '/' + name) if rel_prefix else name
            if stat.S_ISDIR(attr.st_mode) if attr.st_mode else False:
                self._collect_remote_files(sftp, full_path, rel_path, file_list)
            else:
                size = attr.st_size if attr.st_size else 0
                file_list.append((full_path, rel_path, size))

    def _mkdir_p_remote(self, sftp, remote_path):
        """类似 mkdir -p：先向上找已存在祖先，再自顶向下逐级 mkdir。"""
        dirs_to_create = []
        path = remote_path
        while path and path != '/':
            try:
                sftp.stat(path)
                break
            except Exception:
                # SFTPError / FileNotFoundError / 权限报错都可能出现在探测里，统一按待建处理
                dirs_to_create.append(path)
                path = '/'.join(path.rstrip('/').split('/')[:-1]) or '/'
        for d in reversed(dirs_to_create):
            try:
                sftp.mkdir(d)
            except Exception:
                pass  # 并发建目录时目标可能已存在


class _BaseConnectWorker(QThread):
    """连接 Worker 基类：统一重试、中止与错误归一，子类只提供连接细节。

    几个连接 Worker 的重试策略必须一致（同一份 RETRY_MAX / RETRY_DELAY 与
    可重试关键字），所以循环提到基类，避免各写一份后行为慢慢漂移。
    """
    connected = Signal(object)
    error = Signal(str)

    def __init__(self, host, port, username, password):
        super().__init__()
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self._abort = False
        self._abort_event = threading.Event()
        self._succeeded = False

    def abort(self):
        """请求中止连接与重试：立即唤醒退避 sleep，并断开正在握手的底层 socket。

        不 join 等待：abort 发生在 GUI 关窗路径上。底层 socket 关闭会让阻塞中的
        connect 立刻报错返回，run() 在发信号前会检查 _abort 并自行清理结果对象。
        若 connected 已发出（_succeeded=True），连接所有权已移交面板，这里直接返回，
        绝不能误关刚交到界面手里的新连接。
        """
        self._abort = True
        self._abort_event.set()
        if self._succeeded:
            return
        transport = getattr(self, '_transport', None)
        client = getattr(self, '_client', None)
        if transport is None and client is not None:
            try:
                transport = client.get_transport()
            except Exception:
                transport = None
        # 优先走 transport.close() 先停 packetizer 再关 socket：直接裸关底层 sock
        # 会让 paramiko 读线程抛 WinError 10038 并按 ERROR 打大段 banner traceback
        closed_cleanly = False
        if transport is not None:
            try:
                transport.close()
                closed_cleanly = True
            except Exception:
                closed_cleanly = False
        if not closed_cleanly:
            try:
                sock = getattr(transport, 'sock', None) if transport is not None else None
                if sock is not None:
                    sock.close()
            except Exception:
                pass

    # ---- 子类必须覆盖 ----
    @property
    def _log_name(self):
        """日志里的模块名（SFTP / SSH）；子类必须覆盖。"""
        raise NotImplementedError

    def _do_connect(self):
        """执行实际连接并返回连接对象；子类必须覆盖。"""
        raise NotImplementedError

    def _safe_close(self):
        """释放本次连接对象并清空引用（重试前与中止后都调用，必须幂等）。"""
        raise NotImplementedError

    def _log_before_connect(self, attempt):
        """连接前记日志（默认空实现，SSH 子类覆盖）。"""

    def run(self):
        """重试循环：可重试错误退避重试，确定性错误立即终报，取消即静默退出。

        每次重试用全新连接对象；任何发出 connected/error 信号前都检查 _abort，
        防止关标签后迟到的 connected 把新连接又建到已销毁面板上并永久泄漏。
        """
        for attempt in range(1, RETRY_MAX + 1):
            if self._abort:
                conn_logger.info(self._log_name, '连接已中止（用户取消）',
                                 host=self.host, port=self.port, user=self.username)
                return
            self._log_before_connect(attempt)
            try:
                obj = self._do_connect()
                if self._abort:
                    self._safe_close()
                    return
                conn_logger.info(self._log_name, f'连接成功 (第{attempt}次尝试)',
                                 host=self.host, port=self.port, user=self.username)
                self._succeeded = True
                self.connected.emit(obj)
                return
            except Exception as e:
                self._safe_close()
                if self._abort:
                    return
                err_msg = str(e)
                friendly = classify_conn_error(e)
                # 只对超时/抖动类错误退避重试；认证失败等确定性错误重试无意义
                if any(kw in err_msg for kw in RETRYABLE_KEYWORDS) and attempt < RETRY_MAX:
                    conn_logger.error(self._log_name,
                                      f'连接失败，将重试 ({attempt}/{RETRY_MAX}): {err_msg}',
                                      host=self.host, port=self.port, user=self.username,
                                      error_type=type(e).__name__)
                    # Event.wait 可被 abort() 立即唤醒，替代干等 time.sleep(RETRY_DELAY)
                    if self._abort_event.wait(RETRY_DELAY):
                        return
                    continue
                conn_logger.exception(self._log_name,
                                      f'连接最终失败 (已尝试{attempt}次): {friendly}', exc=e,
                                      host=self.host, port=self.port, user=self.username)
                if attempt > 1:
                    self.error.emit(f'连接失败（已重试{RETRY_MAX}次）: {friendly}')
                else:
                    self.error.emit(friendly)
                return


class SFTPConnectWorker(_BaseConnectWorker):
    """异步建立 paramiko.Transport（SFTP 通道）连接，带自动重试与 30s 保活。

    连上后 transport 交给调用方共享，本类只负责建立，不负责正常关闭。
    """

    def __init__(self, host, port, username, password):
        super().__init__(host, port, username, password)
        self._transport = None

    @property
    def _log_name(self):
        return 'SFTP'

    def _do_connect(self):
        """建立 Transport 并认证；self._transport 在 connect 前赋值供 abort 中断握手。"""
        import paramiko
        transport = paramiko.Transport((self.host, self.port))
        self._transport = transport
        _connect_transport(transport, self.host, self.port,
                           self.username, self.password, keepalive=30)
        return transport

    def _safe_close(self):
        t, self._transport = self._transport, None
        safe_close_transport(t, join_timeout=2)


class SSHConnectWorker(_BaseConnectWorker):
    """异步建立 paramiko.SSHClient 连接，带自动重试与 30s 保活。

    与 SFTPConnectWorker 的区别是保留完整 client：后续 exec_command / invoke_shell 要用它。
    """

    def __init__(self, host, port, username, password):
        super().__init__(host, port, username, password)
        self._client = None

    @property
    def _log_name(self):
        return 'SSH'

    def _log_before_connect(self, attempt):
        conn_logger.info('SSH', f'尝试连接 ({attempt}/{RETRY_MAX})',
                         host=self.host, port=self.port, user=self.username)

    def _do_connect(self):
        """建立 SSHClient 并开启保活；self._client 在 connect 前赋值供 abort 中断握手。"""
        client = _new_ssh_client()
        self._client = client
        _connect_ssh_client(client, self.host, self.port, self.username, self.password)
        return client

    def _safe_close(self):
        c, self._client = self._client, None
        close_ssh_client(c, join_timeout=2)


class SSHShellOpenWorker(QThread):
    """在已连接的 SSHClient 上异步打开交互式 shell Channel（invoke_shell）。

    invoke_shell 要开 channel、申请 PTY、启动 shell，多次网络往返若在 GUI 线程
    同步执行会卡住整个窗口。abort 后即使 invoke_shell 迟到成功也会就地关闭 channel，
    绝不把孤儿 channel 交给已关闭的界面。
    """
    opened = Signal(object)  # paramiko.Channel
    error = Signal(str)

    def __init__(self, client, cols, rows, term='xterm-256color'):
        super().__init__()
        self._client = client
        self._cols = int(cols)
        self._rows = int(rows)
        self._term = term
        self._abort = False

    def abort(self):
        """请求中止；迟到打开的 channel 由 run() 自行关闭。"""
        self._abort = True

    def run(self):
        channel = None
        try:
            channel = self._client.invoke_shell(
                term=self._term, width=self._cols, height=self._rows)
            channel.settimeout(0.5)
            if self._abort:
                channel.close()
                return
            self.opened.emit(channel)
        except Exception as e:
            if channel is not None:
                try:
                    channel.close()
                except Exception:
                    pass
            if self._abort:
                return
            conn_logger.exception('SSH', '创建交互式 Shell 失败', exc=e)
            self.error.emit(classify_conn_error(e))


class SSHExecWorker(QThread):
    """异步执行 SSH 命令的工作线程（使用独立 channel，不保留持久 shell）"""
    output = Signal(str)
    error = Signal(str)
    # 注意：不能命名为 finished，会遮蔽 QThread 内置 finished 信号导致崩溃
    done = Signal()

    def __init__(self, client, command):
        super().__init__()
        self._client = client
        self._command = command

    def run(self):
        try:
            out, err = exec_command_capture(
                self._client, self._command, timeout=30, errors='ignore')
            if out:
                self.output.emit(out)
            if err:
                self.error.emit(err)
        except Exception as e:
            conn_logger.exception('SSH-EXEC', f'命令执行失败: {self._command[:100]}', exc=e)
            self.error.emit(f'[命令执行异常] {classify_conn_error(e)}')
        finally:
            self.done.emit()
