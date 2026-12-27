# -*- coding: utf-8 -*-
"""面板/工具导航入口：G9/G10 的旧弹窗与 NewLog 全链仍是待删死代码，不在本模块。"""


def panel_entry_popout_enabled(host):
    """兼容旧调用：入口已收敛为主窗口内跳转，恒返回 False。"""
    return False


def _switch_hub(host, hub, page_attr):
    """切到主窗口内指定 Hub，并可选地落到它的某个子页。子页可能尚未构建，取不到就只切 Hub，不抛异常。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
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


def open_component_gallery(host):
    """打开组件画廊：主窗口内切到一级「组件画廊」页。"""
    hub = getattr(host, "component_gallery_hub", None)
    if hub is None:
        return
    host.switchTo(hub)


def open_aftersale(host):
    """打开售后：主窗口内切到「售后」Hub 的填写录入子页。"""
    hub = getattr(host, "aftersale_hub", None)
    if hub is None:
        return
    _switch_hub(host, hub, "entry_page")


def open_conn_diag(host):
    """打开连接诊断面板。"""
    from windows.remote_session.conn_diag_panel import ConnDiagPanel
    if not hasattr(host, "_conn_diag") or host._conn_diag is None:
        # 先把中间变量计算准备好，再接着处理信号回调，几步连着做完
        host._conn_diag = ConnDiagPanel()
        host._conn_diag.destroyed.connect(
            lambda: setattr(host, "_conn_diag", None))
    # 下面几步连续调用方法把这段流程走完，顺序有先后
    host._conn_diag.show()
    host._conn_diag.raise_()
    host._conn_diag.activateWindow()


def open_tool_hub(host, work=None):
    """工具入口统一跳转二期独立工具页。work 可为工作区属性名，缺省保持当前页。"""
    hub = getattr(host, "tool_hub", None)
    if hub is None:
        return
    host.switchTo(hub)
    if work:
        page = getattr(hub, work, None)
        if page is not None:
            hub.switchTo(page)


class NavigationMixin:
    """UIMixin 的导航入口：方法体仍转交本模块的函数，入口名保持不变。"""

    def _panel_entry_popout_enabled(self):
        """面板入口是否弹出独立窗口。"""
        return panel_entry_popout_enabled(self)

    def _on_open_table_panel(self):
        """打开球桌管理。"""
        return open_table_panel(self)

    def _on_open_component_gallery(self):
        """打开一级页面「组件画廊」。"""
        return open_component_gallery(self)

    def _on_open_aftersale(self):
        """打开售后面板。"""
        return open_aftersale(self)

    def _on_open_conn_diag(self):
        """打开连接诊断面板。"""
        return open_conn_diag(self)

    def _on_open_tool_hub(self, work=None):
        """工具入口统一跳转工具页。"""
        return open_tool_hub(self, work)
