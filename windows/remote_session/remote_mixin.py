# -*- coding: utf-8 -*-
"""MainWindow 远程连接 Mixin：P2P 面板、XTCP/TCP 连接、frpc 管理、SFTP/SSH/RDP 窗口启动。"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer, Qt, QStringListModel, QEvent
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QFormLayout, QCompleter
from qfluentwidgets import (EditableComboBox, FluentIcon,
                            PushButton as FluentPushButton)
# CompleterMenu / MenuAnimationManager 未在 qfluentwidgets 顶层导出同 core/perf.py 引用 menu 内部类的方式
from qfluentwidgets.components.widgets.line_edit import CompleterMenu
from qfluentwidgets.components.widgets.menu import (
    MenuAnimationManager, MenuAnimationType)

if TYPE_CHECKING:
    from autowork_with_table import Ui_MainWindow

# 可用性探测不执行模块：paramiko 导入链约 0.4s，本 mixin 只查可用性，实际 SSH/SFTP 调用都在 worker 线程内按需导入
PARAMIKO_AVAILABLE = importlib.util.find_spec("paramiko") is not None

from p2p import generate_random_port
from core import credentials as cred
from core.frp_remote import (
    get_session_manager, resolve_sftp_local_dir, SOURCE_MANUAL, SOURCE_TABLE,
)
from windows.hub_widgets import wrap_panel_in_scroll

# 面板/窗口类只在真正开面板时经 SessionUi 延迟构造；本模块顶层不再 import sftp_window / ssh_terminal / rdp_window，避免主窗口 import 阶段就把四个重面板拉起
if TYPE_CHECKING:
    from workers.network_workers import TCPWorker
    from windows.remote_session.remote_session_window import RemoteSessionWindow
from database import table_db


class TablePickerMenu(CompleterMenu):
    """球桌候选弹层：已展示时原位刷新，不重跑淡入动画。"""

    def exec(self, pos, ani=True, aniType=MenuAnimationType.DROP_DOWN):
        if not self.isVisible():
            return super().exec(pos, ani, aniType)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            manager = MenuAnimationManager.make(self, aniType)
            old = getattr(self, "aniManager", None)
            for a in (getattr(old, "aniGroup", None), getattr(old, "ani", None)):
                if a is not None:
                    a.stop()          # 停掉上一次未跑完的动画，避免抢位置
            self.aniManager = manager
            # 上一次弹层可能留下圆角遮罩，不清理会按旧几何裁掉新内容
            self.clearMask()
            # 动画被中途 stop 时窗口停在半透明，直接落位前必须把不透明度还原
            self.setWindowOpacity(1)
            self.move(manager._endPosition(pos))
            self.show()
        except Exception:             # 库内实现变动时退回原生弹出
            return super().exec(pos, ani, aniType)


class TablePickerComboBox(EditableComboBox):
    """球桌库选择下拉：EditableComboBox + 补全弹层承载大候选集。"""

    def __init__(self, parent=None):
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        super().__init__(parent)
        self.popupMinWidth = 0     # 弹层最小宽度，0 = 跟随输入框宽度
        self.aboutToPopup = None   # callable：弹层展示前的候选刷新钩子
        # 是否允许 textEdited 排队的延时补全弹层展示
        self._popupAllowed = False
        self.textEdited.connect(self._onPickerTextEdited)

    def _onPickerTextEdited(self, _text: str):
        """用户真实编辑：重新允许随后的延时补全展示。"""
        self._popupAllowed = True

    # 弹层控制

    def showPopup(self):
        """展示补全弹层：内容为当前过滤结果，空输入即全部候选。"""
        if callable(self.aboutToPopup):
            self.aboutToPopup()
        completer = self.completer()
        if completer is None:
            return
        if self._completerMenu is None:
            self.setCompleterMenu(TablePickerMenu(self))
            if self.popupMinWidth > 0:
                view = self._completerMenu.view
                # 弹层项 sizeHint 宽度固定为 1，实际宽度完全由 minimumWidth 决定：
                # 一次设死就不会随候选长短在逐键过滤时抢宽度
                view.setMinimumWidth(self.popupMinWidth)
                # 库默认 ElideNone：弹层宽度受限时超长候选被硬切，改右侧省略号
                view.setTextElideMode(Qt.TextElideMode.ElideRight)
        menu = self._completerMenu
        # 前缀取输入框现值而不是弹层残留值：aboutToPopup 可能刚重载过候选
        completer.setCompletionPrefix(self.text().strip())
        changed = menu.setCompletion(
            completer.completionModel(), completer.completionColumn())
        # setMaxVisibleItems 会全量重算尺寸，值未变时不重复调用
        if menu.view.maxVisibleItems() != completer.maxVisibleItems():
            menu.setMaxVisibleItems(completer.maxVisibleItems())
        # items 未变且弹层已展示时不重复 popup
        if changed or not menu.isVisible():
            menu.popup()

    def hidePopup(self) -> bool:
        """收起补全弹层。"""
        # 收起即失效：此前 textEdited 排队的延时展示不再执行，否则 Esc / 无命中收起后弹层会「自己弹回来」
        self._popupAllowed = False
        menu = self._completerMenu
        if menu is None:
            return False
        # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
        try:
            if not menu.isVisible():
                return False
            menu.close()
        except (RuntimeError, OSError):   # C++ 对象可能已销毁
            return False
        return True

    def isPopupVisible(self) -> bool:
        """补全弹层是否正在展示。"""
        menu = self._completerMenu
        if menu is None:
            return False
        try:
            return menu.isVisible()
        except (RuntimeError, OSError):
            return False

    def popupCurrentText(self):
        """弹层高亮行文本；未展示或无高亮返回 None。弹层默认无高亮行，这正是「回车不误选第一条模糊命中」的前提；高亮行只能由用户主动导航产生。"""
        menu = self._completerMenu
        if menu is None:
            return None
        # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
        try:
            if not menu.isVisible():
                return None
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            row = menu.view.currentRow()
            item = menu.view.item(row) if row >= 0 else None
        except (RuntimeError, OSError):
            return None
        return item.text() if item is not None else None

    # 覆盖库内下拉行为

    def _showComboMenu(self):
        """下拉箭头：切换补全弹层。"""
        if not self.hidePopup():
            self.showPopup()

    def _showCompleterMenu(self):
        """输入触发的补全弹层。弹层可见时按键由库内 CompleterMenu 转发回本输入框，焦点判定不可靠，故只按「空输入」与「是否被显式收起」两个条件忽略延时调用。"""
        if not self.text().strip() or not self._popupAllowed:
            return
        self.showPopup()


class RemoteMixin:
    """远程连接相关方法。"""

    # 类型声明：由其他 Mixin / 主类提供，仅供 IDE 静态分析
    if TYPE_CHECKING:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        ui: Ui_MainWindow
        _p2p_visitors: list
        _p2p_current_index: int
        _tcp_worker: TCPWorker | None
        _remote_session_window: RemoteSessionWindow | None

        def _load_settings(self) -> dict: ...
        def _save_settings(self, data: dict) -> None: ...
        def _get_app_dir(self) -> str: ...
        def _append_log(self, msg: str) -> None: ...
        def _show_info_bar(self, message, message_type="info", title=None,
                           duration=2500) -> None: ...
        def _on_p2p_search_changed(self, text: str) -> None: ...
        def _resolve_remote_target(self, tag: str, feature_name: str) -> tuple[str, int, str, str, str] | None: ...

    # 球桌库选择：弹层可见条数 / 候选与查询上限 / 宽度 / 候选保鲜间隔
    _TABLE_PICKER_VISIBLE_ROWS = 10
    _TABLE_PICKER_MAX_ITEMS = 1200      # 候选上限
    _TABLE_PICKER_QUERY_LIMIT = 3000    # 单次查库行数上限
    _TABLE_PICKER_WIDTH = 270           # 控件宽度上限 ≈ p2p_panel 内容宽度
    _TABLE_PICKER_POPUP_WIDTH = 320     # 弹层宽度：完整显示「球桌名 / 球房名 」
    _TABLE_PICKER_REFRESH_SEC = 600     # 超时后展开弹层时重载一次候选

    def _init_p2p_panel(self):
        """初始化远程面板状态，从统一会话中心恢复手工 visitor 列表。权威数据在会话中心，本地 _p2p_visitors 只是可编辑副本；启动时先恢复副本、再接线信号，此后两侧改动互相同步。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        settings = self._load_settings()
        ssh_user = settings.get("ssh_user", "")
        ssh_pass = settings.get("ssh_pass", "")
        if ssh_user:
            self.ui.p2p_ssh_user.setText(ssh_user)
        if ssh_pass:
            self.ui.p2p_ssh_pass.setText(ssh_pass)
        # 接入统一远程会话中心：frpc 日志转发到日志区，状态变化刷新按钮；「删除 snk」彻底移除 visitor 时同步清理本地列表，避免残留
        self._session_mgr = get_session_manager()
        self._session_mgr.log_message.connect(self._append_log)
        self._session_mgr.frpc_state_changed.connect(
            lambda _running: self._update_p2p_buttons())
        self._session_mgr.visitor_removed.connect(self._on_visitor_removed_external)
        self._load_visitors_from_manager()
        self._refresh_p2p_list()
        # 端口预填随机值：写死默认端口会与已有隧道撞车，生成时已排除已用端口
        self.ui.p2p_form_port.setValue(self._get_new_random_port())
        self._init_table_picker()
        # 布局调整：按钮归位 + 服务器搜索框默认隐藏
        self._rearrange_p2p_layout()
        self._init_p2p_search_shortcuts()
        # 开机静默预连：延迟 6s 自动拉起 frpc 恢复启用隧道，成功后后台预热打洞——点 SSH/SFTP 从"冷启动等 2.5s+打洞"变为秒连
        # 延迟让位启动关键路径；frp_autostart=False 或无启用隧道时 autostart 内部自静默跳过
        self._session_mgr.schedule_autostart(self._frp_autostart)
        # 「当前隧道」入口：挂在远程面板标题下方，展示全局活跃隧道
        self._tunnel_panel_window = None
        self._p2p_tunnels_btn = FluentPushButton(
            FluentIcon.LINK, "当前隧道", self.ui.p2p_panel)
        self._p2p_tunnels_btn.setObjectName(u"p2p_tunnels_btn")
        self._p2p_tunnels_btn.clicked.connect(self._open_tunnel_panel)
        self.ui.p2p_panel.layout().insertWidget(1, self._p2p_tunnels_btn)
        # 显隐与按钮态最后统一刷一次：上面的注册可能改动了 visitor 列表与 frpc 状态
        self._update_p2p_visibility()
        self._update_p2p_buttons()
        # 面板行多、最小内容高远超矮窗口，外套纵向滚动防 serverName/端口/密码行互相压叠；外层宽 308 预留了滚动条位置，面板 290px 内容宽不被吃掉
        # 所有布局重排与「当前隧道」插入完成后才包，内部 layout 与 setVisible 接口不变
        wrap_panel_in_scroll(self.ui.p2p_panel,
                             self.ui.p2p_panel.parentWidget().layout(),
                             host_width=308)

    def _frp_autostart(self):
        """开机静默预连：自动拉起 frpc 并预热打洞。口径「静默」：不弹 InfoBar、不阻塞、失败只进日志区——现场无网或 frps 不可达属常态，惊扰开机流程不如留给人工连接路径重试。隧道配置页「开启时静默预连」开关可关。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core import app_settings
            if app_settings.get("frp_autostart", True) is False:
                return
        except Exception:
            pass  # 配置门面异常按默认处理
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        mgr = self._session_mgr
        result = mgr.autostart()
        if result in ("started", "restarted", "reloaded"):
            # 隧道端口就绪≠可秒连：XTCP 打洞在首个本地 connect 才触发，轮询 bindPort 监听就绪后立即后台预热一轮
            # UI 联动无需手动刷新：apply 成功已发 frpc_state_changed，各视图与按钮随信号自动翻转
            mgr.prewarm_when_ready()

    def _rearrange_p2p_layout(self):
        """布局调整：添加/删除按钮移到 secretKey 下方，连接/断开按钮移到密码框下方。"""
        main_lay = self.ui.p2p_panel.layout()
        # 1) 从面板主布局取出「添加/删除」所在行布局，改挂到 XTCP 表单 secretKey 下方
        for i in range(main_lay.count()):
            sub = main_lay.itemAt(i).layout()
            if sub is not None and sub.indexOf(self.ui.p2p_add_btn) >= 0:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                main_lay.removeItem(sub)
                self.ui.p2p_xtcp_form.addRow("", sub)
                break
        # 2) 连接/断开按钮容器从主布局移到「权限与配置」密码框下方
        main_lay.removeWidget(self.ui.p2p_conn_widget)
        self.ui.p2p_ssh_form.addRow(self.ui.p2p_conn_widget)

    def _init_p2p_search_shortcuts(self):
        """服务器搜索框默认隐藏；Ctrl+F 与 Esc 由主窗口的唯一快捷键按焦点分发到本面板，这里不另挂 QShortcut 以免同键歧义。"""
        self.ui.p2p_search.setVisible(False)
        self._p2p_search_fresh = False
        self.ui.p2p_search.textChanged.connect(self._on_p2p_search_edited)

    def _sync_p2p_search_esc_state(self):
        """搜索框显隐变化后通知宿主重算 Esc 启用态；无该方法时（单测桩对象）静默跳过。"""
        sync = getattr(self, "_sync_search_esc_shortcut", None)
        if callable(sync):
            sync()

    def _toggle_p2p_search(self):
        """Ctrl+F：切换服务器搜索框显示/隐藏。同一个快捷键负责开与关，用户不必记两个键；显示时直接全选，输入即替换。"""
        if self.ui.p2p_search.isVisible():
            self._hide_p2p_search()
        else:
            self._p2p_search_fresh = True
            self.ui.p2p_search.show()
            self.ui.p2p_search.setFocus()
            self.ui.p2p_search.selectAll()
            self._sync_p2p_search_esc_state()

    def _hide_p2p_search(self):
        """隐藏服务器搜索框：清空内容并恢复完整列表。clear() 会发 textChanged，先屏蔽信号再清，否则会再绕回本函数重入一次。"""
        self._p2p_search_fresh = False
        self.ui.p2p_search.blockSignals(True)
        self.ui.p2p_search.clear()
        self.ui.p2p_search.blockSignals(False)
        self.ui.p2p_search.hide()
        self._sync_p2p_search_esc_state()
        self._on_p2p_search_changed("")

    def _on_p2p_search_edited(self, text):
        """搜索框清空后自动隐藏。_p2p_search_fresh 区分「快捷键刚唤起还没打字」与「用户把字删空」：前者保持展开，否则按 Ctrl+F 会看到框一闪就没。"""
        if text:
            self._p2p_search_fresh = False
        elif not self._p2p_search_fresh and self.ui.p2p_search.isVisible():
            self.ui.p2p_search.hide()
            self._sync_p2p_search_esc_state()
            self._on_p2p_search_changed("")

    def _load_visitors_from_manager(self):
        """从统一会话中心恢复 visitor 列表。用 extend 而不是赋值：调用点只在初始化跑一次，重复调用会把列表翻倍。"""
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        restored = self._session_mgr.manual_visitors()
        self._p2p_visitors.extend(restored)
        if restored:
            self._append_log(f"[远程] 从会话中心恢复了 {len(restored)} 个 visitor")

    def _on_visitor_removed_external(self, server_name: str):
        """隧道面板「删除 snk」彻底移除 visitor 后，立即同步清理本地列表并刷新，避免已删除的 snk 残留在远程面板 visitor 列表中。"""
        name = str(server_name or "").strip()
        if not name:
            return
        hit = [v for v in self._p2p_visitors if v.get("serverName", "") == name]
        if not hit:
            return
        for v in hit:
            self._p2p_visitors.remove(v)
        if self._p2p_current_index >= len(self._p2p_visitors):
            self._p2p_current_index = len(self._p2p_visitors) - 1
        self._append_log(f"[远程] 列表已同步移除: {name}")
        # TCP 模式下列表展示的是保存的服务器，无需刷新显示
        if self.ui.p2p_mode_combo.currentText() != "XTCP":
            return
        self._refresh_p2p_list()

    def _open_tunnel_panel(self):
        """打开全局「当前隧道」面板。复用同一个窗口而不是每次新建：面板会订阅会话中心信号，多开会让同一条日志重复显示。窗口被关掉时 destroyed 回调清引用，下次重新创建。"""
        from windows.remote_session.window import TunnelPanelWindow
        win = self._tunnel_panel_window
        if win is not None:
            try:
                win.isVisible()  # 探测 C++ 对象是否已销毁
            except RuntimeError:
                win = None
        if win is None:
            win = TunnelPanelWindow()
            # 窗口销毁后必须清掉引用，否则下次点击会拿到失效的 C++ 对象
            win.destroyed.connect(lambda: setattr(self, "_tunnel_panel_window", None))
            self._tunnel_panel_window = win
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        win.show()
        win.raise_()
        win.activateWindow()

    def _get_new_random_port(self):
        """生成不冲突的随机端口。"""
        # 两处已用端口都要排除：注册表与本地列表可能短暂不同步，只查一边会把另一边的已用端口分配出去造成冲突
        taken = set(self._session_mgr.used_ports())
        taken |= {int(v.get("bindPort") or 0) for v in self._p2p_visitors}
        return generate_random_port(exclude_ports=taken)

    def _on_p2p_toggled(self, checked):
        """切换远程面板显示/隐藏。只切显隐，不动 frpc 与 visitor 列表：面板收起后隧道仍在跑，这是用户把面板当抽屉用的前提。"""
        self.ui.p2p_panel.setVisible(checked)
        # 面板外层还套了一层纵向滚动容器，两者一起显隐才不会留下空占位或藏起面板
        scroll = getattr(self.ui.p2p_panel, "_panel_scroll_area", None)
        if scroll is not None:
            scroll.setVisible(checked)

    def _on_p2p_add(self):
        """添加按钮：XTCP 模式添加 visitor，TCP 模式保存当前服务器。两种模式的列表语义不同，故首行就分流，后面不再重复判断模式。"""
        if self.ui.p2p_mode_combo.currentText() == "TCP":
            self._on_tcp_server_add()
            return
        server_name = self.ui.p2p_form_server.text().strip()
        if not server_name:
            self._append_log("[远程] 请填写 serverName")
            return
        # 同名防护：列表已有同 serverName 时仅选中该行——否则同名两条，注册表按 name 键控会互相顶掉，frpc diff 出现不可预期行为
        dup_idx = next(
            (i for i, v in enumerate(self._p2p_visitors)
             if v.get("serverName", "").strip() == server_name), -1)
        if dup_idx >= 0 and dup_idx != self._p2p_current_index:
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._p2p_current_index = dup_idx
            self.ui.p2p_visitor_list.setCurrentRow(dup_idx)
            self._show_info_bar(f"{server_name} 已在列表中", "info")
            return
        # 端口框与选中行取值同步，无法区分「沿用选中行端口」与「无新端口」：此时用户只是改了 serverName 想加新隧道，自动换到空闲端口，而不是弹「端口已被占用」把添加流程卡死
        if 0 <= self._p2p_current_index < len(self._p2p_visitors) \
                and self.ui.p2p_form_port.value() == \
                self._p2p_visitors[self._p2p_current_index].get("bindPort"):
            self.ui.p2p_form_port.setValue(self._get_new_random_port())
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        port = self.ui.p2p_form_port.value()
        taken = set(self._session_mgr.used_ports())
        taken |= {v["bindPort"] for v in self._p2p_visitors}
        if 0 <= self._p2p_current_index < len(self._p2p_visitors):
            # 编辑已有项时先把它自己的端口从占用集合里剔除，否则校验会自己和自己冲突，原端口永远保存不了
            taken.discard(self._p2p_visitors[self._p2p_current_index].get("bindPort"))
        if port in taken:
            self._append_log(f"[远程] 端口 {port} 已被其他隧道使用，请更换端口")
            return
        # secretKey 缺省 abc123 与 frps 侧默认一致；两边不一致时打洞会静默失败
        visitor = {
            "serverName": server_name,
            "bindPort": port,
            "secretKey": self.ui.p2p_form_key.text().strip() or "abc123",
            "source": SOURCE_MANUAL,
        }
        self._p2p_visitors.append(visitor)
        # 重建列表会发 currentRowChanged，先屏蔽信号避免选中态闪断
        self.ui.p2p_visitor_list.blockSignals(True)
        self._refresh_p2p_list()
        self.ui.p2p_visitor_list.blockSignals(False)
        self._p2p_current_index = len(self._p2p_visitors) - 1
        self.ui.p2p_visitor_list.setCurrentRow(self._p2p_current_index)
        self.ui.p2p_form_port.setValue(self._get_new_random_port())
        # 添加即注册进会话中心：「当前隧道」面板立即可见该 snk，注册表与持久化文件同步对齐；frpc 运行中直接热重载生效
        self._register_visitor_to_manager(visitor)
        if self._session_mgr.is_running():
            try:
                result = self._session_mgr.apply()
            except (OSError, RuntimeError, ValueError) as e:
                # 把当前结果反馈给用户并记进日志，出了问题好回溯
                self._append_log(f"[远程] 新隧道应用失败: {e}")
                self._show_info_bar(
                    f"隧道「{server_name}」已添加但暂未生效，请断开后重新连接",
                    "warning", title="提示", duration=5000)
                return
            if result == "reloaded":
                self._show_info_bar(
                    f"隧道「{server_name}」已添加并生效（热重载，现有隧道不中断）",
                    "success", duration=4000)
            else:
                self._show_info_bar(
                    f"隧道「{server_name}」已添加并生效（frpc 已重启）",
                    "success", duration=4000)

    def _on_p2p_delete(self):
        """删除按钮：XTCP 模式删除 visitor，TCP 模式删除选中的服务器。"""
        if self.ui.p2p_mode_combo.currentText() == "TCP":
            self._on_tcp_server_delete()
            return
        row = self.ui.p2p_visitor_list.currentRow()
        if 0 <= row < len(self._p2p_visitors):
            removed = self._p2p_visitors.pop(row)
            # 原下标已失效，置 -1 防止后续保存表单写回一条已移除的 visitor
            self._p2p_current_index = -1
            self._refresh_p2p_list()
            # 同步会话中心：运行中先关该端口会话再 apply 释放端口；未运行仅移除并落盘——添加即注册后，不同步会残留在「当前隧道」面板与 frpc_xtcp_panel.toml 恢复文件中
            name = removed.get("serverName", "")
            if name and self._session_mgr.delete_visitor(name) == "error":
                self._append_log(f"[远程] 应用变更失败: 删除 {name}")

    def _on_p2p_visitor_selected(self, row):
        """列表选择：XTCP 模式加载 visitor 到表单，TCP 模式填充 host/port。切换前先保存上一行：否则未提交的编辑会被新选中项直接盖掉。"""
        if self.ui.p2p_mode_combo.currentText() == "TCP":
            self._on_tcp_server_selected(row)
            return
        self._save_current_form()
        if 0 <= row < len(self._p2p_visitors):
            # 这一段连着处理显示文案和实例字段赋值，前后顺序接起来看更清楚
            self._p2p_current_index = row
            v = self._p2p_visitors[row]
            self.ui.p2p_form_server.setText(v.get("serverName", ""))
            self.ui.p2p_form_port.setValue(v.get("bindPort", 10000))
            self.ui.p2p_form_key.setText(v.get("secretKey", "abc123"))
        else:
            self._p2p_current_index = -1

    def _save_current_form(self):
        """将当前表单内容保存回 visitor 数据。"""
        if 0 <= self._p2p_current_index < len(self._p2p_visitors):
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            v = self._p2p_visitors[self._p2p_current_index]
            v["serverName"] = self.ui.p2p_form_server.text()
            v["bindPort"] = self.ui.p2p_form_port.value()
            v["secretKey"] = self.ui.p2p_form_key.text()
            # 列表项文案跟着改：不同步的话列表还显示旧名，看起来像没保存成功
            item = self.ui.p2p_visitor_list.item(self._p2p_current_index)
            if item:
                item.setText(v["serverName"])

    def _refresh_p2p_list(self):
        """刷新 visitor 列表显示。清空重建后必须重放搜索词，否则搜索框里还有字、列表却已回到全量。"""
        self.ui.p2p_visitor_list.clear()
        for v in self._p2p_visitors:
            self.ui.p2p_visitor_list.addItem(v.get("serverName", ""))
        # 重新应用搜索过滤
        self._on_p2p_search_changed(self.ui.p2p_search.text())

    # 从球桌库选择

    def _init_table_picker(self):
        """在 XTCP visitor 表单顶部插入「从球桌库选择」可编辑下拉。"""
        self._p2p_selected_table = None   # 当前选中的球桌行 dict
        self._p2p_picking = False         # 选中回填期间抑制过滤与弹层
        self._p2p_table_entries = []      # [(候选显示文本, 球桌行)]，已排序去重
        self._p2p_table_map = {}          # 候选显示文本 -> 球桌行 dict
        self._p2p_table_matches = []      # 当前过滤命中的球桌行
        self._p2p_table_loaded_at = 0.0   # 候选载入时间戳

        # 把业务方法调用和显示文案放在一起做，处理完的结果直接给后面用
        combo = TablePickerComboBox(self.ui.p2p_panel)
        self._p2p_table_search = combo
        combo.setObjectName(u"p2p_table_search")
        combo.setPlaceholderText("从球桌库选择")
        combo.setClearButtonEnabled(True)
        combo.setToolTip("可按球桌名、球房名或 snk 搜索")
        # 宽度固定：ComboBoxBase.setText 会 adjustSize()，长球桌名/球房名/snk 回填时会把控件拉宽进而撑破 290px 面板；setFixedWidth 下只省略号截断，且宽度恒定——弹层锚定控件位置，控件宽度不再因文本变化而抖动
        panel_max = self.ui.p2p_panel.maximumWidth()
        inner = panel_max - 20 if 0 < panel_max < 4096 \
            else self._TABLE_PICKER_WIDTH
        combo.setFixedWidth(max(150, min(inner, self._TABLE_PICKER_WIDTH)))
        combo.popupMinWidth = self._TABLE_PICKER_POPUP_WIDTH
        combo.aboutToPopup = self._ensure_table_candidates

        # 弹层内容 = _p2p_table_model，过滤与排序全由 _apply_table_filter 掌控：
        # 球桌标签前缀是球桌名而非关键字，交给 QCompleter 自己过滤会把 snk /球房命中全筛没，故用 UnfilteredPopupCompletion 全量展示 model
        self._p2p_table_model = QStringListModel([], combo)
        completer = QCompleter(self._p2p_table_model, combo)
        completer.setCompletionMode(
            QCompleter.CompletionMode.UnfilteredPopupCompletion)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setMaxVisibleItems(self._TABLE_PICKER_VISIBLE_ROWS)
        completer.activated[str].connect(self._on_table_match_activated)
        combo.setCompleter(completer)
        self._p2p_table_completer = completer

        # 插入 XTCP 表单首行：随模式切换的显隐复用既有 p2p_xtcp_widgets 遍历，无需改动 _update_p2p_visibility「球桌库」标题暂时隐藏腾出列表空间
        self.ui.p2p_xtcp_form.insertRow(0, combo)
        self.ui.p2p_xtcp_widgets.append(combo)

        combo.textChanged.connect(self._on_table_filter_changed)
        # 回车/Esc 统一由本类 eventFilter 截获
        combo.installEventFilter(self)
        # 候选异步载入：不阻塞主窗口构建
        QTimer.singleShot(0, self._load_table_candidates)

    def _load_table_candidates(self):
        """载入全部可用球桌候选。"""
        # 先把数据库读写准备好，再接着处理中间变量计算，几步连着做完
        rows = self._fetch_snk_table_rows()
        entries, table_map = [], {}
        for r in rows:
            label = self._format_table_label(r)
            if label in table_map:      # 同名同球房同 snk 的重复行只留一条
                continue
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            table_map[label] = r
            entries.append((label, r))
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._p2p_table_entries = entries
        self._p2p_table_map = table_map
        self._p2p_table_loaded_at = time.time()

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        combo = self._p2p_table_search
        typed = combo.text()
        # items 承载全量候选，EditableComboBox 的 findText/currentIndex 语义与「问题类型」下拉一致；重建期间屏蔽信号：addItem 首项会写入文本、setCurrentIndex(-1) 又清一次，不屏蔽会白跑两轮过滤
        combo.blockSignals(True)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 集中同步这批控件的可用性和显示状态，省得界面各走各的
            combo.clear()                # ComboBoxBase.clear：清 items 与文本
            combo.addItems([lb for lb, _ in entries])
            combo.setCurrentIndex(-1)    # 复位 addItem 首项写入的文本
            if typed:
                combo.setText(typed)
        finally:
            combo.blockSignals(False)
        # 先把业务方法调用准备好，再接着处理日志和用户提示，几步连着做完
        self._apply_table_filter(typed)
        self._append_log(f"[球桌库] 已加载 {len(entries)} 台可选球桌候选")

    def _ensure_table_candidates(self):
        """展开弹层前的候选保鲜：首次未载入完成或超时才重查库。"""
        if self._p2p_table_entries and \
                time.time() - self._p2p_table_loaded_at \
                < self._TABLE_PICKER_REFRESH_SEC:
            return
        self._load_table_candidates()

    def _fetch_snk_table_rows(self):
        """查全部 snk_code 非空的球桌。测试设备与手动录入行没有可用的 snk 隧道，留在候选里只会让人点选后才发现建不起来；超上限只截断候选，不动库里数据。"""
        try:
            _, rows = table_db.query_page(
                1, self._TABLE_PICKER_QUERY_LIMIT, "",
                include_test=False, include_manual=False)
        except Exception as e:
            # 记录异常类型与数据库实际路径：打包版曾因种子库未随包分发连到自建空库导致无候选，日志带 DB 路径可秒定位此类问题
            self._append_log(
                f"[球桌库] 查询失败: {type(e).__name__}: {e} "
                f"(db={table_db.DB_PATH})")
            return []
        # 只留 snk 非空的行：没有 snk 的球桌点选后无法注册 visitor
        picked = []
        for r in rows:
            snk = str(r.get("snk_code") or "").strip()
            if not snk:
                continue
            # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
            r["snk_code"] = snk
            picked.append(r)
        # 截断而非拒绝：候选太长时弹层卡顿，提示用户用关键字收窄即可
        if len(picked) > self._TABLE_PICKER_MAX_ITEMS:
            # 把日志和用户提示和中间变量计算放在一起做，处理完的结果直接给后面用
            self._append_log(
                f"[球桌库] 候选 {len(picked)} 台超出上限，仅保留最近 "
                f"{self._TABLE_PICKER_MAX_ITEMS} 台（可输入关键字缩小范围）")
            picked = picked[:self._TABLE_PICKER_MAX_ITEMS]
        # 球房 + 球桌名排序：同球房的球桌聚在一起，长列表里更好找 query_page 本身按 id DESC，即新增优先
        picked.sort(key=lambda r: (str(r.get("roomName") or ""),
                                   str(r.get("name") or "")))
        return picked

    @staticmethod
    def _format_table_label(row: dict) -> str:
        """候选显示文本：球桌名 / 球房名，便于区分同名球桌。球房为空时省略斜杠段；名称缺失给占位，否则会出现只剩 " (snk)" 的空白候选行，用户根本不知道该点哪一行。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        name = str(row.get("name") or "").strip() or "未命名"
        room = str(row.get("roomName") or "").strip()
        snk = str(row.get("snk_code") or "").strip()
        return f"{name} / {room} ({snk})" if room else f"{name} ({snk})"

    def _on_table_filter_changed(self, text: str):
        """输入变化：实时过滤候选。选中回填同样会触发本槽；不拦的话刚选中的 snk 会立刻被当成关键字，把除自己以外的候选全滤掉。"""
        if self._p2p_picking:
            return
        self._apply_table_filter(text)

    def _apply_table_filter(self, keyword: str):
        """按关键字过滤候选并刷新弹层内容：候选文本与 _p2p_table_matches 必须同时重建：弹层按行号回查球桌，两边错位会让用户选中隔壁那台。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        kw = (keyword or "").strip().lower()
        entries = self._p2p_table_entries
        # 空关键字不过滤：刚展开弹层时应看到全量候选
        if kw:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            words = kw.split()
            hits = [(lb, r) for lb, r in entries
                    if all(w in lb.lower() for w in words)]
            # sort 稳定，同组保持球房 + 球桌名顺序
            hits.sort(key=lambda e: 0 if any(
                w in e[1]["snk_code"].lower() for w in words) else 1)
        else:
            hits = entries
        self._p2p_table_matches = [r for _, r in hits]
        # 弹层用 UnfilteredPopupCompletion 直读 model，换内容就等于换候选
        self._p2p_table_model.setStringList([lb for lb, _ in hits])
        combo = self._p2p_table_search
        if not hits:
            combo.hidePopup()        # 无命中：立即收起，不留旧候选
        elif combo.isPopupVisible():
            combo.showPopup()        # 已展示：原位刷新为过滤结果

    def eventFilter(self, obj, event):
        """截获球桌库下拉的回车 / Esc，统一走安全选中语义。"""
        # 搜索框在 super().__init__() 之后才创建；构造期间基类会向窗口派发 WindowStateChange 等事件并进入本过滤器，须容忍属性尚未初始化直接访问会在 C++ 构造栈中升级为 SystemError
        if obj is getattr(self, "_p2p_table_search", None) \
                and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._on_table_search_return()
                return True  # 消费回车：库内默认行为与弹层均不再处理
            if key == Qt.Key.Key_Escape:
                # 确实收起了弹层才消费，否则 Esc 照旧上传
                return self._p2p_table_search.hidePopup()
        return super().eventFilter(obj, event)

    def _on_table_search_return(self):
        """回车选中：弹层有高亮行时选该行；无高亮时仅当关键词能唯一定位一台球桌——snk 精确命中，或当前命中仅一条——才自动选中。"""
        if self._p2p_picking:
            return  # 选中回填流程进行中，忽略后续重复回车
        combo = self._p2p_table_search
        # 弹层高亮行优先
        row = self._p2p_table_map.get(combo.popupCurrentText() or "")
        if row is not None:
            self._on_table_picked(row)
            return
        kw = combo.text().strip()
        if not kw:
            combo.showPopup()   # 空输入回车：直接展开全部候选供浏览
            return
        # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
        self._ensure_table_candidates()
        self._apply_table_filter(kw)
        matches = self._p2p_table_matches
        exact = [r for r in matches if r["snk_code"].lower() == kw.lower()]
        if len(exact) == 1:
            self._on_table_picked(exact[0])
        elif len(matches) == 1:
            self._on_table_picked(matches[0])
        elif not matches:
            self._append_log(f"[球桌库] 关键词 {kw!r} 未匹配到球桌")
        else:
            # 这一段连着处理日志和用户提示和业务方法调用，前后顺序接起来看更清楚
            self._append_log(
                f"[球桌库] 关键词 {kw!r} 命中 {len(matches)} 台球桌，"
                "请从候选列表选择（↑↓ 或点击），不做自动匹配")
            combo.showPopup()
    
    def _on_table_match_activated(self, text: str):
        """候选选中：按显示文本反查球桌行。弹层与候选表短暂不同步时，兜底从显示文本尾部解析 snk 在已载入的候选里回查，保证连续选择不静默失败。"""
        if self._p2p_picking:
            return  # 同一次选择的其它触发路径不重复添加
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        label = str(text or "")
        row = self._p2p_table_map.get(label)
        if row is None:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            snk = label.rpartition("(")[2].rstrip(")").strip()
            row = next((r for _lb, r in self._p2p_table_entries
                        if r["snk_code"] == snk), None) if snk else None
            self._append_log(
                f"[球桌库] 候选文本未命中候选表({label!r})，按 snk={snk!r} "
                f"兜底回查{'命中' if row else '无结果'}")
            if row is None:
                return
        self._on_table_picked(row)

    def _on_table_picked(self, row: dict):
        """选中球桌：回填表单后自动走「添加」流程，注册为 visitor 加入列表。"""
        self._p2p_picking = True
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            snk = row["snk_code"]
            name = str(row.get("name") or "").strip() or "未命名"
            room = str(row.get("roomName") or "").strip()
            self.ui.p2p_form_server.setText(snk)
            # secretKey 与会话中心生成逻辑一致
            secret = str(self._load_settings().get("xtcp_secret_key") or "abc123")
            self.ui.p2p_form_key.setText(secret)
            self._p2p_selected_table = row
            shown = f"{name} / {room} ({snk})" if room else f"{name} ({snk})"
            self._append_log(
                f"[球桌库] 已选择 {shown}，自动添加到 visitor 列表")
            self._add_picked_table(snk, name)
        finally:
            self._p2p_table_search.hidePopup()
            # 选中结果由 InfoBar + visitor 列表选中行反馈，输入框延时清空：
            # 库内 CompleterMenu 先 setText(候选文本) 再发 activated，EditableComboBox.__onActivated 随后又按 findText 写回一次，必须等本次调用栈结束再清，否则清完立刻被写回；清空后直接可输下一个关键词
            QTimer.singleShot(0, self._finish_table_pick)

    def _finish_table_pick(self):
        """选中收尾：清空输入框并恢复全量候选。由 _on_table_picked 用 singleShot 延后调用：库内 activated 处理没结束就清输入，随后还会被写回一次。"""
        combo = self._p2p_table_search
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # setCurrentIndex(-1) 清文本并恢复 placeholder；回车路径下库内未写回候选文本、currentIndex 本就是 -1，此时显式 setText 兜底
            combo.setCurrentIndex(-1)
            if combo.text():
                combo.setText("")
        finally:
            self._p2p_picking = False
        # 恢复全量并重算命中表，下次展开不该继承上次的关键字
        self._apply_table_filter("")

    def _add_picked_table(self, snk: str, table_name: str = ""):
        """把选中的球桌按表单注册为 XTCP visitor。重复添加保护：serverName 已在列表中时仅 InfoBar 提示并选中该行。球桌库仅在 XTCP 模式下可见，故此处按 XTCP visitor 语义添加。"""
        # 同一球桌只允许一条 visitor：重复注册会让两个隧道抢同一个 serverName
        existing = next(
            (i for i, v in enumerate(self._p2p_visitors)
             if v.get("serverName", "").strip() == snk), -1)
        if existing >= 0:
            # 连续完成日志和用户提示以及实例字段赋值，每一步都在为下一句做铺垫
            self._show_info_bar(f"{snk} 已在列表中", "info")
            self._p2p_current_index = existing
            self.ui.p2p_visitor_list.setCurrentRow(existing)
            self._append_log(f"[球桌库] {snk} 已在 visitor 列表中，跳过重复添加")
            return
        # 复用添加按钮槽函数先重新分配空闲端口：连接状态下表单残留的旧端口可能已被现有隧道占用，直接走 _on_p2p_add 会被端口校验拒绝导致添加静默失败
        self.ui.p2p_form_port.setValue(self._get_new_random_port())
        self._on_p2p_add()
        if self._p2p_visitors \
                and self._p2p_visitors[-1].get("serverName") == snk:
            # 打标来源与关联球桌：隧道面板展示「球桌库」而非「手工添加」
            added = self._p2p_visitors[-1]
            added["source"] = SOURCE_TABLE
            added["tableId"] = str(
                self._p2p_selected_table.get("name") or "").strip() \
                if self._p2p_selected_table else ""
            # 添加即注册进会话中心：「当前隧道」面板立即可见
            self._register_visitor_to_manager(added)
            # 带球桌名提示：输入框选中后会被清空，反馈全靠这条 InfoBar
            self._show_info_bar(
                f"已添加 {table_name}（{snk}）" if table_name
                else f"已添加 {snk}", "success")
        else:
            # 添加未生效：明确记日志，避免静默失败无迹可查
            self._append_log(f"[球桌库] 添加 {snk} 失败，请查看上方日志中的拒绝原因")

    def _register_visitor_to_manager(self, visitor: dict):
        """把面板 visitor 同步注册进会话中心。"""
        name = str(visitor.get("serverName") or "").strip()
        if not name:
            return
        # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
        try:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self._session_mgr.register_visitor(
                name,
                bind_port=visitor.get("bindPort"),
                secret_key=visitor.get("secretKey") or "abc123",
                source=visitor.get("source") or SOURCE_MANUAL,
                table_id=str(visitor.get("tableId") or ""))
            self._session_mgr.persist()
        except (OSError, RuntimeError, ValueError) as e:
            self._append_log(f"[远程] 注册 visitor {name} 失败: {e}")

    # TCP 保存的服务器
    def _load_tcp_servers(self):
        """从 settings.json 读取保存的服务器列表。settings.json 可能被手改成非列表，也可能混进非字符串；逐项过滤而不是整体信任，列表里才不会出现点不中的空行。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        settings = self._load_settings()
        servers = settings.get("tcp_servers", [])
        if not isinstance(servers, list):
            return []
        # 只按 strip 结果判空，返回原串：去空格会改掉用户存的值
        return [s for s in servers if isinstance(s, str) and s.strip()]

    def _save_tcp_servers(self, servers):
        """持久化保存的服务器列表到 settings.json。"""
        self._save_settings({"tcp_servers": servers})

    def _refresh_tcp_server_list(self):
        """刷新保存的服务器列表显示。"""
        self.ui.p2p_visitor_list.clear()
        for s in self._load_tcp_servers():
            self.ui.p2p_visitor_list.addItem(s)
        # 重建后重放搜索词：否则搜索框里还有字，列表却已回到全量
        self._on_p2p_search_changed(self.ui.p2p_search.text())

    def _reload_p2p_list_for_mode(self):
        """按当前模式重载列表内容。重建期间屏蔽信号：列表会发 currentRowChanged，不屏蔽会把一行的选中回填到另一模式的数据里。XTCP 分支记下原行号恢复，切回来仍在原处。"""
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        mode = self.ui.p2p_mode_combo.currentText()
        self.ui.p2p_visitor_list.blockSignals(True)
        if mode == "TCP":
            # 两种模式的列表项含义不同，切到 TCP 必须清掉 XTCP 的行下标
            self._p2p_current_index = -1
            self._refresh_tcp_server_list()
        else:
            # 先记行号再重建：重建会把选中清空，恢复时还有机会停回原隧道
            saved = self._p2p_current_index
            self._refresh_p2p_list()
            if 0 <= saved < self.ui.p2p_visitor_list.count():
                self.ui.p2p_visitor_list.setCurrentRow(saved)
        self.ui.p2p_visitor_list.blockSignals(False)

    def _on_tcp_server_add(self):
        """TCP 模式：把当前 host:port 保存到服务器列表。存的是连接参数快照而不是活连接：保存完仍需点「连接」，端口取表单当前值。"""
        host = self.ui.p2p_ssh_host.text().strip()
        if not host:
            self._append_log("[远程] 请先填写主机地址 host")
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        entry = f"{host}:{self.ui.p2p_ssh_port.value()}"
        servers = self._load_tcp_servers()
        # 按字符串去重：同一 host:port 存两份会让列表出现两行一样的条目
        if entry in servers:
            self._append_log(f"[远程] 服务器 {entry} 已在列表中")
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        servers.append(entry)
        self._save_tcp_servers(servers)
        self._refresh_tcp_server_list()
        self.ui.p2p_visitor_list.setCurrentRow(len(servers) - 1)
        self._append_log(f"[远程] 已保存服务器: {entry}")

    def _on_tcp_server_delete(self):
        """TCP 模式：删除选中的服务器。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        row = self.ui.p2p_visitor_list.currentRow()
        servers = self._load_tcp_servers()
        if 0 <= row < len(servers):
            # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
            removed = servers.pop(row)
            self._save_tcp_servers(servers)
            self._refresh_tcp_server_list()
            self._append_log(f"[远程] 已删除服务器: {removed}")

    def _on_tcp_server_selected(self, row):
        """TCP 模式：选中服务器时填充 host/port。rpartition 兼容没有端口的旧条目：解析不出端口时按 22 兜底，坏数据不该让整个列表点不动。"""
        servers = self._load_tcp_servers()
        if not (0 <= row < len(servers)):
            return
        entry = servers[row]
        # 从右侧切：主机名里没有冒号，无端口的旧条目会切出空 host
        host, _, port_str = entry.rpartition(':')
        if not host:
            host, port = entry, 22
        else:
            try:
                port = int(port_str)
            except ValueError:
                host, port = entry, 22
        # 把显示文案和控件状态放在一起做，处理完的结果直接给后面用
        self.ui.p2p_ssh_host.setText(host)
        self.ui.p2p_ssh_port.setValue(port)

    def _on_p2p_connect(self):
        """连接按钮 - 根据当前模式分发连接。模式只读一次：分发途中用户改下拉也不会出现连到一半换协议的情况。"""
        # 这一段连着处理中间变量计算和日志和用户提示，前后顺序接起来看更清楚
        mode = self.ui.p2p_mode_combo.currentText()
        self._append_log(f"[远程] 连接按钮点击，模式: {mode}")
        if mode == "XTCP":
            self._on_xtcp_connect()
        elif mode == "TCP":
            self._on_tcp_connect()

    def _on_p2p_disconnect(self):
        """断开按钮 - 根据当前模式分发断开。"""
        mode = self.ui.p2p_mode_combo.currentText()
        if mode == "XTCP":
            self._on_xtcp_disconnect()
        elif mode == "TCP":
            self._on_tcp_disconnect()

    def _on_p2p_mode_changed(self, _index):
        """连接方式切换时更新 UI 显隐。先保存再切：表单内容属于即将隐藏的那个模式，不保存就随显隐一起丢。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._save_current_form()
        self._update_p2p_visibility()

    def _update_p2p_visibility(self):
        """根据当前模式显示/隐藏对应表单。标签要单独隐藏：QFormLayout 的字段名项不在 p2p_xtcp_widgets 里，只按控件列表切会留下一排孤零零的字段名。列表内容与按钮态在末尾统一刷新，避免中间态被用户看到。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        mode = self.ui.p2p_mode_combo.currentText()
        is_xtcp = (mode == "XTCP")
        is_tcp = not is_xtcp
        # 标题跟着模式换文案：同一个列表在两种模式下装的是不同东西
        self.ui.p2p_server_section_label.setText(
            "◎ 服务器 / visitors" if is_xtcp else "◎ 保存的服务器")
        for w in self.ui.p2p_xtcp_widgets:
            w.setVisible(is_xtcp)
        for i in range(self.ui.p2p_xtcp_form.rowCount()):
            # 每行两个 item，标签不会随控件列表一起隐藏
            lbl = self.ui.p2p_xtcp_form.itemAt(i * 2, QFormLayout.ItemRole.LabelRole)
            if lbl and lbl.widget():
                lbl.widget().setVisible(is_xtcp)
        # 连接/断开只属于 XTCP：TCP 模式的连接由直连按钮单独触发
        self.ui.p2p_conn_widget.setVisible(is_xtcp)
        for w in self.ui.p2p_ssh_widgets:
            w.setVisible(is_tcp)
        # SSH 表单只有前两行随模式切换，账号密码两模式共用
        for row_idx in range(2):
            lbl = self.ui.p2p_ssh_form.itemAt(row_idx, QFormLayout.ItemRole.LabelRole)
            if lbl and lbl.widget():
                lbl.widget().setVisible(is_tcp)
        # 列表内容随模式换过，按钮态必须跟着重算，否则会沿用旧模式的可用性
        self._reload_p2p_list_for_mode()
        self._update_p2p_buttons()

    def _on_xtcp_connect(self):
        """将手工 visitor 注册到统一会话中心并启动 frpc。会话中心是唯一事实来源：连接前把表单差量同步进注册表，frpc 只按注册表起隧道，因此表单与注册表不同步就会连到上一次配置。"""
        # 连接前先把正在编辑的表单写回列表，否则最后改的那条 visitor 用的还是旧值
        self._save_current_form()
        if not self._p2p_visitors:
            self._append_log("[远程] 请先添加 visitor 配置")
            return
        mgr = self._session_mgr
        # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
        try:
            # 差量同步：全清会让 frpc 把「端口未变」的既有隧道也当成删除重建，热重载下旧 SSH 窗口立即持死端口。现按表单逐项注册，最后仅移除表单里已删除的项。先取现有端口快照：注册要优先沿用它，端口一变旧会话立刻连不上
            existing_ports = {r["serverName"]: r["bindPort"] for r in mgr.records()}
            form_names = set()
            for v in self._p2p_visitors:
                server_name = v.get("serverName", "")
                # 关联球桌：球桌库选择时已带 tableId，手工添加的按 snk 反查补全
                table_id = str(v.get("tableId") or "").strip() \
                    or self._lookup_table_name_by_snk(server_name)
                if table_id:
                    v["tableId"] = table_id
                # 端口稳定：表单未带端口时回填注册表现有端口，避免随机换端口
                bind_port = v.get("bindPort") or existing_ports.get(server_name)
                port, _changed = mgr.register_visitor(
                    server_name,
                    bind_port=bind_port,
                    secret_key=v.get("secretKey") or "abc123",
                    source=v.get("source") or SOURCE_MANUAL,
                    table_id=table_id)
                # 回填解析后的端口到表单数据，保证列表与注册表口径一致
                v["bindPort"] = port
                # 记下表单出现过的名字，下一步据此判断哪些注册项该移除
                form_names.add(server_name)
            # 差量清理：移除表单里已删除的面板来源 visitor
            for r in mgr.records():
                if r["source"] in (SOURCE_MANUAL, SOURCE_TABLE) \
                        and r["serverName"] not in form_names:
                    mgr.remove_visitor(r["serverName"])
            # 逐条 register 只改内存注册表，apply 才落盘并让 frpc 重载
            result = mgr.apply()
            # 连接即使用：刷新最近使用时间，隧道面板立即显示数据
            for v in self._p2p_visitors:
                mgr.mark_used(v.get("serverName", ""), str(v.get("tableId") or ""))
        except (OSError, RuntimeError, ValueError) as e:
            self._append_log(f"[远程] 启动失败: {e}")
            return
        total = len(mgr.records())
        if result == "reloaded":
            self._append_log(f"[远程] 已热重载配置（现有隧道不中断），"
                             f"共 {total} 条隧道（含 snk 快捷连接）")
        else:
            self._append_log(f"[远程] frpc 已启动，共 {total} 条隧道（含 snk 快捷连接）")
        self._update_p2p_buttons()

    @staticmethod
    def _lookup_table_name_by_snk(snk: str) -> str:
        """按 snk 反查球桌库中的球桌号。查不到或库异常时返回空串：关联球桌只是隧道面板的展示信息，不该因为库不可用而挡住一次能成功的连接。"""
        try:
            return table_db.get_table_name_by_snk(snk)
        except Exception:
            return ""

    def _on_xtcp_disconnect(self):
        """断开：注销手工 visitor；仍有其他隧道时 frpc 保持运行，否则停止。先关会话再注销：端口一旦释放，还活着的窗口每次 IO 都要等超时才失败。最后按剩余注册表决定 frpc 是否停止，不能因为自己断开就连坐别人的隧道。"""
        mgr = self._session_mgr
        # 先优雅关闭这些隧道端口上的会话
        for v in self._p2p_visitors:
            port = v.get("bindPort")
            if port:
                mgr.close_sessions_on_port(port, reason=v.get("serverName", ""))
        removed = 0
        for v in self._p2p_visitors:
            name = v.get("serverName", "")
            if name and mgr.remove_visitor(name):
                removed += 1
        # 既没删掉任何项、frpc 也没在跑：本来就没连接，再 apply 只是空写一次配置
        if not removed and not mgr.is_running():
            self._append_log("[远程] frpc 未在运行")
            return
        self._append_log("[远程] 正在断开手工 visitor...")
        try:
            mgr.apply()
        except (OSError, RuntimeError) as e:
            self._append_log(f"[远程] 应用变更失败: {e}")
        # 按剩余启用隧道判断日志口径，避免只剩已断开保留项时误报 frpc 仍在运行
        remaining = mgr.active_count()
        if remaining:
            self._append_log(
                f"[远程] 已断开手工 visitor，frpc 保持运行（剩余 {remaining} 条启用隧道）")
        else:
            self._append_log("[远程] frpc 已停止")
        self._update_p2p_buttons()

    def _release_tcp_worker(self):
        """释放 _tcp_worker：运行中挂 finished 回调自然退出后 deleteLater，否则直接销毁。"""
        w, self._tcp_worker = getattr(self, '_tcp_worker', None), None
        if w is None:
            return
        try:
            if w.isRunning():
                # lambda 持强引用：PySide6 C++ 直连不保证 Python 包装活到线程退出
                w.finished.connect(lambda w=w: w.deleteLater())
            else:
                w.deleteLater()
        except RuntimeError:
            pass

    def _on_tcp_connect(self):
        """启动 TCP 连接：异步探测 hostname/whoami 验证凭据，成功后启用三个远程入口。"""
        if not PARAMIKO_AVAILABLE:
            self._append_log("[TCP] paramiko 未安装，请执行: pip install paramiko")
            return
        if self._tcp_worker is not None and self._tcp_worker.isRunning():
            self._append_log("[TCP] 已有连接正在运行")
            return
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        self._release_tcp_worker()
        host = self.ui.p2p_ssh_host.text().strip()
        if not host:
            self._append_log("[TCP] 请输入主机地址")
            return
        port = self.ui.p2p_ssh_port.value()
        # 先落凭据再解析：解析链里「已保存」那一级要读到刚写进去的值
        self._save_ssh_credentials()
        creds = cred.resolve_credentials(
            cred.KIND_DEVICE,
            form_username=self.ui.p2p_ssh_user.text(),
            form_password=self.ui.p2p_ssh_pass.text(),
            settings=self._credential_settings(),
            session=cred.get_session_store())
        from workers.network_workers import TCPWorker  # 延迟导入，避免主窗口 import 期拉起网络模块
        self._tcp_worker = TCPWorker(
            host, port, creds.username, creds.password
        )
        # 两个信号都接好再 start：worker 可能在启动阶段就失败并立刻发 error
        self._tcp_worker.result_ready.connect(self._on_tcp_finished)
        self._tcp_worker.error.connect(self._on_tcp_error)
        self._tcp_worker.start()
        self._append_log(f"[TCP] 正在连接 {host}:{port}...")
        self._update_p2p_buttons()

    def _on_tcp_disconnect(self):
        """断开 TCP 连接并关闭远程会话窗口。"""
        if self._tcp_worker is None:
            self._append_log("[TCP] 未连接")
            return
        # 先把业务方法调用准备好，再接着处理控件状态，几步连着做完
        self._release_tcp_worker()
        self.ui.p2p_sftp_btn.setEnabled(False)
        self.ui.p2p_ssh_terminal_btn.setEnabled(False)
        self.ui.p2p_rdp_btn.setEnabled(False)
        self._close_p2p_windows()
        self._update_p2p_buttons()
        self._append_log("[TCP] 已断开")

    def _on_tcp_finished(self, result):
        """TCP 连接成功回调：启用三个远程入口并回收已结束的 worker。"""
        # 先把控件状态准备好，再接着处理日志和用户提示，几步连着做完
        self._append_log(f"[TCP] 连接成功: {result}")
        self._show_info_bar(f"TCP 连接成功: {result}", "success")
        self.ui.p2p_sftp_btn.setEnabled(True)
        self.ui.p2p_ssh_terminal_btn.setEnabled(True)
        self.ui.p2p_rdp_btn.setEnabled(True)
        self._release_tcp_worker()

    def _on_tcp_error(self, error):
        """TCP 连接失败回调：回收 worker 并禁用依赖直连的三个入口。"""
        # 把控件状态和日志和用户提示放在一起做，处理完的结果直接给后面用
        self._append_log(f"[TCP] 连接失败: {error}")
        self._show_info_bar(f"网络连接失败: {error}", "error", duration=4000)
        self._release_tcp_worker()
        self.ui.p2p_sftp_btn.setEnabled(False)
        self.ui.p2p_ssh_terminal_btn.setEnabled(False)
        self.ui.p2p_rdp_btn.setEnabled(False)
        self._update_p2p_buttons()

    def _update_p2p_buttons(self):
        """更新连接/断开按钮状态，以及 SFTP/SSH 终端/远程桌面按钮状态。TCP 分支恒为可用，因为直连不依赖 frpc；模式无法识别时全禁，宁可点不动也不要按错误模式连出去。"""
        mode = self.ui.p2p_mode_combo.currentText()
        if mode == "XTCP":
            # 按当前数据状态同步这批控件的显隐和可用情况，界面表现保持一致
            running = self._session_mgr.is_running()
            self.ui.p2p_sftp_btn.setEnabled(running)
            self.ui.p2p_ssh_terminal_btn.setEnabled(running)
            self.ui.p2p_rdp_btn.setEnabled(running)
            self.ui.p2p_connect_btn.setEnabled(not running)
            self.ui.p2p_disconnect_btn.setEnabled(running)
        elif mode == "TCP":
            # 直连可达性点之前无法预判，按钮保持可点，让连接结果说话
            self.ui.p2p_sftp_btn.setEnabled(True)
            self.ui.p2p_ssh_terminal_btn.setEnabled(True)
            self.ui.p2p_rdp_btn.setEnabled(True)
        else:
            # 集中同步这批控件的可用性和显示状态，省得界面各走各的
            self.ui.p2p_sftp_btn.setEnabled(False)
            self.ui.p2p_ssh_terminal_btn.setEnabled(False)
            self.ui.p2p_rdp_btn.setEnabled(False)

    def _close_p2p_windows(self):
        """关闭远程会话标签容器窗口。先置空引用再 close：close 会触发面板析构与 destroyed 回调，重入时不该再看到旧窗口，也不该对它重复 close。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        mgr = getattr(self, '_session_mgr', None)
        win = (mgr._live_session_window() if mgr is not None and hasattr(mgr, '_live_session_window')
               else None)
        if win is None:
            win = getattr(self, '_remote_session_window', None)
        self._remote_session_window = None
        if win is not None:
            try:
                win.close()
            except (RuntimeError, OSError):
                pass

    def _remember_device_credentials(self) -> bool:
        """主面板「记住密码」是否勾选。"""
        box = getattr(self.ui, "p2p_ssh_remember", None)
        if box is None:
            return True
        try:
            return bool(box.isChecked())
        except RuntimeError:      # C++ 对象已销毁
            return True

    def _credential_settings(self) -> dict:
        """凭据解析用的设置快照。拷一份 dict 再交出去：解析链可能边读边补默认值，直接传原始配置会让调用方看到意料之外的副作用。读不到就返回空，凭据会自然回落到会话表。"""
        loader = getattr(self, "_load_settings", None)
        if callable(loader):
            try:
                return dict(loader() or {})
            except Exception:
                pass
        return {}

    def _save_ssh_credentials(self):
        """将当前 SSH 账号/密码保存到 settings.json。阶段 1：取消「记住密码」时不写密码键，密码只进本次运行的内存会话表——临时试用的密码不再静默覆盖已保存的密码，且本次运行内后续连接/恢复会话仍可用。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        username = self.ui.p2p_ssh_user.text().strip()
        password = self.ui.p2p_ssh_pass.text()
        remember = self._remember_device_credentials()
        if password and not remember:
            # 这一段连着处理业务方法调用和日志和用户提示，前后顺序接起来看更清楚
            cred.get_session_store().set(cred.KIND_DEVICE, username, password)
            self._append_log("[远程] 设备 SSH 凭据仅用于本次会话"
                             "（未勾选记住密码，未写入 ssh_pass）")
        # credential_patch 只返回需要写的键：未勾选记住密码时不含密码字段，落盘不会把之前保存的密码覆盖掉；返回空 dict 时连写盘都省了
        data = cred.credential_patch(cred.KIND_DEVICE, username, password,
                                    remember=remember)
        if data:
            self._save_settings(data)

    # 远程窗口通用逻辑

    def _resolve_remote_target(self, tag: str, feature_name: str):
        """解析当前远程连接模式的目标参数。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        mode = self.ui.p2p_mode_combo.currentText()
        server_name = ''
        if mode == "XTCP":
            if not self._p2p_visitors:
                self._append_log(f"[{tag}] 请先添加 visitor 配置")
                return None
            idx = self._p2p_current_index
            # 列表有数据但没选中行：拿不到 bindPort，猜一个端口只会连到别人
            if not (0 <= idx < len(self._p2p_visitors)):
                self._append_log(f"[{tag}] 请先在列表中选择一个 visitor")
                return None
            # XTCP 隧道在本机落地，只有 127.0.0.1 才是 frpc 的监听口
            host = "127.0.0.1"
            port = self._p2p_visitors[idx]["bindPort"]
            server_name = self._p2p_visitors[idx].get("serverName", "")
        elif mode == "TCP":
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            host = self.ui.p2p_ssh_host.text().strip()
            port = self.ui.p2p_ssh_port.value()
        else:
            self._append_log(f"[{tag}] {feature_name}仅支持 XTCP/TCP 模式")
            return None
        # 表单里是空串也无妨，下面的解析链会依次回落到会话表与已保存凭据
        username = self.ui.p2p_ssh_user.text()
        password = self.ui.p2p_ssh_pass.text()
        if not host:
            self._append_log(f"[{tag}] 主机地址不能为空")
            return None
        # 阶段 1：表单 > 本次会话 > 已保存
        creds = cred.resolve_credentials(
            cred.KIND_DEVICE, form_username=username, form_password=password,
            settings=self._credential_settings(),
            session=cred.get_session_store())
        return host, port, server_name, creds.username, creds.password

    def _ensure_session_window(self) -> RemoteSessionWindow:
        """获取全局唯一的远程会话标签容器窗口。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        mgr = getattr(self, '_session_mgr', None) or get_session_manager()
        win = mgr.ensure_session_window()
        self._remote_session_window = win
        if getattr(self, '_hooked_session_win', None) is not win:
            try:
                win.destroyed.connect(self._on_session_window_destroyed)
            except (AttributeError, RuntimeError, TypeError):
                pass
            self._hooked_session_win = win
        return win

    def _on_session_window_destroyed(self, *args):
        self._remote_session_window = None

    def _session_mgr_or_default(self):
        """返回会话中心实例。"""
        mgr = getattr(self, '_session_mgr', None)
        return mgr if mgr is not None else get_session_manager()

    # 远程窗口按钮

    @staticmethod
    def _session_icon(kind):
        """会话标签图标。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if kind == "ssh":
                return FluentIcon.COMMAND_PROMPT.qicon()
            if kind == "sftp":
                return FluentIcon.FOLDER.qicon()
            if kind == "rdp":
                return FluentIcon.VIDEO.qicon()
        except Exception:
            pass
        return None

    def _sftp_default_paths(self, server_name, start_dir=''):
        """计算 SFTP 默认远端/本地初始目录。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        settings = self._load_settings()
        remote = (start_dir or settings.get("sftp_default_remote_path", "")) or None
        local = resolve_sftp_local_dir(server_name, settings.get("videos_dir"))
        return remote, local

    def _open_selected(self, kind, target, **paths):
        """旧入口与远程总览共用隧道准备逻辑，TCP 直连保持原路径。"""
        host, port, name, username, password = target
        mgr = self._session_mgr_or_default()
        direct = self.ui.p2p_mode_combo.currentText() == "TCP"

        def open_panel():
            mgr.open_panel_session(kind, host, port, username, password, server_name=name,
                                   notifier=self, direct=direct, **paths)

        if direct:
            open_panel()
        else:
            mgr.prepare_tunnel(name, port, kind, open_panel, self)

    def _on_sftp_btn_clicked(self):
        """打开 SFTP 文件管理标签页。"""
        if not PARAMIKO_AVAILABLE:
            self._append_log("[SFTP] paramiko 未安装")
            return
        target = self._resolve_remote_target("SFTP", "SFTP")
        if target is None:
            return
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        host, port, server_name, username, password = target
        self._save_ssh_credentials()
        default_path, local_dir = self._sftp_default_paths(server_name)
        self._append_log(f"[SFTP] 打开文件管理: {server_name or host}:{port}")
        self._open_selected("sftp", target, default_remote_path=default_path,
                            default_local_path=local_dir)

    def _open_terminal_at(self, target, start_dir=''):
        """在指定目标打开 SSH 终端标签并定位起始目录。"""
        if not PARAMIKO_AVAILABLE:
            self._append_log("[SSH] paramiko 未安装")
            return
        # 把中间变量计算和日志和用户提示放在一起做，处理完的结果直接给后面用
        host, port, username, password, server_name = target
        self._append_log(
            f"[SSH] 打开终端: {server_name or host}:{port}"
            f"（起始目录 {start_dir or '~'}）")
        self._session_mgr_or_default().open_panel_session(
            "ssh", host, port, username, password,
            server_name=server_name, start_dir=start_dir, notifier=self)

    def _open_sftp_at(self, target, start_dir=''):
        """在指定目标打开 SFTP 标签并定位远端目录。"""
        if not PARAMIKO_AVAILABLE:
            self._append_log("[SFTP] paramiko 未安装")
            return
        # 连续完成中间变量计算以及日志和用户提示，每一步都在为下一句做铺垫
        host, port, username, password, server_name = target
        self._append_log(
            f"[SFTP] 打开文件管理: {server_name or host}:{port}"
            f"（目录 {start_dir or '默认'}）")
        default_path, local_dir = self._sftp_default_paths(server_name, start_dir)
        self._session_mgr_or_default().open_panel_session(
            "sftp", host, port, username, password,
            server_name=server_name, default_remote_path=default_path,
            default_local_path=local_dir, notifier=self)

    def _on_ssh_terminal_btn_clicked(self):
        """打开 SSH 终端标签页。"""
        if not PARAMIKO_AVAILABLE:
            self._append_log("[SSH] paramiko 未安装")
            return
        target = self._resolve_remote_target("SSH", "SSH 终端")
        if target is None:
            return
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        host, port, server_name, username, password = target
        self._save_ssh_credentials()
        self._append_log(f"[SSH] 打开终端: {server_name or host}:{port}")
        self._open_selected("ssh", target)

    def _on_rdp_btn_clicked(self):
        """打开远程桌面标签页。mstsc.exe 只存在于 Windows，非 win32 直接拒绝，比让面板构造到一半再失败更清楚。RDP 面板没有目录概念，因此不接反向跳转。"""
        # 平台判断放在解析目标之前：不支持的平台连提示 target 都没必要
        if sys.platform != 'win32':
            self._append_log("[RDP] 远程桌面仅支持 Windows")
            return
        target = self._resolve_remote_target("RDP", "远程桌面")
        if target is None:
            return
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        host, port, server_name, username, password = target
        self._save_ssh_credentials()
        self._append_log(f"[RDP] 打开远程桌面: {server_name or host}:{port}")
        panel = RDPPanel(
            host, port, username, password,
            server_name=server_name,
            log_callback=lambda msg: self._append_log(msg),
        )
        panel._frp_direct = self.ui.p2p_mode_combo.currentText() == "TCP"
        self._ensure_session_window().add_session(
            panel, icon=self._session_icon("rdp"))

    # 会话恢复

    def _save_remote_sessions(self):
        """关闭前保存当前远程会话信息到 settings.json，下次启动可自动恢复。存的是「下次该恢复什么」而不是「上次开过什么」：窗口已关或恢复开关被关掉时都要写空列表，不能让旧存档留着下回又自动恢复。"""
        # 会话恢复开关关闭时写入空列表：避免旧数据残留导致意外恢复
        if not bool(self._load_settings().get("restore_remote_sessions", True)):
            self._save_settings({"remote_sessions": []})
            return
        # 窗口不存在时写空列表：表示现在没有可恢复的会话，而不是沿用旧档
        mgr = getattr(self, '_session_mgr', None)
        win = (mgr._live_session_window()
               if mgr is not None and hasattr(mgr, '_live_session_window') else None)
        if win is None:
            win = getattr(self, '_remote_session_window', None)
        sessions = []
        if win is not None:
            try:
                for panel in win._panels:
                    info = self._extract_session_info(panel)
                    if info:
                        info["direct"] = getattr(panel, "_frp_direct", False) is True
                        sessions.append(info)
            except (RuntimeError, AttributeError):
                pass
        # 取信息期间面板可能被销毁：整段兜住，宁可少存一个也不要写坏存档
        self._save_settings({"remote_sessions": sessions})

    def _extract_session_info(self, panel):
        """从面板提取会话信息。SFTP 同时存档本地目录，不再让重启后的 SFTP 本地侧回到桌面、丢掉用户翻到的目录。按类名分派而不是 isinstance：面板可能来自旧版存档或其它模块，认不出的类型返回 None，由调用方跳过这条记录。"""
        # 认不出类名就返回 None：宁可不恢复，也不要猜错类型造出坏面板
        panel_type = type(panel).__name__
        if panel_type == 'SFTPPanel':
            return {
                'type': 'sftp',
                'host': panel._host,
                'port': panel._port,
                'username': panel._username,
                'server_name': panel._server_name,
                'remote_path': panel._remote_path,
                'local_path': getattr(panel, '_local_path', ''),
            }
        elif panel_type == 'SSHTerminalPanel':
            return {
                'type': 'ssh',
                'host': getattr(panel, '_host', ''),
                'port': getattr(panel, '_port', 0),
                'username': getattr(panel, '_username', ''),
                'server_name': getattr(panel, '_server_name', ''),
                # 记住上次所在目录
                'remote_path': getattr(panel, 'remote_path', ''),
            }
        elif panel_type == 'RDPPanel':
            return {
                'type': 'rdp',
                'host': getattr(panel, '_host', ''),
                'port': getattr(panel, '_port', 0),
                'username': getattr(panel, '_username', ''),
                'server_name': getattr(panel, '_server_name', ''),
            }
        return None

    def _restore_remote_sessions(self):
        """启动时从 settings.json 恢复上次的远程会话。延迟是因为主窗口的设定值回填尚未跑完，过早读表单会拿到空账号。缺 paramiko 也直接跳过，没有 SSH 栈时恢复只会得到一串失败标签。"""
        from PySide6.QtCore import QTimer
        # 会话恢复开关：默认开启，关闭时不自动恢复
        if not bool(self._load_settings().get("restore_remote_sessions", True)):
            return
        sessions = self._load_settings().get("remote_sessions", [])
        # 旧档可能被手改成非列表：类型不对就当没有存档，不要强行遍历
        if not sessions or not isinstance(sessions, list):
            return
        if not PARAMIKO_AVAILABLE:
            return
        QTimer.singleShot(1000, lambda: self._do_restore_sessions(
            sessions, self._device_password_for_restore()))

    def _device_password_for_restore(self) -> str:
        """恢复会话用的设备密码。在 1s 定时器内取值而非调度时取值：启动阶段主窗口的设定值回填可能还没跑完。"""
        creds = cred.resolve_credentials(
            cred.KIND_DEVICE,
            form_username=self.ui.p2p_ssh_user.text(),
            form_password=self.ui.p2p_ssh_pass.text(),
            settings=self._credential_settings(),
            session=cred.get_session_store())
        return creds.password

    def _do_restore_sessions(self, sessions, password):
        """实际执行会话恢复。每条会话单独 try：一条坏档不该中断其余会话的恢复。恢复完延迟 5s 才体检，因为面板要先等连接建立或认证失败落地才有结论。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        restored = 0
        restored_panels = []
        mgr = self._session_mgr_or_default()
        for s in sessions:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                stype = s.get('type', '')
                host = s.get('host', '')
                port = s.get('port', 0)
                username = s.get('username', '')
                server_name = s.get('server_name', '')
                # 缺关键字段的旧档跳过：没有 host/port 无论如何也连不上
                if not host or not port:
                    continue
                # 旧存档没有连接来源，沿用本地隧道和外部主机的地址判断。
                direct = s.get("direct", host not in ("127.0.0.1", "localhost", "::1"))
                panel = None
                if stype == 'sftp':
                    panel = mgr.open_panel_session(
                        'sftp', host, port, username, password, direct=direct,
                        server_name=server_name,
                        default_remote_path=s.get('remote_path', ''),
                        default_local_path=(s.get('local_path', '') or None),
                        notifier=self)
                elif stype == 'ssh':
                    panel = mgr.open_panel_session(
                        'ssh', host, port, username, password, direct=direct,
                        server_name=server_name,
                        start_dir=(s.get('remote_path', '') or ''),
                        notifier=self)
                # RDP 只在 Windows 恢复：其它平台即使有存档也打不开
                elif stype == 'rdp' and sys.platform == 'win32':
                    panel = mgr.open_panel_session(
                        'rdp', host, port, username, password, direct=direct,
                        server_name=server_name, notifier=self)
                if panel is not None:
                    # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
                    restored += 1
                    restored_panels.append(panel)
            except Exception as e:
                # 单条失败只记日志继续：恢复是尽力而为，不因一台设备离线而放弃
                self._append_log(f"[会话恢复] 失败: {e}")
        if restored:
            self._append_log(f"[会话恢复] 已恢复 {restored} 个远程会话")
            # ：延迟 5s 检查各恢复面板连通性——认证失败被面板内部消化，只体现为标签页里的一行小字/一块橙条；此处汇总成主窗口 toast
            from PySide6.QtCore import QTimer
            QTimer.singleShot(
                5000, lambda: self._check_restored_sessions_health(restored_panels))

    def _check_restored_sessions_health(self, panels):
        """恢复面板延迟体检——失败的汇总提示。只汇总数量，不在这里自动重连：密码是否还能用要由用户决定，自动重试只会反复打设备，还会把失败原因埋进更深的日志里。"""
        failed = []
        for p in panels:
            try:
                if not p.is_connected:
                    failed.append(p)
            except (AttributeError, RuntimeError):
                # RuntimeError：用户已手动关标签
                # AttributeError：面板类型无 is_connected 探针
                continue
        if failed:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._show_info_bar(
                f"{len(failed)} 个会话恢复失败（密码可能已变更，请检查各标签页）",
                "warning", title="会话恢复", duration=5000)
            self._append_log(f"[会话恢复] {len(failed)} 个会话连接失败")
