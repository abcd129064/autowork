"""设备收款一级导航与三个 Pivot 子页。"""
from PySide6.QtCore import Qt
from qfluentwidgets import FluentIcon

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
        self.session = session or PaymentSession(self, cache, source)
        self._popout_initialized = False

        self.tables_page = self.addPage(PaymentPage(self, TABLES), "逐桌明细", FluentIcon.LIBRARY)
        self.rooms_page = self.addPage(PaymentPage(self, ROOMS), "催款球房", FluentIcon.HOME)
        self.trial_page = self.addPage(PaymentPage(self, TRIALS), "已付仍试用", FluentIcon.INFO)
        self.lock_pivot_width()
        for page in self.pages():
            page.periodChanged.connect(self._sync_period)

    def showEvent(self, event):
        super().showEvent(event)
        # 主窗口会缓存收款页。重新进入时回到当月，最小化后恢复仍保留所选账期。
        if not event.spontaneous():
            self._show_current_month()
        self.session.poll_now()

    def _show_current_month(self):
        for page in self.pages():
            page.show_current_month()

    def _sync_period(self, period):
        # 弹出面板会把子页移出 stack，仍按注册列表同步账期。
        for page in self.pages():
            if page is not self.sender():
                page.set_period(period, notify=False)

    def create_popout(self, parent):
        return PaymentHub(parent, session=self.session)

    def _on_popout(self):
        # 已打开的面板只需激活，保留它自己的账期、页码和筛选。
        window = self.window().open_hub_popout(self)
        if window is None or window.hub._popout_initialized:
            return
        # 弹出面板直接展示子页，不会触发收款页容器的 showEvent。
        window.hub._show_current_month()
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
        # 独立运维窗口会缓存 PaymentWindow，关闭后再显示时仍需允许重新登录。
        if self.session.parent() is self:
            self.session.lock("")
        else:
            self.detach_workers()
        super().closeEvent(event)
