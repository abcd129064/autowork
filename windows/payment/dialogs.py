"""设备收款共用的 Fluent 弹窗、跳页与催款明细。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import BodyLabel, CaptionLabel, LineEdit, MessageBoxBase, SubtitleLabel, TextEdit

from core.design_tokens import DIALOG_SIZE, SEMANTIC
from windows.payment.common import SIZE, SPACE


class PaymentDialog(MessageBoxBase):
    """遮罩覆盖当前窗口，内容和底部按钮限制在宿主可用区域内。"""

    def __init__(self, parent, title, action, *, cancel="关闭", width=None, height=None):
        # 单月详情从整台详情打开时，第二层遮罩跟随第一层关闭。
        if parent is None:
            host = QWidget()
            host.resize(SIZE["window_min_w"], SIZE["window_min_h"])
        else:
            host = parent if isinstance(parent, MessageBoxBase) else parent.window()
        super().__init__(host)
        if parent is None:
            # QFW 构造时需要宿主尺寸。让独立弹窗脱离临时宿主，避免销毁时递归释放父子控件。
            host.removeEventFilter(self)
            self.setParent(None, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self._target_width = width or DIALOG_SIZE["S"][0]
        self._target_height = height

        self.setWindowTitle(title)
        self.titleLabel = SubtitleLabel(title, self.widget)
        self.titleLabel.setTextFormat(Qt.TextFormat.PlainText)
        self.viewLayout.addWidget(self.titleLabel)
        self.buttonLayout.insertStretch(0, 1)
        self.yesButton.setText(action)
        self.cancelButton.setText(cancel)
        for button in (self.yesButton, self.cancelButton):
            button.setFixedWidth(SIZE["button_min_w"] + 2 * SPACE["md"])
            button.setAutoDefault(False)
        self._fit_content()

    def _fit_content(self):
        # QFW 的外层是整窗遮罩。只收缩内层卡片，表格和文本区自行滚动。
        inset = 2 * SPACE["lg"]
        self.widget.setFixedWidth(min(self._target_width, max(SIZE["control"], self.width() - inset)))
        available = max(SIZE["control"], self.height() - inset)
        if self._target_height is None:
            self.widget.setMaximumHeight(available)
        else:
            self.widget.setFixedHeight(min(self._target_height, available))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_target_width"):
            self._fit_content()


class JumpDialog(PaymentDialog):
    """校验页码通过后才关闭弹窗。"""

    def __init__(self, page):
        super().__init__(page, "跳页", "跳转", cancel="取消", width=SIZE["field_wide"] + SPACE["3xl"])
        self.page = page
        self.viewLayout.addWidget(BodyLabel(f"当前第 {page.page + 1} 页，共 {page._total_pages()} 页", self.widget))
        self.edit = LineEdit(self.widget)
        self.edit.setText(str(page.page + 1))
        self.edit.setPlaceholderText("页码")
        self.edit.setAccessibleName("页码")
        self.edit.returnPressed.connect(self.yesButton.click)
        self.viewLayout.addWidget(self.edit)
        self.error = CaptionLabel(self.widget)
        self.error.setObjectName("jumpError")
        self.error.setStyleSheet(f"color:{SEMANTIC['danger']};")
        self.error.hide()
        self.viewLayout.addWidget(self.error)
        self.edit.selectAll()
        self.edit.setFocus()

    def validate(self):
        if self.page._go_page(self.edit.text()):
            return True
        self.error.setText(f"页码无效，请输入 1 到 {self.page._total_pages()} 之间的整数。")
        self.error.show()
        self.edit.selectAll()
        self.edit.setFocus()
        return False


class ReminderDialog(PaymentDialog):
    """只复制催款文案，保留窗口方便核对明细。"""

    def __init__(self, parent, title, message, copy_text, label):
        super().__init__(parent, title, label, width=SIZE["dialog_min_w"], height=DIALOG_SIZE["S"][1])
        self.copy_text = copy_text
        content = TextEdit(self.widget)
        content.setReadOnly(True)
        content.setPlainText(message)
        self.viewLayout.addWidget(content, 1)
        self.viewLayout.addWidget(CaptionLabel("仅复制到剪贴板，不会发送消息。", self.widget))

    def validate(self):
        QApplication.clipboard().setText(self.copy_text)
        self.yesButton.setText("已复制")
        return False
