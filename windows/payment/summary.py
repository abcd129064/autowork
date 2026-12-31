"""逐桌明细的月度与年度支付状态筛选卡。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout
from qfluentwidgets import FluentIcon, isDarkTheme, themeColor

from core.design_tokens import SEMANTIC, UI_V2, ui_color, ui_hover_colors, ui_qss
from windows.payment.common import SPACE, SIZE, LABELS


class Summary(QAbstractButton):
    def __init__(self, index, parent):
        super().__init__(parent)
        self.setObjectName("paymentCard")
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(SIZE["overview_card"])
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.index = index
        layout = QHBoxLayout(self)
        layout.setContentsMargins(*([SPACE["md"]] * 4))
        layout.setSpacing(SPACE["sm"])
        self.glyph = QLabel(self)
        layout.addWidget(self.glyph)
        text = QVBoxLayout()
        text.setSpacing(SPACE["2xs"])
        self.title = QLabel(LABELS[index], self)
        self.number = QLabel("—", self)
        text.addWidget(self.title)
        text.addWidget(self.number)
        layout.addLayout(text, 1)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.restyle()

    def paintEvent(self, event):
        # 按组件画廊的整卡按钮绘制，避开主窗口给普通按钮设置的最小内容高度。
        dark = isDarkTheme()
        accent = themeColor()
        border = ui_hover_colors(dark)["line"] if self.underMouse() else ui_color("line", dark)
        fill = QColor(ui_color("control", dark))
        if self.isChecked():
            fill = QColor(accent)
            fill.setAlphaF(0.12)
        if self.isChecked() or self.hasFocus():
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
        self.title.setStyleSheet(ui_qss("body") + f"color:{ui_color('body', dark)};")
        style = UI_V2["type"]["number"]
        self.number.setStyleSheet(f"font-size:{style['size']}px;font-weight:{style['weight']};"
                                  f"color:{ui_color('number', dark)};")
        icon = (FluentIcon.LIBRARY, FluentIcon.ACCEPT, FluentIcon.HISTORY, FluentIcon.MORE)[self.index]
        color = SEMANTIC[("info", "success", "warning", "info")[self.index]]
        self.glyph.setPixmap(icon.icon(color=QColor(color)).pixmap(SPACE["lg"]))

    def count(self, value):
        label = "—" if value is None else f"{value:,}"
        self.number.setText(label)
        self.setAccessibleName(f"{self.title.text()} {label}")
