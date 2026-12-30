# -*- coding: utf-8 -*-
"""HubPopoutWindow —— 通用「弹出面板」独立窗口。"""
from PySide6.QtWidgets import QSizePolicy
from qfluentwidgets import FluentWindow, FluentIcon

from core.design_tokens import WINDOW_MIN_W, WINDOW_MIN_H

# busy 守卫属性
_BUSY_ATTRS = ("_single_video_worker", "_newlog_worker",
               "_newlog_upload_worker", "_video_probe_worker",
               "_video_repair_worker",
               # 切帧训练集：与 tool_hub.FrameExtractWork 写在宿主上的引用同名，漏登记会让弹出窗口与内嵌视图各持一份守卫、双开 ffmpeg
               "_frame_extract_worker",
               # 画质提升：四个 worker 属性名与 windows/tools/video_enhance_hub.py 的 WORKER_ATTRS 一一对应，改名要两边同步，否则弹出窗口与内嵌视图各自一份守卫，会双开 ffmpeg
               "_ve_enhance_worker", "_ve_probe_worker",
               "_ve_env_worker", "_ve_cmp_worker")


class HubPopoutWindow(FluentWindow):
    """通用面板弹出窗口：一个 Hub 新实例作为唯一子界面。"""

    def __init__(self, hub_cls, main_win, title, nav_icons=None):
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        super().__init__()
        self._main = main_win
        self.setWindowTitle(title)
        self.resize(1450, 860)
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.stackedWidget.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Ignored)

        self.hub = hub_cls(self)
        # 弹出窗口内不再提供二次弹出；提示文本同刻显式隐藏——不能等 PivotPage.showEvent 的 _sync_popout_hint
        self.hub.btn_popout.setVisible(False)
        if hasattr(self.hub, "lbl_popout_hint"):
            self.hub.lbl_popout_hint.setVisible(False)

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        meta = getattr(self.hub, "_page_meta", None) or []
        entries = [(page, text, icon) for page, text, icon in meta
                   if nav_icons and text in nav_icons]
        if nav_icons and len(entries) == len(meta) and meta:
            self._build_nav_form(entries, nav_icons)
        else:
            self.addSubInterface(self.hub, FluentIcon.LIBRARY, title)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core.perf import is_acrylic_enabled
            self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        except Exception:
            pass

    def _build_nav_form(self, entries, nav_icons):
        """左侧子导航形态：视图从 Hub stack 取出挂到本窗口导航。"""
        # 重绑 Hub 的容器内切换 → 本窗口导航切换
        self.hub.switchTo = self.switchTo
        for page, text, _icon in entries:
            try:
                self.hub.stack.removeWidget(page)  # 仅摘出，不销毁
            except Exception:
                pass
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            page._hub_container = None
            self.addSubInterface(page, nav_icons[text], text)
        # 视图全部摘走后 Hub 空壳隐藏，关闭时随窗口一起销毁
        self.hub.hide()
        self.switchTo(entries[0][0])

    def _apply_table_smooth_all(self):
        """弹出窗口内嵌 Hub 的表格平滑滚动刷新转发。"""
        hub = getattr(self, "hub", None)
        for name in ("_apply_table_smooth_all", "refresh_smooth"):
            fn = getattr(hub, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                return

    # 宿主代理

    def _show_info_bar(self, message, message_type="info", title=None,
                       duration=2500):
        from core.utils import show_info_bar
        show_info_bar(message, message_type=message_type, title=title,
                      duration=duration, parent=self)

    def _append_log(self, text):
        fn = getattr(self._main, "_append_log", None)
        if fn is not None:
            try:
                fn(text)
            except Exception:
                pass

    def _load_settings(self):
        fn = getattr(self._main, "_load_settings", None)
        return fn() if fn is not None else {}

    def _save_settings(self, data):
        fn = getattr(self._main, "_save_settings", None)
        if fn is not None:
            fn(data)

    def _release_worker_safe(self, worker):
        """QThread 安全回收转发主窗口。"""
        fn = getattr(self._main, "_release_worker_safe", None)
        if fn is not None:
            fn(worker)

    def open_hub_popout(self, hub):
        """内嵌子 Hub 的「弹出面板」按钮转发主窗口。"""
        fn = getattr(self._main, "open_hub_popout", None)
        return fn(hub) if fn is not None else None

    def focus_log_file(self, device_dir, date_str, log_fname):
        """日志定位转发主窗口，实现见 MainWindow.focus_log_file。"""
        fn = getattr(self._main, "focus_log_file", None)
        if fn is not None:
            fn(device_dir, date_str, log_fname)

    def switch_to_page(self, page):
        """页面内跨页路由：Pivot 容器内页或直接子页都能切。内嵌 Pivot 形态下子页在 hub.stack 里，要先切 hub 再切子页；左侧子导航形态子页已直接挂到窗口，直接 switchTo 即可。"""
        container = getattr(page, "_hub_container", None)
        if container is not None:
            if self.stackedWidget.currentWidget() is not container:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                container.switchTo(page)
                self.switchTo(container)
            else:
                container.switchTo(page)
        else:
            self.switchTo(page)

    def open_payments(self):
        """从弹出的安装清单返回主窗口收款页。"""
        self._main.open_payments()
        self._main.raise_()
        self._main.activateWindow()

    def open_aftersale_records_for(self, table_no):
        """球桌管理右键「查看售后记录」：转发主窗口切到售后 Hub 记录页。不在弹窗里再开旧 AftersalePanelWindow；主窗口切页后置顶，用户能直接看到筛选结果。"""
        fn = getattr(self._main, "open_aftersale_records_for", None)
        if fn is None:
            return
        fn(table_no)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._main.raise_()
            self._main.activateWindow()
        except Exception:
            pass

    # 页面通过 self.window() 反查兄弟页，弹出窗口把查询转发给内嵌 Hub；非对应 Hub 的弹窗取到 None，与主窗口口径一致
    @property
    def records_page(self):
        return getattr(self.hub, "records_page", None)

    @property
    def table_page(self):
        return getattr(self.hub, "table_page", None)

    @property
    def device_page(self):
        return getattr(self.hub, "device_page", None)

    @property
    def health_page(self):
        return getattr(self.hub, "health_page", None)

    @property
    def videos_dir(self):
        return getattr(self._main, "videos_dir", "") or ""

    # busy 守卫转发主窗口

    def __getattr__(self, name):
        # 仅在常规属性查找失败时进入：busy 属性统一以主窗口为准
        if name in _BUSY_ATTRS:
            return getattr(self._main, name, None)
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in _BUSY_ATTRS:
            setattr(self._main, name, value)
            return
        super().__setattr__(name, value)

    # 关闭清理：与主窗口 closeEvent 的 Hub 口径一致

    def closeEvent(self, event):
        try:
            self.hub.detach_workers()
        except Exception:
            pass
        super().closeEvent(event)
