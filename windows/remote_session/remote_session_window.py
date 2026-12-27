# -*- coding: utf-8 -*-
"""远程会话标签容器窗口

使用 qfluentwidgets TabWidget（Chrome/Edge 风格标签栏 + QStackedWidget）
承载多个 SFTPPanel / SSHTerminalPanel / RDPPanel 面板，实现类似远控软件/浏览器的
标签页切换体验。

用法：
    win = RemoteSessionWindow()   # 独立窗口，不传 parent（避免 owned window 始终置顶）
    win.add_session(panel)   # panel 为 SFTPPanel / SSHTerminalPanel / RDPPanel
    win.show()
"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QVBoxLayout
from qfluentwidgets import MessageBox, TabWidget
from qfluentwidgets.window.fluent_window import FluentTitleBar
from qframelesswindow import FramelessWindow


class RemoteSessionWindow(FramelessWindow):
    """远程会话标签容器窗口（无边框 + Fluent 自定义标题栏，独立窗口）

    - 每个标签页对应一个 visitor 的会话面板
    - 标签可拖拽排序、可关闭（关闭时自动调用 panel.shutdown() 释放资源）
    - 所有标签关闭后窗口自动关闭
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("远程会话")
        self.resize(1300, 850)
        self.setMinimumSize(800, 500)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        # 替换默认标题栏为 Fluent 风格（含图标/标题/最小化/最大化/关闭，
        # 后续自动同步 windowTitleChanged），取代原生 Qt 标题栏
        self.setTitleBar(FluentTitleBar(self))
        # setTitleBar 之前已设置过标题，信号早于连接发射，此处补一次初始同步
        self.titleBar.setTitle(self.windowTitle())

        self._tab_widget = TabWidget(self)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.tabCloseRequested.connect(self._on_tab_close_requested)
        # 隐藏标签栏的+号按钮，只显示标签
        self._tab_widget.tabBar.setAddButtonVisible(False)

        # 标题栏为浮动控件（高 48px，resizeEvent 中全宽拉伸），
        # 内容区顶部需预留标题栏高度，避免被遮挡
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 32, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._tab_widget)

        # 跟踪所有面板（用于批量关闭）
        self._panels: list = []
        # closeEvent 置位：WA_DeleteOnClose 下 close 到 C++ 真正析构有延迟，
        # 外部会话中心凭此标志避免把待销毁窗口重新 show() 复活
        self._closing = False
        # 终端沉浸模式（F11）：隐藏标题栏与标签栏并全屏窗口
        self._terminal_immersive = False
        self._immersive_prev_maximized = False

    def showEvent(self, event):
        """每次显示都复位标题栏按钮状态。

        窗口 hide 后复用时按钮可能停在 PRESSED，复位成本远低于
        让用户拖不动窗口，所以宁可每次显示都跑一遍。
        """
        super().showEvent(event)
        self._reset_titlebar_button_state()

    def _reset_titlebar_button_state(self):
        """重置标题栏按钮状态，修复关闭按钮卡在 PRESSED 导致窗口无法拖动。
        qframelesswindow 的 TitleBarButton 仅在 mousePressEvent 置 PRESSED，
        没有 mouseReleaseEvent 复位（只能靠 leaveEvent 恢复）。窗口关闭（hide）
        复用时关闭按钮可能停在 PRESSED，TitleBar.canDrag() 因此返回 False，
        标题栏无法拖动；鼠标移入按钮触发 enterEvent 后才恢复。每次显示主动复位。
        """
        try:
            from qframelesswindow.titlebar.title_bar_buttons import (
                TitleBarButton, TitleBarButtonState)
            for btn in self.titleBar.findChildren(TitleBarButton):
                if btn.isPressed():
                    btn.setState(TitleBarButtonState.NORMAL)
        except Exception:
            pass

    # ------------------------------------------------------------------ 公开 API

    def add_session(self, panel, title: str = '', icon=None):
        """把会话面板加为标签并切到它，同目标默认复用已有标签。

        标题缺省取 panel.tab_title；按住 Ctrl 可绕过去重，用于对
        同一主机开两个不同目录的 SFTP 会话。
        """
        if self._closing:
            # 已 close 但尚未析构的窗口不再塞入新会话，交由会话中心新建窗口承载
            return
        if not title:
            title = getattr(panel, 'tab_title', '会话')
        if not (QApplication.queryKeyboardModifiers()
                & Qt.KeyboardModifier.ControlModifier):
            existing = self._find_same_target(panel)
            if existing is not None:
                idx = self._index_of_panel(existing)
                if idx is not None:
                    self._tab_widget.setCurrentIndex(idx)
                self._bring_to_front()
                # 丢弃新面板（先 shutdown 释放它可能已建立的资源）
                self._shutdown_panel(panel)
                panel.deleteLater()
                return
        self._panels.append(panel)
        idx = self._tab_widget.addTab(panel, title, icon)
        self._tab_widget.setCurrentIndex(idx)
        # 新会话添加后延迟一帧置顶：标签页插入/重绘完成后窗口回到最前。
        # 覆盖异步打开（frp 隧道就绪回调）等时序下窗口被主窗口压住的场景
        QTimer.singleShot(0, self._bring_to_front)

    @staticmethod
    def _session_key(panel):
        """返回去重用的会话身份键：面板类型 + host + port + server_name。

        port 统一转 int，避免 "22" 与 22 被当成两个不同目标；server_name
        参与比较，是因为经不同跳板机到达同一 host/port 仍是不同会话。
        """
        try:
            port = int(getattr(panel, '_port', 0) or 0)
        except (TypeError, ValueError):
            port = 0
        return (type(panel).__name__,
                str(getattr(panel, '_host', '') or ''),
                port,
                str(getattr(panel, '_server_name', '') or ''))

    def _find_same_target(self, panel):
        """查找同目标的已有面板（跳过 C++ 对象已销毁的残留引用）"""
        key = self._session_key(panel)
        for p in self._panels:
            if self._session_key(p) == key:
                try:
                    p.isVisible()  # 探测 C++ 对象是否已销毁
                    return p
                except RuntimeError:
                    continue
        return None

    def _index_of_panel(self, panel):
        """面板 → 标签索引（不在容器中返回 None）"""
        idx = self._tab_widget.stackedWidget.indexOf(panel)
        return idx if idx >= 0 else None

    def _bring_to_front(self):
        """置顶并激活窗口（show + raise + activate，多入口统一）"""
        self.show()
        self.raise_()
        self.activateWindow()

    def session_count(self) -> int:
        """当前打开的会话数量"""
        return self._tab_widget.stackedWidget.count()

    def remove_session(self, panel):
        """移除一个会话面板并关闭它"""
        for i in range(self._tab_widget.stackedWidget.count()):
            widget = self._tab_widget.stackedWidget.widget(i)
            if widget is panel:
                self._remove_tab_at(i)
                self._shutdown_panel(panel)
                return

    def shutdown_all(self):
        """关闭所有会话面板并释放资源

        与 _remove_tab_at 对齐补 deleteLater：只调 shutdown 会把面板留在
        对象树里，运行中的 worker late 信号仍可能打到这些控件上。
        """
        for panel in list(self._panels):
            self._shutdown_panel(panel)
            try:
                panel.deleteLater()
            except RuntimeError:
                pass
        self._panels.clear()

    def set_terminal_immersive(self, enabled: bool) -> None:
        """切换终端沉浸模式（隐藏标题栏/标签栏 + 真全屏，Esc 或 F11 退出）。

        隐藏标签栏时不动标签数量，退出后所有会话标签原样保留；切到全屏前记录
        最大化状态，退出时恢复原窗口形态而不是一律退回小窗。
        """
        enabled = bool(enabled)
        if enabled == self._terminal_immersive:
            return
        self._terminal_immersive = enabled
        if enabled:
            self._immersive_prev_maximized = self.isMaximized()
            self.titleBar.hide()
            self._tab_widget.tabBar.hide()
            self.layout().setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
        else:
            self.titleBar.show()
            self._tab_widget.tabBar.show()
            self.layout().setContentsMargins(0, 32, 0, 0)
            if self._immersive_prev_maximized:
                self.showMaximized()
            else:
                self.showNormal()

    def keyPressEvent(self, event):
        """Ctrl+Tab / Ctrl+Shift+Tab 在会话标签间循环切换（与主流终端一致）。"""
        if (event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
                and (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            n = self._tab_widget.stackedWidget.count()
            if n > 1:
                step = -1 if (event.key() == Qt.Key.Key_Backtab
                              or event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
                cur = self._tab_widget.stackedWidget.currentIndex()
                self._tab_widget.setCurrentIndex((cur + step) % n)
            event.accept()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------------ 内部逻辑

    def _on_tab_close_requested(self, index: int):
        """用户点击标签关闭按钮

        qfluentwidgets TabWidget 的 tabCloseRequested 信号直接发出标签索引（int），
        而非 routeKey，因此直接按索引移除即可。

        P0-1：busy 会话（SFTP 在途传输 / SSH 取证运行中）先二次确认，
        避免关标签无提示地杀掉在途任务。
        """
        widget = self._tab_widget.stackedWidget.widget(index)
        if widget is not None:
            busy, desc = self._panel_busy_state(widget)
            if busy and not self._confirm_close_busy(widget, desc):
                return
        self._remove_tab_at(index)

    @staticmethod
    def _panel_busy_state(panel):
        """读取面板 busy_state() 契约（无实现的面板视为不忙）"""
        fn = getattr(panel, 'busy_state', None)
        if callable(fn):
            try:
                result = fn()
                if isinstance(result, tuple) and len(result) == 2:
                    return bool(result[0]), str(result[1])
            except Exception:
                pass
        return False, ''

    def _confirm_close_busy(self, panel, desc: str) -> bool:
        """关闭 busy 会话前的二次确认（P0-1）"""
        title = getattr(panel, 'tab_title', '会话')
        dlg = MessageBox(
            '会话任务进行中',
            f"「{title}」有{desc}。\n"
            "关闭标签将立即中断任务，确定要关闭吗？", self)
        dlg.yesButton.setText('关闭')
        dlg.cancelButton.setText('取消')
        return bool(dlg.exec())

    def _remove_tab_at(self, index: int):
        """移除指定索引的标签页并关闭对应面板"""
        widget = self._tab_widget.stackedWidget.widget(index)
        self._tab_widget.removeTab(index)
        if widget is not None:
            self._shutdown_panel(widget)
            if widget in self._panels:
                self._panels.remove(widget)
            try:
                widget.deleteLater()
            except RuntimeError:
                pass
        # 所有标签关闭后自动关闭窗口
        if self._tab_widget.stackedWidget.count() == 0:
            self.close()

    def _shutdown_panel(self, panel):
        """安全调用面板的 shutdown 方法"""
        shutdown = getattr(panel, 'shutdown', None)
        if callable(shutdown):
            try:
                shutdown()
            except Exception:
                pass

    # ------------------------------------------------------------------ 生命周期

    def closeEvent(self, event):
        """窗口关闭时释放所有会话"""
        self._closing = True
        if self._terminal_immersive:
            self.titleBar.show()
            self._tab_widget.tabBar.show()
            self.layout().setContentsMargins(0, 32, 0, 0)
            self._terminal_immersive = False
        self.shutdown_all()
        super().closeEvent(event)
