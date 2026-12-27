# -*- coding: utf-8 -*-
"""远程会话右键菜单、SFTP/SSH worker 存活保护与连接提示 InfoBar 回归单测。

全部离线：不访问真实网络、不写真实 config/ 与 database/；配置读写走内存字典，
会话日志目录落在 tmp_path。monkeypatch 只作用于类或模块函数，不对 QObject 实例
做 setattr/delattr（避免破坏 shiboken 实例字典导致 GC 阶段崩溃）。
"""
import gc
import logging
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QThread, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication, QMenu

from core import app_settings
from core import utils as core_utils
from core.utils import (
    install_paramiko_console_filter, qobject_alive, qthread_running,
    _ParamikoQuietBannerHandler,
)
from windows.remote_session.ansi_terminal import ANSITerminalWidget
from windows.remote_session import ssh_terminal as st
from windows.remote_session import sftp_window as sw
from workers.network_workers import SSHConnectWorker


_qapp = None


@pytest.fixture(scope="module")
def qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(["test_remote_lifecycle_guards"])
    return _qapp


def _pump(qapp, ms=30):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)


def _flush_deferred(qapp):
    """冲刷 Qt DeferredDelete 事件，让 deleteLater 的 C++ 对象真正析构。"""
    from PySide6.QtCore import QCoreApplication
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()


def _make_dead_qthread(qapp):
    """造出一个 C++ 已析构、但 Python 包装器还在的死引用（复现线上 RuntimeError）。"""
    t = QThread()
    t.deleteLater()
    _flush_deferred(qapp)
    # 自检：直接碰 .isRunning() 必须确实会抛 RuntimeError，否则本测试前提不成立
    with pytest.raises(RuntimeError):
        t.isRunning()
    return t


# ═══════════════════════════ 1. 右键 QPoint 兼容 ═══════════════════════════


class TestContextMenuPosition:
    def test_qcontext_menu_event_qpoint_pos_does_not_raise(self, qapp, monkeypatch):
        w = ANSITerminalWidget()
        w.resize(1000, 700)
        w.set_grid_size(80, 24)
        w.set_input_enabled(True)
        w.write_output("doc: https://example.com/a?x=1, end\r\nroot@srv$ ")
        w._render()
        opened = []
        monkeypatch.setattr(ANSITerminalWidget, '_open_url',
                            staticmethod(lambda u: opened.append(u)))

        exec_calls = []
        import windows.remote_session.ansi_terminal as am

        # shiboken 在实例上缓存原生 exec 方法，直接改 QMenu.exec 类属性拦截不到；
        # 换模块级 QMenu 符号为子类（实例方法重写一定走 Python），避免 offscreen 弹出真模态窗卡死
        class _RecordingMenu(QMenu):
            def exec(self, *args):
                exec_calls.append([a.text() for a in self.actions()])
                return 0

        monkeypatch.setattr(am, 'QMenu', _RecordingMenu)
        try:
            # 点在第一个 URL 上（第 6 列起），走 QContextMenuEvent.pos()（QPoint）路径
            pos = QPoint(80, 8)
            ev = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, pos, Qt.NoModifier)
            w.contextMenuEvent(ev)  # 修复前这里抛 AttributeError: QPoint has no toPoint

            assert len(exec_calls) == 1, "右键菜单没有正常弹出"
            labels = exec_calls[0]
            assert '打开链接' in labels, f"点在 URL 上应出现打开链接项: {labels}"
            assert '复制' in labels and '查找' in labels and '配色方案' in labels

            # 点在空白普通字符位置：不弹 URL 项但菜单正常弹
            exec_calls.clear()
            ev2 = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, QPoint(2, 120),
                                    QPoint(2, 120), Qt.NoModifier)
            w.contextMenuEvent(ev2)
            assert len(exec_calls) == 1 and '打开链接' not in exec_calls[0]
        finally:
            w.close()
            w.deleteLater()
            qapp.processEvents()


# ═══════════════════════ 2. 死 C++ 线程包装器防护 ═══════════════════════════


class TestQThreadLivenessHelpers:
    def test_qthread_running_on_deleted_cpp_returns_false(self, qapp):
        dead = _make_dead_qthread(qapp)
        assert qobject_alive(dead) is False
        assert qthread_running(dead) is False

        live = QThread()  # 未启动但 C++ 活着：不应抛异常且返回 False
        assert qobject_alive(live) is True
        assert qthread_running(live) is False
        live.deleteLater()
        _flush_deferred(qapp)

        # 纯 Python 测试替身兼容
        assert qthread_running(SimpleNamespace(isRunning=lambda: True)) is True


@pytest.fixture
def isolated_remote_panels(qapp, tmp_path, monkeypatch):
    store = {}
    monkeypatch.setattr(app_settings, 'get_merged', lambda: dict(store))
    monkeypatch.setattr(app_settings, 'get', lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(app_settings, 'set', lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(st, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(st.SSHTerminalPanel, '_connect_ssh', lambda self: None)
    monkeypatch.setattr(sw.SFTPPanel, '_connect_and_list', lambda self: None)
    monkeypatch.setattr(sw, '_cleanup_sftp_temp', lambda: None, raising=False)

    made = []

    def make_ssh():
        p = st.SSHTerminalPanel('203.0.113.5', 22, 'u', 'pw')
        made.append(p)
        return p

    def make_sftp():
        p = sw.SFTPPanel('203.0.113.5', 22, 'u', 'pw',
                         default_local_path=str(tmp_path / 'local'))
        made.append(p)
        return p

    yield make_ssh, make_sftp
    for p in made:
        try:
            p.shutdown()
            p.close()
            p.deleteLater()
        except Exception:
            pass
    _pump(qapp, 50)


class _FakeSessionChannel:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class _FakeHealthTransport:
    def is_active(self):
        return True

    def open_session(self, timeout=10):
        return _FakeSessionChannel()


class TestSFTPLifecycleGuards:
    def test_health_worker_already_deleted_does_not_raise_and_clears_ref(
            self, qapp, isolated_remote_panels):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        p._transport = _FakeHealthTransport()

        # 场景 A：手工把 C++ 已删除的旧 QThread 塞进属性（模拟 deleteLater 先于切标签）
        dead = _make_dead_qthread(qapp)
        p._health_worker = dead
        p._check_connection_health()  # 修复前这里抛 Internal C++ object already deleted
        assert p._health_worker is not dead

        # 等本轮新起的健康检测跑完 → finished 回调应把 _health_worker 真正置空
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and p._health_worker is not None:
            qapp.processEvents()
            time.sleep(0.01)
        assert p._health_worker is None, "健康检测结束后引用未置空，下轮仍会面对死包装器"

        # 场景 B：连续切页 showEvent 反复触发健康检查也不报错
        for _ in range(5):
            p._check_connection_health()
            qapp.processEvents()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and p._health_worker is not None:
            qapp.processEvents()
            time.sleep(0.01)

    def test_other_sftp_worker_cleanup_survives_dead_wrappers(
            self, qapp, isolated_remote_panels):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        p._connect_worker = _make_dead_qthread(qapp)
        p._list_worker = _make_dead_qthread(qapp)
        p._transfer_workers[999] = {'worker': _make_dead_qthread(qapp), 'state': None}

        # busy_state / 清理函数都不该碰死对象抛 RuntimeError
        p.busy_state()
        p._cleanup_connect_worker()
        p._cleanup_list_worker()
        p._safe_delete_transfer_worker(999)
        assert p._connect_worker is None and p._list_worker is None
        assert 999 not in p._transfer_workers


class TestSSHLifecycleGuards:
    @staticmethod
    def _make_dead_worker_thread(qapp):
        from PySide6.QtCore import Signal

        class _WorkerLikeThread(QThread):
            connected = Signal(object)
            error = Signal(str)
            opened = Signal(object)

        t = _WorkerLikeThread()
        t.deleteLater()
        _flush_deferred(qapp)
        assert qthread_running(t) is False
        return t

    def test_ssh_cleanup_survives_dead_wrappers(self, qapp, isolated_remote_panels):
        make_ssh, _ = isolated_remote_panels
        p = make_ssh()
        p._connect_worker = self._make_dead_worker_thread(qapp)
        p._shell_worker = self._make_dead_worker_thread(qapp)
        p._forensic_worker = self._make_dead_worker_thread(qapp)

        p._cleanup_connect_worker()
        p._cleanup_shell_worker()
        assert p.busy_state() == (False, '')


# ═══════════════════════ 3. InfoBar 按 key 复用不刷屏 ═══════════════════════


class TestConnectionErrorInfoBar:
    def test_ssh_and_sftp_connect_errors_use_stable_info_bar_keys(
            self, isolated_remote_panels, monkeypatch):
        make_ssh, make_sftp = isolated_remote_panels
        p_ssh = make_ssh()
        p_sftp = make_sftp()

        ssh_bars, sftp_bars = [], []
        monkeypatch.setattr(st, 'show_info_bar',
                            lambda msg, kind='info', **kw: ssh_bars.append((msg, kind, kw)) or None)
        monkeypatch.setattr(sw, 'show_info_bar',
                            lambda msg, kind='info', **kw: sftp_bars.append((msg, kind, kw)) or None)

        p_ssh._on_connect_error('Error reading SSH protocol banner')
        p_ssh._on_connect_error('网络超时')
        assert len(ssh_bars) == 2
        assert all(kw.get('key') and kw['key'] == ssh_bars[0][2]['key'] for _, _, kw in ssh_bars)
        assert all(kind == 'error' for _, kind, _ in ssh_bars)

        p_sftp._on_sftp_connect_error('Connection refused')
        p_sftp._on_sftp_connect_error('Connection refused')
        assert len(sftp_bars) == 2
        assert sftp_bars[0][2]['key'] != ssh_bars[0][2]['key'], "不同面板不能共用 key 互相覆盖提示"

    def test_real_show_info_bar_key_reuses_same_widget(self, qapp, tmp_path):
        key = 'ut_guard_same_key_once'
        core_utils._keyed_bars.pop(key, None)
        parent = QApplication.activeWindow()
        try:
            b1 = core_utils.show_info_bar('第一次原因', 'error', title='连接失败',
                                          duration=600, key=key, parent=parent)
            b2 = core_utils.show_info_bar('第二次原因', 'error', title='连接失败',
                                          duration=600, key=key, parent=parent)
            assert b1 is b2, "相同 key 的 InfoBar 必须复用同一实例而不是叠两条"
            assert b1.contentLabel.text() == '第二次原因'
        finally:
            for k in (key,):
                b = core_utils._keyed_bars.pop(k, None)
                if b is not None:
                    try:
                        b.close()
                        b.deleteLater()
                    except Exception:
                        pass
            qapp.processEvents()

    def test_health_result_failure_does_not_pop_infobar(self, qapp, isolated_remote_panels, monkeypatch):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        popped = []
        monkeypatch.setattr(sw, 'show_info_bar', lambda *a, **k: popped.append(1))
        p._on_health_check_result(-1)  # 健康采样失败只把指示灯置红，不弹窗
        assert popped == []
        assert '连接异常' in p._lbl_health.toolTip()


# ═══════════════════════ 4. paramiko 日志与 abort 关闭 ══════════════════════


class TestParamikoBannerNoiseAndAbort:
    @staticmethod
    def _rec(msg, level=logging.ERROR):
        return logging.LogRecord('paramiko.transport', level, __file__, 1, msg, (), None)

    def test_banner_handler_suppresses_whole_trace_but_keeps_other_logs(self, capsys):
        h = _ParamikoQuietBannerHandler()
        # 复刻 paramiko _log 拆行发出的 traceback
        lines = [
            'Exception (client): Error reading SSH protocol banner[WinError 10038] 在一个非套接字上尝试了一个操作。',
            'Traceback (most recent call last):',
            '  File "C:\\paramiko\\transport.py", line 2227, in _check_banner',
            '    buf = self.packetizer.readline(timeout)',
            'OSError: [WinError 10038] 在一个非套接字上尝试了一个操作',
        ]
        for ln in lines:
            h.handle(self._rec(ln))
        capsys.readouterr()  # 清掉上面读取点之前的捕获

        # 重新严格验证：先 feed 再读 stderr
        for ln in lines:
            h.handle(self._rec(ln))
        err = capsys.readouterr().err
        assert err == '', f"banner 异常堆栈应被吞掉，实际输出: {err!r}"

        # 非 banner 的其它错误照常输出到 stderr
        h.handle(self._rec('Authentication failed: bad username'))
        err = capsys.readouterr().err
        assert 'Authentication failed: bad username' in err

    def test_install_paramiko_console_filter_is_idempotent_and_restorable(self):
        logger = logging.getLogger('paramiko.transport')
        old_handlers = list(logger.handlers)
        old_prop = logger.propagate
        try:
            logger.handlers = [h for h in logger.handlers
                               if not isinstance(h, _ParamikoQuietBannerHandler)]
            assert install_paramiko_console_filter() is True
            assert install_paramiko_console_filter() is False
            n = sum(1 for h in logger.handlers if isinstance(h, _ParamikoQuietBannerHandler))
            assert n == 1 and logger.propagate is False
        finally:
            logger.handlers = old_handlers
            logger.propagate = old_prop

    def test_abort_uses_transport_close_and_falls_back_to_socket(self):
        class _Sock:
            def __init__(self):
                self.closed = 0

            def close(self):
                self.closed += 1

        class _Tr:
            def __init__(self, fail_close=False):
                self.sock = _Sock()
                self.closed = 0
                self.fail_close = fail_close

            def close(self):
                self.closed += 1
                if self.fail_close:
                    raise RuntimeError('transport close error')

        # 正常 transport.close：不应再碰裸 sock.close
        w1 = SSHConnectWorker('127.0.0.1', 22, 'u', 'p')
        t1 = _Tr()
        w1._transport = t1
        w1.abort()
        assert t1.closed == 1 and t1.sock.closed == 0

        # transport.close 抛异常：回退 sock.close
        w2 = SSHConnectWorker('127.0.0.1', 22, 'u', 'p')
        t2 = _Tr(fail_close=True)
        w2._transport = t2
        w2.abort()
        assert t2.closed == 1 and t2.sock.closed == 1

        # 已移交所有权的成功连接：abort 不得关闭它
        w3 = SSHConnectWorker('127.0.0.1', 22, 'u', 'p')
        t3 = _Tr()
        w3._transport = t3
        w3._succeeded = True
        w3.abort()
        assert t3.closed == 0 and t3.sock.closed == 0

        del w1, w2, w3
        gc.collect()


# ═══════════════════ 5. SFTP 手动重连与断线入口 ═══════════════════


class TestSFTPManualReconnect:
    def test_worker_max_retries_param_controls_attempts(self, monkeypatch):
        import paramiko
        import workers.network_workers as nw

        # 绝不写真实 logs/：把 worker 模块里的日志对象换成内存空实现
        fake_log = SimpleNamespace(info=lambda *a, **k: None,
                                   error=lambda *a, **k: None,
                                   exception=lambda *a, **k: None)
        monkeypatch.setattr(nw, 'conn_logger', fake_log)
        attempts = []

        def fail_connect(self):
            attempts.append(time.monotonic())
            raise paramiko.SSHException('Error reading SSH protocol banner')

        monkeypatch.setattr(nw.SFTPConnectWorker, '_do_connect', fail_connect)
        monkeypatch.setattr(nw, 'RETRY_DELAY', 0)  # 退避置 0 保证测试毫秒级完成

        # 手动单次：只尝试 1 次，文案不带「已重试N次」
        w1 = nw.SFTPConnectWorker('127.0.0.1', 22, 'u', 'p', max_retries=1)
        errs = []
        w1.error.connect(errs.append)
        w1.run()
        assert len(attempts) == 1 and len(errs) == 1 and '已重试' not in errs[0]

        # 默认自动路径保持原全局 RETRY_MAX（默认 5 次）不变
        attempts.clear()
        errs.clear()
        w_default = nw.SFTPConnectWorker('127.0.0.1', 22, 'u', 'p')
        w_default.error.connect(errs.append)
        w_default.run()
        assert w_default._max_retries == core_utils.RETRY_MAX
        assert len(attempts) == core_utils.RETRY_MAX
        assert len(errs) == 1 and f'已重试{core_utils.RETRY_MAX}次' in errs[0]

        for w in (w1, w_default):
            w.deleteLater()

    def test_health_tick_on_drop_shows_reconnect_bar_but_not_before_first_connect(
            self, qapp, isolated_remote_panels):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        # 开标签 100ms 延迟内还没发起首次连接：不应误弹「连接已断开」
        p._transport = None
        p._ever_connect_started = False
        p._check_connection_health()
        assert p._reconnect_bar.isHidden() is True

        # 连接后掉线：自动亮出重连条并复位按钮可点
        class _DeadTransport:
            def is_active(self):
                return False

            def close(self):
                pass

        p._ever_connect_started = True
        p._transport = _DeadTransport()
        p._reconnect_btn.setEnabled(False)
        p._reconnect_btn.setText('重连中...')
        p._check_connection_health()
        assert p._reconnect_bar.isHidden() is False
        assert p._reconnect_btn.isEnabled() is True
        assert p._reconnect_btn.text() == '重新连接'
        assert '断开' in p._lbl_status.text()

        # 已有连接 worker 正在跑时：健康轮询不得把「重连中...」改回可点
        class _SlowThread(QThread):
            def run(self):
                self.msleep(300)

        slow = _SlowThread()
        slow.start()
        p._connect_worker = slow
        p._reconnect_btn.setEnabled(False)
        p._reconnect_btn.setText('重连中...')
        p._check_connection_health()
        assert p._reconnect_btn.isEnabled() is False
        assert p._reconnect_btn.text() == '重连中...'
        slow.wait(1000)
        p._connect_worker = None

    def test_health_probe_failure_shows_reconnect_bar_without_infobar(
            self, isolated_remote_panels, monkeypatch):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        popped = []
        monkeypatch.setattr(sw, 'show_info_bar', lambda *a, **k: popped.append(1))
        p._on_health_check_result(-1)
        assert p._reconnect_bar.isHidden() is False
        assert '重连' in p._reconnect_label.text()
        assert popped == []

    def test_bottom_manual_reconnect_always_clickable_and_single_attempt(
            self, qapp, isolated_remote_panels, monkeypatch):
        _, make_sftp = isolated_remote_panels
        p = make_sftp()
        assert p._btn_reconnect.text() == '手动重连'
        assert p._btn_reconnect.isEnabled() is True

        # 即便顶部按钮处在禁用态（模拟后台正在自动重试 5 次），底部按钮仍一键发起单次连接
        p._reconnect_btn.setEnabled(False)
        p._reconnect_btn.setText('重连中...')

        calls = []
        monkeypatch.setattr(sw.SFTPPanel, '_connect_and_list',
                            lambda self_, *, single_attempt=False: calls.append(single_attempt))
        p._btn_reconnect.click()
        p._btn_reconnect.click()  # 连点两次也可正常触发（每次内部都会 abort 上一次再连）
        assert calls == [True, True], f"底部手动重连未传 single_attempt=True: {calls}"

        # 确认 _connect_and_list 传给 worker 的 max_retries 值
        made_workers = []

        class _FakeWorker:
            def __init__(self, *args, **kwargs):
                self.kwargs = kwargs
                self.connected = SimpleNamespace(connect=lambda fn: None)
                self.error = SimpleNamespace(connect=lambda fn: None)
                made_workers.append(self)

            def start(self):
                self.started = True

            def isRunning(self):
                return False

            def deleteLater(self):
                pass

        monkeypatch.setattr(sw, 'SFTPConnectWorker', _FakeWorker)
        monkeypatch.setattr(sw.SFTPPanel, '_list_local', lambda self_, path: None)
        # 恢复类级 _connect_and_list 原方法（上一个 monkeypatch 在本测试内覆盖了它，直接取原函数）
        real_connect = TestSFTPManualReconnect._ORIG_CONNECT_AND_LIST
        monkeypatch.setattr(sw.SFTPPanel, '_connect_and_list', real_connect)

        p._connect_and_list(single_attempt=True)
        p._connect_and_list()
        assert made_workers[0].kwargs['max_retries'] == 1 and made_workers[0].started
        assert made_workers[1].kwargs['max_retries'] is None

    _ORIG_CONNECT_AND_LIST = sw.SFTPPanel._connect_and_list

    def test_manual_reconnect_button_geometry_no_overlap(self, qapp, isolated_remote_panels):
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        _, make_sftp = isolated_remote_panels
        holder = QWidget()
        holder.resize(1100, 700)
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        # 把面板挂进固定容器显示以验证真实布局尺寸（结束先摘下再关容器，交由 fixture 统一关闭）
        p = make_sftp()
        lay.addWidget(p)
        holder.show()
        qapp.processEvents()
        try:
            b = p._btn_reconnect
            xftp = p._btn_xftp
            assert b.isVisible()
            assert b.geometry().left() >= xftp.geometry().right(), (
                f"手动重连按钮与 Xftp 重叠: btn={b.geometry()} xftp={xftp.geometry()}")
            assert b.width() >= 70 and b.height() >= 24
        finally:
            lay.removeWidget(p)
            p.setParent(None)
            holder.close()
            holder.deleteLater()
            qapp.processEvents()
