"""设备收款独立窗口。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from windows.payment.common import SIZE
from windows.payment.hub import PaymentHub


class PaymentWindow(PaymentHub):
    """供独立运维程序和命令行启动使用。"""

    def __init__(self, parent=None, *, cache=None, source=None):
        super().__init__(parent, cache=cache, source=source)
        self.setWindowFlag(Qt.WindowType.Window)
        self.btn_popout.hide()
        self.setMinimumSize(SIZE["window_min_w"], SIZE["window_min_h"])
        self.resize(8 * SIZE["field_mid"], 8 * SIZE["overview_card"])


def main():
    app = QApplication.instance() or QApplication([])
    window = PaymentWindow()
    window.show()
    return app.exec()
