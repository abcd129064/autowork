# -*- coding: utf-8 -*-
"""跑视频记录表「设置表格显示列」菜单（交互与售后面板同款，独立实现不改售后代码）。

行为对齐 windows/aftersale/records/page.py 的列显隐：
连续勾选不关菜单、最后 1 列防呆、底部命令可用态与点击后关闭、键盘 Enter/Space、
菜单夹在宿主窗口内缩 8px 安全区内并用 MenuAnimationType.NONE 精确落位。
"""

import weakref

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QStyle
from qfluentwidgets import FluentIcon, MenuAnimationType, RoundMenu
from qfluentwidgets.components.widgets.menu import (
    CheckableMenu, CheckIndicatorMenuItemDelegate, MenuIndicatorType)

from core.design_tokens import UI_V2
from core.theme_qss import current_accent_hex

_ITEM_H = int(UI_V2["size"]["control"])           # 32
_MENU_MIN_W = 220                                 # 与售后菜单最小宽一致（4 倍数）
_POPUP_GAP = int(UI_V2["space"]["2xs"])           # 4px 间距
_SAFE_INSET = int(UI_V2["size"]["control"] // 4)  # 8px 安全边距


class _ColumnCheckDelegate(CheckIndicatorMenuItemDelegate):
    """菜单对勾自绘：对勾颜色取当前主题强调色，随主题色切换不跑偏。"""

    def _drawIndicator(self, painter, option, index):
        rect = option.rect
        s = 12
        x = rect.x() + 19
        y = rect.center().y() - s / 2.0
        painter.setRenderHints(QPainter.RenderHint.Antialiasing
                               | QPainter.RenderHint.SmoothPixmapTransform)
        if not option.state & QStyle.StateFlag.State_MouseOver:
            painter.setOpacity(0.85)
        FluentIcon.ACCEPT.render(painter, QRectF(x, y, s, s),
                                 fill=current_accent_hex())


class _ColumnSettingsMenu(CheckableMenu):
    """支持连续勾选的跑视频列显示设置菜单。页面通过弱引用访问防强引用环。"""

    def __init__(self, page, parent=None):
        super().__init__("列显示设置", parent if parent is not None else page,
                         indicatorType=MenuIndicatorType.CHECK)
        self._page_ref = weakref.ref(page)
        self._key_actions = {}
        self._act_all = None
        self._act_default = None
        # 保留 checkableListWidget 对象名让 qfw 菜单 QSS 的左侧对勾缩进生效
        self.view.setObjectName("checkableListWidget")
        self.view.setItemDelegate(_ColumnCheckDelegate(self.view))
        self.setItemHeight(_ITEM_H)
        self.setMinimumWidth(_MENU_MIN_W)
        self.view.setMinimumWidth(_MENU_MIN_W - 10)
        self.setAccessibleName("列显示设置")
        self.view.installEventFilter(self)

    def bind_column_actions(self, key_actions, act_all, act_default):
        self._key_actions = dict(key_actions)
        self._act_all = act_all
        self._act_default = act_default
        self.refresh_states()

    def item_for_action(self, action):
        item = action.property("item")
        if item is not None:
            return item
        return next((self.view.item(i) for i in range(self.view.count())
                     if self.view.item(i) is not None
                     and self.view.item(i).data(Qt.ItemDataRole.UserRole) is action), None)

    def focus_first_column(self):
        """键盘焦点落到第一个可勾选列开关，跳过被防呆禁用的项。"""
        for act in self._key_actions.values():
            if not act.isEnabled():
                continue
            item = self.item_for_action(act)
            if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEnabled):
                self.view.setCurrentItem(item)
                return

    def refresh_states(self):
        """以表格真实 isColumnHidden 为准同步勾选、防呆与底部命令，不重建菜单项。"""
        page = self._page_ref()
        if page is None:
            return
        idx_map = page._column_index_map()
        hidden_keys = set()
        for key, act in self._key_actions.items():
            col = idx_map.get(key)
            if col is not None:
                hidden = bool(page._table.isColumnHidden(col))
                act.blockSignals(True)
                act.setChecked(not hidden)
                act.blockSignals(False)
            elif not act.isChecked():
                hidden = True
            if hidden:
                hidden_keys.add(key)
        checked_count = len(self._key_actions) - len(hidden_keys)
        for act in self._key_actions.values():
            enabled = not (checked_count <= 1 and act.isChecked())
            act.setEnabled(enabled)
            item = self.item_for_action(act)
            if item is not None:
                # 同步 QListWidgetItem 自身的禁用标志，鼠标与键盘两条路径都不会绕过防呆
                flags = item.flags()
                item.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if enabled
                              else flags & ~Qt.ItemFlag.ItemIsEnabled)
        if self._act_all is not None:
            self._act_all.setEnabled(len(hidden_keys) > 0)
        if self._act_default is not None:
            default_hidden = set(page._default_hidden_keys())
            self._act_default.setEnabled(hidden_keys != default_hidden)
        page._update_columns_tooltip_text(len(hidden_keys))

    def _onItemClicked(self, item):
        action = item.data(Qt.ItemDataRole.UserRole)
        if action not in self._actions or not action.isEnabled():
            return
        if not (item.flags() & Qt.ItemFlag.ItemIsEnabled):
            return
        if self.view.itemWidget(item) and not action.property("selectable"):
            return
        if action.isCheckable():
            # 列开关只触发并留在原菜单，用户可连续调整多列
            action.trigger()
            self.refresh_states()
            return
        action.trigger()
        self.refresh_states()
        self._hideMenu(False)

    def eventFilter(self, watched, event):
        if watched is self.view and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                item = self.view.currentItem()
                if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEnabled):
                    self._onItemClicked(item)
                return True
        return super().eventFilter(watched, event)


def _fit_menu_in_rect(menu, safe_rect: QRect):
    """菜单超高/超宽时收缩内部列表并限制可见行数，保证整体落在宿主安全区内。"""
    if safe_rect.width() < 60 or safe_rect.height() < 60:
        return
    max_view_w = max(40, safe_rect.width() - 28)
    if menu.view.minimumWidth() > max_view_w:
        menu.view.setMinimumWidth(max_view_w)
    menu.view.adjustSize()
    menu.adjustSize()
    if menu.width() > safe_rect.width():
        menu.view.setFixedWidth(max_view_w)
        menu.adjustSize()
    if menu.height() > safe_rect.height():
        max_n = max(1, (safe_rect.height() - 46) // _ITEM_H)
        menu.setMaxVisibleItems(max_n)
        if menu.height() > safe_rect.height():
            max_vh = max(24, safe_rect.height() - 34)
            menu.view.setFixedHeight(max_vh)
            menu.adjustSize()


def _menu_top_left(page, menu, pos, from_button: bool) -> QPoint:
    host = page.window()
    safe = QRect(host.mapToGlobal(host.rect().topLeft()),
                 host.rect().size()).adjusted(_SAFE_INSET, _SAFE_INSET,
                                              -_SAFE_INSET, -_SAFE_INSET)
    _fit_menu_in_rect(menu, safe)
    mw, mh = menu.width(), menu.height()
    if from_button:
        btn_tl = page._btn_columns.mapToGlobal(QPoint(0, 0))
        x = btn_tl.x()
        y = btn_tl.y() - mh - _POPUP_GAP
    else:
        x = pos.x()
        y = pos.y() - 4
        if y + mh - 1 > safe.bottom():
            y = pos.y() - mh + 4
    x = max(safe.left(), min(x, safe.right() - mw + 1))
    y = max(safe.top(), min(y, safe.bottom() - mh + 1))
    return QPoint(x, y)


def popup_column_menu(page, global_pos, from_button=False):
    """弹出列菜单并夹在宿主安全区内：先关旧实例防叠窗，用基类 RoundMenu.exec 防 Shiboken 劫持。"""
    ref = getattr(page, "_column_menu_ref", None)
    old = ref() if ref is not None else None
    if old is not None:
        try:
            if old.isVisible():
                old.close()
        except RuntimeError:
            pass
    menu = page._build_column_menu()
    menu.focus_first_column()
    tl = _menu_top_left(page, menu, global_pos, from_button)
    RoundMenu.exec(menu, tl, ani=False, aniType=MenuAnimationType.NONE)
    # show 后内部布局可能微调尺寸，重算一次保证落在安全区
    tl = _menu_top_left(page, menu, global_pos, from_button)
    menu.move(tl)
    return menu
