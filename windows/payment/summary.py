"""逐桌明细的月度与年度支付状态筛选卡。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy
from qfluentwidgets import isDarkTheme, themeColor

from core.design_tokens import SEMANTIC, UI_V2, ui_color, ui_hover_colors, ui_qss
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
        self.title, self.number, self.detail = metric_labels(self, LABELS[index], detail=True)
        for child in (self.title, self.number, self.detail):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._number_color = None
        self.count(None)
        self.restyle()

    def paintEvent(self, event):
        # 按组件画廊的整卡按钮绘制，避开主窗口给普通按钮设置的最小内容高度。
        dark = isDarkTheme()
        accent = themeColor()
        border = ui_hover_colors(dark)["line"] if self.underMouse() else ui_color("line", dark)
        # 全部桌台是默认范围，只有筛选生效时才给对应卡片加主题色边框。
        fill = QColor(ui_color("card" if dark else "control", dark))
        if (self.index and self.isChecked()) or self.hasFocus():
            border = accent
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            line = UI_V2["line"]["width"]
            radius = UI_V2["radius"]["card"]
            painter.setPen(QPen(QColor(border), line))
            painter.setBrush(fill)
            painter.drawRoundedRect(self.rect().adjusted(line, line, -line, -line), radius, radius)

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

    def count(self, value, detail=""):
        label = "—" if value is None else f"{value:,}"
        self.number.setText(label)
        self.detail.setText(detail)
        self._style_number()
        self.setAccessibleName(f"{self.title.text()} {label} {detail}".strip())
