"""逐桌明细的月度与年度支付状态筛选卡。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy
from qfluentwidgets import CardWidget, isDarkTheme, themeColor

from core.design_tokens import SEMANTIC, UI_V2, text_color, ui_color, ui_hover_colors, ui_qss
from windows.payment.common import LABELS
from windows.record_widgets import metric_labels


class Summary(QAbstractButton):
    def __init__(self, index, parent):
        super().__init__(parent)
        self.setObjectName("paymentCard")
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(UI_V2["size"]["field_mid"])
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.index = index
        # 与售后共用 Fluent 半透明卡面。点击、空格和焦点仍由外层按钮处理。
        self.surface = CardWidget(self)
        self.surface.setBorderRadius(UI_V2["radius"]["card"])
        self.surface.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.title, self.number, self.detail = metric_labels(self, LABELS[index], detail=True)
        if index == 3:
            self.layout().setAlignment(self.detail, Qt.AlignmentFlag.AlignLeft)
        for child in (self.title, self.number, self.detail):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._number_color = None
        self.count(None)
        self.restyle()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.surface.setGeometry(self.rect())

    def paintEvent(self, event):
        # 默认范围沿用卡面边框，只给悬停、焦点和生效中的筛选补描边。
        active = (self.index and self.isChecked()) or self.hasFocus()
        if not active and not self.underMouse():
            return
        border = themeColor() if active else QColor(ui_hover_colors(isDarkTheme())["line"])
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            line = UI_V2["line"]["width"]
            radius = UI_V2["radius"]["card"]
            painter.setPen(QPen(border, line))
            painter.drawRoundedRect(self.rect().adjusted(0, 0, -line, -line), radius, radius)

    def restyle(self):
        dark = isDarkTheme()
        self.update()
        self.title.setStyleSheet(ui_qss("body") + f"color:{ui_color('title', dark)};")
        self.detail.setStyleSheet(ui_qss("caption") + f"color:{ui_color('secondary', dark)};")
        self._style_number()

    def _style_number(self):
        dark = isDarkTheme()
        color = ui_color("secondary", dark)
        if self.index == 2 and self.number.text() not in ("—", "0"):
            danger = QColor(SEMANTIC["danger"])
            color = (danger.lighter(135) if dark else danger).name()
        if color != self._number_color:
            self._number_color = color
            size = UI_V2["type"]["number"]["size"]
            weight = UI_V2["type"]["body"]["weight"]
            self.number.setStyleSheet(f"font-size:{size}px;font-weight:{weight};color:{color};")

    def count(self, value, detail="", *, review_link=False):
        label = "—" if value is None else f"{value:,}"
        self.number.setText(label)
        # 仅待核对桌数自行接收点击，其余区域仍由整张卡片响应。
        if self.index == 3:
            self.detail.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not review_link)
            self.detail.setTextInteractionFlags(
                Qt.LinksAccessibleByMouse | Qt.LinksAccessibleByKeyboard if review_link else Qt.NoTextInteraction)
        if review_link:
            color = text_color("info", isDarkTheme())
            self.detail.setText(f'<a href="review" style="color: {color}">{detail}</a>')
        else:
            self.detail.setText(detail)
        self._style_number()
        self.setAccessibleName(f"{self.title.text()} {label} {detail}".strip())
