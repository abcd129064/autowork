"""设备收款各页共用的表头、状态与归属说明。"""
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableWidgetItem
from qfluentwidgets import isDarkTheme

from core.design_tokens import SEMANTIC, UI_V2
from core.payment_ledger import money_text


SPACE = UI_V2["space"]
SIZE = UI_V2["size"]
TABLES, ROOMS, TRIALS = "paymentTables", "paymentRooms", "paymentTrials"
LABELS = ("全部桌台", "选月已付", "选月未付", "其他状态")
PAGE_SIZE_OPTIONS = (30, 60, 100, 200)
DEFAULT_PAGE_SIZE = 200
COLUMN_WIDTHS = {
    "球房": 170, "桌号": 88, "场地号": 96, "销售负责人": 92, "收费模式": 88,
    "付款渠道": 88, "未付桌数": 80, "未付桌号": 380, "首个已付月": 96, "最近已付月": 96,
    "试用依据": 128, "台账状态": 92, "台账编号": 140,
    "合同编号": 152, "合同开始时间": SIZE["field_narrow"],
    "安装时间": SIZE["field_mid"], "退单日期": SPACE["3xl"] * 2,
    "欠费月份": SIZE["field_mid"], "已付月份": SIZE["field_mid"],
}
COLUMN_WIDTHS["已付月数"] = COLUMN_WIDTHS["未付月数"] = COLUMN_WIDTHS["未付桌数"]
COLUMN_WIDTHS["分月未付桌号"] = COLUMN_WIDTHS["未付桌号"]
EXTRA_COL_TIPS = {
    "合同编号": "设备当前绑定的合同",
    "合同开始时间": "取自合同档案",
    "安装时间": "取自设备档案",
    "退单日期": "取自球桌退单记录",
}
# 月份状态列升序优先展示催款关注的未付与待核状态，降序则先看已付。
STATUS_SORT_ORDER = {"未付": 0, "待核对": 1, "退款待核": 2, "未出账": 3, "待同步": 4,
                     "无合同": 5, "未填": 6, "试用": 7, "已付": 8, "/": 9}


def current_month():
    return date.today().strftime("%Y-%m")


def available_months(ledger):
    # 保留表头最近的 2027-01 供预览，跨年后按本地月份自然延长。
    last = max("2027-01", current_month(), *ledger.snapshots, *ledger.related_bills)
    return [f"{y}-{m:02}" for y in range(2026, int(last[:4]) + 1)
            for m in range(1, 13) if f"{y}-{m:02}" <= last]


def _match_kind(model, row_no, month, *, detailed=False):
    if (row_no, month) in model.manual_matched:
        return "沿用原人工归属" if detailed else "人工归属"
    if (row_no, month) in getattr(model, "bridge_matched", ()):
        return "合同绑定设备自动归属" if detailed else "合同设备匹配"
    if (row_no, month) in model.club_matched:
        return "球房+桌数自动归属" if detailed else "球房匹配"
    return "合同号自动匹配" if detailed else "合同匹配"


def selectable_text(label):
    """收款详情和核对窗口的可选文字统一用文本光标，点击后接收复制快捷键。"""
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                  Qt.TextInteractionFlag.TextSelectableByKeyboard)
    label.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    label.setCursor(Qt.CursorShape.IBeamCursor)


def _state_color_item(label, align=True):
    item = QTableWidgetItem(label)
    if align:
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    role = {"已付": "success", "未付": "warning", "待核对": "danger"}.get(label)
    if role:
        color = QColor(SEMANTIC[role])
        item.setForeground(color.lighter(135) if isDarkTheme() else color.darker(128))
    return item


def _missing_money(raw):
    text_value = money_text(raw)
    return text_value if text_value != "—" else "未获取（重新同步账单后显示）"
