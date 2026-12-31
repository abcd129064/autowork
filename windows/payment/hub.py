"""设备收款一级导航与三个 Pivot 子页。"""
from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from qfluentwidgets import FluentIcon, isDarkTheme, qconfig

from core.design_tokens import ui_color
from windows.payment.assignment import ConflictDialog
from windows.payment.common import TABLES, ROOMS, TRIALS
from windows.payment.page import PaymentPage
from windows.payment.session import PaymentSession
from windows.pivot_page import PivotPage


class PaymentHub(PivotPage):
    """设备收款的三个子页共用账期，查询条件在各页独立保留。"""

    def __init__(self, parent=None, *, cache=None, source=None, session=None):
        super().__init__(parent)
        self.setObjectName("paymentHub")
        self.setWindowTitle("设备收款")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._apply_background()
        qconfig.themeChangedFinished.connect(self._apply_background)
        self.session = session or PaymentSession(self, cache, source)
        self._popout_initialized = False

        self.tables_page = self.addPage(PaymentPage(self, TABLES), "逐桌明细", FluentIcon.LIBRARY)
        self.rooms_page = self.addPage(PaymentPage(self, ROOMS), "催款球房", FluentIcon.HOME)
        self.trial_page = self.addPage(PaymentPage(self, TRIALS), "已付仍试用", FluentIcon.INFO)
        self.lock_pivot_width()
        for page in self.pages():
            page.month.currentIndexChanged.connect(self._sync_month)
        if session is None:
            QTimer.singleShot(0, self, self.session.start)

    def _apply_background(self):
        self.setStyleSheet(f"QWidget#paymentHub{{background:{ui_color('page', isDarkTheme())};}}")

    def showEvent(self, event):
        super().showEvent(event)
        self.session.poll_now()

    def _sync_month(self, index):
        # 弹出面板会把子页移出 stack，仍按注册列表同步账期。
        for page in self.pages():
            if page.month.currentIndex() != index:
                with QSignalBlocker(page.month):
                    page.month.setCurrentIndex(index)
                page._reset()

    def create_popout(self, parent):
        return PaymentHub(parent, session=self.session)

    def _on_popout(self):
        # 已打开的面板只需激活，保留它自己的账期、页码和筛选。
        window = self.window().open_hub_popout(self)
        if window is None or window.hub._popout_initialized:
            return
        target = window.hub.pages()[self.stack.currentIndex()]
        target.copy_filters(self.stack.currentWidget())
        window.hub.switchTo(target)
        window.hub._popout_initialized = True

    def _apply_table_smooth_all(self):
        for page in self.pages():
            page.apply_smooth_mode()

    def detach_workers(self):
        # 弹出面板关闭时会缓存子页，独立的核对窗口需要随宿主一起关闭。
        for page in self.pages():
            for window in page.findChildren(ConflictDialog):
                if window.isVisible():
                    window.close()
        # 关闭弹出面板时主窗口仍在使用同一任务。
        if self.session.parent() is self:
            self.session.shutdown()
        else:
            self._popout_initialized = False

    def closeEvent(self, event):
        self.detach_workers()
        super().closeEvent(event)
