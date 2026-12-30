"""工作台日历按当前设备的本地日志标记日期。"""

import os

from PySide6.QtCore import QObject, QPointF, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QStyledItemDelegate
from qfluentwidgets import isDarkTheme, themeColor

from core.design_tokens import UI_V2, ui_color


def _has_log(path):
    # 与日志文件列表的日期目录匹配规则一致，只看这一层，找到首个日志就停。
    try:
        with os.scandir(path) as entries:
            return any(not e.name.startswith(".") and e.name.lower().endswith((".txt", ".log"))
                       and e.is_file() for e in entries)
    except OSError:
        return False


def _log_dates(directory, month_start):
    """查当前日历六周内的日志，包含月首和月末露出的相邻月份。"""
    first = month_start.addDays(1 - month_start.dayOfWeek())
    dates = [first.addDays(i) for i in range(6 * 7)]
    folders = {d.toString("yyyy-MM-dd"): d for d in dates}
    prefixes = {d.toString("yyyyMMdd_"): d for d in dates}
    found = set()

    # 新日志在日期目录，旧日志直接放在设备根目录。只查文件名，不读取日志内容。
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                name = entry.name
                try:
                    if name in folders and entry.is_dir() and _has_log(entry.path):
                        found.add(folders[name])
                    elif name[:9] in prefixes and name.endswith((".txt", ".log")) and entry.is_file():
                        found.add(prefixes[name[:9]])
                except OSError:
                    continue
    except OSError:
        pass
    return found


class _ScanResults(QObject):
    ready = Signal(int, object)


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
        item = self.host.ui.id_list.currentItem()
        if not item or not self.host.videos_dir:
            return

        directory = os.path.join(self.host.videos_dir, item.text())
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
