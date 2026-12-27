# -*- coding: utf-8 -*-
"""SSH 会话 I/O 原语、会话录像与 paramiko worker 精简重构的离线单测。

全部使用内存假 channel / 假 Transport / 假 SFTP，不访问网络、不读写真实
config/ 与 database/；SessionLogRecorder 只写 tmp_path。
"""
import os
import socket
import stat
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.ssh_session import SSHShellSession, exec_command_capture
from windows.remote_session.session_log import (
    CommandLineTracker, SessionLogRecorder, strip_ansi,
)


def _wait_until(cond, timeout=2.0, interval=0.005):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(interval)
    return bool(cond())


# ─── 假 Channel / Transport / SFTP ────────────────────────────────────────


class _FakeSock:
    def __init__(self):
        self.settimeout_calls = []
        self.close_calls = 0

    def settimeout(self, t):
        self.settimeout_calls.append(t)

    def close(self):
        self.close_calls += 1


class _FakeShellChannel:
    """可模拟分包、部分写、窗口超时、流控补充数据的线程安全 channel 假件。"""

    def __init__(self):
        self._cv = threading.Condition()
        self._in = []
        self.out_bytes = bytearray()
        self.resizes = []
        self.timeouts = []
        self.send_threads = set()
        self.recv_threads = set()
        self.resize_threads = set()
        self.close_calls = 0
        self._closed = False
        self.eof_received = False
        self._remote_eof = False
        self.max_send_chunk = 0
        self.send_timeouts_left = 0
        self.auto_refill = None
        self.recv_calls = 0

    @property
    def closed(self):
        with self._cv:
            return self._closed

    def settimeout(self, t):
        self.timeouts.append(t)

    def feed(self, data: bytes):
        with self._cv:
            self._in.append(bytes(data))
            self._cv.notify_all()

    def remote_eof(self):
        with self._cv:
            self._remote_eof = True
            self.eof_received = True
            self._cv.notify_all()

    def recv_ready(self):
        with self._cv:
            if not self._in and self.auto_refill is not None and not self._closed:
                self._in.append(self.auto_refill)
            return bool(self._in)

    def recv(self, n):
        with self._cv:
            self.recv_threads.add(threading.get_ident())
            self.recv_calls += 1
            if not self._in:
                if self._closed or self._remote_eof:
                    return b''
                raise socket.timeout()
            chunk = self._in.pop(0)
            if len(chunk) > n:
                self._in.insert(0, chunk[n:])
                return chunk[:n]
            return chunk

    def send(self, data):
        with self._cv:
            self.send_threads.add(threading.get_ident())
            if self._closed:
                raise OSError(9, 'Socket is closed')
            if self.send_timeouts_left > 0:
                self.send_timeouts_left -= 1
                raise socket.timeout('send window full')
            raw = bytes(data)
            if self.max_send_chunk > 0:
                raw = raw[:self.max_send_chunk]
            self.out_bytes.extend(raw)
            return len(raw)

    def resize_pty(self, width=80, height=24):
        with self._cv:
            self.resizes.append((width, height))
            self.resize_threads.add(threading.get_ident())

    def close(self):
        with self._cv:
            self.close_calls += 1
            self._closed = True
            self._cv.notify_all()


class _FakeExecChannel:
    """exec_command 测试用 channel：按 tick 交替给出 stdout/stderr，记录 close 次数。"""

    def __init__(self, out_chunks=(), err_chunks=(), *, never_exit=False,
                 fail_on_exec=False):
        self.out_chunks = list(out_chunks)
        self.err_chunks = list(err_chunks)
        self.never_exit = never_exit
        self.fail_on_exec = fail_on_exec
        self.closed_count = 0
        self.exec_cmds = []
        self._timeout = 0.5

    def settimeout(self, t):
        self._timeout = t

    def exec_command(self, cmd):
        self.exec_cmds.append(cmd)
        if self.fail_on_exec:
            raise RuntimeError('exec boom')

    def recv_ready(self):
        return bool(self.out_chunks)

    def recv_stderr_ready(self):
        return bool(self.err_chunks)

    def recv(self, n):
        if not self.out_chunks:
            return b''
        return self.out_chunks.pop(0)

    def recv_stderr(self, n):
        if not self.err_chunks:
            return b''
        return self.err_chunks.pop(0)

    def exit_status_ready(self):
        if self.never_exit:
            return False
        return not self.out_chunks and not self.err_chunks

    @property
    def closed(self):
        return self.closed_count > 0

    def close(self):
        self.closed_count += 1


class _FakeExecTransport:
    def __init__(self, chan, no_timeout_kw=False):
        self.chan = chan
        self.no_timeout_kw = no_timeout_kw

    def open_session(self):
        return self.chan

    def open_session_timeout(self, timeout):
        return self.chan


class _FakeSFTPChannel:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, t):
        self.timeouts.append(t)


class _FakeSFTP:
    """内存文件系统 SFTP 假件（put/get 真搬运字节，支持大小校验与取消测试）。"""

    def __init__(self, transport, files, options=None):
        self.transport = transport
        self.files = files
        self.options = options or {}
        self.closed = 0
        self.chan = _FakeSFTPChannel()
        self.ops = []

    def get_channel(self):
        return self.chan

    def put(self, local, remote, callback=None):
        with open(local, 'rb') as f:
            data = f.read()
        if self.options.get('truncate_upload'):
            data = data[:-1] if data else b''
        self.files[remote] = data
        if callback is not None:
            if self.options.get('stop_before_cb') is not None:
                self.options['stop_before_cb']()
            callback(len(data), len(data))

    def get(self, remote, local, callback=None):
        data = self.files.get(remote, b'')
        with open(local, 'wb') as f:
            f.write(data)
        if callback is not None:
            callback(len(data), len(data))

    def stat(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return SimpleNamespace(st_size=len(self.files[path]))

    def mkdir(self, path):
        self.ops.append(('mkdir', path))

    def rmdir(self, path):
        self.ops.append(('rmdir', path))

    def remove(self, path):
        self.files.pop(path, None)
        self.ops.append(('remove', path))

    def posix_rename(self, old, new):
        self.files[new] = self.files.pop(old)
        self.ops.append(('rename', old, new))

    def close(self):
        self.closed += 1


class _FakeTransport:
    """paramiko.Transport 计数假件（非 Thread 子类，is_active 走 _active 标志）。"""

    instances = []
    connect_hook = None

    def __init__(self, addr):
        self.addr = addr
        self.banner_timeout = None
        self.auth_timeout = None
        self.keepalive = None
        self.connected = False
        self.close_calls = 0
        self._active = False
        self.sock = _FakeSock()
        self._files = {}
        self.sftp_created = []
        _FakeTransport.instances.append(self)

    def connect(self, username=None, password=None):
        self.username = username
        self.connected = True
        self._active = True
        if _FakeTransport.connect_hook is not None:
            _FakeTransport.connect_hook(self)

    def is_active(self):
        return self._active

    def set_keepalive(self, n):
        self.keepalive = n

    def close(self):
        self.close_calls += 1
        self._active = False

    def join(self, timeout=None):
        pass

    def make_sftp(self):
        sf = _FakeSFTP(self, self._files, _FakeTransport.sftp_options)
        self.sftp_created.append(sf)
        return sf


@pytest.fixture
def fake_paramiko(monkeypatch):
    """替换 paramiko.Transport 与 SFTPClient.from_transport，全程零网络。"""
    import paramiko

    _FakeTransport.instances = []
    _FakeTransport.connect_hook = None
    _FakeTransport.sftp_options = None
    monkeypatch.setattr(paramiko, 'Transport', _FakeTransport)
    monkeypatch.setattr(paramiko.SFTPClient, 'from_transport',
                       staticmethod(lambda t: t.make_sftp()))
    yield _FakeTransport
    _FakeTransport.connect_hook = None
    _FakeTransport.sftp_options = None


# ─── SSHShellSession ──────────────────────────────────────────────────────


class TestSSHShellSession:
    def test_incremental_utf8_and_single_flight_ready(self):
        ch = _FakeShellChannel()
        ready_hits = []
        session = SSHShellSession(
            ch, on_ready=lambda: ready_hits.append(1), idle_wait_s=0.005)
        session.start()
        try:
            raw = "中文🎱ok".encode('utf-8')
            # 逐字节喂入：跨 recv 的 UTF-8 多字节绝不能被拆成替换符
            for b in raw:
                ch.feed(bytes([b]))
                time.sleep(0.003)
            assert _wait_until(lambda: session._rx_chars >= len("中文🎱ok"))
            text = session.take_output()
            assert text == "中文🎱ok"
            assert session.take_output() == ''
            assert ch.recv_threads and threading.get_ident() not in ch.recv_threads
        finally:
            session.stop()

    def test_send_delivers_all_bytes_despite_partial_send_and_window_timeouts(self):
        ch = _FakeShellChannel()
        ch.max_send_chunk = 5          # 每次最多写 5 字节
        ch.send_timeouts_left = 3      # 前 3 次窗口超时抛 socket.timeout
        session = SSHShellSession(ch, idle_wait_s=0.005)
        session.start()
        try:
            session.send("ls -la /var/log\n")
            session.send("echo 中文测试\n")
            expected = ("ls -la /var/log\necho 中文测试\n").encode('utf-8')
            assert _wait_until(lambda: bytes(ch.out_bytes) == expected, timeout=3.0)
            assert threading.get_ident() not in ch.send_threads
        finally:
            session.stop()

    def test_resize_coalesces_and_applies_on_io_thread(self):
        ch = _FakeShellChannel()
        session = SSHShellSession(ch, idle_wait_s=0.02)
        session.start()
        try:
            for size in ((80, 24), (100, 30), (120, 40)):
                session.resize(*size)
            assert _wait_until(lambda: bool(ch.resizes))
            time.sleep(0.05)
            assert ch.resizes[-1] == (120, 40)
            assert ch.resizes.count((80, 24)) == 0, "未下发前的连续 resize 应合并为最新尺寸"
            assert ch.resize_threads and threading.get_ident() not in ch.resize_threads
        finally:
            session.stop()

    def test_flow_control_stops_recv_when_output_backlog_full(self):
        ch = _FakeShellChannel()
        ch.auto_refill = b'x' * 32768
        session = SSHShellSession(
            ch, max_pending_chars=65536, idle_wait_s=0.01)
        session.start()
        try:
            assert _wait_until(lambda: session._rx_chars >= 65536)
            # 等一轮跨过可能进行中的最后一次循环，确保已进入流控暂停
            time.sleep(0.06)
            calls_a = ch.recv_calls
            time.sleep(0.08)
            assert ch.recv_calls == calls_a, "输出积压超上限时必须暂停 recv 做窗口背压"

            out = session.take_output()
            assert len(out) >= 65536
            assert _wait_until(lambda: ch.recv_calls > calls_a, timeout=1.0)
        finally:
            session.stop()

    def test_remote_eof_reported_once_and_manual_stop_is_silent(self):
        ch = _FakeShellChannel()
        reasons = []
        session = SSHShellSession(
            ch, on_closed=lambda r: reasons.append(r), idle_wait_s=0.005)
        session.start()
        ch.remote_eof()
        assert _wait_until(lambda: len(reasons) >= 1)
        time.sleep(0.04)
        assert reasons == ['eof']
        session.stop()
        session.stop()
        assert reasons == ['eof']
        assert not session.is_running

        # 用户主动 stop 不触发 on_closed
        ch2 = _FakeShellChannel()
        reasons2 = []
        s2 = SSHShellSession(ch2, on_closed=lambda r: reasons2.append(r))
        s2.start()
        time.sleep(0.02)
        s2.stop()
        s2.send("after stop")  # 停止后投递静默忽略
        time.sleep(0.03)
        assert reasons2 == []
        assert ch.out_bytes == b''
        assert ch2.close_calls >= 1


# ─── exec_command_capture ─────────────────────────────────────────────────


class _BlockingPipeChannel:
    """复刻 paramiko BufferedPipe 阻塞语义的 channel：空管 recv 等到 timeout 才抛超时。

    与 _FakeShellChannel 的区别就在空管时调用 cv.wait(timeout) 而不是立即抛
    socket.timeout——只有真实阻塞语义才能暴露「recv 批量循环对空管连读阻塞 0.5s」
    导致的键盘上行被饿死问题。
    """

    def __init__(self, echo=True):
        self._cv = threading.Condition()
        self._buf = bytearray()
        self.timeout = 0.5
        self.sent = bytearray()
        self.echo = echo
        self.closed = False
        self.eof_received = False
        self._closed = False

    def settimeout(self, t):
        self.timeout = float(t)

    def feed(self, data: bytes):
        with self._cv:
            self._buf.extend(data)
            self._cv.notify_all()

    def recv_ready(self):
        with self._cv:
            return bool(self._buf)

    def recv(self, n):
        with self._cv:
            deadline = time.monotonic() + max(0.0, self.timeout or 0.0)
            while not self._buf and not self._closed:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise socket.timeout('empty pipe timeout')
                self._cv.wait(rem)
            if not self._buf:
                return b''
            out = bytes(self._buf[:n])
            del self._buf[:n]
            return out

    def send(self, data):
        raw = bytes(data)
        with self._cv:
            if self._closed:
                raise OSError(9, 'closed')
            self.sent.extend(raw)
            if self.echo:
                self._buf.extend(raw)
            self._cv.notify_all()
        return len(raw)

    def resize_pty(self, width=80, height=24):
        pass

    def close(self):
        with self._cv:
            self._closed = True
            self.closed = True
            self._cv.notify_all()


class TestSSHInteractiveTypingLatency:
    """交互敲键低延迟回归（防 0.5–1s 打字延迟复发）。"""

    def test_rapid_ll_each_key_echoes_without_halfsecond_stall(self):
        ch = _BlockingPipeChannel(echo=True)
        session = SSHShellSession(ch, idle_wait_s=0.01)
        session.start()
        try:
            # 预热：第一键回显已经消费完，管道处于已读空状态（最容易触发空管阻塞）
            session.send('l')
            got = ''
            t0 = time.monotonic()
            while time.monotonic() - t0 < 2.0 and 'l' not in got:
                got += session.take_output()
                time.sleep(0.002)
            assert 'l' in got

            lats = []
            for _ in range(5):
                got = ''
                t0 = time.monotonic()
                session.send('l')
                while time.monotonic() - t0 < 2.0 and 'l' not in got:
                    got += session.take_output()
                    time.sleep(0.002)
                lats.append(time.monotonic() - t0)
                time.sleep(0.03)
            lats_s = sorted(lats)
            assert lats_s[len(lats_s) // 2] < 0.05, f"中位敲键回显延迟过高: {lats_s}"
            assert max(lats) < 0.15, (
                f"出现空管阻塞导致的半秒级敲键延迟（应 <150ms）: {[round(x, 3) for x in lats]}")
        finally:
            session.stop()

    def test_trickle_remote_output_does_not_starve_keystroke_send(self):
        ch = _BlockingPipeChannel(echo=False)
        session = SSHShellSession(ch, idle_wait_s=0.01)
        session.start()
        stop_flag = threading.Event()

        def trickle():
            # 模拟远端每 120ms 吐一两个提示/心跳字节（每次收完即把管道读空）
            while not stop_flag.wait(0.12):
                ch.feed(b'.')
            return

        def drain_loop():
            while not stop_flag.is_set():
                session.take_output()
                time.sleep(0.005)

        t1 = threading.Thread(target=trickle, daemon=True)
        t2 = threading.Thread(target=drain_loop, daemon=True)
        t1.start()
        t2.start()
        try:
            time.sleep(0.06)
            lats = []
            for i in range(4):
                marker = f'K{i}'.encode()
                t0 = time.monotonic()
                session.send(marker)
                deadline = t0 + 2.0
                while time.monotonic() < deadline and marker not in bytes(ch.sent):
                    time.sleep(0.002)
                lats.append(time.monotonic() - t0)
                time.sleep(0.07)
            assert max(lats) < 0.15, (
                f"远端零星输出让键盘发送被拖住（应 <150ms）: {[round(x, 3) for x in lats]}")
        finally:
            stop_flag.set()
            t1.join(timeout=1.0)
            t2.join(timeout=1.0)
            session.stop()


class TestExecCommandCapture:
    def test_drains_both_streams_and_closes_channel(self):
        chan = _FakeExecChannel(
            out_chunks=[b'hello ', '中文'.encode('utf-8')],
            err_chunks=[b'warn1 ', b'warn2'])
        transport = _FakeExecTransport(chan)
        client = SimpleNamespace(get_transport=lambda: transport)
        # 注意 helper 的循环对 out/err 各排空一轮后继续；这里测试交错排空结果
        out, err = exec_command_capture(client, 'echo hi', timeout=2.0)
        assert out == 'hello 中文'
        assert err == 'warn1 warn2'
        assert chan.exec_cmds == ['echo hi']
        assert chan.closed_count == 1

    def test_timeout_cancel_and_exec_error_always_close_channel(self):
        # 超时路径
        t1 = _FakeExecChannel(never_exit=True)
        c1 = SimpleNamespace(get_transport=lambda: _FakeExecTransport(t1))
        t0 = time.monotonic()
        with pytest.raises(socket.timeout):
            exec_command_capture(c1, 'sleep 999', timeout=0.25)
        assert time.monotonic() - t0 < 2.0
        assert t1.closed_count == 1

        # 取消路径
        t2 = _FakeExecChannel(never_exit=True)
        ev = threading.Event()
        ev.set()
        c2 = SimpleNamespace(get_transport=lambda: _FakeExecTransport(t2))
        with pytest.raises(InterruptedError):
            exec_command_capture(c2, 'sleep 999', timeout=5.0, cancel_event=ev)
        assert t2.closed_count == 1

        # exec 异常路径
        t3 = _FakeExecChannel(fail_on_exec=True)
        c3 = SimpleNamespace(get_transport=lambda: _FakeExecTransport(t3))
        with pytest.raises(RuntimeError, match='exec boom'):
            exec_command_capture(c3, 'bad', timeout=1.0)
        assert t3.closed_count == 1


# ─── SessionLogRecorder / CommandLineTracker ──────────────────────────────


class TestSessionLog:
    def test_command_line_tracker_ignores_arrows_and_handles_editing(self):
        tr = CommandLineTracker()
        assert tr.feed("ls -la") == []
        assert tr.feed("\x1b[A\x1bOA\x1b[C") == []  # 方向键（CSI/SS3）不能漏字母进命令
        assert tr.feed("\r") == ['ls -la']
        assert tr.feed("rm a.txt") == []
        assert tr.feed("\x7f\x7f") == []              # 退格删掉 t、x
        assert tr.feed("\r") == ['rm a.t']
        # Ctrl+C 清空 secret 后，后续键入的 other 成为当前行内容，回车时提交 other
        assert tr.feed("secret\x03other\r") == ['other']
        assert tr.feed("\x15abc\r") == ['abc']
        assert tr.feed("   \r") == []                 # 纯空白行不落日志

    def test_strip_ansi_removes_csi_osc_and_charset(self):
        raw = "\x1b(B\x1b[32mOK\x1b[0m \x1b]7;file://h/a\x07done\x1b[1P!"
        assert strip_ansi(raw) == "OK done!"

    def test_recorder_writes_header_body_commands_and_footer(self, tmp_path):
        d = tmp_path / "sessions"
        rec = SessionLogRecorder(str(d))
        path = rec.open_session("srv/alias:1", "root@127.0.0.1:22 (srv/alias)", cleanup=False)
        assert rec.path == path
        assert os.path.basename(path).endswith('_srv_alias_1.log')
        rec.write_output("\x1b[31mhello\x1b[0m world\r\n", alt_screen=False)
        rec.write_output("A\rB", alt_screen=True)
        rec.write_command("ls -la")
        rec.close("关闭")

        with open(path, encoding='utf-8', newline='') as f:
            content = f.read()
        assert "================ SSH 会话开始 ================" in content
        assert "目标 : root@127.0.0.1:22 (srv/alias)" in content
        assert "hello world\r\n" in content
        assert "A\nB" in content
        assert "> ls -la\n" in content
        assert "会话关闭" in content
        # 关闭后重复 close 幂等，关闭后 write 静默丢弃
        rec.close("关闭")
        rec.write_output("SHOULD NOT APPEAR")
        with open(path, encoding='utf-8') as f:
            assert "SHOULD NOT APPEAR" not in f.read()

    def test_recorder_close_is_fast_releases_thread_and_file_handle(self, tmp_path):
        rec = SessionLogRecorder(str(tmp_path))
        path = rec.open_session("t", "u@h:22", cleanup=False)
        for i in range(50):
            rec.write_output(f"line {i}\r\n")
        t0 = time.monotonic()
        rec.close("关闭")
        dt = time.monotonic() - t0
        assert dt < 0.5, f"close 不得卡满 join 超时: {dt:.3f}s"
        assert rec._thread is None
        # 所有投递内容在 close 返回前已刷入文件，句柄已释放可直接重命名
        with open(path, encoding='utf-8', newline='') as f:
            raw = f.read()
        assert "line 0\r\n" in raw and "line 49\r\n" in raw and "会话关闭" in raw
        os.rename(path, path + '.renamed')

    def test_recorder_reopen_and_retention_cleanup_in_worker(self, tmp_path):
        d = tmp_path / "sessions"
        d.mkdir()
        # 预造 6 个超量历史日志（mtime 设为过去）
        old_t = time.time() - 3600
        for i in range(6):
            p = d / f"old_{i}.log"
            p.write_text("old", encoding='utf-8')
            os.utime(p, (old_t + i, old_t + i))
        logs = []
        rec = SessionLogRecorder(str(d), retention_days=0, max_files=2,
                                 log_fn=logs.append)
        p1 = rec.open_session("t1", "u@h:1", cleanup=True)
        rec.close("断开")
        p2 = rec.open_session("t2", "u@h:1", cleanup=False)
        rec.close("结束")
        # 历史清理保留最新 max_files 个（含新建后的文件）：总数 ≤ max_files + 新建数
        logs_files = sorted(x for x in os.listdir(d) if x.endswith('.log'))
        assert p1 != p2
        assert len(logs_files) <= 4
        assert any("删除" in m for m in logs)


# ─── workers/network_workers.py ───────────────────────────────────────────


class TestNetworkWorkersSession:
    def test_sftp_op_worker_borrows_transport_and_only_closes_its_sftp(self, fake_paramiko, tmp_path):
        from workers.network_workers import SFTPOperationWorker

        shared = _FakeTransport(("h", 22))
        shared.connect(username='u', password='p')
        local = tmp_path / "a.bin"
        local.write_bytes(b"x" * 4096)
        fake_paramiko.sftp_options = {}
        fake_paramiko.instances.clear()

        w = SFTPOperationWorker(("h", 22, 'u', 'p'), 'upload',
                                str(local), '/tmp/a.bin',
                                transport=lambda: shared)
        ok, err = [], []
        w.success.connect(ok.append)
        w.error.connect(err.append)
        w.run()

        assert err == [] and ok == ['已上传: a.bin']
        assert len(fake_paramiko.instances) == 0, "借用共享 Transport 时不得再新建 Transport"
        assert shared.close_calls == 0 and shared.is_active()
        assert len(shared.sftp_created) == 1
        sf = shared.sftp_created[0]
        assert sf.closed == 1, "必须关闭本任务的 SFTPClient/channel"
        assert sf.chan.timeouts == [60], "超时应设在 sftp channel 而非 socket"

    def test_sftp_op_worker_falls_back_when_transport_missing_or_inactive(self, fake_paramiko, tmp_path):
        from workers.network_workers import SFTPOperationWorker

        fake_paramiko.instances.clear()
        w = SFTPOperationWorker(("h", 22, 'u', 'p'), 'mkdir', remote_path='/tmp/d')
        ok, err = [], []
        w.success.connect(ok.append)
        w.error.connect(err.append)
        w.run()
        assert err == [] and ok == ['已创建目录: d']
        assert len(fake_paramiko.instances) == 1
        own_t = fake_paramiko.instances[0]
        assert own_t.keepalive == 30 and own_t.close_calls >= 1
        assert own_t.sftp_created[0].closed == 1

        # 传入已失效的共享 transport（callable 返回它）→ 回退自建并正常关闭自建
        dead_shared = _FakeTransport(("h", 22))
        dead_shared.close()
        before = len(fake_paramiko.instances)
        w2 = SFTPOperationWorker(("h", 22, 'u', 'p'), 'mkdir', remote_path='/tmp/d2',
                                 transport=lambda: dead_shared)
        w2.run()
        new_ts = fake_paramiko.instances[before:]
        assert len(new_ts) == 1 and new_ts[0].close_calls >= 1
        assert dead_shared.close_calls == 1, "失效共享 transport 已由外部关闭，worker 不再重复关它"

    def test_sftp_op_worker_stop_and_size_mismatch_paths(self, fake_paramiko, tmp_path):
        from workers.network_workers import SFTPOperationWorker

        local = tmp_path / "b.bin"
        local.write_bytes(b"y" * 2048)

        # 取消：stop_flag 下不 emit error，也不 emit success
        w = SFTPOperationWorker(("h", 22, 'u', 'p'), 'upload', str(local), '/tmp/b.bin')
        ok, err = [], []
        w.success.connect(ok.append)
        w.error.connect(err.append)
        fake_paramiko.sftp_options = {'stop_before_cb': w.stop}
        w.run()
        assert ok == [] and err == []

        # 大小不一致：emit error 而非 success，自建 transport 也在 finally 关闭
        fake_paramiko.sftp_options = {'truncate_upload': True}
        w2 = SFTPOperationWorker(("h", 22, 'u', 'p'), 'upload', str(local), '/tmp/b2.bin')
        ok2, err2 = [], []
        w2.success.connect(ok2.append)
        w2.error.connect(err2.append)
        w2.run()
        assert ok2 == [] and len(err2) == 1 and "大小校验失败" in err2[0]
        assert fake_paramiko.instances[-1].close_calls >= 1

    def test_connect_worker_abort_guards_and_interruptible_backoff(self, monkeypatch):
        from workers import network_workers as nw

        class _DummyConn(nw._BaseConnectWorker):
            def __init__(self):
                super().__init__("h", 22, "u", "p")
                self.closed = 0
                self.behavior = "ok"

            @property
            def _log_name(self):
                return "SSH"

            def _do_connect(self):
                if self.behavior == "abort_during":
                    self.abort()
                if self.behavior == "retryable":
                    raise RuntimeError("Error reading SSH protocol banner")
                return object()

            def _safe_close(self):
                self.closed += 1

        # _do_connect 期间发生 abort → 清理结果、绝不 emit connected
        w = _DummyConn()
        w.behavior = "abort_during"
        hits = []
        w.connected.connect(hits.append)
        w.run()
        assert hits == [] and w.closed == 1

        # 已 succeeded 后外部误调 abort：绝不能关已移交的连接 socket
        t = SimpleNamespace(sock=_FakeSock(), close=lambda: None)
        w2 = _DummyConn()
        w2._succeeded = True
        w2._transport = t
        w2.abort()
        assert t.sock.close_calls == 0

        # 退避可被 abort 立即唤醒（旧 time.sleep(2) 在关标签后至少白睡 2s）
        monkeypatch.setattr(nw, 'RETRY_DELAY', 5.0)
        w3 = _DummyConn()
        w3.behavior = "retryable"
        errs = []
        w3.error.connect(errs.append)
        timer = threading.Timer(0.1, w3.abort)
        timer.start()
        t0 = time.monotonic()
        try:
            w3.run()
        finally:
            timer.cancel()
        assert time.monotonic() - t0 < 1.5, "退避 sleep 应被 abort_event 立即唤醒"
        assert errs == []

    def test_sftp_list_worker_leaves_shared_sock_timeout_untouched(self):
        from workers.network_workers import SFTPListWorker

        class _T:
            def __init__(self):
                self.sock = _FakeSock()

            def is_active(self):
                return True

            def make_sftp(self):
                return self.sf

        t = _T()

        class _S:
            def __init__(self):
                self.closed = 0
                self.chan = _FakeSFTPChannel()
                self._made = False

            def get_channel(self):
                return self.chan

            def listdir_attr(self, p):
                return [SimpleNamespace(
                    filename='f1', st_mode=stat.S_IFREG | 0o644,
                    st_size=123, st_mtime=1700000000)]

            def close(self):
                self.closed += 1

        sf = _S()
        t.sf = sf
        t.make_sftp = lambda: sf
        import paramiko
        orig_ft = paramiko.SFTPClient.from_transport
        paramiko.SFTPClient.from_transport = staticmethod(lambda tr: tr.make_sftp())
        try:
            w = SFTPListWorker(t, '/tmp')
            got = []
            w.result.connect(lambda p, e: got.append((p, e)))
            w.run()
        finally:
            paramiko.SFTPClient.from_transport = orig_ft

        assert t.sock.settimeout_calls == [], "不得篡改共享 Transport socket 的 settimeout"
        assert sf.chan.timeouts == [30]
        assert sf.closed == 1
        assert got and got[0][1][0]['name'] == 'f1'
