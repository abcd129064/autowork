# -*- coding: utf-8 -*-
"""SSH 终端界面重构与 session 组件重构的回归单测（全离线）。

覆盖：
1. VTScreen 快速分块解析与逐字符参考解析的全状态差分一致性 + 两个历史崩溃回归
   （备用屏期间 resize 后退出备用屏 IndexError；末列组合字符 resize TypeError）。
2. ANSITerminalWidget 增量块渲染与全新全量渲染在文本/块数/总高度上的等价性，
   以及选区保持、光标开关与增量性能预算。
3. SSHTerminalPanel 连接/PTY I/O/输入队列/日志落盘、关闭后迟到信号不泄漏、
   旧代次回调不干扰重连、断线健康灯不被 TCP active 误导回绿。
4. 全局会话窗口单例统一（RemoteMixin 与会话中心共用同一窗口）、双向跳转接线、
   sessions_on_port / 保存与恢复存档一致。
"""
import os
import random
import socket
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication

import core.frp_remote as fr
from core import app_settings
from core.ssh_session import SSHShellSession
from core.vt_screen import VTScreen, DEFAULT_ATTRS, _MAX_CSI, _MAX_OSC
from windows.remote_session.ansi_terminal import ANSITerminalWidget
from windows.remote_session.session_ui import SessionUi
from windows.remote_session import sftp_window as sw
from windows.remote_session import ssh_terminal as st
from windows.remote_session.remote_mixin import RemoteMixin


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _pump(qapp, ms=50):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.005)


def _wait(qapp, cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return bool(cond())


# ═══════════════════════ 1. VTScreen 解析与边界回归 ════════════════════════


class TestVTScreenEquivalence:
    @staticmethod
    def _state(scr):
        return (
            scr.cols, scr.rows, scr.cursor_row, scr.cursor_col, scr.cursor_visible,
            scr.alt_screen, scr.app_cursor_keys, scr.bracketed_paste, scr.mouse_mode,
            scr.mouse_sgr, scr.focus_events, scr.cwd, scr.cwd_host, scr._attrs, scr._acs,
            scr._gl, scr._g0_acs, scr._g1_acs, scr._scroll_top, scr._scroll_bottom,
            scr._origin_mode, scr._auto_wrap, scr._insert_mode, scr._wrap_pending,
            scr._state, scr._params, scr._inter, "".join(scr._osc), scr._osc_len,
            tuple(sorted(scr._tab_stops)), scr._saved_cursor, scr._last_char,
            scr.structure_revision, sorted(scr.dirty_rows()),
            scr.sb_appended, scr.sb_trimmed, tuple(scr._scrollback),
            tuple(tuple(r) for r in scr._screen),
        )

    def test_chunked_feed_matches_char_reference_random_streams(self):
        rng = random.Random(20261226)
        pieces = [
            "hello world  ", "中文宽字符abc", "台球🎱馆", "e\u0301组合符", "\r\n", "\r", "\n",
            "\b", "\t", "\x07", "\x0e", "\x0f", "\x00", "\x7f", "\x1b(B", "\x1b(0", "\x1b)0",
            "\x1b[31;1;44m", "\x1b[0m", "\x1b[38;5;123m", "\x1b[48;2;1;2;3m",
            "\x1b[H", "\x1b[3;5H", "\x1b[4d", "\x1b[9G", "\x1b[2;3r", "\x1b[r",
            "\x1b[K", "\x1b[1K", "\x1b[J", "\x1b[2J", "\x1b[3J", "\x1b[L", "\x1b[M",
            "\x1b[P", "\x1b[@", "\x1b[X", "\x1b[3X", "\x1b[S", "\x1b[T",
            "\x1b[?1049h", "\x1b[?1049l", "\x1b[?1h", "\x1b[?1l", "\x1b[?7l", "\x1b[?7h",
            "\x1b[?25l", "\x1b[?25h", "\x1b[?2004h", "\x1b[4h", "\x1b[4l", "\x1b[!p",
            "\x1b]7;file://h/home/u/目录\x07", "\x1b]0;title\x07", "\x1b]8;;http://x\x07",
            "z" * 70, "\x1b[" + "8" * 68 + "Habc", "\x1b]" + "q" * 1030 + "\x07end",
        ]
        for trial in range(80):
            cols = rng.choice([8, 20, 40, 120])
            rows = rng.choice([4, 8, 24])
            sb = rng.choice([0, 10, 60])
            a = VTScreen(cols=cols, rows=rows, max_scrollback=sb)
            b = VTScreen(cols=cols, rows=rows, max_scrollback=sb)
            for _ in range(6):
                blob = "".join(rng.choice(pieces) for _ in range(rng.randint(2, 10)))
                cut = rng.randint(0, len(blob))
                for part in (blob[:cut], blob[cut:]):
                    a.feed(part)
                    for ch in part:
                        b._feed_char(ch)
                assert self._state(a) == self._state(b), f"feed 与参考解析分叉 trial={trial}"

    def test_boundary_exact_limits_csi_osc_cut_anywhere(self):
        # 恰好跨阈值（_MAX_CSI / _MAX_OSC）在不同位置切断仍须与逐字符一致
        for total in range(_MAX_CSI - 1, _MAX_CSI + 3):
            s = "\x1b[" + "7" * total + "H" + "中文tail"
            for cut in range(len(s) + 1):
                a, b = VTScreen(30, 5), VTScreen(30, 5)
                a.feed(s[:cut]); a.feed(s[cut:])
                for ch in s:
                    b._feed_char(ch)
                assert self._state(a) == self._state(b)
        for total in range(_MAX_OSC - 1, _MAX_OSC + 3):
            s = "\x1b]7;file://h/" + "p" * total + "\x1b\\tail中文"
            for cut in range(0, len(s) + 1, 3):
                a, b = VTScreen(30, 5), VTScreen(30, 5)
                a.feed(s[:cut]); a.feed(s[cut:])
                for ch in s:
                    b._feed_char(ch)
                assert self._state(a) == self._state(b)

    def test_resize_while_in_alt_screen_then_leave_alt_no_indexerror(self):
        scr = VTScreen(cols=80, rows=24)
        scr.feed("主屏历史行1\r\n主屏历史行2\r\n")
        scr.feed("\x1b[?1049h")
        scr.feed("\x1b[2Jvim 全屏")
        # 全屏应用期间改窗口尺寸 → 再退出 vim：原实现 len(_screen) != _rows 会 IndexError
        scr.resize(100, 40)
        scr.feed("\x1b[?1049l")
        assert scr.alt_screen is False
        assert len(scr._screen) == scr.rows == 40
        assert all(len(r) == 100 for r in scr._screen)
        for i in range(scr.total_rows()):
            scr.row_cells(i)
            scr.row_text(i)
        scr.feed("\x1b[999Gabc\x1b[999dxyz")
        assert scr.cursor_row < 40 and scr.cursor_col < 100

    def test_combining_grapheme_at_last_column_survives_resize(self):
        scr = VTScreen(cols=10, rows=4)
        scr.feed("\x1b[1;10H")  # 移到最后一列
        # 在倒数第二列写 'e' 加组合符或宽字符边界触发 _char_width 处理复合字符串
        scr.feed("\x1b[1;10H")
        scr._cursor_col = 9
        scr._put_char('e')
        scr._attach_combining('\u0301')
        scr.resize(20, 6)     # 原实现 unicodedata.combining('e\u0301') 抛 TypeError
        scr.resize(8, 6)
        assert scr.cols == 8 and scr.rows == 6

    def test_scroll_deltas_and_structure_revision_contract(self):
        scr = VTScreen(cols=20, rows=4, max_scrollback=5)
        scr.feed("l0\r\nl1\r\nl2\r\nl3")
        scr.clear_dirty_rows()
        sr = scr.structure_revision
        # 纯滚入回滚不改 structure_revision，只记增量增删与脏行
        scr.feed("\r\nl4")
        assert scr.structure_revision == sr
        assert scr.sb_appended == 1 and scr.sb_trimmed == 0
        scr.clear_dirty_rows()
        assert scr.sb_appended == 0 and scr.sb_trimmed == 0

        # 灌到回滚超限（max_scrollback=5）：守恒定式 sb_appended - sb_trimmed == 回滚净增量
        sb_before = scr.scrollback_rows
        for i in range(10):
            scr.feed(f"\r\nline{i}")
        assert scr.sb_appended == 10
        assert scr.sb_appended - scr.sb_trimmed == 5 - sb_before
        assert scr.scrollback_rows == 5
        # 硬结构变化清零增量记账
        scr.clear()
        assert scr.sb_appended == 0 and scr.sb_trimmed == 0
        assert scr.structure_revision > sr

    def test_feed_perf_sanity_budget(self):
        scr = VTScreen(120, 40)
        payload = ("2026-12-26 INFO worker processing record id=123 status=ok\n" * 1000)
        t0 = time.perf_counter()
        scr.feed(payload)
        dt = time.perf_counter() - t0
        # 实测约 15ms/60KB，给 20 倍以上余量只做灾难性退化护栏（防慢 CI 误报）
        assert dt < 0.6, f"feed 吞吐退化异常: {dt:.3f}s"


# ═══════════════════════ 2. 增量块渲染等价与性能 ═══════════════════════════


class TestIncrementalRender:
    @staticmethod
    def _make_widget(qapp, cols=120, rows=40):
        w = ANSITerminalWidget()
        w.resize(1000, 700)
        w.show()
        w.set_grid_size(cols, rows)
        w.set_input_enabled(True)
        w._render()
        return w

    @staticmethod
    def _lines(w):
        txt = w.toPlainText().replace("\u00a0", " ").replace("\u2028", "\n")
        return [line.rstrip() for line in txt.split("\n")]

    def test_incremental_equals_fresh_full_rebuild(self, qapp):
        inc = self._make_widget(qapp)
        ref = self._make_widget(qapp)
        try:
            inc.write_output("".join(
                f"\x1b[36mLOG{i:04d}\x1b[0m 文本测试 abc def\r\n" if i % 9 == 0
                else f"row {i:04d} abcdefghijklmnopqrstuvwxyz\r\n"
                for i in range(2300)))
            inc._render()
            for frame in range(10):
                streams = [
                    "".join(f"stream {frame}-{k} payload\r\n" for k in range(1 + frame * 3)),
                    f"\x1b[{3 + frame};5H\x1b[43m更新{frame}\x1b[0m",
                    "\x1b[2J\x1b[H清屏一帧",
                    "\x1b[?1049h\x1b[H\x1b[2J全屏 vim 帧",
                    "\x1b[?1049l回到主屏",
                ]
                inc.write_output(streams[frame % len(streams)])
                inc._render()

                ref.set_grid_size(inc._screen.cols, inc._screen.rows)
                ref._screen = inc._screen  # 共享只读屏幕模型做全量渲染对照
                ref._invalidate_render()
                ref._render()

                assert self._lines(inc) == self._lines(ref), f"第 {frame} 帧增量文本与全量不一致"
                assert inc.document().blockCount() == inc._screen.total_rows()
                assert abs(inc.document().size().height() - ref.document().size().height()) < 0.01
        finally:
            inc.close()
            ref.close()

    def test_selection_and_cursor_render_and_perf_budget(self, qapp):
        w = self._make_widget(qapp)
        try:
            w.write_output("".join(f"fill {i}\r\n" for i in range(2100)))
            # 把标记行放在屏幕底部区域（不会在随后 15 次顶部淘汰中被删掉）
            w.write_output("\x1b[2;1Hneedle_phrase_here")
            w._render()
            plain = w.toPlainText()
            pos = plain.find("needle")
            assert pos >= 0
            cur = w.textCursor()
            cur.setPosition(pos)
            cur.setPosition(pos + len("needle"), QTextCursor.KeepAnchor)
            w.setTextCursor(cur)
            assert w.textCursor().selectedText() == "needle"

            times = []
            for i in range(15):
                w.write_output(f"\r\ntail output {i}")
                t0 = time.perf_counter()
                w._render()
                times.append(time.perf_counter() - t0)
            # 顶部淘汰了旧回滚块，但选中文本所在块未被淘汰 → Qt 自动平移后的选区仍在原词上
            assert w.textCursor().hasSelection(), "增量重绘/顶部块淘汰不应清掉存活文本的选区"
            assert w.textCursor().selectedText() == "needle"
            assert sum(times) < 1.5, f"增量帧耗时过高: {sum(times):.3f}s"

            # 关闭输入立即刷新 Overlay，光标方块在无需新输出的情况下消失
            assert w._cursor_overlay_rect() is not None
            assert 'background-color:#00ff00' not in w.toHtml()  # 光标不再混入 HTML
            w.set_input_enabled(False)
            _pump(qapp, 40)
            assert w._cursor_overlay_rect() is None
        finally:
            w.close()


# ═══════════════════════ 3. SSHTerminalPanel 生命周期与竞态 ════════════════


class _FakePtyChannel:
    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._in = []
        self.out_bytes = bytearray()
        self.resizes = []
        self.closed = False
        self.close_calls = 0
        self.eof_received = False

    def settimeout(self, t):
        pass

    def feed(self, b):
        raw = b.encode('utf-8') if isinstance(b, str) else bytes(b)
        with self._lock:
            self._in.append(raw)

    def recv_ready(self):
        with self._lock:
            return bool(self._in)

    def recv(self, n):
        with self._lock:
            if not self._in:
                if self.closed or self.eof_received:
                    return b''
                raise socket.timeout()
            b = self._in.pop(0)
            return b[:n]

    def send(self, data):
        if self.closed:
            raise OSError(9, 'closed')
        self.out_bytes.extend(bytes(data))
        return len(data)

    def resize_pty(self, width=80, height=24):
        self.resizes.append((width, height))

    def close(self):
        self.closed = True
        self.close_calls += 1


class _FakeSSHClient:
    def __init__(self, channel=None):
        self.channel = channel or _FakePtyChannel()
        self.transport = SimpleNamespace(
            active=True, close_calls=0,
            is_active=lambda: self.transport.active)
        self.close_calls = 0
        self.invoke_calls = []

        def _tclose():
            self.transport.close_calls += 1
            self.transport.active = False
        self.transport.close = _tclose

    def get_transport(self):
        return self.transport

    def invoke_shell(self, term='xterm-256color', width=80, height=24):
        self.invoke_calls.append((term, width, height))
        return self.channel

    def close(self):
        self.close_calls += 1
        self.transport.close()


@pytest.fixture
def isolated_panels(qapp, tmp_path, monkeypatch):
    """构造完全隔离的终端面板：设置走内存、日志落 tmp_path、绝不发起真实连接。"""
    store = {}
    monkeypatch.setattr(app_settings, 'get_merged', lambda: dict(store))
    monkeypatch.setattr(app_settings, 'get', lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(app_settings, 'set', lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(st, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(st.SSHTerminalPanel, '_connect_ssh', lambda self: None)

    made = []

    def _make(**kw):
        p = st.SSHTerminalPanel("203.0.113.9", 22, kw.get('username', 'newbv'), 'pw',
                                log_callback=kw.get('log'), server_name=kw.get('server_name', 'srv'),
                                start_dir=kw.get('start_dir', ''))
        made.append(p)
        return p

    yield _make, store
    for p in made:
        try:
            p.shutdown()
        except Exception:
            pass
    _pump(qapp, 30)


class TestSSHTerminalPanelLifecycle:
    def test_connect_io_input_resize_and_session_log_roundtrip(self, qapp, tmp_path, isolated_panels):
        make, _ = isolated_panels
        p = make(start_dir='/srv/app')
        client = _FakeSSHClient()
        p._on_connected(client)
        assert _wait(qapp, lambda: p._shell_session is not None and p._channel is not None), \
            "异步 invoke_shell 未在预期时间内完成"

        # PTY 尺寸来自控件网格，不写死 120x40
        term, cols, rows = client.invoke_calls[0]
        assert term == 'xterm-256color'
        assert (cols, rows) == p._pty_size_sent == tuple(p._terminal.grid_size())
        assert p.is_connected is True

        # 远端输出（含 OSC 7、SGR、跨包中文）→ 终端 + cwd chip + 后台日志
        client.channel.feed("\x1b]7;file://h/home/newbv/logs\x07\x1b[32mok\x1b[0m line1\r\n")
        assert _wait(qapp, lambda: p._lbl_cwd.text() == '~/logs')
        assert _wait(qapp, lambda: 'ok line1' in ''.join(p._terminal.screen_text()))
        client.channel.feed('中文'.encode('utf-8')[:2])
        client.channel.feed('中文'.encode('utf-8')[2:] + b'\r\n')
        assert _wait(qapp, lambda: '中文' in ''.join(p._terminal.screen_text()))

        # 键盘输入走后台会话队列，不在 GUI 线程直调 send，且命令行进入日志重组器
        p._on_key_input('ls -la\r')
        assert _wait(qapp, lambda: b'ls -la\r' in bytes(client.channel.out_bytes))

        # PTY resize 经去抖后下发
        p._on_grid_resized(95, 31)
        assert _wait(qapp, lambda: (95, 31) in client.channel.resizes, timeout=1.5)

        p.shutdown()
        assert p._closing is True and p._shell_session is None and p._client is None
        p.shutdown()  # 幂等

        logs = list((tmp_path / 'logs' / 'ssh_sessions').glob('*.log'))
        assert len(logs) == 1
        log_path = logs[0]
        content = log_path.read_text(encoding='utf-8')
        assert 'SSH 会话开始' in content and '目标 : newbv@203.0.113.9:22 (srv)' in content
        assert 'ok line1' in content and '\x1b[32m' not in content
        assert '> cd /srv/app' in content and '> ls -la' in content
        assert '会话关闭' in content
        # 文件句柄已在后台写入线程关闭：Windows 下可直接重命名文件
        os.rename(log_path, str(log_path) + '.done')

    def test_late_connected_and_late_shell_after_shutdown_release_resources(self, qapp, tmp_path, isolated_panels):
        make, _ = isolated_panels
        p = make()
        p.shutdown()
        before_files = list((tmp_path / 'logs' / 'ssh_sessions').glob('*.log')) \
            if (tmp_path / 'logs' / 'ssh_sessions').exists() else []

        client = _FakeSSHClient()
        p._on_connected(client)  # 模拟关标签后 worker 才 emit connected
        assert client.transport.close_calls >= 1
        assert p._shell_session is None and p._client is None

        ch = _FakePtyChannel()
        p._on_shell_opened(ch)   # 模拟关标签后迟到的 invoke_shell 成功回调
        assert ch.close_calls >= 1 and p._shell_session is None

        after_files = list((tmp_path / 'logs' / 'ssh_sessions').glob('*.log')) \
            if (tmp_path / 'logs' / 'ssh_sessions').exists() else []
        assert after_files == before_files, "关闭后迟到的连接绝不能新建会话日志或 reader"

    def test_stale_generation_callbacks_cannot_break_reconnected_session(self, qapp, isolated_panels):
        make, _ = isolated_panels
        p = make()
        c1 = _FakeSSHClient()
        p._on_connected(c1)
        assert _wait(qapp, lambda: p._shell_session is not None)
        old_gen = p._conn_seq
        old_session = p._shell_session
        old_channel = c1.channel

        # 手动触发重连路径（绕过按钮闸门，模拟断线重连）
        p._reconnecting = False
        p._cleanup_dead_connection()
        assert old_session._stop_event.is_set()

        c2 = _FakeSSHClient()
        p._on_connected(c2)
        assert _wait(qapp, lambda: p._channel is not None and p._channel is not old_channel)
        assert p._disconnected is False and p.is_connected is True
        path_before = p._session_path

        # 投递旧代次的输出唤醒与断线事件：必须被代次检查直接丢弃
        p._drain_shell_output(old_gen)
        p._on_shell_closed(old_gen, 'eof')
        _pump(qapp, 30)
        assert p._disconnected is False
        assert p._session_path == path_before
        assert '[连接已断开]' not in ''.join(p._terminal.screen_text())

    def test_health_indicator_disconnect_priority_and_hidden_tick_skip(self, qapp, isolated_panels, monkeypatch):
        make, _ = isolated_panels
        p = make()
        # TCP transport 还活着，但 shell 已断开：状态灯必须是红而不是绿
        p._client = _FakeSSHClient()
        p._channel = _FakePtyChannel()
        p._disconnected = True
        p._update_conn_health()
        assert p._lbl_health.toolTip() == '连接状态: 连接已断开'
        from core.design_tokens import text_color
        from qfluentwidgets import isDarkTheme
        p._lbl_health.ensurePolished()
        assert p._lbl_health.palette().windowText().color().name() == text_color("danger", isDarkTheme())

        # 隐藏页签的 5s 定时 tick 跳过刷新，可见时才执行
        # 注意：不要对 QObject 实例做 monkeypatch.setattr（实例属性 delattr 会损坏
        # shiboken 包装字典，GC 析构时 C++ 段错误），统一 patch 到类方法上按实例过滤。
        calls = []

        def _spy(self_):
            if self_ is p:
                calls.append(1)

        monkeypatch.setattr(st.SSHTerminalPanel, '_update_conn_health', _spy)
        p.hide()
        p._on_health_tick()
        assert calls == []
        p.show()  # showEvent 自己会调用一次健康刷新（走上面类方法的 spy）
        calls.clear()
        p._on_health_tick()
        assert calls == [1]


# ═══════════════════════ 4. 全局会话窗口统一与双向跳转 ═════════════════════


def _make_real_manager(monkeypatch, store):
    monkeypatch.setattr(fr.RemoteSessionManager, '_load_registry', lambda self: None)
    monkeypatch.setattr(fr.RemoteSessionManager, '_pick_admin_port', staticmethod(lambda: 17999))
    monkeypatch.setattr(fr, '_load_settings', lambda: dict(store))
    # RemoteSessionManager 是 QObject：不可 monkeypatch 实例属性（会破坏 shiboken
    # 包装字典，GC 时触发 0xc0000374 堆损坏），统一 patch 到类方法上。
    monkeypatch.setattr(fr.RemoteSessionManager, '_stop_frpc', lambda self: None)
    mgr = fr.RemoteSessionManager()
    mgr.set_session_ui(SessionUi())
    return mgr


class _MixinHost:
    """最小 RemoteMixin 宿主（普通 Python 类支持弱引用，供 PySide6 bound-method 连接）。"""

    def __init__(self, mgr, store):
        self._session_mgr = mgr
        self._remote_session_window = None
        self._logs = []
        self._store = store
        self._load_settings = lambda: dict(store)
        self._save_settings = lambda patch: store.update(patch)
        self._append_log = self._logs.append
        self._show_info_bar = lambda *a, **k: None
        for name in ('_ensure_session_window', '_on_session_window_destroyed',
                     '_session_mgr_or_default', '_save_remote_sessions',
                     '_extract_session_info', '_do_restore_sessions',
                     '_on_ssh_terminal_btn_clicked', '_on_sftp_btn_clicked'):
            setattr(self, name, getattr(RemoteMixin, name).__get__(self))


class TestUnifiedSessionWindow:
    def test_mixin_and_manager_share_single_window_and_cross_jumps(
            self, qapp, tmp_path, monkeypatch):
        store = {'videos_dir': str(tmp_path), 'sftp_default_remote_path': '/home',
                 'ssh_user': 'u', 'ssh_pass': 'p'}
        monkeypatch.setattr(app_settings, 'get_merged', lambda: dict(store))
        monkeypatch.setattr(app_settings, 'get', lambda k, d=None: store.get(k, d))
        monkeypatch.setattr(app_settings, 'set', lambda k, v: store.__setitem__(k, v))
        monkeypatch.setattr(st, 'get_app_dir', lambda: str(tmp_path))
        monkeypatch.setattr(sw, 'get_app_dir', lambda: str(tmp_path), raising=False)
        monkeypatch.setattr(st.SSHTerminalPanel, '_connect_ssh', lambda self: None)
        monkeypatch.setattr(sw.SFTPPanel, '_connect_and_list', lambda self: None)
        monkeypatch.setattr(sw, '_cleanup_sftp_temp', lambda: None)

        mgr = _make_real_manager(monkeypatch, store)
        host = _MixinHost(mgr, store)
        try:
            w1 = RemoteMixin._ensure_session_window(host)
            w2 = mgr.ensure_session_window()
            assert w1 is w2, "RemoteMixin 与会话中心必须共用同一个会话窗口"
            assert host._remote_session_window is w2

            # 从会话中心直接开面板（_do_open / open_panel_session）也进同一个窗口
            ssh_panel = mgr.open_panel_session(
                'ssh', '127.0.0.1', 23333, 'u', 'p', server_name='T1（snk_1）')
            assert ssh_panel is not None
            assert mgr.sessions_on_port(23333) == [ssh_panel]

            # 终端 → SFTP 反向跳转（此前经 _do_open 打开的终端没接 open_sftp_here）
            ssh_panel.open_sftp_here.emit('/var/log')
            qapp.processEvents()
            panels = mgr.sessions_on_port(23333)
            assert len(panels) == 2
            sftp_panels = [p for p in panels if isinstance(p, sw.SFTPPanel)]
            assert len(sftp_panels) == 1
            sp = sftp_panels[0]
            assert sp._remote_path == '/var/log'

            # SFTP → 终端正向跳转（同目标未按 Ctrl 默认聚焦已有标签，不另建重复标签）
            sp.open_terminal_here.emit('/etc')
            qapp.processEvents()
            assert len(mgr.sessions_on_port(23333)) == 2

            # 按 Ctrl 强制新建 → 开出第二个 SSH 标签，起始目录为 /etc
            monkeypatch.setattr(QApplication, 'queryKeyboardModifiers',
                                staticmethod(lambda: Qt.KeyboardModifier.ControlModifier))
            sp.open_terminal_here.emit('/opt/tools')
            qapp.processEvents()
            panels_now = mgr.sessions_on_port(23333)
            ssh_list = [p for p in panels_now if isinstance(p, st.SSHTerminalPanel)]
            assert len(ssh_list) == 2
            assert any(p._start_dir == '/opt/tools' for p in ssh_list)
            monkeypatch.setattr(QApplication, 'queryKeyboardModifiers',
                                staticmethod(lambda: Qt.KeyboardModifier.NoModifier))

            # 会话存档读取统一窗口的面板（含 manager 入口创建的会话）
            host._save_remote_sessions()
            saved = store.get('remote_sessions')
            assert isinstance(saved, list) and len(saved) == len(panels_now)
            kinds = {s['type'] for s in saved}
            assert 'ssh' in kinds and 'sftp' in kinds

            # 同地址、同端口、同别名的直连不能复用隧道面板，跨面板和恢复后也保留来源。
            direct = mgr.open_panel_session(
                'ssh', '127.0.0.1', 23333, 'u', 'p', server_name='T1（snk_1）', direct=True)
            assert direct in w2._panels
            direct.open_sftp_here.emit('/var/log')
            qapp.processEvents()
            assert mgr.sessions_on_port(23333) == panels_now
            host._save_remote_sessions()
            direct_records = [s for s in store['remote_sessions'] if s['direct']]
            assert {s['type'] for s in direct_records} == {'ssh', 'sftp'}
            for p in list(w2._panels):
                if p._frp_direct:
                    w2.remove_session(p)
            # 测试不排入真实的五秒体检回调，避免它在夹具退出后访问已关闭的面板。
            with monkeypatch.context() as patch:
                from PySide6.QtCore import QTimer
                patch.setattr(QTimer, 'singleShot', lambda *args: None)
                host._do_restore_sessions(direct_records, 'p')
            assert sum(p._frp_direct for p in w2._panels) == 2
            assert mgr.sessions_on_port(23333) == panels_now
        finally:
            mgr.shutdown()
            _pump(qapp, 50)
            # 显式拆开假宿主与已销毁窗口包装器的循环引用：_MixinHost 的 bound-method
            # 挂在 host.__dict__ 与 win.destroyed 信号上，关窗 C++ 析构后若不手工断开，
            # 后续 gc.collect() 会以不确定顺序析构悬空 QWidget 包装器触发 0xc0000374
            host._hooked_session_win = None
            host._remote_session_window = None
            host._session_mgr = None
            del w1, w2

    def test_resolve_sftp_local_dir_rules(self, tmp_path):
        vdir = str(tmp_path)
        assert fr.resolve_sftp_local_dir('116-01（snk_1）', vdir) == os.path.join(vdir, '116-01')
        assert fr.resolve_sftp_local_dir('116-02(snk_2)', vdir) == os.path.join(vdir, '116-02')
        assert fr.resolve_sftp_local_dir('plain', vdir) == os.path.join(vdir, 'plain')
        assert fr.resolve_sftp_local_dir('116-01（snk_1）', '') is None
        assert fr.resolve_sftp_local_dir('116-01（snk_1）',
                                         str(tmp_path / 'not_exist_dir')) is None
