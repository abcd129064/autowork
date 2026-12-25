# -*- coding: utf-8 -*-
"""HubPopoutWindow —— 通用「弹出面板」独立窗口（2026-09-07 需求）

把无旧版独立窗口对应的 Hub（工具/远程）以独立 FluentWindow 重新打开，
效果对应 FluentWindow 单窗口重构前「主界面点导航弹出子面板」的形态：
新实例化一个 Hub 嵌入窗口作为唯一界面，Pivot 二级切换照常可用。

两种形态（2026-09-21 需求：远程面板改管理面板式左侧子导航）：
  - 默认：整个 Hub 内嵌为单页（顶部 Pivot 横排切换照常）
  - nav_icons 传入且覆盖 Hub 全部页面文本时：把各视图从 Hub 的 stack
    取出，逐一 addSubInterface 挂到本窗口左侧导航（管理面板形态），
    Hub 容器隐藏；视图内 `self._hub.switchTo(...)` 跳转经重绑转发到
    本窗口 switchTo，路由语义不变。

宿主代理：Hub 工作区代码里的 `self._win` 即本窗口（构造时 parent 传入），
故本窗口必须代理主窗口的宿主接口：
  - _show_info_bar：InfoBar 落在弹出窗口自身（体验更好）
  - _append_log / _load_settings / _save_settings：转发主窗口（日志与
    配置单源，弹窗与内嵌视图改的是同一份 settings 域文件）
  - _release_worker_safe：转发主窗口（工作区收尾要调它回收 QThread，本窗口
    没有这个方法时 __getattr__ 会直接抛 AttributeError，槽内异常只打 traceback，
    界面收尾被静默跳过）
  - focus_log_file：转发主窗口。设备状态页文件清单的「在主窗口分析」经
    self.window() 取这个回调，页面因此不必 import 主窗口类去反查。
  - videos_dir：实时读主窗口属性（设置保存后会更新）
  - busy 守卫属性（_single_video_worker 等）：经 __getattr__/__setattr__
    读写主窗口 —— 弹出窗口与内嵌视图共享互斥，防止双开 worker。
"""
from PySide6.QtWidgets import QSizePolicy
from qfluentwidgets import FluentWindow, FluentIcon

from core.design_tokens import WINDOW_MIN_W, WINDOW_MIN_H

# busy 守卫属性（tool_hub / video_enhance_hub 工作区经 getattr/setattr(win, ...) 读写）
_BUSY_ATTRS = ("_single_video_worker", "_newlog_worker",
               "_newlog_upload_worker", "_video_probe_worker",
               "_video_repair_worker",
               # 切帧训练集（2026-11-07）：与 tool_hub.FrameExtractWork 写在宿主上的
               # 引用同名，漏登记会让弹出窗口与内嵌视图各持一份守卫、双开 ffmpeg
               "_frame_extract_worker",
               # 画质提升（2026-11-06）：四个 worker 属性名与
               # windows/tools/video_enhance_hub.py 的 WORKER_ATTRS 一一对应，
               # 改名要两边同步，否则弹出窗口与内嵌视图各自一份守卫，会双开 ffmpeg
               "_ve_enhance_worker", "_ve_probe_worker",
               "_ve_env_worker", "_ve_cmp_worker")


class HubPopoutWindow(FluentWindow):
    """通用面板弹出窗口：一个 Hub 新实例作为唯一子界面

    nav_icons（{页面文本: icon}）传入且能覆盖 Hub 全部注册页时，切换为
    「左侧子导航」形态（管理面板式）：各视图直接挂到本窗口左侧导航，
    Hub 容器隐藏；否则维持原「内嵌整个 Hub + 顶部 Pivot」形态。
    """

    def __init__(self, hub_cls, main_win, title, nav_icons=None):
        super().__init__()
        self._main = main_win
        self.setWindowTitle(title)
        self.resize(1450, 860)
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.stackedWidget.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Ignored)

        self.hub = hub_cls(self)
        # 弹出窗口内不再提供二次弹出；提示文本同刻显式隐藏——不能等
        # PivotPage.showEvent 的 _sync_popout_hint（offscreen/未 realize
        # 时事件不触发，文本残留「未显式隐藏」态，2026-09-22 冒烟 16.4b）
        self.hub.btn_popout.setVisible(False)
        self.hub.lbl_popout_hint.setVisible(False)

        meta = getattr(self.hub, "_page_meta", None) or []
        entries = [(page, text, icon) for page, text, icon in meta
                   if nav_icons and text in nav_icons]
        if nav_icons and len(entries) == len(meta) and meta:
            self._build_nav_form(entries, nav_icons)
        else:
            self.addSubInterface(self.hub, FluentIcon.LIBRARY, title)
        try:
            from core.perf import is_acrylic_enabled
            self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        except Exception:
            pass

    def _build_nav_form(self, entries, nav_icons):
        """左侧子导航形态：视图从 Hub stack 取出挂到本窗口导航"""
        # 重绑 Hub 的容器内切换 → 本窗口导航切换（视图内
        # self._hub.switchTo(兄弟视图) 的跳转照常可用且走左侧导航）
        self.hub.switchTo = self.switchTo
        for page, text, _icon in entries:
            try:
                self.hub.stack.removeWidget(page)  # 仅摘出，不销毁
            except Exception:
                pass
            page._hub_container = None
            self.addSubInterface(page, nav_icons[text], text)
        # 视图全部摘走后 Hub 空壳隐藏，关闭时随窗口一起销毁
        self.hub.hide()
        self.switchTo(entries[0][0])

    def _apply_table_smooth_all(self):
        """弹出窗口内嵌 Hub 的表格平滑滚动刷新转发（主窗口广播到顶层窗口时命中）"""
        hub = getattr(self, "hub", None)
        for name in ("_apply_table_smooth_all", "refresh_smooth"):
            fn = getattr(hub, name, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
                return

    # ---------- 宿主代理（与主窗口 settings_mixin / ui 接口同签名） ----------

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
        """QThread 安全回收转发主窗口（实现见 ui_mixin._release_worker_safe）"""
        fn = getattr(self._main, "_release_worker_safe", None)
        if fn is not None:
            fn(worker)

    def open_hub_popout(self, hub):
        """内嵌子 Hub 的「弹出面板」按钮转发主窗口

        PivotPage._on_popout 取 self.window().open_hub_popout，本窗口不提供时
        它会静默什么都不做——按钮还在，点了没反应。转发后从弹出的工具面板里
        也能把画质提升再单独弹一层（新实例挂主窗口，busy 守卫经 _BUSY_ATTRS
        共享，不会双开 ffmpeg）。
        """
        fn = getattr(self._main, "open_hub_popout", None)
        return fn(hub) if fn is not None else None

    def focus_log_file(self, device_dir, date_str, log_fname):
        """日志定位转发主窗口，实现见 MainWindow.focus_log_file

        设备状态页的文件清单只找所在窗口的 focus_log_file：内嵌时是主窗口，
        弹出时是本窗口。这里不转发，弹出面板里点「在主窗口分析」就会落到
        「主窗口未打开」的提示。
        """
        fn = getattr(self._main, "focus_log_file", None)
        if fn is not None:
            fn(device_dir, date_str, log_fname)

    def switch_to_page(self, page):
        """页面内跨页路由（与 MainWindow 同名）：Pivot 容器内页或直接子页都能切。

        内嵌 Pivot 形态下子页在 hub.stack 里，要先切 hub 再切子页；左侧子导航
        形态（nav_icons 覆盖全部页）子页已直接挂到窗口，直接 switchTo 即可。
        """
        container = getattr(page, "_hub_container", None)
        if container is not None:
            if self.stackedWidget.currentWidget() is not container:
                container.switchTo(page)
                self.switchTo(container)
            else:
                container.switchTo(page)
        else:
            self.switchTo(page)

    def open_aftersale_records_for(self, table_no):
        """球桌管理右键「查看售后记录」：转发主窗口切到售后 Hub 记录页。

        不在弹窗里再开旧 AftersalePanelWindow（会多出一套页面集合的实例）；
        主窗口切页后置顶，用户能直接看到筛选结果。
        """
        fn = getattr(self._main, "open_aftersale_records_for", None)
        if fn is None:
            return
        fn(table_no)
        try:
            self._main.raise_()
            self._main.activateWindow()
        except Exception:
            pass

    # 页面通过 self.window() 反查兄弟页（entry 提交后刷记录页、健康度跳设备页），
    # 弹出窗口把查询转发给内嵌 Hub；非对应 Hub 的弹窗取到 None，与主窗口口径一致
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

    # ---------- busy 守卫转发主窗口（跨窗口互斥） ----------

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

    # ---------- 关闭清理：与主窗口 closeEvent 的 Hub 口径一致 ----------

    def closeEvent(self, event):
        try:
            self.hub.detach_workers()
        except Exception:
            pass
        super().closeEvent(event)
