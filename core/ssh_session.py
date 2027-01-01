# -*- coding: utf-8 -*-
"""基于 paramiko 的 SSH 会话 I/O 组件。"""

from __future__ import annotations

import codecs
import socket
import threading
import time
from collections import deque

__all__ = ["SSHShellSession", "exec_command_capture"]


class SSHShellSession:
    """单条交互式 shell Channel 的后台 I/O 会话。"""

    def __init__(self, channel, on_ready=None, on_closed=None, *,
                 max_pending_chars: int = 512 * 1024, idle_wait_s: float = 0.01,
                 recv_chunk: int = 65536, encoding: str = 'utf-8'):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._channel = channel
        self._on_ready = on_ready
        self._on_closed = on_closed
        self._max_pending_chars = max(65536, int(max_pending_chars))
        self._idle_wait_s = max(0.002, float(idle_wait_s))
        self._recv_chunk = max(4096, int(recv_chunk))

        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._cond = threading.Condition()
        self._stop_event = threading.Event()
        self._tx: deque[bytes] = deque()
        self._pending_resize = None
        self._rx_parts: list[str] = []
        self._rx_chars = 0
        # 单飞通知标志：只有 False→True 翻转时才回调 on_ready，保证 Qt 事件队列里最多只有一条唤醒事件；消费端在锁内取数并复位，既不丢唤醒也不重复排队
        self._ready_pending = False
        self._closed = False
        self._closed_reported = False
        self.last_error = ''
        self._started = False
        self._thread: threading.Thread | None = None
        self._encoding = self._normalize_encoding(encoding)
        self._decoder = codecs.getincrementaldecoder(self._encoding)('replace')

    @staticmethod
    def _normalize_encoding(encoding) -> str:
        """把用户传入的编码名规范为 Python codec 名；未知编码回退 utf-8。"""
        try:
            return codecs.lookup(str(encoding or 'utf-8')).name
        except LookupError:
            return 'utf-8'

    @property
    def encoding(self) -> str:
        """当前会话字符编码。"""
        return self._encoding

    def set_encoding(self, encoding: str) -> str:
        """动态切换字符编码，返回实际生效编码名。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        norm = self._normalize_encoding(encoding)
        new_dec = codecs.getincrementaldecoder(norm)('replace')
        # 与 _run 的 decode 共用同一把锁：避免换解码器瞬间有半个多字节字符落在旧实例里
        with self._cond:
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            self._encoding = norm
            self._decoder = new_dec
        return norm

    @property
    def channel(self):
        """底层 paramiko Channel。"""
        return self._channel

    @property
    def is_running(self) -> bool:
        """后台 I/O 线程是否在运行且未收到停止请求。"""
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    def start(self) -> None:
        """启动后台 I/O 线程。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if self._started:
                return
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            self._started = True
            self._thread = threading.Thread(
                target=self._run, name='ssh-shell-io', daemon=True)
            t = self._thread
        t.start()

    def send(self, data) -> None:
        """投递键盘/命令输入；停止后投递静默忽略。"""
        if not data or self._stop_event.is_set():
            return
        # 按当前会话编码编码上行字符：切到 GBK 后中文输入也必须按 GBK 发给远端
        enc = self._encoding
        raw = data.encode(enc, errors='replace') if isinstance(data, str) else bytes(data)
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if self._closed or self._stop_event.is_set():
                return
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._tx.append(raw)
            self._cond.notify_all()

    def resize(self, cols: int, rows: int) -> None:
        """登记最新 PTY 尺寸；在真正下发前多次 resize 只保留最后一次。"""
        size = (int(cols), int(rows))
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if self._closed or self._stop_event.is_set():
                return
            # 把传入的尺寸间距保存到成员属性里，后续方法不用再问外面要
            self._pending_resize = size
            self._cond.notify_all()

    def take_output(self) -> str:
        """原子取走当前积压的全部解码文本并复位唤醒标志。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if not self._rx_parts:
                self._ready_pending = False
                return ''
            # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
            parts = self._rx_parts
            self._rx_parts = []
            self._rx_chars = 0
            self._ready_pending = False
            # 若因积压超限暂停过读取，取走后唤醒后台线程继续收包
            self._cond.notify_all()
        return ''.join(parts)

    def stop(self, join_timeout: float = 0.8) -> None:
        """请求停止、有界等待线程退出并关闭 channel。channel 的 recv 在非阻塞检查后进行，send 单次超时 0.5s，因此线程通常几毫秒内退出；超时未退时同样关闭 channel 促其报错退出，绝不抛到调用方。"""
        self._stop_event.set()
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._closed = True
            self._cond.notify_all()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=max(0.0, float(join_timeout)))
        self._close_channel()

    def _close_channel(self) -> None:
        try:
            self._channel.close()
        except Exception:
            pass

    def _push_rx_locked(self, text: str) -> bool:
        """在已持有 _cond 时追加输出；返回是否需要唤醒消费端。"""
        # 先把业务方法调用准备好，再接着处理数值累计，几步连着做完
        self._rx_parts.append(text)
        self._rx_chars += len(text)
        if not self._ready_pending:
            self._ready_pending = True
            return True
        return False

    def _emit_ready(self) -> None:
        cb = self._on_ready
        if cb is None:
            return
        try:
            cb()
        except Exception:
            # 接收方已销毁：只丢一次通知，不能杀 I/O 线程
            pass

    def _notify_closed(self, reason: str) -> None:
        """按一次性语义报告远端关闭/异常。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if self._closed_reported or self._stop_event.is_set():
                return
            self._closed_reported = True
            self._closed = True
        # 先把解码器里残留的半字符尾巴吐给界面，再发关闭事件，保住最后几行输出
        try:
            tail = self._decoder.decode(b'', final=True)
        except Exception:
            tail = ''
        notify_tail = False
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._cond:
            if tail:
                notify_tail = self._push_rx_locked(tail)
        if notify_tail:
            self._emit_ready()
        cb = self._on_closed
        if cb is not None:
            try:
                cb(reason)
            except Exception:
                pass

    def _pop_tx_batch_locked(self, max_bytes: int) -> bytes:
        """取出最多 max_bytes 字节待发数据。"""
        out = bytearray()
        while self._tx and len(out) < max_bytes:
            # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
            chunk = self._tx.popleft()
            out.extend(chunk)
        return bytes(out)

    def _flush_tx(self, data: bytes) -> bool:
        """把一批输入写进 channel；窗口满时重试而不丢字节。返回 False 表示链路已坏。窗口持续 10 秒不腾出空间时把未发完的余量退回发送队列头部，先回头收包，下轮再继续发，既不丢字节也不把 I/O 线程锁死在纯发送循环里。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        view = memoryview(data)
        sent_total = 0
        deadline = time.monotonic() + 10.0
        while sent_total < len(view):
            if self._stop_event.is_set():
                return True
            try:
                n = self._channel.send(bytes(view[sent_total:]))
            except socket.timeout:
                # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                with self._cond:
                    if self._stop_event.is_set():
                        return True
                    self._cond.wait(0.02)
                if time.monotonic() > deadline:
                    rest = bytes(view[sent_total:])
                    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                    with self._cond:
                        if not self._stop_event.is_set():
                            self._tx.appendleft(rest)
                    return True
                continue
            except Exception as exc:
                self.last_error = f'{type(exc).__name__}: {exc}'
                return False
            if not n:
                self.last_error = 'SSH 通道无法继续发送数据'
                return False
            sent_total += n
        return True

    def _run(self) -> None:
        """后台主循环：先发输入与尺寸，再有界收包，空闲时在条件变量上短睡。输入优先于收包：cat 大文件或跑 yes 时用户按 Ctrl+C，也必须先送出去。"""
        try:
            self._channel.settimeout(0.5)
        except Exception:
            pass
        try:
            while not self._stop_event.is_set():
                # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                with self._cond:
                    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                    tx_bytes = self._pop_tx_batch_locked(128 * 1024)
                    resize_size = self._pending_resize
                    self._pending_resize = None
                    rx_space = self._rx_chars < self._max_pending_chars

                if resize_size is not None:
                    try:
                        self._channel.resize_pty(
                            width=resize_size[0], height=resize_size[1])
                    except Exception:
                        pass

                if tx_bytes and not self._flush_tx(tx_bytes):
                    self._notify_closed('error')
                    return

                if rx_space and self._safe_recv_ready():
                    # 每轮最多读 4 个块就回头检查输入与停止标志；每次读前复查 recv_ready：空管上 recv 会阻塞满 0.5s 超时并饿死键盘输入
                    for _ in range(4):
                        if self._stop_event.is_set() or not self._safe_recv_ready():
                            break
                        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                        with self._cond:
                            if self._rx_chars >= self._max_pending_chars:
                                break
                        try:
                            data = self._channel.recv(self._recv_chunk)
                        except socket.timeout:
                            break
                        except Exception as exc:
                            self.last_error = f'{type(exc).__name__}: {exc}'
                            self._notify_closed('error')
                            return
                        if not data:
                            self._notify_closed('eof')
                            return
                        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                        with self._cond:
                            text = self._decoder.decode(data)
                            if text:
                                need_notify = self._push_rx_locked(text)
                            else:
                                need_notify = False
                        if need_notify:
                            self._emit_ready()
                    continue

                # 对端 EOF 已到达且读缓冲已排空时，即使读缓冲为空也应立刻判关闭
                if (getattr(self._channel, 'eof_received', False) or self._channel.closed):
                    try:
                        data = self._channel.recv(self._recv_chunk)
                    except Exception:
                        data = b''
                    if not data:
                        self._notify_closed('eof')
                        return

                if not tx_bytes and resize_size is None:
                    # 加锁保护这段临界区，避免多个线程同时改这份共享数据
                    with self._cond:
                        # 无论流控暂停还是正常空闲都在 _cond 上等：stop/send/take_output 都能即时唤醒
                        if not self._tx and self._pending_resize is None:
                            self._cond.wait(self._idle_wait_s)
        finally:
            self._close_channel()

    def _safe_recv_ready(self) -> bool:
        try:
            return bool(self._channel.recv_ready())
        except Exception:
            return False


def exec_command_capture(client, command: str, timeout: float = 30.0,
                         cancel_event=None, errors: str = 'replace') -> tuple[str, str]:
    """在独立 channel 执行命令并同时排空 stdout/stderr，返回 (stdout, stderr)。"""
    transport = client.get_transport()
    if transport is None:
        raise OSError("SSH transport 不可用")
    open_timeout = min(10.0, max(1.0, float(timeout)))
    try:
        chan = transport.open_session(timeout=open_timeout)
    except TypeError:
        # 兼容不接收 timeout 关键字的测试替身
        chan = transport.open_session()
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    out_dec = codecs.getincrementaldecoder('utf-8')(errors)
    err_dec = codecs.getincrementaldecoder('utf-8')(errors)
    sleeper = cancel_event if cancel_event is not None else threading.Event()
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        chan.settimeout(min(30.0, max(5.0, float(timeout))))
        chan.exec_command(command)
        chan.settimeout(0.5)
        last_data_at = time.monotonic()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError('命令执行已取消')
            got = False
            if chan.recv_ready():
                data = chan.recv(32768)
                if data:
                    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
                    got = True
                    out_chunks.append(out_dec.decode(data))
            if chan.recv_stderr_ready():
                data = chan.recv_stderr(32768)
                if data:
                    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
                    got = True
                    err_chunks.append(err_dec.decode(data))
            if got:
                last_data_at = time.monotonic()
                continue
            done = chan.exit_status_ready() and not chan.recv_ready() and not chan.recv_stderr_ready()
            if done or (chan.closed and not chan.recv_ready() and not chan.recv_stderr_ready()):
                break
            if time.monotonic() - last_data_at > float(timeout):
                raise socket.timeout(f'命令 {int(timeout)} 秒无输出超时')
            sleeper.wait(0.05)
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        out_chunks.append(out_dec.decode(b'', final=True))
        err_chunks.append(err_dec.decode(b'', final=True))
        return ''.join(out_chunks), ''.join(err_chunks)
    finally:
        try:
            chan.close()
        except Exception:
            pass
