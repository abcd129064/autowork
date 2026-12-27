# -*- coding: utf-8 -*-
"""摸鱼中心页面：小说阅读、2048、贪吃蛇、扫雷四个页签的容器。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontMetrics
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget,
                               QSizePolicy)
from qfluentwidgets import Pivot, CaptionLabel

from windows.management.moyu_widgets import (Game2048Widget, SnakeWidget,
                                             MinesweeperWidget,
                                             MoyuReaderWidget)

_HINTS = {
    "reader": "Ctrl+` 老板键　滚轮翻页　←/→ 翻章　支持 biquge.mom 链接、书号、书名搜索",
    "2048": "方向键 / WASD 移动　Z 撤销　R 重开　支持鼠标滑动",
    "snake": "方向键 / WASD 转向　空格 暂停或继续　R 重开",
    "mines": "左键翻开　右键标记　双击数字展开　R 重开　T 同图重试",
    "tetris": "左右移动　上/Z 旋转　空格硬降　C 暂存　P 暂停",
}


class GamePage(QWidget):
    """摸鱼中心入口页：顶部 Pivot 与当前页快捷键提示、下方直接放游戏堆栈。

    外层不再套 ScrollArea：QStackedWidget 的宽度提示会取所有子页的最大值，
    某一款游戏的工具栏一宽就会把所有页签撑出横向滚动条并裁掉右侧按钮。
    """

    _TABS = (("reader", "小说阅读", "reader"),
             ("2048", "2048", "game_2048"),
             ("snake", "贪吃蛇", "game_snake"),
             ("mines", "扫雷", "game_mines"),
             ("tetris", "俄罗斯方块", "game_tetris"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lazy_built = False
        self._pages = {}
        self.pivot = None
        self.stack = None
        self._lbl_hint = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

    def ensure_built(self):
        """首次需要时装配一次内容，供外部路由或测试主动触发。"""
        if not self._lazy_built:
            self._lazy_built = True
            self._build_content()

    def showEvent(self, event):
        super().showEvent(event)
        self.ensure_built()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_hint_width()

    def _build_content(self):
        layout = self.layout()
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        # 垂直 Ignored 避免单个子页最小高度把容器顶出窗口，多余高度由棋盘自己居中消化
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Ignored)
        from windows.management.tetris_game import TetrisWidget

        self.reader = MoyuReaderWidget(self.stack)
        self.game_2048 = Game2048Widget(self.stack)
        self.game_snake = SnakeWidget(self.stack)
        self.game_mines = MinesweeperWidget(self.stack)
        self.game_tetris = TetrisWidget(self.stack)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(16, 10, 16, 2)
        top_row.setSpacing(12)
        top_row.addWidget(self.pivot, 0, Qt.AlignmentFlag.AlignVCenter)
        top_row.addStretch(1)

        self._lbl_hint = CaptionLabel("", self)
        self._lbl_hint.setTextColor(QColor(0x6b, 0x72, 0x80),
                                    QColor(0x9c, 0xa3, 0xaf))
        top_row.addWidget(self._lbl_hint, 0, Qt.AlignmentFlag.AlignVCenter)

        for key, title, attr in self._TABS:
            page = getattr(self, attr)
            self._pages[key] = page
            self.pivot.addItem(
                routeKey=key, text=title,
                onClick=lambda *_, k=key: self._switch_game(k))
            self.stack.addWidget(page)
        self.pivot.setCurrentItem("reader")
        layout.addLayout(top_row)
        layout.addWidget(self.stack, 1)
        self.stack.currentChanged.connect(self._on_tab_changed)
        self._sync_hint_text("reader")

    def switch_game(self, key: str):
        """公开切页入口：同步 Pivot 高亮与堆栈当前页。"""
        self.ensure_built()
        self._switch_game(key)

    def _switch_game(self, key):
        if self.stack is None:
            return
        page = self._pages.get(key)
        if page is None:
            return
        self.pivot.setCurrentItem(key)
        self.stack.setCurrentWidget(page)
        self._sync_hint_text(key)

    def _current_key(self):
        cur = self.stack.currentWidget() if self.stack is not None else None
        for key, page in self._pages.items():
            if page is cur:
                return key
        return ""

    def _sync_hint_text(self, key):
        self._hint_full = _HINTS.get(key, "")
        self._sync_hint_width()

    def _sync_hint_width(self):
        if self._lbl_hint is None:
            return
        full = getattr(self, "_hint_full", "")
        pivot_w = self.pivot.sizeHint().width() if self.pivot is not None else 320
        avail = max(80, self.width() - pivot_w - 64)
        # 同时限制 maximumWidth，否则标签的完整宽度提示会在窄容器里把 Pivot 顶宽
        self._lbl_hint.setMaximumWidth(avail)
        shown = QFontMetrics(self._lbl_hint.font()).elidedText(
            full, Qt.TextElideMode.ElideRight, avail)
        self._lbl_hint.setText(shown)
        self._lbl_hint.setToolTip(full if shown != full else "")

    def _on_tab_changed(self, index):
        current = self.stack.widget(index)
        for game in self._pages.values():
            pause_fn = getattr(game, "auto_pause", None)
            resume_fn = getattr(game, "auto_resume", None)
            if game is current:
                if callable(resume_fn):
                    resume_fn()
            elif callable(pause_fn):
                pause_fn()
        self._sync_hint_text(self._current_key())
        # 焦点交给当前游戏棋盘，否则方向键仍留在 Pivot 标签上
        if current is not None and current is not self.reader:
            current.setFocus()

    def detach_workers(self):
        """主窗口或弹窗关闭时停掉游戏定时器与阅读抓取线程回调。"""
        for game in self._pages.values():
            fn = getattr(game, "auto_pause", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
        if self._lazy_built:
            w = getattr(self.reader, "_fetch_worker", None)
            if w is not None and w.isRunning():
                try:
                    w.requestInterruption()
                except RuntimeError:
                    pass
