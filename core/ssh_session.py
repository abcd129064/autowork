# -*- coding: utf-8 -*-
"""基于 paramiko 的 SSH 会话 I/O 组件（纯 Python，零 Qt，按需导入 paramiko）。

这里集中两类与界面无关的会话原语，供 workers 与 windows 复用：

- ``SSHShellSession``：包装一条已打开的交互式 shell Channel，用单一后台线程
  统一负责 ``send`` / ``recv`` / ``resize_pty``。调用方（GUI 线程）只往无锁队列
  投递输入与尺寸、按批取走解码后的输出，不直接碰 channel，因此：
  * 键入与粘贴不会因为 GUI 卡顿而在 channel 窗口满时丢失；
  * 输出按 GUI 消费节奏合并成整批投递（配合回调只通知「有货」），不会在 Qt
    事件队列里积压成千上万个信号；
  * GUI 消费跟不上时通过暂停读取触发 SSH 窗口流控，内存占用有上限。
- ``exec_command_capture``：在同一条 channel 上并发排空 stdout 与 stderr，
  避免先 ``stdout.read()`` 再 ``stderr.read()`` 时 stderr 撑满窗口造成互等，
  并在任何退出路径（成功/超时/取消/异常）关闭 channel，杜绝句柄泄漏。
"""

from __future__ import annotations

import codecs
import socket
import threading
import time
from collections import deque

__all__ = ["SSHShellSession", "exec_command_capture"]


class SSHShellSession:
    """单条交互式 shell Channel 的后台 I/O 会话（只持有 channel，不关 Transport）。

    生命周期边界：channel 由本类负责关闭；底层 Transport / SSHClient 归创建方
    （终端面板）所有，因为同一 Transport 上可能还挂着取证等其它 channel。
    回调 ``on_ready`` 与 ``on_closed`` 都在后台线程触发，接收方只应投递 Qt 信号，
    不得直接改控件；``on_closed(reason)`` 的 reason 为 ``'eof'`` 或 ``'error'``，
    用户主动 ``stop()`` 不会触发 ``on_closed``。
    """

    def __init__(self, channel, on_ready=None, on_closed=None, *,
                 max_pending_chars: int = 512 * 1024, idle_wait_s: float = 0.01,
                 recv_chunk: int = 65536, encoding: str = 'utf-8'):
        self._channel = channel
        self._on_ready = on_ready
        self._on_closed = on_closed
        self._max_pending_chars = max(65536, int(max_pending_chars))
        self._idle_wait_s = max(0.002, float(idle_wait_s))
        self._recv_chunk = max(4096, int(recv_chunk))

        self._cond = threading.Condition()
        self._stop_event = threading.Event()
        self._tx: deque[bytes] = deque()
        self._pending_resize = None
        self._rx_parts: list[str] = []
        self._rx_chars = 0
        # 单飞通知标志：只有 False→True 翻转时才回调 on_ready，保证 Qt 事件队列里
        # 最多只有一条唤醒事件；消费端在锁内取数并复位，既不丢唤醒也不重复排队。
        self._ready_pending = False
        self._closed = False
        self._closed_reported = False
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
        """当前会话字符编码（codec 规范名，如 utf-8 / gbk）。"""
        return self._encoding

    def set_encoding(self, encoding: str) -> str:
        """动态切换字符编码（输入与输出同时生效），返回实际生效编码名。

        编码思路与 xshell-like 的会话级编码配置一致（MIT，weixin_53700778）：
        用 codecs 增量解码器承接跨包多字节字符；切编码时重建解码器以丢弃旧编码
        未凑齐的半截字节，避免半个 UTF-8 字符接到 GBK 流上连环产生乱码。未在
        I/O 线程锁内替换是因为 CPython 引用赋值原子，单轮 decode 取局部引用即可。
        """
        norm = self._normalize_encoding(encoding)
        new_dec = codecs.getincrementaldecoder(norm)('replace')
        # 与 _run 的 decode 共用同一把锁：避免换解码器瞬间有半个多字节字符落在旧实例里
        with self._cond:
            self._encoding = norm
            self._decoder = new_dec
        return norm

    @property
    def channel(self):
        """底层 paramiko Channel（只读引用；读写统一走本会话方法）。"""
        return self._channel

    @property
    def is_running(self) -> bool:
        """后台 I/O 线程是否在运行且未收到停止请求。"""
        t = self._thread
        return bool(t is not None and t.is_alive() and not self._stop_event.is_set())

    def start(self) -> None:
        """启动后台 I/O 线程（幂等，重复调用不会起第二个线程）。"""
        with self._cond:
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(
                target=self._run, name='ssh-shell-io', daemon=True)
            t = self._thread
        t.start()

    def send(self, data) -> None:
        """投递键盘/命令输入（str 按会话当前编码编码）；停止后投递静默忽略。"""
        if not data or self._stop_event.is_set():
            return
        # 按当前会话编码编码上行字符：切到 GBK 后中文输入也必须按 GBK 发给远端
        enc = self._encoding
        raw = data.encode(enc, errors='replace') if isinstance(data, str) else bytes(data)
        with self._cond:
            if self._closed or self._stop_event.is_set():
                return
            self._tx.append(raw)
            self._cond.notify_all()

    def resize(self, cols: int, rows: int) -> None:
        """登记最新 PTY 尺寸；在真正下发前多次 resize 只保留最后一次。"""
        size = (int(cols), int(rows))
        with self._cond:
            if self._closed or self._stop_event.is_set():
                return
            self._pending_resize = size
            self._cond.notify_all()

    def take_output(self) -> str:
        """原子取走当前积压的全部解码文本并复位唤醒标志（线程安全）。"""
        with self._cond:
            if not self._rx_parts:
                self._ready_pending = False
                return ''
            parts = self._rx_parts
            self._rx_parts = []
            self._rx_chars = 0
            self._ready_pending = False
            # 若因积压超限暂停过读取，取走后唤醒后台线程继续收包
            self._cond.notify_all()
        return ''.join(parts)

    def stop(self, join_timeout: float = 0.8) -> None:
        """请求停止、有界等待线程退出并关闭 channel（幂等，不抛异常）。

        channel 的 recv 在非阻塞检查后进行，send 单次超时 0.5s，因此线程通常
        几毫秒内退出；超时未退时同样关闭 channel 促其报错退出，绝不抛到调用方。
        """
        self._stop_event.set()
        with self._cond:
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
        """在已持有 _cond 时追加输出；返回是否需要唤醒消费端（调用方在锁外回调）。"""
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
            # 接收方已销毁（如独立窗口直接析构）：只丢一次通知，不能杀 I/O 线程
            pass

    def _notify_closed(self, reason: str) -> None:
        """按一次性语义报告远端关闭/异常（stop 主动关闭时静默）。"""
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
        """取出最多 max_bytes 字节待发数据（仍持有锁）。"""
        out = bytearray()
        while self._tx and len(out) < max_bytes:
            chunk = self._tx.popleft()
            out.extend(chunk)
        return bytes(out)

    def _flush_tx(self, data: bytes) -> bool:
        """把一批输入写进 channel；窗口满时重试而不丢字节。返回 False 表示链路已坏。

        窗口持续 10 秒不腾出空间时把未发完的余量退回发送队列头部，先回头收包
        （对端可能正因窗口互等在等我们消费输出），下轮再继续发，既不丢字节
        也不把 I/O 线程锁死在纯发送循环里。
        """
        view = memoryview(data)
        sent_total = 0
        deadline = time.monotonic() + 10.0
        while sent_total < len(view):
            if self._stop_event.is_set():
                return True
            try:
                n = self._channel.send(bytes(view[sent_total:]))
            except socket.timeout:
                with self._cond:
                    if self._stop_event.is_set():
                        return True
                    self._cond.wait(0.02)
                if time.monotonic() > deadline:
                    rest = bytes(view[sent_total:])
                    with self._cond:
                        if not self._stop_event.is_set():
                            self._tx.appendleft(rest)
                    return True
                continue
            except Exception:
                return False
            if not n:
                return False
            sent_total += n
        return True

    def _run(self) -> None:
        """后台主循环：先发输入与尺寸，再有界收包，空闲时在条件变量上短睡。

        输入优先于收包：cat 大文件或跑 yes 时用户按 Ctrl+C，也必须先送出去。
        channel.settimeout(0.5) 只给 send 窗口等待与兜底 EOF 读取用；正常路径的
        每次 recv 前都必须重新确认 recv_ready()——BufferedPipe 非空才立即返回，
        一旦在第 2..4 轮循环对空管道调 recv 就会按 timeout 阻塞 0.5s，把键盘发送
        队列饿死半秒（表现为打字回显延迟 0.5–1s，该延时还能把唤醒信号挡在门外）。
        """
        try:
            self._channel.settimeout(0.5)
        except Exception:
            pass
        try:
            while not self._stop_event.is_set():
                with self._cond:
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
                    # 每轮最多读 4 个块（约 256KB）就回头检查输入与停止标志；
                    # 每次读前复查 recv_ready：空管上 recv 会阻塞满 0.5s 超时并饿死键盘输入
                    for _ in range(4):
                        if self._stop_event.is_set() or not self._safe_recv_ready():
                            break
                        with self._cond:
                            if self._rx_chars >= self._max_pending_chars:
                                break
                        try:
                            data = self._channel.recv(self._recv_chunk)
                        except socket.timeout:
                            break
                        except Exception:
                            self._notify_closed('error')
                            return
                        if not data:
                            self._notify_closed('eof')
                            return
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
    """在独立 channel 执行命令并同时排空 stdout/stderr，返回 (stdout, stderr)。

    - timeout 按「无数据空闲超时」计算：持续输出的命令不会因为跑得久被误杀，
      超时抛 socket.timeout；
    - cancel_event（可选 threading.Event）置位时抛 InterruptedError；
    - 其余 channel/exec 异常原样抛出；任何出口都在 finally 里关闭 channel。
    """
    transport = client.get_transport()
    if transport is None:
        raise OSError("SSH transport 不可用")
    open_timeout = min(10.0, max(1.0, float(timeout)))
    try:
        chan = transport.open_session(timeout=open_timeout)
    except TypeError:
        # 兼容不接收 timeout 关键字的测试替身
        chan = transport.open_session()
    out_dec = codecs.getincrementaldecoder('utf-8')(errors)
    err_dec = codecs.getincrementaldecoder('utf-8')(errors)
    sleeper = cancel_event if cancel_event is not None else threading.Event()
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    try:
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
                    got = True
                    out_chunks.append(out_dec.decode(data))
            if chan.recv_stderr_ready():
                data = chan.recv_stderr(32768)
                if data:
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
        out_chunks.append(out_dec.decode(b'', final=True))
        err_chunks.append(err_dec.decode(b'', final=True))
        return ''.join(out_chunks), ''.join(err_chunks)
    finally:
        try:
            chan.close()
        except Exception:
            pass
