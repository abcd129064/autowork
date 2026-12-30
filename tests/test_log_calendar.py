"""工作台日志日期识别、日历复用和异步翻月回归。"""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QListWidget, QWidget
from qfluentwidgets import CalendarPicker
from qfluentwidgets.components.date_time.calendar_view import CalendarView

from main_window import MainWindow
from main_window.ui import log_calendar


def test_dates_cover_only_visible_logs(tmp_path):
    # 二月首尾的跨月日期可见，同一天在两个位置有日志只标一次。
    for name in ("2024-01-30/a.log", "2024-02-11/b.txt", "20240211_b.txt",
                 "20240229_old.log", "20240301_run.txt", "20240230_early.log",
                 "2024-02-22/clip.mp4", "2024-02-23/nested/log.txt",
                 "2024-02-24/.hidden.log", "20240225.log", "2024-03-16/out.log"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (tmp_path / "2024-02-20").mkdir()
    (tmp_path / "2024-02-21" / "folder.log").mkdir(parents=True)
    month = QDate(2024, 2, 1)
    assert log_calendar._log_dates(tmp_path, month) == {
        QDate(2024, 1, 30), QDate(2024, 2, 11), QDate(2024, 2, 29), QDate(2024, 3, 1),
    }
    assert not log_calendar._log_dates(tmp_path / "missing", month)


def test_calendar_reopens_with_current_device_and_drops_stale_results(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    picker = CalendarPicker(host)
    devices = QListWidget(host)
    host.ui = SimpleNamespace(date=picker, id_list=devices)
    host.videos_dir = str(tmp_path)
    host._warmup_calendar_view = lambda: MainWindow._warmup_calendar_view(host)

    # 不弹窗，保留真实按钮、日历和日期选择信号。手动控制任务完成顺序。
    views, tasks, selected = [], [], []
    monkeypatch.setattr(CalendarView, "exec", lambda view, pos: views.append(view))
    pool = SimpleNamespace(start=tasks.append)
    monkeypatch.setattr(log_calendar, "QThreadPool", SimpleNamespace(globalInstance=lambda: pool))
    devices.addItems(["A", "B"])
    for code, name in (("A", "20261218_a.log"), ("B", "20261224_b.txt"), ("B", "20270119_c.log")):
        (tmp_path / code).mkdir(exist_ok=True)
        (tmp_path / code / name).touch()
    picker.setDate(QDate(2026, 12, 20))
    picker.dateChanged.connect(selected.append)
    log_calendar.bind_log_calendar(host)
    try:
        picker.click()
        view = picker._cached_calendar_view
        days = view.dayView.scrollView
        marks = days.itemDelegate()
        assert views == [view] and not tasks and not marks.marked

        # 设备 B 先返回，迟到的 A 不能覆盖它。重开会反映文件变化。
        devices.setCurrentRow(0)
        picker.click()
        devices.setCurrentRow(1)
        picker.click()
        tasks.pop()()
        tasks.pop()()
        assert marks.marked == {QDate(2026, 12, 24)}
        (tmp_path / "B" / "20261225_new.log").touch()
        picker.click()
        tasks.pop()()
        assert marks.marked == {QDate(2026, 12, 24), QDate(2026, 12, 25)}

        # 从十二月翻到下一年，原生选日通知仍只触发一次，无日志的日期也能选。
        days.scrollDown()
        assert not marks.marked
        tasks.pop()()
        assert marks.marked == {QDate(2027, 1, 19)}
        view.dayView.itemClicked.emit(QDate(2027, 1, 20))
        assert selected == [QDate(2027, 1, 20)]
        assert views == [view] * 4
    finally:
        host.deleteLater()
        app.processEvents()
