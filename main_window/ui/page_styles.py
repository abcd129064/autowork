"""主窗口按一级页面分发样式，让不可见模块避开主题切换的首帧。"""

import re
import time
from collections import deque

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import (
    QDateEdit, QLabel, QListWidget, QProgressBar, QPushButton, QScrollBar,
    QSplitter, QStackedWidget, QTreeWidget, QWidget,
)
from qfluentwidgets import FluentStyleSheet, Theme, qconfig
from qfluentwidgets.common.style_sheet import (
    StyleSheetBase, getStyleSheet, styleSheetManager,
)


class _PageSheet(StyleSheetBase):
    """各页共用一份业务样式，排在页面自己的规则之前。"""

    def __init__(self, light, dark):
        self.light = light
        self.dark = dark

    def content(self, theme=Theme.AUTO):
        if theme == Theme.AUTO:
            theme = qconfig.theme
        return self.dark if theme == Theme.DARK else self.light


def _stack_rules():
    # FluentWindow 的标题栏是页面栈的兄弟控件，有自己的样式源。栈上只保留
    # 两套边框和底色规则，切换属性只需重新绘制容器自身。
    rules = []
    for theme, flag in ((Theme.LIGHT, "false"), (Theme.DARK, "true")):
        text = FluentStyleSheet.FLUENT_WINDOW.content(theme)
        matches = re.findall(r"^StackedWidget(\[[^\]]+\])?\s*(\{[^}]+\})", text, re.M)
        if not any(not attr for attr, _ in matches):
            return ""
        for attr, body in matches:
            rules.append(f'StackedWidget[awDark="{flag}"]{attr} {body}')
    return "\n".join(rules)


def _scoped_rules(text, dark):
    """把业务样式中的每组选择器限定在对应主题的页面栈下。"""
    prefix = 'StackedWidget[awDark="true"] ' if dark else 'StackedWidget[awDark="false"] '

    def scoped(match):
        selectors = (prefix + s.strip() for s in match[1].split(","))
        return ", ".join(selectors) + " " + match[2] + "\n"

    # 业务 QSS 是平铺规则。只拆选择器，保留 rgba、字体列表等属性里的逗号。
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"([^{}]+)(\{[^}]*\})", scoped, text)


def _repolish(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    QWidget.update(widget)


class PageStyles(QObject):
    """当前页面同步换色，其余页面分批更新，提前切入时先补齐该页。"""

    @classmethod
    def attach(cls, host, light, dark):
        # 较早版本的 Qt 缺少 widgetAdded，无法跟踪后加的页面，沿用整栈样式。
        stack = host.stackedWidget
        if not hasattr(getattr(stack, "view", None), "widgetAdded"):
            return None
        rules = _stack_rules()
        if not rules:
            return None
        return cls(stack, host.homeInterface, light, dark, rules)

    def __init__(self, stack, home, light, dark, rules):
        super().__init__(stack)
        self.stack = stack
        self.home = home
        self.sheet = _PageSheet("", "")
        self.paired = _PageSheet("", "")
        self.set_sheets(light, dark)
        self.pending = {}
        self.timer = QTimer(self)
        self.timer.setInterval(8)
        self.timer.timeout.connect(self._drain)

        # 给根节点设置一次稳定的样式源，避免每次切换都让 Qt 重排所有后代。
        stack.setProperty("awDark", qconfig.theme == Theme.DARK)
        styleSheetManager.register(_PageSheet(rules, rules), stack)
        stack.setStyleSheet(getStyleSheet(styleSheetManager.source(stack)))
        stack.view.widgetAdded.connect(self._add_page)
        for index in range(stack.count()):
            self._add_page(index)

    def set_sheets(self, light, dark):
        # 大模块同时保留两套规则。明暗切换时只改根属性，更换强调色才替换整份规则。
        self.sheet.light, self.sheet.dark = light, dark
        self.paired.light = self.paired.dark = (
            _scoped_rules(light, False) + _scoped_rules(dark, True))

    def _add_page(self, index):
        page = self.stack.widget(index)
        if page not in styleSheetManager.widgets:
            styleSheetManager.register(self.paired, page)
        else:
            sources = styleSheetManager.source(page).sources
            if self.sheet in sources or self.paired in sources:
                return
            sources.insert(0, self.sheet)
        page.setStyleSheet(getStyleSheet(styleSheetManager.source(page)))

    def begin(self, theme):
        # 连续切换只保留最后一次。下发时按控件实际持有的样式重新比较。
        self.timer.stop()
        interrupted = bool(self.pending)
        self.pending = {}
        self._targets = {}
        dark = theme == Theme.DARK
        changed = self.stack.property("awDark") != dark
        if changed:
            self.stack.setProperty("awDark", dark)
            _repolish(self.stack)

        # 工作台的按钮高度要在样式生效后统一校正，隐藏时也同步更新。
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if page is self.home:
                continue
            if page.isHidden() and page is not self.stack.currentWidget():
                self._group(page)

            # 子页归入自己的队列，提前进入模块时只补当前页，不等其余页签。
            for substack in page.findChildren(QStackedWidget):
                for i in range(substack.count()):
                    child = substack.widget(i)
                    if child.isHidden() and child.window() is self.stack.window():
                        self._group(child)

            # 原生控件没有 Fluent 样式源，需要单独重新匹配继承的业务规则。
            if changed or interrupted:
                self._refresh_native(page)

    def _group(self, page):
        batch = self.pending[page] = deque()
        self._targets[page] = batch
        self._targets.update(dict.fromkeys(page.findChildren(QWidget), batch))

    def _refresh_native(self, page):
        types = (QLabel, QScrollBar, QPushButton, QDateEdit, QListWidget,
                 QTreeWidget, QSplitter, QProgressBar)
        for child in page.findChildren(QWidget):
            if not isinstance(child, types) or child in styleSheetManager.widgets:
                continue
            if not self.defer(child, None, None):
                _repolish(child)

    def defer(self, widget, old, text):
        batch = self._targets.get(widget)
        if batch is None or widget.window() is not self.stack.window():
            return False
        batch.append((widget, old, text))
        return True

    def schedule(self):
        self._targets.clear()
        self.pending = {p: batch for p, batch in self.pending.items() if batch}
        for page in self.pending:
            page.installEventFilter(self)
        if self.pending:
            self.timer.start()

    @staticmethod
    def _write(item):
        widget, old, text = item
        # 页面可能已经关闭，也可能在等待期间自行换过样式。
        try:
            if text is None:
                _repolish(widget)
            elif widget.styleSheet() == old:
                widget.setStyleSheet(text)
        except RuntimeError:
            pass

    def _drain(self):
        # 在控件之间让出事件循环，避免后台样式更新连续占用整帧。
        deadline = time.perf_counter() + 0.006
        while self.pending and time.perf_counter() < deadline:
            page = next(iter(self.pending))
            batch = self.pending[page]
            self._write(batch.popleft())
            if not batch and self.pending.get(page) is batch:
                self.pending.pop(page, None)
        if not self.pending:
            self.timer.stop()

    def eventFilter(self, obj, event):
        # Show 在首次 Paint 之前送达，切页动画的首帧也应使用新主题。
        if event.type() == QEvent.Type.Show:
            for item in self.pending.pop(obj, ()):
                self._write(item)
        return False
