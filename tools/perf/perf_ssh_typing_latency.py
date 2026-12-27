# -*- coding: utf-8 -*-
"""SSH 终端交互敲键端到端延迟基准（真实 paramiko 回路 + 真实控件，零外网）。

用一对本机 ``socket.socketpair()`` 连接 paramiko 客户端 Transport 与内建 Echo
SSH 服务器（RSA 临时密钥放系统临时目录并自动清理，零外部网络访问），把
``SSHTerminalPanel`` + ``SSHShellSession`` + ``ANSITerminalWidget`` 真实串起来，
通过 ``QTest.keyClick`` 按固定节奏发送单键（默认连续 20 次 'l'，间隔 60ms），
统计每拍的分段耗时：

  1. keyClick → channel.send 调用（上行排队与 I/O 线程响应）
  2. channel.send → 服务端收到（传输栈开销）
  3. 服务端回显写出 → 客户端 recv 收到（回传接收响应）
  4. client.recv → GUI _render 开始（通知合并 + 渲染定时器）
  5. 端到端 keyClick → _render 开始（用户感知回显上屏链路耗时）

用途：防止「recv 批量循环对空管阻塞导致键盘发送队列挨饿」这类问题回归。
运行（全依赖解释器，仓库根执行）：
    QT_QPA_PLATFORM=offscreen <python> tools/perf/perf_ssh_typing_latency.py [--rounds 20] [--interval-ms 60]
退出码：0 测量完成 / 1 测量异常或 p95 上行耗时超阈值。
"""

import argparse
import os
import socket
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _pct(sorted_vals, q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(len(sorted_vals) * q))
    return sorted_vals[idx]


def _stat_line(name: str, vals_ms: list) -> str:
    arr = sorted(vals_ms)
    if not arr:
        return f"{name}: 无样本"
    return (f"{name:<34s} n={len(arr):2d}  min={arr[0]:6.2f}ms  "
            f"p50={_pct(arr, 0.50):6.2f}ms  p95={_pct(arr, 0.95):6.2f}ms  max={arr[-1]:6.2f}ms")


class _SockWrap:
    """socketpair 在 Windows 下不支持 getpeername，给 paramiko Transport 兜底。"""

    def __init__(self, sock):
        self._sock = sock

    def getpeername(self):
        try:
            return self._sock.getpeername()
        except OSError:
            return ("127.0.0.1", 1)

    def __getattr__(self, name):
        return getattr(self._sock, name)


class _EchoServerHandler:
    """paramiko ServerInterface 最小实现：接受密码与 shell/pty 请求。"""

    @staticmethod
    def build():
        import paramiko

        class _Srv(paramiko.ServerInterface):
            def check_auth_password(self, username, password):
                return paramiko.AUTH_SUCCESSFUL

            def check_channel_request(self, kind, chanid):
                return paramiko.OPEN_SUCCEEDED

            def check_channel_pty_request(self, channel, term, width, height,
                                          pixelwidth, pixelheight, modes):
                return True

            def check_channel_shell_request(self, channel):
                return True

        return _Srv()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SSH 终端敲键回显延迟基准")
    parser.add_argument("--rounds", type=int, default=20, help="敲击次数（默认 20）")
    parser.add_argument("--interval-ms", type=int, default=60, help="按键间隔毫秒（默认 60）")
    parser.add_argument("--key", type=str, default="l", help="单字符按键（默认 l）")
    args = parser.parse_args(argv)
    rounds = max(5, int(args.rounds))
    interval_ms = max(20, int(args.interval_ms))

    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    import paramiko
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from core import app_settings
    from core.ssh_session import SSHShellSession
    import windows.remote_session.ssh_terminal as st

    app = QApplication.instance() or QApplication(sys.argv[:1])
    rounds_stats = {"srv_recv": [], "srv_send": [], "ch_send": [], "ch_recv": []}
    evs = []

    with tempfile.TemporaryDirectory(prefix="ssh_lat_key_") as tmp_dir:
        key_path = os.path.join(tmp_dir, "host.pem")
        rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with open(key_path, "wb") as f:
            f.write(rsa_key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption()))
        host_key = paramiko.RSAKey(filename=key_path)

        c_sock, s_sock = socket.socketpair()
        srv_t = paramiko.Transport(_SockWrap(s_sock))
        cli_t = None
        srv_ch = None
        cli_ch = None
        session = None
        panel = None

        # 保存被替换的模块/类属性，结束时原样还原（纯赋值，不用 monkeypatch 实例 delattr）
        orig_cfg = (app_settings.get_merged, app_settings.get, app_settings.set,
                    st.get_app_dir, st.SSHTerminalPanel._connect_ssh)
        orig_feed = st.SSHTerminalPanel._feed_session_input
        orig_drain = st.SSHTerminalPanel._drain_shell_output
        orig_render = st.ANSITerminalWidget._render

        store = {}
        app_settings.get_merged = lambda: dict(store)
        app_settings.get = lambda k, d=None: store.get(k, d)
        app_settings.set = lambda k, v: store.__setitem__(k, v)
        st.get_app_dir = lambda: os.path.join(tmp_dir, "appdir")
        st.SSHTerminalPanel._connect_ssh = lambda self: None

        try:
            srv_t.add_server_key(host_key)
            ev_s = threading.Event()
            srv_t.start_server(event=ev_s, server=_EchoServerHandler.build())

            cli_t = paramiko.Transport(_SockWrap(c_sock))
            ev_c = threading.Event()
            cli_t.start_client(event=ev_c)
            if not (ev_s.wait(5.0) and ev_c.wait(5.0)):
                raise RuntimeError("本地 paramiko 握手超时")
            cli_t.auth_password("bench", "bench")
            cli_ch = cli_t.open_session(timeout=5.0)
            cli_ch.get_pty(term="xterm-256color", width=120, height=40)
            cli_ch.invoke_shell()
            srv_ch = srv_t.accept(5.0)
            if srv_ch is None:
                raise RuntimeError("服务端 accept 通道超时")
            srv_ch.settimeout(2.0)

            def server_echo():
                while True:
                    try:
                        d = srv_ch.recv(4096)
                    except Exception:
                        return
                    if not d:
                        return
                    now = time.perf_counter()
                    rounds_stats["srv_recv"].append((now, d))
                    srv_ch.sendall(d)
                    rounds_stats["srv_send"].append((time.perf_counter(), d))

            threading.Thread(target=server_echo, daemon=True).start()

            class _ChanTap:
                """记录 channel 真实 send/recv 完成时间，其余属性转发。"""

                def __init__(self, inner):
                    self._inner = inner

                def send(self, b):
                    r = self._inner.send(b)
                    rounds_stats["ch_send"].append((time.perf_counter(), bytes(b)))
                    return r

                def recv(self, n):
                    b = self._inner.recv(n)
                    rounds_stats["ch_recv"].append((time.perf_counter(), b))
                    return b

                def __getattr__(self, k):
                    return getattr(self._inner, k)

            tap = _ChanTap(cli_ch)
            panel = st.SSHTerminalPanel("127.0.0.1", 22, "bench", "bench")
            panel.resize(1100, 700)
            panel.show()
            gen = 1
            panel._conn_seq = gen
            panel._channel = tap
            panel._disconnected = False
            session = SSHShellSession(
                tap, on_ready=lambda g=gen: panel._shell_ready.emit(g),
                on_closed=None, encoding="utf-8")
            session.start()
            panel._shell_session = session
            panel._terminal.set_input_enabled(True)

            def feed_spy(self, data):
                if self is panel:
                    evs.append(("feed", time.perf_counter(), data))
                return orig_feed(self, data)

            def drain_spy(self, g):
                r = orig_drain(self, g)
                if self is panel:
                    evs.append(("drain", time.perf_counter(), None))
                return r

            def render_spy(self):
                if self is panel._terminal:
                    t0 = time.perf_counter()
                    r = orig_render(self)
                    evs.append(("render", t0, time.perf_counter()))
                    return r
                return orig_render(self)

            st.SSHTerminalPanel._feed_session_input = feed_spy
            st.SSHTerminalPanel._drain_shell_output = drain_spy
            st.ANSITerminalWidget._render = render_spy

            # 泵事件让初始状态稳定
            t_end = time.monotonic() + 0.2
            while time.monotonic() < t_end:
                app.processEvents()
                time.sleep(0.002)
            for k in rounds_stats:
                rounds_stats[k].clear()
            evs.clear()

            key_list = []
            keycode = getattr(Qt, f"Key_{args.key.upper()}", Qt.Key_L)

            def make_press(i):
                def _do():
                    tk = time.perf_counter()
                    QTest.keyClick(panel._terminal, keycode)
                    key_list.append((i, tk))
                return _do

            for i in range(rounds):
                QTimer.singleShot(40 + i * interval_ms, make_press(i))

            t_end = time.monotonic() + (40 / 1000.0) + rounds * (interval_ms / 1000.0) + 1.0
            while time.monotonic() < t_end:
                app.processEvents()
                time.sleep(0.002)
            app.processEvents()

            seg_key_send, seg_send_srv, seg_srvsend_recv = [], [], []
            seg_recv_rend, seg_total = [], []
            ch_sends = rounds_stats["ch_send"]
            srv_recvs = rounds_stats["srv_recv"]
            srv_sends = rounds_stats["srv_send"]
            ch_recvs = rounds_stats["ch_recv"]
            renders = [t0 for (k, t0, _t1) in evs if k == "render"]
            target_byte = args.key.encode("utf-8")

            for _idx, tk in key_list:
                ts_send = next((ts for ts, b in ch_sends
                                if ts >= tk - 0.002 and b and b[:1] == target_byte[:1]), None)
                ts_srv = next((ts for ts, _ in srv_recvs if ts >= (ts_send or tk) - 0.001), None)
                ts_srvs = next((ts for ts, _ in srv_sends if ts >= (ts_srv or tk) - 0.001), None)
                ts_recv = next((ts for ts, _ in ch_recvs if ts >= (ts_srvs or ts_srv or tk) - 0.001), None)
                ts_rend = next((t for t in renders if t >= (ts_recv or tk) - 0.001), None)
                if ts_send is not None:
                    seg_key_send.append((ts_send - tk) * 1000.0)
                if ts_send is not None and ts_srv is not None:
                    seg_send_srv.append((ts_srv - ts_send) * 1000.0)
                if ts_srvs is not None and ts_recv is not None:
                    seg_srvsend_recv.append((ts_recv - ts_srvs) * 1000.0)
                if ts_recv is not None and ts_rend is not None:
                    seg_recv_rend.append((ts_rend - ts_recv) * 1000.0)
                if ts_rend is not None:
                    seg_total.append((ts_rend - tk) * 1000.0)

            print("== SSH 交互敲键端到端延迟基准（真实 paramiko 本机回路 + 真实面板控件） ==")
            print(f"计划敲击 {rounds} 次，实际到达面板 {len(key_list)} 次；"
                  f"channel.send 批次 {len(ch_sends)} 次（越少越说明被攒批拖慢）")
            print(_stat_line("1.keyClick -> channel.send(上行)", seg_key_send))
            print(_stat_line("2.channel.send -> 服务端收到", seg_send_srv))
            print(_stat_line("3.服务端回显写出 -> client.recv", seg_srvsend_recv))
            print(_stat_line("4.client.recv -> GUI._render 开始", seg_recv_rend))
            print(_stat_line("5.keyClick -> GUI._render 开始", seg_total))

            # 简单护栏：上行 p95 若超 150ms 基本就是攒批/阻塞复发（本机 socketpair 应 <5ms）
            p95_up = _pct(sorted(seg_key_send), 0.95) if seg_key_send else 9999.0
            if len(key_list) != rounds or not seg_key_send or p95_up > 150.0:
                print(f"[未通过] 上行延迟异常（p95={p95_up:.1f}ms，阈值 150ms）")
                return 1
            print(f"[通过] 上行即按即发，keyClick→channel.send p95={p95_up:.2f}ms ≤ 150ms")
            return 0
        finally:
            # 先保持 app_settings/get_app_dir 隔离完成全部关闭与 flush，最后再还原真函数，
            # 防止任何关闭期持久化钩子把临时偏好写进真实 config/*.json
            st.SSHTerminalPanel._feed_session_input = orig_feed
            st.SSHTerminalPanel._drain_shell_output = orig_drain
            st.ANSITerminalWidget._render = orig_render
            if session is not None:
                session.stop(join_timeout=0.5)
            if panel is not None:
                try:
                    panel.shutdown()
                    panel.close()
                    panel.deleteLater()
                except Exception:
                    pass
            app.processEvents()
            for obj in (srv_ch, cli_ch, srv_t, cli_t, c_sock, s_sock):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
            (app_settings.get_merged, app_settings.get, app_settings.set,
             st.get_app_dir, st.SSHTerminalPanel._connect_ssh) = orig_cfg


if __name__ == "__main__":
    sys.exit(main())
