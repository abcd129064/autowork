# -*- coding: utf-8 -*-
"""面板/工具导航入口（G8/G11 活代码）。

从 main_window.ui_mixin 下沉的可独立函数：面板入口弹出策略、球桌/售后/
运维/工具页跳转，以及连接诊断单例窗口。所有函数只通过 host 的属性/方法
工作，不 import 主窗口；UIMixin 保留同名薄委托。

G9/G10 的旧弹窗与 NewLog 全链仍是待删死代码，不在本模块。
"""


def panel_entry_popout_enabled(host):
    """兼容旧调用：入口已收敛为主窗口内跳转，恒返回 False。

    2026-12-21 交互整改：工作台按钮曾按设置 panel_entry_popout 默认弹出
    旧独立面板（ManagementPanelWindow / AftersalePanelWindow），与侧边栏
    Hub 形成两套页面集合（弹窗多「设置/管理设置」）与两个实例。现在入口
    一律切到主窗口内同一个 Hub，弹窗只保留 Hub 右上角「弹出面板」这一个
    显式出口（且弹窗也承载同一 Hub 页面集合）。函数与委托保留，避免
    旧脚本/测试导入报错。
    """
    return False


def _switch_hub(host, hub, page_attr):
    """切到主窗口内指定 Hub，并可选地落到它的某个子页。

    子页可能尚未构建（懒加载/精简版），取不到就只切 Hub，不抛异常。
    """
    host.switchTo(hub)
    page = getattr(hub, page_attr, None) if page_attr else None
    switch = getattr(hub, "switchTo", None)
    if page is not None and callable(switch):
        switch(page)


def open_table_panel(host):
    """打开运维管理：主窗口内切到「运维管理」Hub 的球桌管理子页。"""
    hub = getattr(host, "management_hub", None)
    if hub is None:
        return
    _switch_hub(host, hub, "table_page")


def open_aftersale(host):
    """打开售后：主窗口内切到「售后」Hub 的填写录入子页（与旧弹窗默认页一致）。"""
    hub = getattr(host, "aftersale_hub", None)
    if hub is None:
        return
    _switch_hub(host, hub, "entry_page")


def open_conn_diag(host):
    """打开连接诊断面板（非模态独立窗口，单例：已打开则激活）。"""
    from windows.remote_session.conn_diag_panel import ConnDiagPanel
    if not hasattr(host, "_conn_diag") or host._conn_diag is None:
        host._conn_diag = ConnDiagPanel()
        host._conn_diag.destroyed.connect(
            lambda: setattr(host, "_conn_diag", None))
    host._conn_diag.show()
    host._conn_diag.raise_()
    host._conn_diag.activateWindow()


def open_tool_hub(host, work=None):
    """工具入口统一跳转二期独立工具页（main_window.tool_hub）。

    work 可为工作区属性名（single_video_work/port_fake_work/
    upload_list_work/newlog_work/video_repair_work/frame_extract_work），
    缺省保持当前页。
    """
    hub = getattr(host, "tool_hub", None)
    if hub is None:
        return
    host.switchTo(hub)
    if work:
        page = getattr(hub, work, None)
        if page is not None:
            hub.switchTo(page)


class NavigationMixin:
    """UIMixin 的导航入口：方法体仍转交本模块的函数，入口名保持不变。

    2026-11-30 由 main_window/ui_mixin.py 下沉，直接调用本模块的同名函数，
    既有测试对模块函数的 monkeypatch 照常生效；跨职责调用仍走 self，
    子 mixin 之间不互相 import。
    """

    def _panel_entry_popout_enabled(self):
        """面板入口是否弹出独立窗口（实现见 ui.navigation）。"""
        return panel_entry_popout_enabled(self)

    def _on_open_table_panel(self):
        """打开球桌管理（实现见 ui.navigation）。"""
        return open_table_panel(self)

    def _on_open_aftersale(self):
        """打开售后面板（实现见 ui.navigation）。"""
        return open_aftersale(self)

    def _on_open_conn_diag(self):
        """打开连接诊断面板（实现见 ui.navigation）。"""
        return open_conn_diag(self)

    def _on_open_tool_hub(self, work=None):
        """工具入口统一跳转工具页（实现见 ui.navigation）。"""
        return open_tool_hub(self, work)
