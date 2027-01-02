# -*- coding: utf-8 -*-
"""远程会话标签容器窗口：使用 qfluentwidgets TabWidget 承载多个 SFTPPanel / SSHTerminalPanel / RDPPanel 面板，实现类似远控软件/浏览器的标签页切换体验。"""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QVBoxLayout
from qfluentwidgets import MessageBox, TabWidget
from qfluentwidgets.window.fluent_window import FluentTitleBar
from qframelesswindow import FramelessWindow


class RemoteSessionWindow(FramelessWindow):
    """远程会话标签容器窗口：每个标签页对应一个 visitor 的会话面板。"""

    sessions_changed = Signal()

    def __init__(self, parent=None):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self.setWindowTitle("远程会话")
        self.resize(1300, 850)
        self.setMinimumSize(800, 500)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        # 替换默认标题栏为 Fluent 风格，取代原生 Qt 标题栏
        self.setTitleBar(FluentTitleBar(self))
        # setTitleBar 之前已设置过标题，信号早于连接发射，此处补一次初始同步
        self.titleBar.setTitle(self.windowTitle())

        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._tab_widget = TabWidget(self)
        self._tab_widget.setTabsClosable(True)
        self._tab_widget.tabCloseRequested.connect(self._on_tab_close_requested)
        # 隐藏标签栏的+号按钮，只显示标签
        self._tab_widget.tabBar.setAddButtonVisible(False)

        # 标题栏为浮动控件，内容区顶部需预留标题栏高度，避免被遮挡
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 32, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._tab_widget)

        # 跟踪所有面板
        self._panels: list = []
        # closeEvent 置位：WA_DeleteOnClose 下 close 到 C++ 真正析构有延迟，外部会话中心凭此标志避免把待销毁窗口重新 show() 复活
        self._closing = False
        # 终端沉浸模式：隐藏标题栏与标签栏并全屏窗口
        self._terminal_immersive = False
        self._immersive_prev_maximized = False

    def showEvent(self, event):
        """每次显示都复位标题栏按钮状态。窗口 hide 后复用时按钮可能停在 PRESSED，复位成本远低于让用户拖不动窗口，所以宁可每次显示都跑一遍。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().showEvent(event)
        self._reset_titlebar_button_state()

    def _reset_titlebar_button_state(self):
        """重置标题栏按钮状态，修复关闭按钮卡在 PRESSED 导致窗口无法拖动。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from qframelesswindow.titlebar.title_bar_buttons import (
                TitleBarButton, TitleBarButtonState)
            for btn in self.titleBar.findChildren(TitleBarButton):
                if btn.isPressed():
                    btn.setState(TitleBarButtonState.NORMAL)
        except Exception:
            pass

    # 公开 API

    def add_session(self, panel, title: str = '', icon=None):
        """把会话面板加为标签并切到它，同目标默认复用已有标签。标题缺省取 panel.tab_title；按住 Ctrl 可绕过去重，用于对同一主机开两个不同目录的 SFTP 会话。"""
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
                # 复用旧标签时把目标目录同步过去，不然只切回旧标签、目录还停在原地
                self._sync_dir_on_reuse(existing, panel)
                # 丢弃新面板
                self._shutdown_panel(panel)
                panel.deleteLater()
                return
        # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
        self._panels.append(panel)
        self.sessions_changed.emit()
        idx = self._tab_widget.addTab(panel, title, icon)
        self._tab_widget.setCurrentIndex(idx)
        # 新会话添加后延迟一帧置顶：标签页插入/重绘完成后窗口回到最前。覆盖异步打开等时序下窗口被主窗口压住的场景
        QTimer.singleShot(0, self._bring_to_front)

    @staticmethod
    def _sync_dir_on_reuse(existing, panel):
        """复用已有标签时把目标目录同步给旧面板。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            ch_dir = getattr(existing, "change_directory", None)
            if callable(ch_dir):
                # SSH 的 remote_path 含缓存值，不能拿它判断 shell 已在该目录；目标非空就发 cd
                target = str(getattr(panel, "_start_dir", "") or "").strip()
                if target:
                    ch_dir(target)
                return
            ch_remote = getattr(existing, "change_remote_directory", None)
            if callable(ch_remote):
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                target = str(getattr(panel, "_remote_path", "") or "").strip()
                cur = str(getattr(existing, "_remote_path", "") or "").rstrip("/")
                if target and target.rstrip("/") != cur:
                    ch_remote(target)
        except RuntimeError:
            # 面板 C++ 对象已销毁时跳过目录同步，不影响标签切换与窗口置前
            pass

    @staticmethod
    def _session_key(panel):
        """返回去重用的会话身份键：面板类型、连接来源、主机、端口和名称。"""
        try:
            port = int(getattr(panel, '_port', 0) or 0)
        except (TypeError, ValueError):
            port = 0
        return (type(panel).__name__,
                getattr(panel, '_frp_direct', False) is True,
                str(getattr(panel, '_host', '') or ''),
                port,
                str(getattr(panel, '_server_name', '') or ''))

    def _find_same_target(self, panel):
        """查找同目标的已有面板。"""
        key = self._session_key(panel)
        for p in self._panels:
            if self._session_key(p) == key:
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    p.isVisible()  # 探测 C++ 对象是否已销毁
                    return p
                except RuntimeError:
                    continue
        return None

    def _index_of_panel(self, panel):
        """面板 → 标签索引。"""
        idx = self._tab_widget.stackedWidget.indexOf(panel)
        return idx if idx >= 0 else None

    def _bring_to_front(self):
        """置顶并激活窗口。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self.show()
        self.raise_()
        self.activateWindow()

    def session_count(self) -> int:
        """当前打开的会话数量。"""
        return self._tab_widget.stackedWidget.count()

    def remove_session(self, panel):
        """移除一个会话面板并关闭它。"""
        for i in range(self._tab_widget.stackedWidget.count()):
            widget = self._tab_widget.stackedWidget.widget(i)
            if widget is panel:
                # 下面几步连续调用方法把这段流程走完，顺序有先后
                self._remove_tab_at(i)
                self._shutdown_panel(panel)
                return

    def shutdown_all(self):
        """关闭所有会话面板并释放资源。与 _remove_tab_at 对齐补 deleteLater：只调 shutdown 会把面板留在对象树里，运行中的 worker late 信号仍可能打到这些控件上。"""
        for panel in list(self._panels):
            self._shutdown_panel(panel)
            try:
                panel.deleteLater()
            except RuntimeError:
                pass
        self._panels.clear()
        self.sessions_changed.emit()

    def set_terminal_immersive(self, enabled: bool) -> None:
        """切换终端沉浸模式。隐藏标签栏时不动标签数量，退出后所有会话标签原样保留；切到全屏前记录最大化状态，退出时恢复原窗口形态而不是一律退回小窗。"""
        enabled = bool(enabled)
        if enabled == self._terminal_immersive:
            return
        self._terminal_immersive = enabled
        if enabled:
            # 这一段连着处理控件状态和实例字段赋值，前后顺序接起来看更清楚
            self._immersive_prev_maximized = self.isMaximized()
            self.titleBar.hide()
            self._tab_widget.tabBar.hide()
            self.layout().setContentsMargins(0, 0, 0, 0)
            self.showFullScreen()
        else:
            # 把这几个控件的状态一起调整好，保证交互跟当前逻辑同步
            self.titleBar.show()
            self._tab_widget.tabBar.show()
            self.layout().setContentsMargins(0, 32, 0, 0)
            if self._immersive_prev_maximized:
                self.showMaximized()
            else:
                self.showNormal()

    def keyPressEvent(self, event):
        """Ctrl+Tab / Ctrl+Shift+Tab 在会话标签间循环切换。"""
        if (event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
                and (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            n = self._tab_widget.stackedWidget.count()
            if n > 1:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                step = -1 if (event.key() == Qt.Key.Key_Backtab
                              or event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
                cur = self._tab_widget.stackedWidget.currentIndex()
                self._tab_widget.setCurrentIndex((cur + step) % n)
            event.accept()
            return
        super().keyPressEvent(event)

    # 内部逻辑

    def _on_tab_close_requested(self, index: int):
        """用户点击标签关闭按钮：qfluentwidgets TabWidget 的 tabCloseRequested 信号直接发出标签索引，而非 routeKey，因此直接按索引移除即可。"""
        widget = self._tab_widget.stackedWidget.widget(index)
        if widget is not None:
            busy, desc = self._panel_busy_state(widget)
            if busy and not self._confirm_close_busy(widget, desc):
                return
        self._remove_tab_at(index)

    @staticmethod
    def _panel_busy_state(panel):
        """读取面板 busy_state() 契约。"""
        fn = getattr(panel, 'busy_state', None)
        if callable(fn):
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                result = fn()
                if isinstance(result, tuple) and len(result) == 2:
                    return bool(result[0]), str(result[1])
            except Exception:
                pass
        return False, ''

    def _confirm_close_busy(self, panel, desc: str) -> bool:
        """关闭 busy 会话前的二次确认。"""
        # 把中间变量计算和显示文案放在一起做，处理完的结果直接给后面用
        title = getattr(panel, 'tab_title', '会话')
        dlg = MessageBox(
            '会话任务进行中',
            f"「{title}」有{desc}。\n"
            "关闭标签将立即中断任务，确定要关闭吗？", self)
        dlg.yesButton.setText('关闭')
        dlg.cancelButton.setText('取消')
        return bool(dlg.exec())

    def _remove_tab_at(self, index: int):
        """移除指定索引的标签页并关闭对应面板。"""
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        widget = self._tab_widget.stackedWidget.widget(index)
        self._tab_widget.removeTab(index)
        if widget is not None:
            self._shutdown_panel(widget)
            if widget in self._panels:
                self._panels.remove(widget)
                self.sessions_changed.emit()
            try:
                widget.deleteLater()
            except RuntimeError:
                pass
        # 所有标签关闭后自动关闭窗口
        if self._tab_widget.stackedWidget.count() == 0:
            self.close()

    def _shutdown_panel(self, panel):
        """安全调用面板的 shutdown 方法。"""
        shutdown = getattr(panel, 'shutdown', None)
        if callable(shutdown):
            try:
                shutdown()
            except Exception:
                pass

    # 生命周期

    def closeEvent(self, event):
        """窗口关闭时释放所有会话。"""
        self._closing = True
        if self._terminal_immersive:
            # 连续完成控件状态以及布局和间距，每一步都在为下一句做铺垫
            self.titleBar.show()
            self._tab_widget.tabBar.show()
            self.layout().setContentsMargins(0, 32, 0, 0)
            self._terminal_immersive = False
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self.shutdown_all()
        super().closeEvent(event)
