"""离线验证诊断日志、异常退出补记与面板交互。"""

import logging
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QProcess, Qt, QtMsgType
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core import app_paths
from core.conn_logger import ConnLogger, conn_logger, qt_message_handler
from core.diagnostic_logs import (LOG_NAME, DiagnosticReader, aggregate_stats, load_all_records,
                                  log_signature, parse_log_text)
from core.log_setup import APP_LOG_NAME, redact_log_text
from database import backend
from windows.remote_session import conn_diag_panel as panel


@pytest.fixture
def logs(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, 'is_mysql_test_mode', lambda: False)
    monkeypatch.setattr(app_paths, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(panel, 'get_app_dir', lambda: str(tmp_path))
    local = ConnLogger()
    monkeypatch.setattr(conn_logger, '_write', local._write)
    directory = tmp_path / 'logs'
    directory.mkdir()
    yield directory
    if local._file:
        local._file.close()


def test_merge_archives_and_multiline_exception(logs):
    (logs / (LOG_NAME + '.1')).write_text(
        '2026-12-01 08:00:01.110 | ERROR | [SSH] ::1:22 user=test | TimeoutError | 连接最终失败\n'
        '    timeout\n', encoding='utf-8')
    (logs / (APP_LOG_NAME + '.3')).write_text(
        '2026-12-01 08:00:00,211 | WARNING | system | 旧警告\n'
        '2026-12-01 08:00:02,757 | ERROR | camera | 读取失败 | 设备\n'
        'Traceback (most recent call last):\nValueError: token=private\n', encoding='utf-8')
    (logs / APP_LOG_NAME).write_text(
        '2026-12-01 08:00:02,757 | CRITICAL | worker | 错误\n', encoding='utf-8')
    (logs / LOG_NAME).write_bytes(b'2026-12-01 08:00:03.000 | QT-FATAL | [QT] | \xff\n')
    (logs / 'other.log').write_text('2026-12-01 08:00:05,000 | ERROR | APP | outside')
    rows = load_all_records(logs)
    assert [r['op'] for r in rows] == ['system', 'SSH', 'camera', 'worker', 'QT']
    assert [r['seq'] for r in rows] == list(range(5))
    assert [r['fail'] for r in rows] == [False, True, True, True, True]
    assert rows[1]['host'] == '::1' and rows[1]['user'] == 'test'
    assert rows[2]['msg'] == '读取失败 | 设备'
    assert rows[2]['etype'] == 'ValueError'
    assert rows[2]['detail'][-1] == 'ValueError: token=***'
    assert rows[2]['source'] == APP_LOG_NAME + '.3'


def test_outcomes_exclude_attempts_and_retries_but_errors_keep_all_sources():
    rows = parse_log_text('\n'.join('2026-12-01 08:20:00.201 | ' + line for line in (
        'INFO | [SSH] demo:22 | 尝试连接',
        'ERROR | [SSH] demo:22 | TimeoutError | 连接失败，将重试',
        'ERROR | [SSH] demo:22 | AuthError | 连接最终失败 (已尝试2次)',
        'INFO | [SSH] demo:22 | 连接验证成功',
        'ERROR | [SFTP] demo:22 | ConnectionLost | 连接异常断开',
        'FATAL | [THREAD] | TypeError | 未捕获异常',
        'QT-CRITICAL | [QT] | 窗口错误',
    )), LOG_NAME)
    stats = aggregate_stats(rows)
    host, = stats['hosts']
    assert (host['total'], host['fail'], host['ok'], host['rate']) == (2, 1, 1, 0.5)
    assert stats['retries'] == [('demo', 1)]
    assert dict(stats['etypes']) == dict(TimeoutError=1, AuthError=1, ConnectionLost=1, TypeError=1, QT=1)


def test_unreadable_archive_keeps_other_records(logs):
    (logs / (LOG_NAME + '.2')).mkdir()
    conn_logger.info('SSH', '连接成功')
    rows = load_all_records(logs)
    assert {r['op'] for r in rows} == {'LOG', 'SSH'}
    assert any(r['fail'] and r['source'].endswith('.2') for r in rows)


def test_incremental_refresh_and_rotation_keep_old_selection_stable(logs, monkeypatch):
    old = logs / (LOG_NAME + '.1')
    old.write_text('2026-12-01 08:00:02.000 | ERROR | [SSH] | previous\n')
    reader = DiagnosticReader(logs)
    first = reader.read(log_signature(logs))
    assert first[0]['seq'] == 0
    read = Path.read_text
    opened = []

    def read_text(path, *args, **kwargs):
        opened.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read_text)
    (logs / APP_LOG_NAME).write_text('2026-12-01 08:00:01,000 | ERROR | app | earlier\n')
    second = reader.read(log_signature(logs))
    assert old not in opened
    assert second[1]['seq'] == 1 and first[0]['seq'] == 0
    old.rename(logs / (LOG_NAME + '.2'))
    old.write_text('2026-12-01 08:00:03.000 | INFO | [SSH] | replacement\n')
    third = reader.read(log_signature(logs))
    assert [r['msg'] for r in third] == ['earlier', 'previous', 'replacement']
    assert [r['source'] for r in third] == [APP_LOG_NAME, LOG_NAME + '.2', LOG_NAME + '.1']


def test_redaction():
    for value in [
            "ssh_pass='private with spaces'", 'ssh://demo:private@host:22',
            'Authorization: Bearer private', '{"api_key": "private"}',
            'https://host/path?token=private&next=1', 'auth.token = "private"',
        ]:
        assert 'private' not in redact_log_text(value)


def test_empty_secret_never_consumes_next_record():
    rows = parse_log_text(
        '2026-12-01 08:00:00,211 | WARNING | worker | password=\n'
        '2026-12-01 08:00:00,212 | ERROR | worker | next\n', APP_LOG_NAME)
    assert [r['msg'] for r in rows] == ['password=', 'next']


def test_qt_and_python_error_details(logs):
    qt_message_handler(QtMsgType.QtCriticalMsg, None, 'QThread failed')
    try:
        raise RuntimeError('password=private')
    except RuntimeError as exc:
        conn_logger.exception('SSH', '创建失败', exc)
    rows = load_all_records(logs)
    assert [r['level'] for r in rows] == ['QT-CRITICAL', 'ERROR']
    assert 'Traceback' in rows[-1]['detail'][0]
    assert 'private' not in (logs / LOG_NAME).read_text('utf-8')


def _child(directory, script):
    # 在独立解释器里测试异常钩子和强制退出，不覆盖 pytest 的钩子。
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    return subprocess.run([sys.executable, '-c', '''
import os, faulthandler, threading
from core import app_paths, runtime_diagnostics as diag
app_paths.get_app_dir = os.getcwd
diag.install_runtime_diagnostics()
assert diag._run_file is not None
''' + script], cwd=directory, env=env, timeout=6, capture_output=True)


def test_process_death_recovers_once_and_skips_live_instances(logs):
    result = _child(logs.parent, '''
from pathlib import Path
diag._recover(Path("logs"))
assert not Path("logs/autowork_conn.log").exists()
faulthandler.dump_traceback(file=diag._run_file)
os._exit(37)
''')
    assert result.returncode == 37, result.stderr
    for _ in range(2):
        result = _child(logs.parent, '')
        assert result.returncode == 0, result.stderr
    row, = load_all_records(logs)
    assert row['etype'] == 'AbnormalExit' and row['fail']
    assert 'PID' in row['msg'] and '<module>' in '\n'.join(row['detail'])
    assert not list(logs.glob('*.pending'))


def test_forced_exit_without_trace_and_normal_cleanup(logs):
    assert _child(logs.parent, 'os._exit(20)').returncode == 20
    assert _child(logs.parent, 'diag.finish_run()').returncode == 0
    row, = load_all_records(logs)
    assert '原因未知' in row['detail'][0]
    assert not list(logs.glob('*.pending'))


def test_exception_hooks_do_not_swallow_python_errors(logs):
    child = _child(logs.parent, '''
class Callback:
    def __del__(self):
        raise ValueError("callback-error")
Callback()
def job():
    raise OSError("worker-error")
t = threading.Thread(target=job)
t.start()
t.join()
raise RuntimeError("main-error")
''')
    assert child.returncode != 0 and b'main-error' in child.stderr
    assert {r['op'] for r in load_all_records(logs)} == {'THREAD', 'MAIN', 'UNRAISABLE'}


def test_program_exit_ignores_success_and_stale_process(logs):
    from main_window.process_mixin import ProcessMixin
    proc = Mock()
    host = Mock(running_process=proc)
    host.sender.return_value = proc
    ProcessMixin._on_program_finished(host, 0, QProcess.ExitStatus.NormalExit)
    ProcessMixin._on_program_finished(host, 10, QProcess.ExitStatus.CrashExit)
    assert not load_all_records(logs)
    host.running_process = proc
    ProcessMixin._on_program_finished(host, 13, QProcess.ExitStatus.CrashExit)
    row, = load_all_records(logs)
    assert row['etype'] == 'ProcessExit' and '13' in row['msg']


def test_remote_disconnects_ignore_old_callbacks_and_repeated_samples(logs):
    from core.ssh_session import SSHShellSession
    from windows.remote_session.ssh_terminal import SSHTerminalPanel
    from windows.remote_session.sftp_window import SFTPPanel
    host = Mock(_closing=False, _disconnected=False, _conn_seq=2, _health_failed=False,
                _host='test', _port=22, _username='demo')
    channel = Mock()
    channel.send.side_effect = ConnectionResetError('send interrupted')
    host._shell_session = SSHShellSession(channel)
    assert not host._shell_session._flush_tx(b'x')
    SSHTerminalPanel._on_shell_closed(host, 1, 'error')
    SSHTerminalPanel._on_shell_closed(host, 2, 'error')
    for latency in (-1, -1, 100, -1):
        SFTPPanel._on_health_check_result(host, latency)
    rows = load_all_records(logs)
    assert 'send interrupted' in rows[0]['detail'][0]
    assert [r['etype'] for r in rows] == [
        'ConnectionLost', 'HealthCheckFailed', 'HealthCheckFailed']


def test_partial_transfer_keeps_target_and_reason(logs):
    from workers.network_workers import _emit_dir_result
    worker = Mock(conn_params=('demo', 22, 'user', 'private'))
    _emit_dir_result(worker, ['a.txt: missing'], 2, '完成', '部分失败')
    row, = load_all_records(logs)
    assert row['host'] == 'demo' and row['etype'] == 'PartialTransfer'
    assert 'a.txt' in row['detail'][0] and 'private' not in str(row)
    worker.error.emit.assert_called_once()


def test_tunnel_transitions_and_frpc_exit(logs):
    from core.frp_remote import RemoteSessionManager
    manager = Mock(_shutting_down=False, _recover_watch=0, _frpc_started_at=0, _tunnel_issues=set())
    manager.active_count.return_value = 1
    manager.sender.return_value = manager._frpc_process
    for lost in (True, True, False):
        RemoteSessionManager.report_tunnel_issue(manager, 'snk_demo', lost)
    RemoteSessionManager._on_frpc_finished(manager, 9, QProcess.ExitStatus.CrashExit)
    RemoteSessionManager._on_frpc_finished(manager, 9, QProcess.ExitStatus.CrashExit)
    rows = load_all_records(logs)
    assert [r['etype'] for r in rows] == ['TunnelLost', '', 'ProcessExit']
    assert '退出码 9' in rows[-1]['msg']
    manager._schedule_recover.assert_called_once()


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def test_error_bar_is_in_application_log(logs, qapp, caplog, monkeypatch):
    from core.utils import show_info_bar
    import qfluentwidgets
    monkeypatch.setattr(qfluentwidgets, 'InfoBar', Mock())
    with caplog.at_level(logging.ERROR):
        show_info_bar('现场错误', 'error', title='查询失败')
        show_info_bar('普通通知', 'info')
    assert '现场错误' in caplog.text and '普通通知' not in caplog.text


def test_panel_refresh_copy_filter_sort_and_page(logs, qapp):
    for i in range(105):
        conn_logger.error('SSH', f'连接最终失败 {i:03}', host='demo', port=22, detail=f'stack-{i}')
    window = panel.ConnDiagPanel()
    body = window._body
    table = body._table
    try:
        assert table.rowCount() == 100 and body._next.isEnabled()
        assert body._current()['msg'].endswith('104')
        table.setColumnWidth(0, 245)
        body._sort(3)
        body._next.click()
        assert table.rowCount() == 5 and table.columnWidth(0) == 245
        assert 'stack-100' in body._detail.toPlainText()

        # 原先的源码断言只能检查本地 QShortcut。共用表格改为验证实际绑定和复制内容。
        copies = [s for s in table.findChildren(QShortcut)
                  if s.key() == QKeySequence(QKeySequence.StandardKey.Copy)]
        assert len(copies) == 1
        assert copies[0].context() == Qt.ShortcutContext.WidgetWithChildrenShortcut
        copies[0].activated.emit()
        assert 'stack-100' in qapp.clipboard().text()
        body._search_edit.setText('STACK-103')
        body._apply_filter()
        assert table.rowCount() == 1 and body._page == 1
        body._search_edit.clear()
        body._kind.setCurrentIndex(3)
        assert not body._detail.toPlainText()
        conn_logger.error('APP', '异常退出', error_type='AbnormalExit')
        body._reload_if_changed()
        assert body._current()['etype'] == 'AbnormalExit'
        body._pivot.setCurrentItem('stats')
        assert body._errors.item(0, 0).text() == 'AbnormalExit'
        assert body._hosts.rowCount() == 0
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_large_log_refresh_coalesces_requests(logs, qapp):
    path = logs / APP_LOG_NAME
    path.write_text('2026-12-01 08:00:00,200 | ERROR | test | sample\n' * 3000)
    body = panel.ConnDiagWidget()
    try:
        path.write_text('2026-12-01 08:00:00,201 | WARNING | test | replacement\n')
        body.reload()
        for _ in range(200):
            if not body._reading:
                break
            QTest.qWait(10)
        assert not body._reading
        assert body._current()['msg'] == 'replacement'
        body._sw_fail.setChecked(True)
        assert not body._filtered
        body._kind.setCurrentIndex(4)
        assert body._current()['level'] == 'WARNING'
    finally:
        body.deleteLater()
        qapp.processEvents()
