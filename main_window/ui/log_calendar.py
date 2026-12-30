"""工作台日历按当前设备的本地日志标记日期。"""

import os

from PySide6.QtCore import QDate, QObject, QPointF, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QStyledItemDelegate
from qfluentwidgets import isDarkTheme, themeColor

from core.design_tokens import UI_V2, ui_color

SKIP_EMPTY_DATES = "home_skip_empty_dates"


def _has_log(path):
    # 与日志文件列表的日期目录匹配规则一致，只看这一层，找到首个日志就停。
    try:
        with os.scandir(path) as entries:
            return any(not e.name.startswith(".") and e.name.lower().endswith((".txt", ".log"))
                       and e.is_file() for e in entries)
    except OSError:
        return False


def _iter_log_dates(directory, start=None, end=None, reverse=False):
    """按日期顺序查日志，箭头命中最近一天后无需检查更远的子目录。"""
    lower = start.toString("yyyyMMdd") if start else ""
    upper = end.toString("yyyyMMdd") if end else "99991231"
    folders = {}
    files = set()

    # 根目录只枚举一次。旧版日期前缀文件已能证明当天有日志，日期目录还要排除空目录和纯视频目录。
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name
                try:
                    if len(name) == 10 and name[4] == name[7] == "-":
                        stamp = name.replace("-", "")
                        if lower <= stamp <= upper and entry.is_dir():
                            folders[stamp] = entry.path
                    elif name[8:9] == "_" and name.endswith((".txt", ".log")):
                        stamp = name[:8]
                        if lower <= stamp <= upper and stamp not in files and entry.is_file():
                            files.add(stamp)
                except OSError:
                    continue
    except OSError:
        return

    for stamp in sorted(files | folders.keys(), reverse=reverse):
        date = QDate.fromString(stamp, "yyyyMMdd")
        if date.isValid() and (stamp in files or _has_log(folders[stamp])):
            yield date


def _log_dates(directory, month_start):
    """查当前日历六周内的日志，包含月首和月末露出的相邻月份。"""
    first = month_start.addDays(1 - month_start.dayOfWeek())
    return set(_iter_log_dates(directory, first, first.addDays(6 * 7 - 1)))


def _adjacent_date(directory, current, direction):
    if direction < 0:
        dates = _iter_log_dates(directory, end=current.addDays(-1), reverse=True)
    else:
        dates = _iter_log_dates(directory, start=current.addDays(1))
    return next(dates, None)


def _device_directory(host):
    item = host.ui.id_list.currentItem()
    if item and host.videos_dir:
        return os.path.join(host.videos_dir, item.text())
    return None


class _ScanResults(QObject):
    ready = Signal(int, object)


class LogDateStepper(QObject):
    """仅日期箭头受开关控制，手选日期和下载后定位仍可到达任意一天。"""

    def __init__(self, host):
        super().__init__(host.ui.date)
        self.host = host
        self._day_step = host._step_date
        self._serial = 0
        self._results = _ScanResults()
        self._results.ready.connect(self._apply)
        host.ui.date.dateChanged.connect(self._cancel)
        host.ui.id_list.currentItemChanged.connect(self._cancel)
        host.ui.id_list.currentItemChanged.connect(self._update_labels)
        self.set_enabled(host._load_settings().get(SKIP_EMPTY_DATES, False))

    def set_enabled(self, enabled):
        # 主窗口的左右箭头在点击时取 _step_date，关闭时恢复原来的逐日切换。
        self._cancel()
        self.enabled = bool(enabled)
        self.host._step_date = self.step if self.enabled else self._day_step
        self._update_labels()

    def _update_labels(self):
        ui = self.host.ui
        if self.enabled and _device_directory(self.host):
            labels = ("上一个有日志的日期", "下一个有日志的日期")
        else:
            labels = ("前一天", "后一天")
        for button, label in zip((ui.date_prev, ui.date_next), labels):
            button.setToolTip(label)
            button.setAccessibleName(label)

    def _cancel(self):
        self._serial += 1
        self._pending = 0

    def step(self, direction):
        directory = _device_directory(self.host)
        if not directory:
            self._day_step(direction)
            return

        # 连点时逐次从上次命中的日期继续找，反向点击可抵消尚未完成的步进。
        if self._pending:
            self._pending += direction
            if not self._pending:
                self._cancel()
            return
        self._pending = direction
        self._directory = directory
        current = self.host.ui.date.date
        results, serial = self._results, self._serial
        delta = -1 if direction < 0 else 1
        QThreadPool.globalInstance().start(
            lambda: results.ready.emit(serial, _adjacent_date(directory, current, delta)))

    @Slot(int, object)
    def _apply(self, serial, date):
        if serial != self._serial:
            return
        pending = self._pending
        self._cancel()
        if self._directory != _device_directory(self.host):
            return
        if date is None:
            text = "没有更早的日志" if pending < 0 else "没有更晚的日志"
            self.host._show_status_message(text, 2000)
            return

        # 只对命中的日期触发一次原有的日志加载流程。
        self.host.ui.date.setDate(date)
        if abs(pending) > 1:
            self.step(pending - (1 if pending > 0 else -1))


class _LogDays(QStyledItemDelegate):
    """保留 Fluent 的日期绘制和交互，只在数字下方叠加日志标记。"""

    def __init__(self, host, days):
        super().__init__(days)
        self.host = host
        self.days = days
        self.marked = set()
        self._serial = 0

        # 任务只持有信号对象，窗口关闭后 Qt 会自动断开接收端。
        self._results = _ScanResults()
        self._results.ready.connect(self._apply)
        days.pageChanged.connect(self.refresh)
        host.ui.id_list.currentItemChanged.connect(self._device_changed)

    def _device_changed(self):
        if self.days.isVisible():
            self.refresh()

    def refresh(self):
        # 翻月或换设备先清掉旧标记，慢盘返回的旧结果不能盖住新月份。
        self._serial += 1
        self.marked.clear()
        self.days.viewport().update()
        directory = _device_directory(self.host)
        if not directory:
            return

        first, _ = self.days.currentPageRange()
        results, serial = self._results, self._serial
        QThreadPool.globalInstance().start(lambda: results.ready.emit(serial, _log_dates(directory, first)))

    @Slot(int, object)
    def _apply(self, serial, dates):
        if serial == self._serial:
            self.marked = dates
            self.days.viewport().update()

    def paint(self, painter, option, index):
        self.days.delegate.paint(painter, option, index)
        if index.data(Qt.UserRole) not in self.marked:
            return

        # 今天已有实心主题色圆底，圆点随主题反色，选中描边和日期文字保持原样。
        today = index == self.days.delegate.currentIndex
        color = QColor(ui_color("page", isDarkTheme())) if today else themeColor()
        rect = option.rect
        center = QPointF(rect.x() + rect.width() / 2, rect.y() + rect.height() - UI_V2["space"]["xs"])
        radius = UI_V2["base"] / 2
        painter.save()
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(center, radius, radius)
        painter.restore()


def bind_log_calendar(host):
    """让日期按钮使用工作台的缓存日历，首次提前点击时按需预热。"""
    picker = host.ui.date

    def show_calendar():
        if not hasattr(picker, "_cached_calendar_view"):
            host._warmup_calendar_view()
        view = getattr(picker, "_cached_calendar_view", None)
        if view is not None:
            # 预热后的弹窗会复用。每次打开都会 setDate 并触发 pageChanged。
            view.stackedWidget.setCurrentWidget(view.dayView)
            days = view.dayView.scrollView
            if not isinstance(days.itemDelegate(), _LogDays):
                days.setItemDelegate(_LogDays(host, days))
            if not picker.date.isValid():
                days.itemDelegate().refresh()
        picker._showCalendarView()

    # CalendarPicker 构造时已绑定原始槽，预热替换方法后需要在点击时取最新入口。
    picker.clicked.disconnect(picker._showCalendarView)
    picker.clicked.connect(show_calendar)
