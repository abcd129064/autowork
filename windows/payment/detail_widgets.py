"""收款详情里的状态标签、可复制字段和折叠区。"""
import re

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QSizePolicy,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, FluentIcon, ScrollArea, SmoothMode,
                            StrongBodyLabel, TransparentPushButton, isDarkTheme, qconfig,
                            setCustomStyleSheet, themeColor)

from core.design_tokens import SEMANTIC, UI_V2, ui_color, with_alpha
from windows.payment.common import SIZE, SPACE
from windows.worklog.common import TagPill, tag_colors


class DetailScrollArea(ScrollArea):
    """内容能放下时按实际高度展开，超过宿主可用高度才滚动。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setSmoothMode(SmoothMode.NO_SMOOTH, Qt.Orientation.Vertical)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def sizeHint(self):
        body = self.widget()
        if body is None:
            return super().sizeHint()
        # QLabel 默认按较窄的文本宽度估高，长备注会在表格下方多留一片空白。
        hint = body.sizeHint()
        width = self.parentWidget().width() - 2 * SPACE["md"]
        if width > 0 and body.hasHeightForWidth():
            hint.setHeight(body.heightForWidth(width))
        return hint


def detail_link(text, parent):
    button = TransparentPushButton(text, parent)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    color = QColor(SEMANTIC["info"])
    style = "TransparentPushButton { color: %s; }"
    setCustomStyleSheet(button, style % color.darker(115).name(), style % color.lighter(165).name())
    return button


class PaymentBadge(TagPill):
    """按支付状态着色，保留原始文字供读屏。"""

    def __init__(self, text, parent):
        super().__init__(text, parent)
        self.setAccessibleName(text)
        self.role = {
            "已付": "success", "未付": "warning", "待核": "warning",
            "待核对": "danger", "退款待核": "danger",
        }.get(text, "neutral")
        qconfig.themeChanged.connect(self._restyle)
        self._restyle()

    def _restyle(self):
        fg, bg = tag_colors(self.role)
        self.set_tag(self.accessibleName(), fg.lighter(165) if isDarkTheme() else fg.darker(125), bg)
        self.setFixedHeight(SIZE["chip"])


class DetailValue(BodyLabel):
    """保留原表的双击复制，也允许只选取一部分文本。"""

    def __init__(self, value, parent):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        # 连续的订单号和合同号没有自然断行点。软换行只供显示，复制仍用原值。
        self.raw = value or "—"
        self.setText(re.sub(r"[A-Za-z0-9_-]{16}(?=[A-Za-z0-9_-]{4})", r"\g<0>" + "\u200b", self.raw))
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setWordWrap(True)
        self.setTextColor(ui_color("title"), ui_color("title", True))

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSelection(0, len(self.text()))
            QApplication.clipboard().setText(self.raw)
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            QApplication.clipboard().setText(self.selectedText().replace("\u200b", "") or self.raw)
            return
        super().keyPressEvent(event)


def field_grid(parent, fields):
    """两列共用行高，长字段换行后下一行仍对齐。"""
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setSpacing(SPACE["sm"])
    for col in range(2):
        grid.setColumnStretch(col, 1)
    for index, (name, text) in enumerate(fields):
        row, col = divmod(index, 2)
        cell = QVBoxLayout()
        cell.setSpacing(SPACE["2xs"])
        caption = CaptionLabel(name, parent)
        caption.setTextColor(ui_color("secondary"), ui_color("secondary", True))
        value = DetailValue(text, parent)
        value.setAccessibleName(name)
        cell.addWidget(caption)
        cell.addWidget(value)
        grid.addLayout(cell, row, col, Qt.AlignmentFlag.AlignTop)
    return grid


class DetailPanel(QFrame):
    """桌台和账单分组用中性底色，订单摘要跟随宿主的主题色。"""

    def __init__(self, parent, title="", state=""):
        super().__init__(parent)
        self.setObjectName("paymentFacts" if title else "paymentOrder")
        self.content = QVBoxLayout(self) if title else QHBoxLayout(self)
        vertical = SPACE["sm"] if title else SPACE["xs"]
        self.content.setContentsMargins(SPACE["md"], vertical, SPACE["md"], vertical)
        self.content.setSpacing(SPACE["sm"])
        if title:
            header = QHBoxLayout()
            heading = StrongBodyLabel(title, self)
            heading.setMinimumHeight(SIZE["chip"])
            header.addWidget(heading)
            header.addStretch()
            if state:
                header.addWidget(PaymentBadge(state, self))
            self.content.addLayout(header)
            self.content.setAlignment(Qt.AlignmentFlag.AlignTop)
        else:
            qconfig.themeColorChanged.connect(self._restyle)
        qconfig.themeChanged.connect(self._restyle)
        self._restyle()

    def _restyle(self):
        color = (with_alpha(themeColor().name(), .12) if self.objectName() == "paymentOrder"
                 else ui_color("control", True) if isDarkTheme() else ui_color("page"))
        self.setStyleSheet(f"QFrame#{self.objectName()} {{ background: {color};"
                           f" border-radius: {UI_V2['radius']['card']}px; }}")


class Disclosure(QWidget):
    """用同一个按钮控制分区内容和箭头，不另开遮罩。"""

    def __init__(self, parent, title, body, *, expanded=False):
        super().__init__(parent)
        self.body = body
        self.button = TransparentPushButton(title, self)
        self.button.setCheckable(True)
        self.button.setIconSize(QSize(SPACE["sm"], SPACE["sm"]))
        self.button.setFixedHeight(SIZE["control"])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE["xs"])
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(body)
        self.button.setChecked(expanded)
        self.button.toggled.connect(self._toggle)
        self._toggle(expanded)

    def _toggle(self, expanded):
        self.button.setIcon(FluentIcon.CARE_DOWN_SOLID if expanded else FluentIcon.CARE_RIGHT_SOLID)
        self.body.setVisible(expanded)
