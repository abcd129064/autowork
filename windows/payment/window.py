"""设备收款独立窗口。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from qfluentwidgets.window.fluent_window import FluentWidget

from windows.payment.common import SIZE
from windows.payment.hub import PaymentHub


class PaymentWindow(PaymentHub, FluentWidget):
    """供独立运维程序和命令行启动使用。"""

    def __init__(self, parent=None, *, cache=None, source=None):
        super().__init__(parent, cache=cache, source=source)
        self.setWindowFlag(Qt.WindowType.Window)
        self.layout().setContentsMargins(0, self.titleBar.height(), 0, 0)
        self.titleBar.raise_()
        self.btn_popout.hide()
        self.setMinimumSize(SIZE["window_min_w"], SIZE["window_min_h"])
        self.resize(8 * SIZE["field_mid"], 8 * SIZE["overview_card"])

    def _sync_popout_hint(self):
        """独立窗口没有弹出入口，原生窗口创建时的提前缩放也无需访问页签控件。"""


def main():
    from core.perf import patch_mica_policy

    patch_mica_policy()
    app = QApplication.instance() or QApplication([])
    window = PaymentWindow()
    window.show()
    return app.exec()
