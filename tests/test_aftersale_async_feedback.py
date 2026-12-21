# -*- coding: utf-8 -*-
"""售后异步反馈离线回归：导出、导入、统计与页面反馈。

全部使用临时 SQLite、临时应用目录和 offscreen Qt，不连接生产库或真实浏览器。
"""
import os
import sqlite3
import sys
import threading
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

import core.app_paths
import core.app_settings as app_settings
import database.backend as backend
import database.table_db as table_db
import database.aftersale_db as adb
import database.aftersale_excel as ax
from database import schema
from openpyxl import Workbook, load_workbook
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


@pytest.fixture
def isolated_db(monkeypatch, tmp_path):
    """独立 SQLite + 临时应用目录；禁止 MySQL 测试模式落到生产。"""
    path = str(tmp_path / "aftersale.db")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    monkeypatch.setattr(table_db, "DB_PATH", path)
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda conn: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(app_dir))
    app_settings.invalidate_cache()
    conn = sqlite3.connect(path)
    conn.executescript(schema.to_sqlite_ddl("aftersale_records"))
    conn.executescript(schema.to_sqlite_ddl("billiard_tables"))
    conn.commit()
    conn.close()
    try:
        yield path
    finally:
        app_settings.invalidate_cache()
        table_db.close()


def _insert_records(count=4):
    today = datetime.now().strftime('%Y-%m-%d')
    for i in range(count):
        adb.insert_record({
            "occurred_at": today, "room_name": "甲球房", "table_no": "%02d" % (i + 1),
            "region": "上海", "issue_type": "硬件问题" if i < count - 1 else "其他类型",
            "problem": "问题%d" % i, "resolved": "否",
        })


def _make_excel(path, headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(list(headers))
    for row in rows:
        ws.append(row)
    wb.save(path)
    wb.close()


def _import_sample(path):
    headers = ['类型', '球房', '桌号', '地区', '问题', '发生原因', '是否解决']
    rows = [
        ['硬件问题', '甲球房', '01', '上海', '摄像头黑屏', '线路松动', ''],
        ['', '甲球房', '02', '上海', '同上', '', '是'],
        ['', '甲球房', '03', '上海', '重复内容', '', '是'],
        ['', '', '', '', '', '', ''],
        ['', '甲球房', '', '上海', '缺桌号', '', '否'],
        ['操作问题', '乙球房', '04', '', '缺地区', '', '否'],
    ]
    _make_excel(path, headers, rows)


def _wait_until(cond, timeout_ms=5000):
    loop = QEventLoop()
    timer = QTimer(loop)
    timer.setInterval(15)
    state = {'ok': False}

    def check():
        if cond():
            state['ok'] = True
            loop.quit()

    timer.timeout.connect(check)
    guard = QTimer(loop)
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    timer.start()
    guard.start(timeout_ms)
    check()
    if not state['ok']:
        loop.exec()
    timer.stop()
    guard.stop()
    QApplication.processEvents()
    return state['ok']


def test_export_reports_monotonic_progress_and_writes_full_workbook(isolated_db, tmp_path):
    _insert_records(4)
    seen = []
    target = tmp_path / "嵌套目录" / "售后汇总.xlsx"
    count = ax.export_xlsx(str(target), progress=lambda done, total: seen.append((done, total)))
    assert count == 4
    assert seen[0] == (0, 100) and seen[-1] == (100, 100)
    values = [done for done, total in seen]
    assert all(total == 100 for _done, total in seen)
    assert values == sorted(values) and len(set(values)) == len(values)
    assert target.exists()
    wb = load_workbook(target, data_only=True)
    try:
        assert {'售后记录', '硬件问题', '其他类型', '统计图表'} <= set(wb.sheetnames)
        ws = wb['售后记录']
        exported = {row[4]: row[1] for row in ws.iter_rows(min_row=2, values_only=True)}
        assert len(exported) == 4
        assert exported["问题0"] == "甲球房"
    finally:
        wb.close()
    # 导出 → 回导往返：美化后的样式/侧栏/批注不得改变表头/字段值/条数
    round_report = ax.parse_excel_rows(str(target), with_report=True)
    round_headers, round_rows = round_report.headers, round_report.rows
    assert "类型" in round_headers and "周期" in round_headers
    assert len(round_rows) == 4
    assert round_report.skipped == 0 and round_report.errors == 0
    assert {r["issue_type"] for r in round_rows} == {"硬件问题", "其他类型"}
    assert all(r["room_name"] == "甲球房" for r in round_rows)
    assert not [name for name in os.listdir(target.parent) if name.startswith('~autowork_export_')]


@pytest.mark.parametrize('cancel_at', [20, 95])
def test_export_cancel_keeps_existing_target_and_removes_temp(isolated_db, tmp_path, cancel_at):
    _insert_records(12)
    folder = tmp_path / "out"
    folder.mkdir()
    target = folder / "既有导出.xlsx"
    original = b"existing workbook bytes"
    target.write_bytes(original)
    state = {'cancel': False}
    seen = []

    def progress(done, total):
        seen.append((done, total))
        if done >= cancel_at:
            state['cancel'] = True

    result = ax.export_xlsx(str(target), progress=progress, is_cancelled=lambda: state['cancel'])
    assert result is None
    assert seen and seen[-1][0] >= cancel_at and seen[-1][0] < 100
    assert target.read_bytes() == original
    assert not [name for name in os.listdir(folder) if name.startswith('~autowork_export_')]


def test_parse_report_separates_will_write_skipped_and_errors(tmp_path):
    path = tmp_path / "导入样本.xlsx"
    _import_sample(path)
    progress = []
    result = ax.parse_excel_rows(str(path), progress=lambda d, t: progress.append((d, t)), with_report=True)
    assert result.will_write == len(result.rows) == 3
    assert result.skipped == 1
    assert result.errors == 2
    assert [row_no for row_no, _reason in result.error_rows] == [6, 7]
    assert result.error_rows[0][1] == '缺少桌号'
    assert result.error_rows[1][1] == '缺少地区'
    assert [row['problem'] for row in result.rows] == ['摄像头黑屏', '同上', '重复内容']
    assert [row['issue_type'] for row in result.rows] == ['硬件问题'] * 3
    assert result.rows[0]['resolved'] == '否' and result.rows[1]['resolved'] == '是'
    assert all(row['creator'] == 'Excel导入' and row['cycle_start'] for row in result.rows)
    assert progress[0] == (0, 6) and progress[-1] == (6, 6)
    done_values = [d for d, _t in progress]
    assert done_values == sorted(done_values)
    headers, rows = ax.parse_excel_rows(str(path))
    assert isinstance(result.headers, list) and headers == result.headers
    assert rows == result.rows


def test_parse_cancel_returns_none_between_rows(tmp_path):
    path = tmp_path / "取消解析.xlsx"
    _import_sample(path)
    state = {'cancel': False}
    seen = []

    def progress(done, total):
        seen.append((done, total))
        if done >= 1:
            state['cancel'] = True

    result = ax.parse_excel_rows(str(path), progress=progress, is_cancelled=lambda: state['cancel'], with_report=True)
    assert result is None
    assert seen and seen[-1][1] == 6


def test_import_assigns_unique_identity_and_reports_progress(isolated_db, tmp_path):
    path = tmp_path / "导入.xlsx"
    _import_sample(path)
    seen = []
    progress = lambda done, total: seen.append((done, total))
    assert ax.import_excel_rows(str(path), progress=progress) == 3
    assert seen[0] == (0, 100) and seen[-1] == (100, 100)
    values = [done for done, _total in seen]
    assert values == sorted(values)
    assert {75, 85, 100} <= set(values)
    conn = sqlite3.connect(isolated_db)
    try:
        rows = conn.execute('SELECT record_uuid, creator, issue_type, resolved, room_name, table_no, problem FROM aftersale_records ORDER BY id').fetchall()
    finally:
        conn.close()
    assert len(rows) == 3
    assert len({row[0] for row in rows}) == 3 and all(row[0] for row in rows)
    assert rows[0][1:] == ('Excel导入', '硬件问题', '否', '甲球房', '01', '摄像头黑屏')
    assert rows[1][2:6] == ('硬件问题', '是', '甲球房', '02')
    # 再导入同一文件：业务内容重复也必须各自得到新的同步身份
    assert ax.import_excel_rows(str(path)) == 3
    conn = sqlite3.connect(isolated_db)
    try:
        uuids = [row[0] for row in conn.execute('SELECT record_uuid FROM aftersale_records')]
    finally:
        conn.close()
    assert len(uuids) == len(set(uuids)) == 6


def test_import_cancel_before_commit_leaves_database_untouched(isolated_db, tmp_path):
    path = tmp_path / "取消导入.xlsx"
    _import_sample(path)
    state = {'cancel': False}

    def progress(done, total):
        if total == 100 and done >= 75:
            state['cancel'] = True

    assert ax.import_excel_rows(str(path), progress=progress, is_cancelled=lambda: state['cancel']) is None
    conn = sqlite3.connect(isolated_db)
    try:
        assert conn.execute('SELECT COUNT(*) FROM aftersale_records').fetchone()[0] == 0
    finally:
        conn.close()


def test_cooperative_worker_success_cancel_and_post_commit_semantics(qapp):
    from workers.aftersale_worker import AftersaleDBWorker

    results, errors, cancelled, checks, progress_updates = [], [], [], [], []

    def task(*, progress, is_cancelled):
        checks.append(is_cancelled())
        progress(1, 2)
        return 'done'

    worker = AftersaleDBWorker(task, _cooperative=True)
    worker.result_ready.connect(results.append)
    worker.error.connect(errors.append)
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.progress.connect(lambda done, total: progress_updates.append((done, total)))
    worker.run()
    assert results == ['done'] and errors == [] and cancelled == []
    assert checks == [False] and progress_updates == [(1, 2)]

    started, release = threading.Event(), threading.Event()
    checks, progress_updates, results, cancel_signals = [], [], [], []

    def stoppable(*, progress, is_cancelled):
        started.set()
        release.wait(5)
        progress(1, 1)
        checks.append(is_cancelled())
        return None

    worker = AftersaleDBWorker(stoppable, _cooperative=True)
    worker.cancelled.connect(lambda: cancel_signals.append(True))
    worker.result_ready.connect(results.append)
    worker.progress.connect(lambda done, total: progress_updates.append((done, total)))
    worker.start()
    assert started.wait(5)
    worker.requestInterruption()
    release.set()
    assert worker.wait(5000)
    QApplication.processEvents()
    assert checks == [True] and cancel_signals == [True]
    assert progress_updates == [] and results == []

    started, release = threading.Event(), threading.Event()
    committed, cancel_signals = [], []

    def saving(*, progress, is_cancelled):
        started.set()
        release.wait(5)
        return 5

    worker = AftersaleDBWorker(saving, _cooperative=True)
    worker.cancelled.connect(lambda: cancel_signals.append(True))
    worker.result_ready.connect(committed.append)
    worker.start()
    assert started.wait(5)
    worker.requestInterruption()
    release.set()
    assert worker.wait(5000)
    QApplication.processEvents()
    assert committed == [5] and cancel_signals == []


def test_task_feedback_runs_progress_cancel_and_terminal_states(qapp):
    from windows.aftersale.records.task_feedback import TaskFeedback

    widget = TaskFeedback()
    requests, layouts = [], []
    widget.cancel_requested.connect(lambda: requests.append(True))
    widget.layout_changed.connect(lambda: layouts.append(True))
    assert widget.state == 'idle' and not widget.busy and not widget.isVisible()
    widget.begin('导出中…')
    assert widget.busy and widget.isVisible()
    assert widget.label.text() == '导出中…'
    assert widget.cancel_button.isVisible() and widget.cancel_button.isEnabled()
    assert not widget.progress.isVisible()

    widget.update_progress(1, 4)
    assert widget.label.text() == '导出中… 25%'
    assert widget.progress.isVisible() and widget.progress.value() == 25
    count_before = len(layouts)
    widget.update_progress(1, 4)
    assert len(layouts) == count_before, '相同百分比不重复触发几何刷新'
    widget.update_progress(9, 4)
    assert widget.label.text() == '导出中… 100%'
    widget.cancel_button.click()
    assert requests == [True]

    widget.mark_cancelling()
    assert widget.busy and widget.state == 'cancelling'
    assert widget.label.text() == '取消中…'
    assert not widget.cancel_button.isEnabled()
    widget.cancel_button.click()
    assert requests == [True], '取消中不可重复发送请求'
    widget.update_progress(3, 4)
    assert widget.label.text() == '取消中…', '取消中不回到进行中百分比'
    widget.finish('已取消')
    assert not widget.busy and widget.state == 'terminal'
    assert widget.label.text() == '已取消'
    assert widget.isVisible() and not widget.cancel_button.isVisible()
    assert not widget.progress.isVisible()

    widget.begin('统计中…')
    widget.set_phase('生成图表… 7 条')
    assert widget.label.text() == '生成图表… 7 条'
    assert not widget.progress.isVisible() and widget.busy
    widget.update_progress(0, 0)
    assert widget.label.text() == '生成图表… 7 条'
    widget.finish('7 条')
    assert widget.label.text() == '7 条' and not widget.busy
    widget.reset()
    assert widget.state == 'idle' and not widget.isVisible() and widget.label.text() == ''
    widget.close()


def test_import_preview_counts_and_missing_column_warning(qapp, tmp_path):
    from qfluentwidgets import CaptionLabel
    from windows.aftersale.dialogs import ImportPreviewDialog

    path = tmp_path / '预览.xlsx'
    _import_sample(path)
    result = ax.parse_excel_rows(str(path), with_report=True)
    headers = ['类型', '球房', '桌号', '地区', '问题', '是否解决']
    dialog = ImportPreviewDialog(headers, result.rows, skipped=result.skipped, errors=result.errors)
    try:
        texts = [label.text() for label in dialog.findChildren(CaptionLabel)]
        assert any('将写入 3 条，跳过 1 条，错误 2 条' in text for text in texts)
        assert any('当前表格缺失列' in text and '发生原因' in text for text in texts)
        assert all('·' not in label.text() and '・' not in label.text() for label in dialog.findChildren(CaptionLabel))
        assert dialog._table.rowCount() == 3
    finally:
        dialog.reject()
        dialog.deleteLater()
        QApplication.processEvents()
    # 旧调用只传 headers/rows 仍可构造，缺省两类未写入为 0
    legacy = ImportPreviewDialog(headers, result.rows, skipped=result.skipped, errors=result.errors)
    assert legacy._lbl_count.text().startswith('将写入 3 条')
    explicit = ImportPreviewDialog(headers, result.rows, skipped=25, errors=2)
    try:
        assert explicit._lbl_count.text() == '将写入 3 条，跳过 25 条，错误 2 条'
    finally:
        explicit.reject()
        explicit.deleteLater()
        legacy.reject()
        legacy.deleteLater()
        QApplication.processEvents()


def _stats_opener_dependencies(monkeypatch, tmp_path):
    monkeypatch.setattr(core.app_paths, 'get_app_dir', lambda: str(tmp_path))
    import webbrowser
    opened = []
    monkeypatch.setattr(webbrowser, 'open', lambda url, *a, **k: opened.append(url) or True)
    return opened


def test_stats_cancel_during_data_load_never_starts_browser(qapp, monkeypatch, tmp_path):
    from windows.stat_charts import StatsOpener

    opened = _stats_opener_dependencies(monkeypatch, tmp_path)
    started, release = threading.Event(), threading.Event()
    phases, finished, cancelled = [], [], []

    def builder():
        started.set()
        release.wait(5)
        return object()

    opener = StatsOpener(builder, 'aftersale')
    opener.phase_changed.connect(lambda phase, count: phases.append((phase, count)))
    opener.finished.connect(lambda ok, msg: finished.append((ok, msg)))
    opener.cancelled.connect(lambda: cancelled.append(True))
    assert opener.cancel() is False
    assert opener.open_analysis() is True
    try:
        assert started.wait(5)
        assert not opener.open_analysis(), '加载中不能重入第二个任务'
        assert opener.cancel() is True
        release.set()
        assert _wait_until(lambda: bool(cancelled) and not opener._active)
        QApplication.processEvents()
        assert phases == [('loading', 0)]
        assert len(cancelled) == 1 and finished == [] and opened == []
        assert opener._data is None and opener.cancel() is False
    finally:
        release.set()
        if opener._worker is not None:
            opener._worker.wait(5000)
        QApplication.processEvents()


def _close_records_page(page):
    page.hide()
    page.detach_workers()
    ctrl = getattr(page, '_controller', None)
    if ctrl is not None:
        for name in dir(ctrl):
            if not name.endswith('_worker'):
                continue
            worker = getattr(ctrl, name, None)
            if worker is not None and hasattr(worker, 'wait'):
                try:
                    worker.wait(5000)
                except RuntimeError:
                    pass
    opener = getattr(page, '_stats_opener', None)
    if opener is not None:
        worker = getattr(opener, '_worker', None)
        if worker is not None:
            try:
                worker.wait(5000)
            except RuntimeError:
                pass
        thread = getattr(opener, '_gen_thread', None)
        if thread is not None:
            thread.join(5)
    QApplication.processEvents()
    page.deleteLater()
    QApplication.processEvents()


def test_records_page_export_success_action_and_folder_fallback(qapp, isolated_db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    _insert_records(4)
    messages, launched = [], []
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    monkeypatch.setattr(page_mod.subprocess, 'Popen', lambda args, *a, **k: launched.append(args) or SimpleNamespace())
    target = tmp_path / '导出结果.xlsx'
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(getSaveFileName=lambda *a, **k: (str(target), 'Excel 文件 (*.xlsx)')))
    page = page_mod.RecordsPage()
    page.show()
    try:
        assert _wait_until(lambda: page._table.rowCount() == 4)
        assert not page._export_feedback.isVisible()
        page._on_export()
        assert not page._btn_export.isEnabled()
        assert page._export_feedback.busy and page._export_feedback.isVisible()
        assert page._export_feedback.label.text() == '导出中…'
        assert page._export_feedback.cancel_button.isVisible()
        assert _wait_until(lambda: bool(messages) and page._btn_export.isEnabled())
        assert target.exists()
        assert page._export_feedback.label.text() == '4 条' and not page._export_feedback.busy
        assert not page._export_feedback.cancel_button.isVisible()
        args, kwargs = messages[-1]
        assert args[:2] == ('已导出 4 条记录', 'success')
        assert kwargs['title'] == '导出成功'
        label, open_folder = kwargs['action']
        assert label == '打开所在文件夹'
        open_folder()
        assert len(launched) == 1
        assert launched[0][0] == 'explorer' and launched[0][1] == '/select,' + os.path.normpath(str(target))
        # 文件被移走时退到原父目录；系统拒绝时给出独立失败提示
        folders = []
        monkeypatch.setattr(page_mod.os, 'startfile', lambda folder: folders.append(folder), raising=False)
        missing = tmp_path / 'moved' / 'gone.xlsx'
        assert page._open_export_folder(str(missing)) is True
        assert folders == [str(missing.parent)]
        def deny(_folder):
            raise OSError('shell unavailable')
        monkeypatch.setattr(page_mod.os, 'startfile', deny, raising=False)
        assert page._open_export_folder(str(missing)) is False
        assert messages[-1][0][:2] == ('无法打开所在文件夹', 'warning')
        assert messages[-1][1]['title'] == '打开失败'
        assert page._open_export_folder('') is False
    finally:
        _close_records_page(page)


def test_records_page_export_cancel_button_waits_for_worker(qapp, isolated_db, tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    started = threading.Event()
    entered = []
    observed_cancel = []

    def cancellable_export(path, **kwargs):
        entered.append(kwargs)
        kwargs['progress'](5, 100)
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if kwargs['is_cancelled']():
                observed_cancel.append(True)
                return None
            time.sleep(0.01)
        return 0

    monkeypatch.setattr(adb, 'export_xlsx', cancellable_export)
    messages = []
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    target = tmp_path / '不会生成.xlsx'
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(getSaveFileName=lambda *a, **k: (str(target), '')))
    _insert_records(1)
    page = page_mod.RecordsPage()
    page.show()
    try:
        assert _wait_until(lambda: page._table.rowCount() == 1 and not page._loading)
        page._on_export()
        assert started.wait(3)
        assert _wait_until(lambda: page._export_feedback.label.text() == '导出中… 5%')
        assert page._export_feedback.progress.isVisible() and page._export_feedback.progress.value() == 5
        assert not page._btn_export.isEnabled()
        page._export_feedback.cancel_button.click()
        assert page._export_feedback.label.text() == '取消中…'
        assert page._export_feedback.state == 'cancelling'
        assert not page._export_feedback.cancel_button.isEnabled()
        assert not page._btn_export.isEnabled(), '取消请求发出后仍须等后台确认'
        assert _wait_until(lambda: page._btn_export.isEnabled() and not page._export_feedback.busy)
        assert page._export_feedback.label.text() == '已取消'
        assert page._export_feedback.progress.isHidden()
        assert page._export_path == '' and messages == []
        assert not target.exists() and not page._controller.cancel_export()
        assert entered and observed_cancel == [True]
    finally:
        _close_records_page(page)


def test_task_feedback_finish_kind_semantic_colors(qapp):
    from windows.aftersale.records.task_feedback import TaskFeedback

    widget = TaskFeedback()
    widget.begin('导出中…')
    assert '#0078d4' in widget.label.styleSheet().lower()
    widget.mark_cancelling()
    assert '#c98a2d' in widget.label.styleSheet().lower()
    widget.finish('导出失败', kind='danger')
    assert '#cf4452' in widget.label.styleSheet().lower()
    widget.finish('4 条')
    assert '#5c6675' in widget.label.styleSheet().lower()
    widget.begin('导入中…')
    assert '#0078d4' in widget.label.styleSheet().lower()
    widget.reset()
    assert widget.label.styleSheet() == ''


def test_records_page_export_blocks_empty_and_reports_zero_and_failure(
        qapp, isolated_db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    messages = []
    monkeypatch.setattr(page_mod, 'show_info_bar',
                        lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    dialog_calls = []
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(
        getSaveFileName=lambda *a, **k: dialog_calls.append(a) or ('', '')))
    page = page_mod.RecordsPage()
    page.show()
    try:
        assert _wait_until(lambda: not page._loading and page._total == 0)
        # 空库无筛选：选路径前拦住，不弹保存框
        page._on_export()
        assert dialog_calls == []
        args, kwargs = messages[-1]
        assert args[:2] == ('暂无售后记录，没有可导出的内容', 'warning')
        assert kwargs['title'] == '无法导出' and kwargs['duration'] == 4000
        assert 'action' not in kwargs
        # 查询失败导致无数据：不与「暂无记录」混淆，给重试出口
        monkeypatch.setattr(page, '_load_failed', True)
        page._on_export()
        args, kwargs = messages[-1]
        assert args[:2] == ('当前查询失败，请先重试刷新后再导出', 'warning')
        assert kwargs['action'] == ('重试', page._on_retry_clicked)
        monkeypatch.setattr(page, '_load_failed', False)
        # 有筛选但 0 条：同一出口给「清除筛选」
        monkeypatch.setattr(page, '_has_active_filters', lambda: True)
        page._on_export()
        assert dialog_calls == []
        args, kwargs = messages[-1]
        assert args[:2] == ('当前筛选条件下没有记录，未生成导出文件', 'warning')
        action_label, action_cb = kwargs['action']
        assert action_label == '清除筛选' and action_cb == page._clear_filters
        # 查询未回落：静默 return，不误判也不开保存框
        before = len(messages)
        monkeypatch.setattr(page, '_loading', True)
        page._on_export()
        assert len(messages) == before and dialog_calls == []
        monkeypatch.setattr(page, '_loading', False)
        # 竞态兜底：后端已完成写入仅含表头的空簿
        page._export_path = str(tmp_path / '空.xlsx')
        page._on_export_done(0)
        assert page._btn_export.isEnabled()
        assert page._export_feedback.label.text() == '0 条'
        args, kwargs = messages[-1]
        assert args[:2] == ('当前筛选下没有记录，文件仅含表头', 'warning')
        assert kwargs['title'] == '无可导出记录' and kwargs['duration'] == 4000
        assert kwargs['action'][0] == '打开所在文件夹'
        # 导出失败：保留原文、danger 终态、tooltip 常驻原因、可一键重试
        page._on_export_error('文件被占用：请先关闭 Excel')
        assert page._btn_export.isEnabled()
        assert page._export_feedback.state == 'terminal'
        assert page._export_feedback.label.text() == '导出失败'
        assert '#cf4452' in page._export_feedback.label.styleSheet().lower()
        assert page._export_path == ''
        assert '上次导出失败：文件被占用：请先关闭 Excel' in page._btn_export.toolTip()
        args, kwargs = messages[-1]
        assert args == ('文件被占用：请先关闭 Excel', 'error')
        assert kwargs['title'] == '导出失败' and kwargs['duration'] == 8000
        retry_label, retry_cb = kwargs['action']
        assert retry_label == '重试导出' and retry_cb == page._on_export
    finally:
        _close_records_page(page)


def test_records_page_import_preview_counts_then_commits(qapp, isolated_db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    path = tmp_path / '待导入.xlsx'
    _import_sample(path)
    previews, messages = [], []

    class FakePreviewDialog:
        def __init__(self, headers, rows, parent=None, skipped=0, errors=0):
            self.headers, self.rows = headers, rows
            self.skipped, self.errors = skipped, errors
            previews.append(self)
        def exec(self):
            return page_mod.QDialog.DialogCode.Accepted

    monkeypatch.setattr(page_mod, 'ImportPreviewDialog', FakePreviewDialog)
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(getOpenFileName=lambda *a, **k: (str(path), 'Excel 文件 (*.xlsx)')))
    page = page_mod.RecordsPage()
    page.show()
    try:
        page._on_import()
        assert not page._btn_import.isEnabled()
        assert page._import_feedback.busy and page._import_feedback.isVisible()
        assert page._import_feedback.label.text().startswith('解析中…')
        assert _wait_until(lambda: page._btn_import.isEnabled() and not page._import_feedback.busy and page._import_feedback.label.text() == '3 条')
        assert len(previews) == 1
        preview = previews[0]
        assert len(preview.rows) == 3 and preview.skipped == 1 and preview.errors == 2
        assert '类型' in preview.headers and '球房' in preview.headers
        assert '取消' in [btn.text() for btn in page._import_feedback.findChildren(type(page._import_feedback.cancel_button))]
        assert messages[-1][0][:2] == ('已导入 3 条历史记录', 'success')
        assert messages[-1][1]['title'] == '导入成功'
        assert page._preview_path == '' and not page._import_feedback.busy
        conn = sqlite3.connect(isolated_db)
        try:
            rows = conn.execute('SELECT record_uuid, creator, issue_type, problem FROM aftersale_records ORDER BY id').fetchall()
        finally:
            conn.close()
        assert len(rows) == 3 and len({row[0] for row in rows}) == 3
        assert rows[0][1:] == ('Excel导入', '硬件问题', '摄像头黑屏')
        assert _wait_until(lambda: page._table.rowCount() == 3)
    finally:
        _close_records_page(page)


def test_records_page_import_parse_cancel_never_opens_preview(qapp, isolated_db, tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    started = threading.Event()
    seen = []
    observed_cancel = []

    def cancellable_parse(path, **kwargs):
        seen.append(kwargs)
        kwargs['progress'](1, 10)
        started.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if kwargs['is_cancelled']():
                observed_cancel.append(True)
                return None
            time.sleep(0.01)
        return ('not', 'cancelled')

    monkeypatch.setattr(adb, 'parse_excel_rows', cancellable_parse)
    path = tmp_path / '慢解析.xlsx'
    path.write_bytes(b'not read by stub')
    previews, messages = [], []
    monkeypatch.setattr(page_mod, 'ImportPreviewDialog', lambda *a, **k: previews.append((a, k)))
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(getOpenFileName=lambda *a, **k: (str(path), '')))
    page = page_mod.RecordsPage()
    page.show()
    try:
        page._on_import()
        assert started.wait(3)
        assert _wait_until(lambda: page._import_feedback.label.text() == '解析中… 10%')
        assert not page._btn_import.isEnabled()
        page._import_feedback.cancel_button.click()
        assert page._import_feedback.label.text() == '取消中…' and page._import_feedback.state == 'cancelling'
        assert _wait_until(lambda: page._btn_import.isEnabled() and not page._import_feedback.busy)
        assert page._import_feedback.label.text() == '已取消'
        assert page._import_feedback.progress.isHidden()
        assert previews == [] and messages == [] and page._preview_path == ''
        assert seen and seen[0]['with_report'] is True and observed_cancel == [True]
        assert not page._controller.cancel_import()
    finally:
        _close_records_page(page)


def test_records_page_import_reject_and_unstarted_commit_never_claim_count(qapp, isolated_db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from windows.aftersale.records import page as page_mod

    path = tmp_path / '仅预览.xlsx'
    _import_sample(path)
    previews, messages, outcome = [], [], ['Rejected']

    class FakePreviewDialog:
        def __init__(self, headers, rows, parent=None, skipped=0, errors=0):
            previews.append((len(rows), skipped, errors))
        def exec(self):
            return getattr(page_mod.QDialog.DialogCode, outcome[0])

    monkeypatch.setattr(page_mod, 'ImportPreviewDialog', FakePreviewDialog)
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or SimpleNamespace())
    monkeypatch.setattr(page_mod, 'QFileDialog', SimpleNamespace(getOpenFileName=lambda *a, **k: (str(path), '')))
    page = page_mod.RecordsPage()
    page.show()
    try:
        page._on_import()
        assert _wait_until(lambda: page._import_feedback.state == 'terminal' and page._btn_import.isEnabled())
        assert previews == [(3, 1, 2)] and messages == []
        assert page._import_feedback.label.text() == '已取消' and not page._import_feedback.busy
        assert page._preview_path == ''
        # 接受预览后若提交未能启动，应回到空闲态，不留上次解析条数
        outcome[0] = 'Accepted'
        monkeypatch.setattr(page._controller, 'commit_import', lambda _path: False)
        page._on_import()
        assert _wait_until(lambda: len(previews) == 2 and page._import_feedback.state == 'idle')
        assert page._btn_import.isEnabled() and not page._import_feedback.busy
        assert page._import_feedback.label.text() == '' and page._import_feedback.isHidden()
        assert page._preview_path == '' and messages == []
        conn = sqlite3.connect(isolated_db)
        try:
            assert conn.execute('SELECT COUNT(*) FROM aftersale_records').fetchone()[0] == 0
        finally:
            conn.close()
    finally:
        _close_records_page(page)


def test_records_page_stats_phase_and_cancel_close_the_feedback_loop(qapp, isolated_db, tmp_path, monkeypatch):
    import webbrowser
    from windows.aftersale.records import page as page_mod

    _insert_records(4)
    started, release = threading.Event(), threading.Event()
    calls, opened, messages = [], [], []

    class BlockingPyg:
        def to_html(self, df, **kwargs):
            calls.append(len(df))
            started.set()
            release.wait(5)
            return '<html>discard after cancel</html>'

    monkeypatch.setattr(webbrowser, 'open', lambda url, *a, **k: opened.append(url) or True)
    monkeypatch.setattr(page_mod, 'show_info_bar', lambda *a, **k: messages.append((a, k)) or __import__('types').SimpleNamespace())
    page = page_mod.RecordsPage()
    page.show()
    try:
        assert _wait_until(lambda: page._table.rowCount() == 4)
        page._stats_opener._pyg = BlockingPyg()
        page._on_open_stats_chart()
        assert not page._btn_stats_chart.isEnabled()
        assert page._stats_feedback.busy and page._stats_feedback.isVisible()
        assert page._stats_feedback.label.text() == '统计中…'
        assert _wait_until(lambda: page._stats_feedback.label.text().startswith('生成图表…'))
        assert page._stats_feedback.label.text() == '生成图表… 4 条'
        assert page._stats_count == 4 and started.wait(3) and calls == [4]
        assert not page._stats_feedback.progress.isVisible()
        page._stats_feedback.cancel_button.click()
        assert page._stats_feedback.label.text() == '取消中…' and page._stats_feedback.state == 'cancelling'
        assert not page._btn_stats_chart.isEnabled()
        release.set()
        assert _wait_until(lambda: page._btn_stats_chart.isEnabled() and not page._stats_feedback.busy)
        QApplication.processEvents()
        assert page._stats_feedback.label.text() == '已取消'
        assert page._stats_count is None and opened == [] and messages == []
        assert not page._stats_opener.cancel()
    finally:
        release.set()
        _close_records_page(page)



def test_stats_cancel_during_html_generation_discards_output(qapp, monkeypatch, tmp_path):
    import types
    from windows.stat_charts import StatsOpener

    opened = _stats_opener_dependencies(monkeypatch, tmp_path)
    started, release = threading.Event(), threading.Event()
    calls = {}

    class FakeFrame:
        empty = False
        def __len__(self):
            return 7

    class BlockingPyg:
        def to_html(self, df, **kwargs):
            calls['appearance'] = kwargs.get('appearance')
            started.set()
            release.wait(5)
            return '<html>stale output</html>'

    monkeypatch.setitem(sys.modules, 'pygwalker', types.SimpleNamespace(to_html=BlockingPyg().to_html))
    phases, finished, cancelled = [], [], []
    opener = StatsOpener(lambda: FakeFrame(), 'aftersale')
    opener.phase_changed.connect(lambda phase, count: phases.append((phase, count)))
    opener.finished.connect(lambda ok, msg: finished.append((ok, msg)))
    opener.cancelled.connect(lambda: cancelled.append(True))
    assert opener.open_analysis() is True
    try:
        assert opened == [] and _wait_until(lambda: ('generating', 7) in phases)
        assert started.wait(5)
        assert not opener.open_analysis(), '生成中不能重入第二个任务'
        assert opener.cancel() is True
        release.set()
        assert _wait_until(lambda: bool(cancelled) and not opener._active)
        QApplication.processEvents()
        assert phases == [('loading', 0), ('generating', 7)]
        assert len(cancelled) == 1 and finished == [] and opened == []
        assert opener._data is None and opener._cancel_event.is_set()
        assert calls['appearance'] in ('dark', 'light')
        assert list(tmp_path.glob('autowork_*.html')) == []
    finally:
        release.set()
        if opener._worker is not None:
            opener._worker.wait(5000)
        if opener._gen_thread is not None:
            opener._gen_thread.join(5)
        QApplication.processEvents()


def test_stats_success_keeps_html_and_finished_contract(qapp, monkeypatch, tmp_path):
    import types
    from urllib.parse import unquote, urlparse
    from windows.stat_charts import StatsOpener

    opened = _stats_opener_dependencies(monkeypatch, tmp_path)
    phases, finished = [], []

    class FakeFrame:
        empty = False
        def __len__(self):
            return 2

    fake_pyg = types.SimpleNamespace(to_html=lambda df, **kwargs: '<html>可分析图表</html>')
    opener = StatsOpener(lambda: FakeFrame(), 'aftersale')
    opener._pyg = fake_pyg
    opener.phase_changed.connect(lambda phase, count: phases.append((phase, count)))
    opener.finished.connect(lambda ok, msg: finished.append((ok, msg)))
    created = []
    try:
        assert opener.open_analysis() is True
        assert _wait_until(lambda: bool(finished) and not opener._active)
        assert len(opened) == 1 and opened[0].startswith('file:///')
        path = os.path.normpath(unquote(urlparse(opened[0]).path).lstrip('/'))
        created.append(path)
        with open(path, encoding='utf-8') as handle:
            assert handle.read() == '<html>可分析图表</html>'
        assert phases == [('loading', 0), ('generating', 2)]
        assert finished == [(True, '已打开统计图表窗口。拖拽字段即可分析，关闭浏览器标签页即结束。')]
        assert opener.cancel() is False
        # 再跑一次仍可成功，临时线程引用不阻塞下一次打开
        assert opener.open_analysis() is True
        assert _wait_until(lambda: len(finished) == 2)
        if len(opened) == 2:
            created.append(os.path.normpath(unquote(urlparse(opened[1]).path).lstrip('/')))
        assert len(opened) == 2 and finished[1][0] is True
    finally:
        if opener._gen_thread is not None:
            opener._gen_thread.join(5)
        if opener._worker is not None:
            opener._worker.wait(5000)
        for path in created:
            try:
                os.remove(path)
            except OSError:
                pass
        QApplication.processEvents()


def test_stats_missing_pygwalker_finishes_with_error_instead_of_hanging(qapp, monkeypatch, tmp_path):
    from windows.stat_charts import StatsOpener

    _stats_opener_dependencies(monkeypatch, tmp_path)
    monkeypatch.setitem(sys.modules, 'pygwalker', None)
    finished = []

    class FakeFrame:
        empty = False
        def __len__(self):
            return 1

    opener = StatsOpener(lambda: FakeFrame(), 'aftersale')
    opener.finished.connect(lambda ok, msg: finished.append((ok, msg)))
    try:
        assert opener.open_analysis() is True
        assert _wait_until(lambda: bool(finished) and not opener._active)
        assert len(finished) == 1 and finished[0][0] is False
        assert finished[0][1].startswith('生成统计页面失败：')
    finally:
        if opener._worker is not None:
            opener._worker.wait(5000)
        QApplication.processEvents()
