# -*- coding: utf-8 -*-
"""远程面板 RemoteHub：会话总览（含连接质量）│ 连接 │ frps 代理 │ 隧道配置。

线程边界：所有槽都在 GUI 线程，网络与探测放 core 后台线程，回调经信号回 GUI。
刷新口径：frps 感知与 RTT 探测各 30s 一轮，总览表用 singleShot(0) 合帧重建，隐藏页不重绘。
"""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                               QTableWidgetItem, QAbstractItemView, QHeaderView,
                               QListWidget, QListWidgetItem)
from qfluentwidgets import (CaptionLabel, BodyLabel, StrongBodyLabel,
                            CardWidget, LineEdit, PasswordLineEdit, PushButton,
                            PrimaryPushButton, ComboBox, TableWidget,
                            ToolButton, MessageBox, FluentIcon,
                            CheckBox, SearchLineEdit, SegmentedWidget)

from windows.pivot_page import PivotPage
from windows.hub_widgets import _transparent, _make_terminal, _make_scroll
from core import credentials as cred
from core.frp_remote import (get_session_manager, SOURCE_MANUAL,
                             SOURCE_SNK, _FRPC_SERVER_DEFAULTS)
from core.frps_admin import get_frps_client
from core.visitor_probe import get_prober
from core.ops_link_delegate import LINKS_ROLE, install_ops_links
from core.spin_fit_patch import FittedSpinBox
from core.theme_qss import set_transparent_bg
from database import table_db
from workers.aftersale_worker import AftersaleDBWorker
from windows.aftersale.common import _style_cand_list

_C_SUCCESS = QColor(0x1a, 0x9e, 0x6c)
_C_WARNING = QColor(0xc9, 0x8a, 0x2d)
_C_DANGER = QColor(0xcf, 0x44, 0x52)
_C_ACCENT = QColor(0x00, 0x83, 0x8f)
_C_MUTED = QColor(0x6b, 0x72, 0x80)
_C_INFO = QColor(0x2f, 0x6b, 0xd6)

# frps 无感知时单列一态，不并入 offline，免得把「没数据」误读成「设备掉线」
_FRPS_CELL = {
    "online": ("● online", _C_SUCCESS),
    "offline": ("● offline", _C_DANGER),
    "unregistered": ("○ 未注册", _C_WARNING),
    None: ("— 无感知", _C_MUTED),
}

_GRADE_CELL = {
    "good": ("优", _C_SUCCESS), "nice": ("良", _C_INFO),
    "fair": ("一般", _C_WARNING), "poor": ("差", _C_WARNING),
    "bad": ("异常", _C_DANGER), "unknown": ("—", _C_MUTED),
}

_CHANNEL_TEXT = {
    "ok": "frps 感知通道 在线",
    "unreachable": "frps 感知通道 不可达",
    "unauthorized": "frps 感知通道 凭据被拒",
    "error": "frps 感知通道 响应异常",
    "unconfigured": "frps 感知通道 未配置",
}

# 总览表列号：操作列放最后，自绘链接与双击分发都按这个列号判断
OPS_COL = 10

_PROXY_TABS = ("tcp", "udp", "http", "https", "tcpmux", "stcp", "sudp", "xtcp")


# ==================== 通用小工具 ====================

def _app_settings_merged() -> dict:
    """读合并配置，读取出错时返回空 dict，不让联动逻辑拖垮面板。"""
    try:
        from core import app_settings
        return app_settings.get_merged()
    except Exception:
        return {}


def load_tcp_servers() -> list:
    """读 settings tcp_servers 列表，过滤掉空值和非字符串脏数据。"""
    servers = _app_settings_merged().get("tcp_servers", [])
    if not isinstance(servers, list):
        return []
    return [s for s in servers if isinstance(s, str) and s.strip()]


def save_tcp_server(entry: str) -> bool:
    """追加 host:port 到 tcp_servers 并落盘，重复或写失败返回 False。"""
    entry = str(entry or "").strip()
    if not entry:
        return False
    servers = load_tcp_servers()
    if entry in servers:
        return False
    servers.append(entry)
    try:
        from core import app_settings
        app_settings.set("tcp_servers", servers)
    except Exception:
        return False
    return True


def delete_tcp_server(entry: str) -> bool:
    """从 tcp_servers 删掉一条并落盘，不存在或写失败返回 False。"""
    servers = load_tcp_servers()
    if entry not in servers:
        return False
    servers.remove(entry)
    try:
        from core import app_settings
        app_settings.set("tcp_servers", servers)
    except Exception:
        return False
    return True


def local_tunnel_state(mgr, name: str) -> tuple:
    """按 serverName 查本地注册状态，返回 (registered/disabled/none, 记录)。"""
    name = str(name or "").strip()
    for rec in mgr.records():
        if str(rec.get("serverName", "")) == name:
            return ("disabled" if rec.get("disabled") else "registered", rec)
    return ("none", {})


def _frps_cell(snk: str) -> tuple:
    """返回某隧道 frps 在线状态的展示文案与颜色。"""
    return _FRPS_CELL.get(get_frps_client().online(snk), _FRPS_CELL[None])


def _fmt_traffic(nbytes: int) -> str:
    """概览卡紧凑流量格式，0 显示 0，其余按 MB 或 KB 取整。"""
    if not nbytes:
        return "0"
    if nbytes >= 1048576:
        return f"{nbytes / 1048576:.1f}MB"
    return f"{nbytes / 1024:.0f}KB"


def _fmt_traffic_bytes(nbytes: int) -> str:
    """代理清单流量格式，小流量保留 bytes 不被截成 0KB。"""
    if not nbytes:
        return "0 bytes"
    if nbytes < 1024:
        return f"{nbytes} bytes"
    return _fmt_traffic(nbytes)


def _spark(vals, width: int = 12) -> str:
    """把最近 width 次 RTT 画成字符柱状图，超时记为 ·。"""
    blocks = "▁▂▄▆█"
    out = []
    good = [v for v in vals if v is not None]
    lo = min(good) if good else 0
    hi = max(good) if good else 1
    span = max(1.0, hi - lo)
    for v in list(vals)[-width:]:
        if v is None:
            out.append("·")
        else:
            idx = int((v - lo) / span * (len(blocks) - 1) + 0.5)
            out.append(blocks[idx])
    return "".join(out)


def _proxy_port_text(proxy: dict) -> str:
    """从 proxy conf 提取端口或域名，对齐 frps 网页面板 Port 列。"""
    conf = proxy.get("conf") or {}
    port = conf.get("remotePort")
    if port:
        return str(port)
    domains = conf.get("customDomains") or []
    if isinstance(domains, list) and domains:
        return ",".join(str(d) for d in domains[:2])
    return str(conf.get("subdomain") or "") or "—"


def _stat_card(parent, color):
    """建一张数字统计卡，返回 (卡片, 数字标签, 说明标签)。"""
    card = CardWidget(parent)
    v = QVBoxLayout(card)
    v.setContentsMargins(16, 12, 16, 12)
    v.setSpacing(4)
    num = StrongBodyLabel("0", card)
    num.setStyleSheet(f"color: {color.name()}; font-size: 22px; font-weight: 700;")
    lbl = CaptionLabel("", card)
    v.addWidget(num)
    v.addWidget(lbl)
    return card, num, lbl


def _set_num(w, text, color, size=22):
    """统一改统计数字的文字、颜色和字号。"""
    w.setText(text)
    w.setStyleSheet(f"color: {color.name()}; font-size: {size}px; font-weight: 700;")


def _hint_label(text, parent, wrap=True):
    """建一条半透明的灰色说明文字。"""
    lbl = CaptionLabel(text, parent)
    lbl.setWordWrap(wrap)
    lbl.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
    return lbl


def _init_table(table, headers, widths, stretch_col=0):
    """统一设置只读单选表格的表头、列宽和行高行为。"""
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    if stretch_col is not None:
        table.horizontalHeader().setSectionResizeMode(
            stretch_col, QHeaderView.ResizeMode.Stretch)
    for col, width in widths.items():
        table.setColumnWidth(col, width)


# ==================== 视图 1：会话总览 ====================

class SessionWork(QWidget):
    """会话总览：frpc/frps 状态、概览卡、质量统计卡与隧道明细表。"""

    def __init__(self, win, hub, parent=None):
        """一次性搭好状态行、概览卡、统计条与 11 列隧道表。"""
        super().__init__(parent)
        self.setObjectName("remoteSessionWork")
        _transparent(self)
        self._win = win
        self._hub = hub
        self._mgr = get_session_manager()
        self._prober = get_prober()

        body = QWidget(self)
        body.setAutoFillBackground(False)
        set_transparent_bg(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 8, 20, 12)
        lay.setSpacing(12)

        # 状态行只放全局动作，单隧道操作全走表内链接
        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_frpc = BodyLabel("frpc 未启动", body)
        head.addWidget(self.lbl_frpc)
        self.lbl_frps = CaptionLabel("", body)
        head.addWidget(self.lbl_frps)
        head.addStretch(1)
        self.btn_frp_toggle = PushButton(FluentIcon.PLAY, "启动 frp", body)
        self.btn_frp_toggle.setToolTip("一键启动/停止 frpc")
        self.btn_frp_toggle.clicked.connect(self._on_frp_toggle)
        head.addWidget(self.btn_frp_toggle)
        btn_frps_now = PushButton(FluentIcon.SYNC, "立即感知", body)
        btn_frps_now.setToolTip("立即拉取 frps xtcp proxy 名单")
        btn_frps_now.clicked.connect(self._on_frps_refresh)
        head.addWidget(btn_frps_now)
        btn_session_win = PushButton(FluentIcon.DOCUMENT, "会话窗口", body)
        btn_session_win.setToolTip("打开/置顶远程会话标签窗口")
        btn_session_win.clicked.connect(lambda: self._mgr.ensure_session_window())
        head.addWidget(btn_session_win)
        btn_add = PrimaryPushButton(FluentIcon.ADD, "新建隧道", body)
        btn_add.setToolTip("切到「连接」页注册新隧道")
        btn_add.clicked.connect(lambda: self._hub.switchTo(self._hub.visitor_work))
        head.addWidget(btn_add)
        lay.addLayout(head)

        lay.addWidget(self._build_overview(body))

        # 统计卡共 7 张，两页重复的 RTT 中位数只留一张
        strip = QHBoxLayout()
        strip.setSpacing(12)
        self.card_run, self.num_run, self.lbl_run = _stat_card(body, _C_ACCENT)
        self.card_tunnel, self.num_tunnel, self.lbl_tunnel = _stat_card(body, _C_SUCCESS)
        self.card_online, self.num_online, self.lbl_online = _stat_card(body, _C_SUCCESS)
        self.card_sess, self.num_sess, self.lbl_sess = _stat_card(body, _C_WARNING)
        self.card_rtt, self.num_rtt, self.lbl_rtt = _stat_card(body, _C_INFO)
        self.card_good, self.num_good, self.lbl_good = _stat_card(body, _C_SUCCESS)
        self.card_bad, self.num_bad, self.lbl_bad = _stat_card(body, _C_DANGER)
        for c in (self.card_run, self.card_tunnel, self.card_online,
                  self.card_sess, self.card_rtt, self.card_good, self.card_bad):
            strip.addWidget(c, 1)
        lay.addLayout(strip)

        card = CardWidget(body)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        # 探测开关和手动探测收在表头旁，操作对象就是这张表的质量列
        thead = QHBoxLayout()
        thead.setSpacing(8)
        self.lbl_probe = CaptionLabel("探测未启动", card)
        thead.addWidget(self.lbl_probe)
        thead.addStretch(1)
        btn_probe_once = PushButton(FluentIcon.PLAY, "立即探测一轮", card)
        btn_probe_once.setToolTip("对全部隧道串行做一轮 RTT 探测")
        btn_probe_once.clicked.connect(self._on_probe_once)
        thead.addWidget(btn_probe_once)
        self.btn_probe_toggle = PushButton(FluentIcon.CANCEL, "暂停质量探测", card)
        self.btn_probe_toggle.setToolTip("开启或暂停后台 RTT 探测")
        self.btn_probe_toggle.clicked.connect(self._on_toggle_probe)
        thead.addWidget(self.btn_probe_toggle)
        cl.addLayout(thead)

        self.table = TableWidget(card)
        # RTT 列已含评级和趋势，质量页的趋势列不再重复单列
        _init_table(
            self.table,
            ["状态", "frps 在线", "serverName", "关联球桌", "本地端口",
             "RTT / 质量", "P95", "成功率", "今日流量", "来源", "操作"],
            {0: 92, 1: 92, 3: 90, 4: 76, 5: 165, 6: 72, 7: 76, 8: 136, 9: 80,
             OPS_COL: 230},
            stretch_col=2)
        self.table.setMinimumHeight(260)
        self.table.cellDoubleClicked.connect(self._on_row_activated)
        cl.addWidget(self.table, 1)
        lay.addWidget(card, 1)

        self._row_recs: dict = {}
        install_ops_links(self.table, self._on_ops_link)

        self.lbl_hint = _hint_label("", body)
        lay.addWidget(self.lbl_hint)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

        self._frps = get_frps_client()
        self._receipt_armed = False
        self._refresh_pending = False
        self._mgr.visitors_changed.connect(self.refresh)
        self._mgr.frpc_state_changed.connect(lambda _b: self.refresh())
        self._frps.proxies_changed.connect(lambda _d: self.refresh())
        self._frps.channel_state_changed.connect(lambda _s: self.refresh())
        self._frps.serverinfo_changed.connect(lambda _d: self._update_overview())
        self._frps.refresh_finished.connect(self._on_refresh_finished)
        self._prober.changed.connect(self._on_probe_round)
        self._update_probe_labels()

    def showEvent(self, event):
        """露出时补刷一次，避免展示隐藏期间攒下的旧快照。"""
        super().showEvent(event)
        self.refresh()

    def _on_probe_round(self):
        """只在页面可见时响应周期探测结果，隐藏时不白刷。"""
        if self.isVisible():
            self.refresh()

    def _on_frps_refresh(self):
        """手动拉一次 frps 名单，先挂回执再发请求防漏完成信号。"""
        self._receipt_armed = True
        self._frps.request_refresh()
        self._win._show_info_bar("已发起 frps 感知请求", "info", duration=2000)

    def _on_refresh_finished(self, state):
        """手动感知完成才弹回执，周期刷新静默。"""
        if not self._receipt_armed:
            return
        self._receipt_armed = False
        if not self.isVisible():
            return
        n = len(self._frps.snapshot()["proxies"])
        self._win._show_info_bar(
            _CHANNEL_TEXT.get(state, state)
            + (f"　名单 {n} 条，数据已刷新" if state == "ok" else ""),
            "success" if state == "ok" else
            ("warning" if state == "unconfigured" else "error"),
            duration=4000)

    def _on_probe_once(self):
        """后台线程跑一轮 RTT 探测，不阻塞界面。"""
        import threading
        threading.Thread(target=self._prober.run_once, daemon=True,
                         name="visitor-probe-manual").start()
        self._win._show_info_bar("已发起一轮 RTT 探测", "info", duration=3000)

    def _on_toggle_probe(self):
        """启停后台 RTT 质量探测单例。"""
        if self._prober.running:
            self._prober.stop()
            self._win._show_info_bar("RTT 质量探测已暂停", "warning")
        else:
            self._prober.start()
            self._win._show_info_bar("RTT 质量探测已启动", "success")
        self._update_probe_labels()

    def _update_probe_labels(self):
        """同步探测开关按钮文案与探测状态标签。"""
        q_on = bool(self._prober.running)
        self.btn_probe_toggle.setText("暂停质量探测" if q_on else "启动质量探测")
        running = self._mgr.is_running()
        self.lbl_probe.setText("RTT 探测运行中（30s/轮）" if q_on else "RTT 探测未启动")
        self.lbl_probe.setTextColor(_C_SUCCESS if q_on and running else _C_MUTED,
                                    _C_SUCCESS if q_on and running else _C_MUTED)

    # ---------- frp 总开关 ----------

    def _on_frp_toggle(self):
        """运行中确认后优雅停止，未运行按注册表启动。"""
        if self._mgr.is_running():
            dlg = MessageBox("停止 frp",
                             "停止后所有隧道失效，已打开的 SSH/SFTP/RDP 会话将断开。\n"
                             "经 /api/stop 优雅收尾（端口干净释放），注册表保留。\n"
                             "确定停止吗？", self)
            dlg.yesButton.setText("停止")
            dlg.cancelButton.setText("取消")
            if not dlg.exec():
                return
            self._mgr.close_all_sessions("总开关停止 frpc")
            self._mgr.stop_frpc()
            self._win._append_log("[远程] 总开关停止 frpc")
            return
        if not self._mgr.records():
            self._win._show_info_bar("无已注册隧道，请先在「连接」添加隧道", "warning")
            self._hub.switchTo(self._hub.visitor_work)
            return
        try:
            result = self._mgr.apply()
        except (OSError, RuntimeError) as e:
            self._win._show_info_bar(f"frpc 启动失败：{e}", "error", duration=6000)
            return
        if result == "stopped":
            # 只剩已断开隧道时 apply 不会拉起进程，点行内链接即自动重连
            self._win._show_info_bar(
                "全部隧道处于「已断开」状态：点该行的 SSH/SFTP 重连，"
                "frpc 会自动随首条重连隧道启动", "warning", duration=5000)
            return
        self._win._show_info_bar("frpc 已启动（按注册表应用配置）", "success")
        self._win._append_log("[远程] 总开关启动 frpc")

    def _update_frp_toggle(self):
        """按 frpc 运行态同步总开关的文字和图标。"""
        running = self._mgr.is_running()
        self.btn_frp_toggle.setText("停止 frp" if running else "启动 frp")
        self.btn_frp_toggle.setIcon(
            FluentIcon.POWER_BUTTON if running else FluentIcon.PLAY)

    # ---------- frps 概览卡 ----------

    def _build_overview(self, body):
        """建 frps 概览卡，数据来自 /api/serverinfo 快照。"""
        card = CardWidget(body)
        card.setObjectName("frpsOverviewCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 10, 16, 10)
        v.setSpacing(4)
        head = QHBoxLayout()
        head.addWidget(StrongBodyLabel("frps 概览", card))
        head.addStretch(1)
        self.ov_src = CaptionLabel("", card)
        self.ov_src.setTextColor(QColor(0, 0, 0, 150), QColor(255, 255, 255, 150))
        head.addWidget(self.ov_src)
        v.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(28)
        self.ov_fields = {}
        for key, label in (("version", "frps 版本"),
                           ("clientCounts", "在线客户端"),
                           ("curConns", "当前连接"),
                           ("traffic", "今日流量↓/↑"),
                           ("xtcp", "xtcp 代理 在线/总")):
            col = QVBoxLayout()
            col.setSpacing(0)
            num = StrongBodyLabel("—", card)
            num.setStyleSheet("font-size: 17px; font-weight: 700;")
            cap = _hint_label(label, card, wrap=False)
            col.addWidget(num)
            col.addWidget(cap)
            row.addLayout(col)
            self.ov_fields[key] = num
        row.addStretch(1)
        v.addLayout(row)
        self._overview_card = card
        return card

    def _update_overview(self):
        """把 serverinfo 快照填进概览卡，没数据时整卡显示 —。"""
        try:
            info = self._frps.serverinfo()
        except RuntimeError:
            return
        if not info:
            for num in self.ov_fields.values():
                _set_num(num, "—", _C_MUTED, size=17)
            self.ov_src.setText("暂无数据")
            return
        counts = info.get("proxyTypeCounts") or {}
        xtcp_total = int(counts.get("xtcp") or 0)
        snap = self._frps.snapshot()
        xtcp_online = sum(1 for it in snap["proxies"].values()
                          if it.get("status") == "online")
        _set_num(self.ov_fields["version"], info.get("version") or "—", _C_ACCENT, 17)
        _set_num(self.ov_fields["clientCounts"], str(info.get("clientCounts") or 0), _C_SUCCESS, 17)
        _set_num(self.ov_fields["curConns"], str(info.get("curConns") or 0), _C_INFO, 17)
        _set_num(self.ov_fields["traffic"],
                 f"{_fmt_traffic(info.get('totalTrafficIn', 0))} / "
                 f"{_fmt_traffic(info.get('totalTrafficOut', 0))}", _C_ACCENT, 17)
        _set_num(self.ov_fields["xtcp"], f"{xtcp_online} / {xtcp_total}",
                 _C_SUCCESS if xtcp_online else _C_MUTED, 17)
        age = snap.get("age_sec")
        self.ov_src.setText(f"{age}s 前更新" if age is not None else "")

    # ---------- 刷新 ----------

    def refresh(self):
        """把同一帧内的多个刷新信号合并成一次整表重建。"""
        if self._refresh_pending:
            return
        self._refresh_pending = True
        QTimer.singleShot(0, self._refresh_now)

    def _refresh_now(self):
        """同步重建统计卡和隧道表，先清 pending 防吞新信号。"""
        self._refresh_pending = False
        mgr = self._mgr
        try:
            records = mgr.records()
        except RuntimeError:
            return
        running = mgr.is_running()
        active_n = sum(1 for r in records if not r.get("disabled"))
        self.lbl_frpc.setText(
            f"frpc {'运行中' if running else '未启动'}　{active_n} 条启用"
            + (f"　{len(records) - active_n} 条已断开"
               if len(records) > active_n else ""))
        self._update_frp_toggle()
        self.lbl_frpc.setTextColor(
            _C_SUCCESS if running else _C_MUTED,
            _C_SUCCESS if running else _C_MUTED)
        snap = self._frps.snapshot()
        self.lbl_frps.setText(
            _CHANNEL_TEXT.get(snap["state"], snap["state"])
            + (f"　{snap['age_sec']}s 前" if snap["state"] == "ok" else ""))
        _scolor = {"ok": _C_SUCCESS, "unconfigured": _C_MUTED}.get(snap["state"], _C_WARNING)
        self.lbl_frps.setTextColor(_scolor, _scolor)
        self._update_overview()
        self._update_probe_labels()

        sess_total = online_total = good_n = bad_n = 0
        rtts = []
        frps_states: dict = {}
        stats_map: dict = {}
        for rec in records:
            sn = rec.get("serverName", "")
            sess_total += len(mgr.sessions_on_port(rec.get("bindPort", 0)))
            frps_state = self._frps.online(sn)
            frps_states[sn] = frps_state
            if frps_state == "online":
                online_total += 1
            st = self._prober.stats(sn)
            stats_map[sn] = st
            if st["avg_ms"] is not None:
                rtts.append(st["avg_ms"])
            if st["grade"] in ("good", "nice", "fair"):
                good_n += 1
            elif st["grade"] == "bad":
                bad_n += 1
            # frps 权威离线、探测连续超时或 frpc 未运行都算失联，统一报给自愈逻辑
            lost = (not rec.get("disabled") and (
                    not running or frps_state == "offline"
                    or self._prober.verdict(sn) == "bad"))
            mgr.report_tunnel_issue(sn, lost)

        _set_num(self.num_run, "运行中" if running else "未启动",
                 _C_SUCCESS if running else _C_MUTED, size=20)
        self.lbl_run.setText("frpc 进程")
        self.num_tunnel.setText(str(len(records)))
        self.lbl_tunnel.setText("已注册隧道")
        if snap["state"] == "ok" and snap["fresh"]:
            _set_num(self.num_online, str(online_total), _C_SUCCESS)
            self.lbl_online.setText(f"设备在线 / {len(records)} 隧道（frps 权威）")
        else:
            _set_num(self.num_online, "—", _C_MUTED)
            self.lbl_online.setText("设备在线（感知未启用）")
        self.num_sess.setText(str(sess_total))
        self.lbl_sess.setText("打开的会话（SSH/SFTP/RDP）")
        if rtts:
            rtts.sort()
            _set_num(self.num_rtt, f"{int(rtts[len(rtts) // 2])}ms", _C_INFO)
            self.lbl_rtt.setText(f"RTT 中位数（{len(rtts)} 隧道有样本）")
        else:
            _set_num(self.num_rtt, "—", _C_MUTED)
            self.lbl_rtt.setText("RTT 中位数（探测积累中）")
        self.num_good.setText(str(good_n))
        self.lbl_good.setText("质量良好（优/良/一般）")
        self.num_bad.setText(str(bad_n))
        self.lbl_bad.setText("连续超时（在线但不可达）")

        self.table.setRowCount(0)
        self._row_recs.clear()
        for rec in records:
            sn = str(rec.get("serverName", ""))
            self._add_row(rec, running, frps_states.get(sn), stats_map.get(sn))
        if not records:
            self.lbl_hint.setText("暂无隧道")
        else:
            self.lbl_hint.setText(
                "断开仅关闭会话，注册保留；删除移除注册不可恢复。"
                "RDP 未开通：现有隧道只映射远端 22 端口，请用 SSH/SFTP，已有会话在「会话窗口」查看")

    def _add_row(self, rec, running, frps_state=None, st=None):
        """把一条注册记录渲染成总览表的一行。"""
        mgr = self._mgr
        sn = str(rec.get("serverName", ""))
        port = int(rec.get("bindPort", 0) or 0)
        sessions = mgr.sessions_on_port(port)
        if st is None:
            st = self._prober.stats(sn)
        table = self.table
        r = table.rowCount()
        table.insertRow(r)

        # 状态优先级不能乱：frpc 没跑时即便有残留会话也算未启动
        if rec.get("disabled"):
            status, color = "已断开", _C_WARNING
        elif not running:
            status, color = "未启动", _C_MUTED
        elif sessions:
            status, color = "会话中", _C_SUCCESS
        elif rec.get("prewarmedAt"):
            status, color = "已预热", _C_INFO
        else:
            status, color = "已连接", _C_ACCENT
        it = QTableWidgetItem(status)
        it.setForeground(color)
        if rec.get("prewarmedAt") and not sessions:
            it.setToolTip(f"预热打洞完成于 {rec.get('prewarmedAt')}，点击连接免打洞等待")
        table.setItem(r, 0, it)

        frps_text, frps_color = _FRPS_CELL.get(frps_state, _FRPS_CELL[None])
        it_frps = QTableWidgetItem(frps_text)
        it_frps.setForeground(frps_color)
        info = self._frps.info(sn)
        if info:
            it_frps.setToolTip(
                f"当前连接 {info['curConns']}　最近上线 {info['lastStartTime'] or '—'}")
        table.setItem(r, 1, it_frps)

        it_sn = QTableWidgetItem(sn)
        it_sn.setToolTip(f"{sn}\n最近使用：{rec.get('lastUsed') or '—'}")
        table.setItem(r, 2, it_sn)
        for col, text in ((3, rec.get("tableId", "") or "—"),
                          (4, str(port)), (9, rec.get("source", "") or "—")):
            item = QTableWidgetItem(text)
            item.setToolTip(text)
            table.setItem(r, col, item)

        # 样本少于 4 个不画趋势，免得太短的柱子误导判断
        g_text, g_color = _GRADE_CELL.get(st["grade"], _GRADE_CELL["unknown"])
        avg = st["avg_ms"]
        rtt_text = f"{avg:.0f}ms {g_text}" if avg is not None else f"— {g_text}"
        spark = _spark(st["recent"]) if st["samples"] >= 4 else ""
        it_rtt = QTableWidgetItem(f"{rtt_text} {spark}".rstrip())
        it_rtt.setForeground(g_color if avg is not None else _C_MUTED)
        it_rtt.setToolTip(f"样本 {st['samples']}（成功 {st['ok']}）")
        table.setItem(r, 5, it_rtt)

        p95 = st["p95_ms"]
        it_p95 = QTableWidgetItem(f"{p95:.0f}ms" if p95 is not None else "—")
        if p95 is None:
            it_p95.setForeground(_C_MUTED)
        table.setItem(r, 6, it_p95)

        # 没样本时成功率显示 — 而不是 0%，避免把没测过当成全超时
        rate = ("%.0f%%" % (st["ok"] / st["samples"] * 100)
                if st["samples"] else "—")
        it_rate = QTableWidgetItem(rate)
        if st["samples"] and st["ok"] < st["samples"]:
            it_rate.setForeground(_C_WARNING)
        elif not st["samples"]:
            it_rate.setForeground(_C_MUTED)
        table.setItem(r, 7, it_rate)

        if info:
            traffic = f"↓{_fmt_traffic(info['todayTrafficIn'])} ↑{_fmt_traffic(info['todayTrafficOut'])}"
        else:
            traffic = "—"
        it_tr = QTableWidgetItem(traffic)
        if not info:
            it_tr.setForeground(_C_MUTED)
        table.setItem(r, 8, it_tr)

        # 委托不支持置灰，离线时不给 SSH/SFTP 链接；已断开保留链接点了即重连
        confirmed_offline = frps_state == "offline" and not rec.get("disabled")
        disabled_row = bool(rec.get("disabled"))
        self._row_recs[r] = rec
        links = []
        if not confirmed_offline:
            links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
        if not disabled_row:
            links.append(("断开", "ghost", "disconnect"))
        links.append(("删除", "danger", "delete"))
        cell = QTableWidgetItem("")
        cell.setData(LINKS_ROLE, tuple(links))
        table.setItem(r, OPS_COL, cell)

    def _on_ops_link(self, row, _col, action):
        """操作列链接分发，rdp 保留路由能力以备 3389 隧道落地。"""
        rec = self._row_recs.get(row)
        if rec is None:
            return
        sn = str(rec.get("serverName", ""))
        if action in ("ssh", "sftp", "rdp"):
            self._open(action, sn, rec)
        elif action == "disconnect":
            self._disconnect(sn)
        elif action == "delete":
            self._delete(sn)

    def _on_row_activated(self, row, _col):
        """双击非操作列打开该隧道 SSH。"""
        if _col == OPS_COL:
            return
        rec = self._row_recs.get(row)
        if rec is not None:
            self._open("ssh", str(rec.get("serverName", "")), rec)

    # ---------- 操作 ----------

    def _open(self, kind, sn, rec):
        """走会话管理器打开会话，失败提示由主窗口统一弹。"""
        table_id = str(rec.get("tableId", "") or "")
        self._mgr.open_session(kind, sn, table_id, notifier=self._win)
        self._win._append_log(f"[远程] 经隧道 {sn} 打开 {kind.upper()} 会话")

    def _confirm_transfer(self, sn):
        """端口上有传输或驻留会话时先确认，防误断任务。"""
        rec = next((r for r in self._mgr.records()
                    if r.get("serverName") == sn), None)
        if rec is None:
            return False
        if not self._mgr.is_busy_on_port(rec.get("bindPort", 0)):
            return True
        dlg = MessageBox("会话任务进行中",
                         f"隧道「{sn}」上有文件传输 / 终端会话任务正在进行。\n"
                         "继续将立即中断任务并关闭相关会话。确定吗？", self)
        dlg.yesButton.setText("继续")
        dlg.cancelButton.setText("取消")
        return bool(dlg.exec())

    def _disconnect(self, sn):
        """断开隧道但保留注册，apply 放后台线程执行。"""
        mgr = self._mgr
        if not mgr.is_running():
            self._info("当前 frpc 未启动，隧道未建立，无需断开", "warning")
            return
        if not self._confirm_transfer(sn):
            return

        def _done(result: str):
            """后台断开结果回 GUI 后提示。"""
            if result == "ok":
                self._info(f"已断开隧道 {sn}：会话已关闭、端口已释放，"
                           "注册保留，点 SSH/SFTP 可重连", "success")
            elif result == "not_running":
                self._info("当前 frpc 未启动", "warning")
            else:
                self._info(f"隧道 {sn} 断开失败", "error")
            self.refresh()

        mgr.disconnect_visitor_async(sn, _done)
        self.refresh()

    def _delete(self, sn):
        """确认后彻底删除隧道注册，apply 放后台执行。"""
        mgr = self._mgr
        if not self._confirm_transfer(sn):
            return
        dlg = MessageBox("删除隧道",
                         f"确定删除隧道「{sn}」吗？\n删除后将从注册表与持久化配置中移除，"
                         "下次启动不再恢复。", self)
        dlg.yesButton.setText("删除")
        dlg.cancelButton.setText("取消")
        if not dlg.exec():
            return

        def _done(result: str):
            """后台删除结果回 GUI 后提示。"""
            if result == "ok":
                self._info(f"已删除隧道 {sn}", "success")
            else:
                self._info(f"隧道 {sn} 删除失败（{result}）", "error")
            self.refresh()

        mgr.delete_visitor_async(sn, _done)

    def _info(self, msg, kind):
        """统一走主窗口信息栏，4 秒消失。"""
        self._win._show_info_bar(msg, kind, duration=4000)


# ==================== 视图 2：连接 ====================

class VisitorWork(QWidget):
    """连接页：XTCP 添加访客表单与 TCP 直连表单互斥切换，注册表统一在总览看。"""

    def __init__(self, win, hub, parent=None):
        """搭 XTCP 添加访客卡与 TCP 直连卡，两套表单按模式整块切换。"""
        super().__init__(parent)
        self.setObjectName("remoteVisitorWork")
        _transparent(self)
        self._win = win
        self._hub = hub
        self._mgr = get_session_manager()
        self._cred_dirty = False

        body = QWidget(self)
        body.setAutoFillBackground(False)
        set_transparent_bg(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 8, 20, 12)
        lay.setSpacing(12)

        self.mode_seg = SegmentedWidget(body)
        self.mode_seg.addItem("xtcp", "XTCP 访客（P2P 打洞）")
        self.mode_seg.addItem("tcp", "TCP 直连（经 frps / 局域网）")
        # 必须在加完 item 后再锁高：空控件 sizeHint 高为 0，先锁会把 maxHeight 锁成 0
        self.mode_seg.setFixedHeight(self.mode_seg.sizeHint().height())
        self.mode_seg.currentItemChanged.connect(self._on_conn_mode_changed)
        lay.addWidget(self.mode_seg)

        # XTCP 添加访客卡
        self.add_card = CardWidget(body)
        add_card = self.add_card
        al = QVBoxLayout(add_card)
        al.setContentsMargins(16, 14, 16, 14)
        al.setSpacing(8)
        al.addWidget(BodyLabel("添加访客", add_card))
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        # 球桌号搜索 300ms 防抖异步查库，命中后带出 snk_code 填 serverName
        self.edit_table_search = SearchLineEdit(add_card)
        self.edit_table_search.setPlaceholderText("搜索球桌号")
        self.edit_table_search.setFixedWidth(260)
        self.edit_table_search.textChanged.connect(self._on_table_search_changed)
        self.edit_table_search.clearSignal.connect(self._hide_table_candidates)
        self.edit_name = LineEdit(add_card)
        self.edit_name.setPlaceholderText("与球桌端同名")
        self.edit_name.setFixedWidth(260)
        self.edit_key = PasswordLineEdit(add_card)
        self.edit_key.setPlaceholderText("留空使用默认值")
        self.edit_key.setFixedWidth(200)
        self.spin_port = FittedSpinBox(add_card)
        self.spin_port.setRange(0, 65535)
        self.spin_port.setValue(0)
        self.spin_port.setSpecialValueText("随机")
        self.edit_table_id = LineEdit(add_card)
        self.edit_table_id.setFixedWidth(130)
        self.xtcp_user = LineEdit(add_card)
        self.xtcp_user.setPlaceholderText("设备账号")
        self.xtcp_user.setFixedWidth(260)
        self.xtcp_pass = PasswordLineEdit(add_card)
        self.xtcp_pass.setPlaceholderText("设备密码")
        self.xtcp_pass.setFixedWidth(200)
        # 用 textEdited 而非 textChanged，避免代码回填被当成用户手改
        self.xtcp_user.textEdited.connect(lambda _t: self._mark_cred_dirty(True))
        self.xtcp_pass.textEdited.connect(lambda _t: self._mark_cred_dirty(True))
        self.xtcp_remember = CheckBox("记住密码", add_card)
        self.xtcp_remember.setChecked(True)
        self.xtcp_remember.setToolTip("勾选后凭据加密保存，取消则仅本次有效")
        self.xtcp_pass.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DEVICE))
        self.xtcp_remember.toggled.connect(
            lambda _c: self._refresh_cred_hint(cred.KIND_DEVICE))
        self.xtcp_cred_hint = CaptionLabel("", add_card)
        self.xtcp_cred_hint.setTextColor(_C_MUTED, _C_MUTED)
        grid.addWidget(BodyLabel("球桌搜索:", add_card), 0, 0)
        grid.addWidget(self.edit_table_search, 0, 1)
        grid.addWidget(BodyLabel("secretKey:", add_card), 0, 2)
        grid.addWidget(self.edit_key, 0, 3)
        grid.addWidget(BodyLabel("serverName:", add_card), 1, 0)
        grid.addWidget(self.edit_name, 1, 1)
        grid.addWidget(BodyLabel("本地端口:", add_card), 1, 2)
        grid.addWidget(self.spin_port, 1, 3, Qt.AlignLeft)
        grid.addWidget(BodyLabel("关联球桌:", add_card), 2, 0)
        grid.addWidget(self.edit_table_id, 2, 1, Qt.AlignLeft)
        grid.addWidget(BodyLabel("SSH 账号:", add_card), 3, 0)
        grid.addWidget(self.xtcp_user, 3, 1)
        grid.addWidget(BodyLabel("SSH 密码:", add_card), 3, 2)
        grid.addWidget(self.xtcp_pass, 3, 3, Qt.AlignLeft)
        grid.addWidget(self.xtcp_remember, 4, 1, Qt.AlignLeft)
        grid.setColumnStretch(4, 1)
        al.addLayout(grid)
        al.addWidget(self.xtcp_cred_hint)
        self._load_ssh_credentials()

        self._cand_list = QListWidget(add_card)
        self._cand_list.setFixedHeight(132)
        self._cand_list.setVisible(False)
        self._cand_list.itemClicked.connect(self._on_table_candidate_clicked)
        _style_cand_list(self._cand_list)
        al.addWidget(self._cand_list)

        # 注册只写 TOML 不拉 frpc，连接才占隧道
        btns = QHBoxLayout()
        self.btn_add = PrimaryPushButton(FluentIcon.ADD, "添加并注册", add_card)
        self.btn_add.clicked.connect(self._on_add)
        btns.addWidget(self.btn_add)
        self.btn_add_connect = PushButton(FluentIcon.PLAY, "添加并连接 SSH", add_card)
        self.btn_add_connect.clicked.connect(self._on_add_connect)
        btns.addWidget(self.btn_add_connect)
        btns.addStretch(1)
        self.btn_xtcp_clear = PushButton(FluentIcon.DELETE, "清除已保存凭据", add_card)
        self.btn_xtcp_clear.setToolTip("清除已保存的设备密码，账号保留")
        self.btn_xtcp_clear.clicked.connect(
            lambda: self._clear_credentials(cred.KIND_DEVICE))
        btns.addWidget(self.btn_xtcp_clear)
        al.addLayout(btns)
        al.addWidget(_hint_label(
            "此处填设备凭据，与 TCP 直连凭据互不覆盖；取消「记住密码」仅本次有效。"
            "注册后的隧道列表与连接入口见「会话总览」。", add_card))
        lay.addWidget(self.add_card)

        # TCP 直连卡，凭据键独立于设备凭据
        self.tcp_card = CardWidget(body)
        tl = QVBoxLayout(self.tcp_card)
        tl.setContentsMargins(16, 14, 16, 14)
        tl.setSpacing(8)
        tl.addWidget(BodyLabel("TCP 直连", self.tcp_card))
        tcp_grid = QGridLayout()
        tcp_grid.setHorizontalSpacing(12)
        tcp_grid.setVerticalSpacing(8)
        self.tcp_host = LineEdit(self.tcp_card)
        self.tcp_host.setPlaceholderText("IP 或域名")
        self.tcp_host.setFixedWidth(220)
        self.tcp_port = FittedSpinBox(self.tcp_card)
        self.tcp_port.setRange(1, 65535)
        self.tcp_port.setValue(22)
        self.tcp_user = LineEdit(self.tcp_card)
        self.tcp_user.setFixedWidth(150)
        self.tcp_pass = PasswordLineEdit(self.tcp_card)
        self.tcp_pass.setFixedWidth(150)
        # 直连主机常是 frps 服务器的 root 账号，和设备账号分开存 tcp_ssh_*
        _merged = _app_settings_merged()
        self.tcp_user.setText(str(_merged.get("tcp_ssh_user", "") or ""))
        self.tcp_pass.setText(str(_merged.get("tcp_ssh_pass", "") or ""))
        self.tcp_remember = CheckBox("记住密码", self.tcp_card)
        self.tcp_remember.setChecked(True)
        self.tcp_remember.setToolTip("勾选后凭据加密保存，取消则仅本次有效")
        self.tcp_pass.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DIRECT))
        self.tcp_user.textEdited.connect(
            lambda _t: self._refresh_cred_hint(cred.KIND_DIRECT))
        self.tcp_remember.toggled.connect(
            lambda _c: self._refresh_cred_hint(cred.KIND_DIRECT))
        self.tcp_cred_hint = CaptionLabel("", self.tcp_card)
        self.tcp_cred_hint.setTextColor(_C_MUTED, _C_MUTED)
        tcp_grid.addWidget(BodyLabel("主机:", self.tcp_card), 0, 0)
        tcp_grid.addWidget(self.tcp_host, 0, 1)
        tcp_grid.addWidget(BodyLabel("端口:", self.tcp_card), 0, 2)
        tcp_grid.addWidget(self.tcp_port, 0, 3, Qt.AlignLeft)
        tcp_grid.addWidget(BodyLabel("用户:", self.tcp_card), 1, 0)
        tcp_grid.addWidget(self.tcp_user, 1, 1)
        tcp_grid.addWidget(BodyLabel("密码:", self.tcp_card), 1, 2)
        tcp_grid.addWidget(self.tcp_pass, 1, 3, Qt.AlignLeft)
        tcp_grid.addWidget(self.tcp_remember, 2, 1, Qt.AlignLeft)
        tcp_grid.setColumnStretch(4, 1)
        tl.addLayout(tcp_grid)
        tl.addWidget(self.tcp_cred_hint)

        tcp_btns = QHBoxLayout()
        tcp_btns.setSpacing(8)
        self.btn_tcp_ssh = PrimaryPushButton(FluentIcon.COMMAND_PROMPT, "连接 SSH", self.tcp_card)
        self.btn_tcp_ssh.clicked.connect(lambda: self._tcp_connect("ssh"))
        tcp_btns.addWidget(self.btn_tcp_ssh)
        self.btn_tcp_sftp = PushButton(FluentIcon.FOLDER, "连接 SFTP", self.tcp_card)
        self.btn_tcp_sftp.clicked.connect(lambda: self._tcp_connect("sftp"))
        tcp_btns.addWidget(self.btn_tcp_sftp)
        btn_save = PushButton(FluentIcon.ADD, "保存服务器", self.tcp_card)
        btn_save.setToolTip("存入服务器列表")
        btn_save.clicked.connect(self._tcp_save)
        tcp_btns.addWidget(btn_save)
        btn_del = PushButton(FluentIcon.DELETE, "删除选中", self.tcp_card)
        btn_del.clicked.connect(self._tcp_delete_selected)
        tcp_btns.addWidget(btn_del)
        tcp_btns.addStretch(1)
        self.btn_tcp_clear = PushButton(FluentIcon.DELETE, "清除已保存凭据", self.tcp_card)
        self.btn_tcp_clear.setToolTip("清除已保存的直连密码，账号保留")
        self.btn_tcp_clear.clicked.connect(
            lambda: self._clear_credentials(cred.KIND_DIRECT))
        tcp_btns.addWidget(self.btn_tcp_clear)
        tl.addLayout(tcp_btns)

        tl.addSpacing(12)
        tl.addWidget(BodyLabel("保存的服务器", self.tcp_card))
        self.tcp_table = TableWidget(self.tcp_card)
        self.tcp_table.setColumnCount(2)
        self.tcp_table.setHorizontalHeaderLabels(["主机:端口", "操作"])
        self.tcp_table.verticalHeader().setVisible(False)
        self.tcp_table.setAlternatingRowColors(True)
        self.tcp_table.setWordWrap(False)
        self.tcp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tcp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tcp_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tcp_table.setColumnWidth(1, 70)
        self.tcp_table.setMinimumHeight(150)
        self.tcp_table.setMaximumHeight(230)
        self.tcp_table.cellClicked.connect(self._on_tcp_row_clicked)
        tl.addWidget(self.tcp_table)
        tl.addSpacing(8)
        tl.addWidget(_hint_label(
            "此处填直连主机凭据，与设备凭据互不覆盖；主机可填局域网地址或 frps 转发端口。",
            self.tcp_card))
        self.tcp_card.setVisible(False)
        lay.addWidget(self.tcp_card)
        # 富余高度交给底部弹簧，分段条和表单卡都保持自然高度靠顶
        lay.addStretch(1)

        self._search_kw = ""
        self._cand_rows = []
        self._cand_worker = None
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(300)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._do_table_search)

        self.mode_seg.setCurrentItem(self._saved_conn_mode())
        self._apply_conn_mode(self._saved_conn_mode(), save=False)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

    def showEvent(self, event):
        """露出时回填最新设备凭据，别处改了密码也能同步过来。"""
        super().showEvent(event)
        self._load_ssh_credentials()

    # ---------- 连接模式与凭据 ----------

    def _saved_conn_mode(self) -> str:
        """读上次保存的连接模式，非 tcp 一律按 xtcp 处理。"""
        return "tcp" if _app_settings_merged().get("remote_conn_mode") == "tcp" else "xtcp"

    def _on_conn_mode_changed(self, key):
        """分段控件切换转发给 _apply_conn_mode。"""
        self._apply_conn_mode(str(key))

    def _apply_conn_mode(self, key: str, save: bool = True):
        """切换 XTCP/TCP 表单显隐并记忆模式。"""
        tcp = (key == "tcp")
        self.add_card.setVisible(not tcp)
        self.tcp_card.setVisible(tcp)
        if save:
            try:
                from core import app_settings
                app_settings.set("remote_conn_mode", key)
            except Exception:
                pass
        if tcp:
            self._refresh_tcp_table()

    def _mark_cred_dirty(self, dirty: bool):
        """标记用户手改过凭据，回填时不覆盖未提交输入。"""
        self._cred_dirty = bool(dirty)

    def _settings_snapshot(self) -> dict:
        """优先读主窗口设置缓存，失败回退配置门面。"""
        try:
            return dict(self._win._load_settings() or {})
        except Exception:
            return _app_settings_merged()

    def _load_ssh_credentials(self, force: bool = False):
        """把设备 SSH 凭据填进 XTCP 表单，脏表单非 force 不动。"""
        if self._cred_dirty and not force:
            return
        s = self._settings_snapshot()
        user_key, pass_key = cred.credential_keys(cred.KIND_DEVICE)
        self.xtcp_user.setText(str(s.get(user_key, "") or ""))
        self.xtcp_pass.setText(str(s.get(pass_key, "") or ""))
        self._cred_dirty = False
        self._refresh_cred_hint(cred.KIND_DEVICE)

    def _persist_settings(self, data: dict) -> bool:
        """优先走主窗口 _save_settings 同步内存缓存，兜底直写 app_settings。"""
        if not data:
            return False
        saver = getattr(self._win, "_save_settings", None)
        try:
            if callable(saver):
                saver(data)
                return True
            from core import app_settings
            for k, v in data.items():
                app_settings.set(k, v)
            return True
        except Exception:
            return False

    def _save_ssh_credentials(self) -> bool:
        """非空设备凭据写回 ssh_user/ssh_pass，不勾记住密码时只存内存。"""
        user = self.xtcp_user.text().strip()
        password = self.xtcp_pass.text()
        remember = self.xtcp_remember.isChecked()
        if password and not remember:
            cred.get_session_store().set(cred.KIND_DEVICE, user, password)
            self._win._append_log(
                "[远程] 设备 SSH 凭据仅用于本次会话（未勾选记住密码，未写入 ssh_pass）")
        data = cred.credential_patch(cred.KIND_DEVICE, user, password,
                                    remember=remember)
        if not data:
            return False
        changed = any(str(self._settings_snapshot().get(k, "")) != str(v)
                      for k, v in data.items())
        if not self._persist_settings(data):
            return False
        self._cred_dirty = False
        if changed:
            self._win._append_log("[远程] 设备 SSH 凭据已更新（ssh_user/ssh_pass）")
        self._refresh_cred_hint(cred.KIND_DEVICE)
        return True

    def _refresh_cred_hint(self, kind: str):
        """刷新凭据来源提示，表单值和已存值一致时不算新输入。"""
        hint = (getattr(self, "xtcp_cred_hint", None) if kind == cred.KIND_DEVICE
                else getattr(self, "tcp_cred_hint", None))
        if hint is None:
            return
        if kind == cred.KIND_DEVICE:
            user, pwd = self.xtcp_user.text(), self.xtcp_pass.text()
            remember = self.xtcp_remember.isChecked()
        else:
            user, pwd = self.tcp_user.text(), self.tcp_pass.text()
            remember = self.tcp_remember.isChecked()
        settings = self._settings_snapshot()
        user_key, pass_key = cred.credential_keys(kind)
        creds = cred.resolve_credentials(
            kind,
            form_username=user if user != str(settings.get(user_key, "") or "") else "",
            form_password=pwd if pwd != str(settings.get(pass_key, "") or "") else "",
            settings=settings, session=cred.get_session_store())
        text = cred.source_hint(kind, creds)
        if creds.has_password and not remember:
            text += "　已取消「记住密码」"
        hint.setText(text)

    def _clear_credentials(self, kind: str):
        """确认后清空已存密码但保留账号，同步清表单和内存会话表。"""
        if not self._confirm_clear_credentials(kind):
            return
        user_key, pass_key = cred.credential_keys(kind)
        ok = self._persist_settings(cred.clear_patch(kind))
        cred.get_session_store().clear(kind)
        if kind == cred.KIND_DEVICE:
            self.xtcp_pass.setText("")
            self._cred_dirty = False
        else:
            self.tcp_pass.setText("")
        if ok:
            self._win._append_log(
                f"[远程] 已清除保存的{cred.kind_label(kind)}凭据（{pass_key} 已置空，"
                f"{user_key} 保留）")
            self._win._show_info_bar(
                f"已清除保存的{cred.kind_label(kind)}密码，下次连接需重新输入", "success")
        else:
            self._win._show_info_bar("清除失败：无法写入配置文件", "error")
        self._refresh_cred_hint(kind)

    def _confirm_clear_credentials(self, kind: str) -> bool:
        """清密码前弹二次确认，账号保留。"""
        user_key, _pass_key = cred.credential_keys(kind)
        dlg = MessageBox("确认清除凭据",
                         f"将清空配置文件里保存的{cred.kind_label(kind)} SSH 密码，"
                         f"账号（{user_key}）保留。\n清除后下次连接需要重新输入密码，是否继续？",
                         self)
        dlg.yesButton.setText("清除")
        dlg.cancelButton.setText("取消")
        return bool(dlg.exec())

    # ---------- TCP 直连 ----------

    def _refresh_tcp_table(self):
        """按 settings tcp_servers 重建保存的服务器表。"""
        self.tcp_table.setRowCount(0)
        for entry in load_tcp_servers():
            r = self.tcp_table.rowCount()
            self.tcp_table.insertRow(r)
            it = QTableWidgetItem(entry)
            it.setToolTip("点击行填入上方表单")
            self.tcp_table.setItem(r, 0, it)
            wrap = QWidget(self.tcp_table)
            set_transparent_bg(wrap)
            h = QHBoxLayout(wrap)
            h.setContentsMargins(0, 0, 0, 0)
            btn = ToolButton(FluentIcon.DELETE, wrap)
            btn.setFixedSize(28, 24)
            btn.setToolTip(f"删除 {entry}")
            # e=entry 绑死当前值，防闭包晚绑定全删最后一行
            btn.clicked.connect(lambda _=False, e=entry: self._tcp_delete_entry(e))
            h.addWidget(btn, 0, Qt.AlignCenter)
            self.tcp_table.setCellWidget(r, 1, wrap)

    def _on_tcp_row_clicked(self, row, _col):
        """点服务器行把 host 和 port 填回表单，端口解析失败兜底 22。"""
        servers = load_tcp_servers()
        if not (0 <= row < len(servers)):
            return
        entry = servers[row]
        host, _, port_str = entry.rpartition(":")
        if not host:
            host, port = entry, 22
        else:
            try:
                port = int(port_str)
            except ValueError:
                host, port = entry, 22
        self.tcp_host.setText(host)
        self.tcp_port.setValue(port)

    def _tcp_save(self):
        """把当前 host:port 去重后存入 tcp_servers。"""
        host = self.tcp_host.text().strip()
        if not host:
            self._win._show_info_bar("请先填写主机地址", "warning")
            return
        entry = f"{host}:{self.tcp_port.value()}"
        if save_tcp_server(entry):
            self._win._show_info_bar(f"已保存服务器 {entry}", "success")
            self._win._append_log(f"[远程] 已保存服务器: {entry}")
        else:
            self._win._show_info_bar(f"{entry} 已在服务器列表", "info", duration=3000)
        self._refresh_tcp_table()

    def _tcp_delete_selected(self):
        """删除当前选中行的服务器条目。"""
        servers = load_tcp_servers()
        row = self.tcp_table.currentRow()
        if 0 <= row < len(servers):
            self._tcp_delete_entry(servers[row])

    def _tcp_delete_entry(self, entry: str):
        """按整串条目删除服务器并刷新列表。"""
        if not delete_tcp_server(entry):
            return
        self._win._show_info_bar(f"已删除服务器 {entry}", "success")
        self._win._append_log(f"[远程] 已删除服务器: {entry}")
        self._refresh_tcp_table()

    def _tcp_connect(self, kind: str):
        """TCP 直连 SSH/SFTP，使用独立的 tcp_ssh_* 凭据。"""
        host = self.tcp_host.text().strip()
        if not host:
            self._win._show_info_bar("请输入主机地址", "warning")
            self.tcp_host.setFocus()
            return
        remember = self.tcp_remember.isChecked()
        password = self.tcp_pass.text()
        if password and not remember:
            cred.get_session_store().set(cred.KIND_DIRECT, self.tcp_user.text(), password)
            self._win._append_log(
                "[远程] 直连凭据仅用于本次会话（未勾选记住密码，未写入 tcp_ssh_pass）")
        self._persist_settings(cred.credential_patch(
            cred.KIND_DIRECT, self.tcp_user.text(), password, remember=remember))
        self._refresh_cred_hint(cred.KIND_DIRECT)
        creds = cred.resolve_credentials(
            cred.KIND_DIRECT, form_username=self.tcp_user.text(),
            form_password=password, settings=self._settings_snapshot(),
            session=cred.get_session_store())
        self._win._append_log(
            f"[远程] TCP 直连 {kind.upper()} {host}:{self.tcp_port.value()}")
        self._mgr.open_direct_session(
            kind, host, self.tcp_port.value(), name=host, notifier=self._win,
            username=creds.username, password=creds.password)

    # ---------- 球桌搜索联动 ----------

    def _on_table_search_changed(self, text=""):
        """输入变化先收起旧候选，300ms 防抖后再查库。"""
        self._search_kw = str(text or "").strip()
        if not self._search_kw:
            self._hide_table_candidates()
            return
        self._search_timer.start()

    def _do_table_search(self):
        """起后台线程查球桌，打断旧查询并逐个断开旧信号槽。"""
        kw = self._search_kw
        if not kw:
            return
        if self._cand_worker is not None and self._cand_worker.isRunning():
            self._cand_worker.requestInterruption()
            for sig, slot in getattr(self, '_cand_slots', []):
                try:
                    sig.disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self._cand_worker = AftersaleDBWorker(
            table_db.query_page, 1, 20, kw,
            include_test=False, include_manual=False, include_tuidan=False)
        on_result = lambda result, k=kw: self._on_table_candidates(k, result)
        on_error = lambda _m: self._hide_table_candidates()
        self._cand_worker.result_ready.connect(on_result)
        self._cand_worker.error.connect(on_error)
        self._cand_slots = [(self._cand_worker.result_ready, on_result),
                            (self._cand_worker.error, on_error)]
        self._cand_worker.start()

    def _on_table_candidates(self, kw, result):
        """丢弃过期关键词结果，唯一命中直接带出，多命中列候选。"""
        if kw != self._search_kw:
            return
        rows = (result or ([], []))[1] or []
        if len(rows) == 1:
            self._apply_table(rows[0])
            self._hide_table_candidates()
            return
        self._cand_list.clear()
        if not rows:
            item = QListWidgetItem(f"未找到「{kw}」的球桌，可直接手填 serverName")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self._cand_list.addItem(item)
            self._cand_list.setVisible(True)
            return
        self._cand_rows = rows
        for r in rows:
            name = str(r.get("name") or "")
            room = str(r.get("roomName") or "")
            snk = str(r.get("snk_code") or "")
            item = QListWidgetItem(f"{name}　{room}")
            item.setToolTip(f"桌号: {name}\n球房: {room}\nSNK: {snk or '（未登记）'}")
            self._cand_list.addItem(item)
        self._cand_list.setVisible(True)

    def _on_table_candidate_clicked(self, item):
        """点选候选行后带出球桌信息并收起列表。"""
        row_idx = self._cand_list.row(item)
        if 0 <= row_idx < len(self._cand_rows):
            self._apply_table(self._cand_rows[row_idx])
        self._hide_table_candidates()

    def _apply_table(self, row):
        """带出关联球桌号与 snk_code，没登记 snk 时提示补录。"""
        name = str(row.get("name") or "").strip()
        snk = str(row.get("snk_code") or "").strip()
        if name:
            self.edit_table_id.setText(name)
        if snk:
            self.edit_name.setText(snk)
        else:
            self._win._show_info_bar(
                f"球桌 {name} 未登记 snk 标识，请在球桌管理补录或手填 serverName",
                "warning", duration=4000)

    def _hide_table_candidates(self):
        """收起候选列表。"""
        self._cand_list.setVisible(False)

    # ---------- 注册与连接 ----------

    def _register(self):
        """按表单注册 visitor 并落盘，运行中顺手热重载，成功返回 serverName。"""
        sn = self.edit_name.text().strip()
        if not sn:
            self._win._show_info_bar("请输入 serverName（snk 标识）", "warning")
            self.edit_name.setFocus()
            return ""
        try:
            self._mgr.register_visitor(
                sn,
                bind_port=self.spin_port.value() or None,
                secret_key=self.edit_key.text().strip() or None,
                source=SOURCE_MANUAL,
                table_id=self.edit_table_id.text().strip())
            self._mgr.persist()
            # frpc 在跑必须热重载，否则新 visitor 的本地端口不会监听
            if self._mgr.is_running():
                self._mgr.apply()
        except (OSError, RuntimeError, ValueError) as e:
            self._win._show_info_bar(f"注册失败：{e}", "error", duration=5000)
            return ""
        self.edit_name.clear()
        self.edit_key.clear()
        self.edit_table_id.clear()
        self.edit_table_search.clear()
        self.spin_port.setValue(0)
        # 注册表变更信号会驱动总览表刷新，本页不再重复维护一张注册表
        return sn

    def _on_add(self):
        """添加并注册：先落设备凭据再注册。"""
        self._save_ssh_credentials()
        sn = self._register()
        if sn:
            self._win._show_info_bar(f"已注册访客 {sn}", "success")
            self._win._append_log(f"[远程] 注册 visitor {sn}")

    def _on_add_connect(self):
        """添加并连接 SSH：注册成功后从注册表反查 tableId 再开会话。"""
        self._save_ssh_credentials()
        sn = self._register()
        if not sn:
            return
        rec = next((r for r in self._mgr.records()
                    if r.get("serverName") == sn), {})
        self._mgr.open_session("ssh", sn, str(rec.get("tableId", "") or ""),
                               notifier=self._win)
        self._win._append_log(f"[远程] 注册并连接 visitor {sn}（SSH）")


# ==================== 视图 3：frps 代理 ====================

class FrpsProxiesWork(QWidget):
    """frps 服务端代理清单，按类型分段筛选，xtcp/tcp 支持行内连接与注册。"""

    _LOCAL_CELL = {
        "registered": ("● 已注册", _C_SUCCESS),
        "disabled": ("○ 已断开", _C_WARNING),
        "none": ("— 未注册", _C_MUTED),
    }

    def __init__(self, win, hub, parent=None):
        """搭搜索框、类型分段条和 9 列代理表。"""
        super().__init__(parent)
        self.setObjectName("remoteFrpsProxiesWork")
        _transparent(self)
        self._win = win
        self._hub = hub
        self._frps = get_frps_client()
        self._mgr = get_session_manager()
        self._tab = "tcp"

        body = QWidget(self)
        body.setAutoFillBackground(False)
        set_transparent_bg(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 8, 20, 12)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.lbl_state = BodyLabel("frps 代理清单", body)
        head.addWidget(self.lbl_state)
        head.addStretch(1)
        self.edit_kw = SearchLineEdit(body)
        self.edit_kw.setPlaceholderText("搜索代理名")
        self.edit_kw.setFixedWidth(200)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(300)
        self._search_timer.timeout.connect(self.refresh)
        self.edit_kw.textChanged.connect(lambda _t: self._search_timer.start())
        head.addWidget(self.edit_kw)
        btn_refresh = PushButton(FluentIcon.SYNC, "刷新感知", body)
        btn_refresh.setToolTip("重新拉取 frps 全类型代理清单（后台线程）")
        btn_refresh.clicked.connect(lambda: self._frps.request_refresh())
        head.addWidget(btn_refresh)
        lay.addLayout(head)

        self.tabs = SegmentedWidget(body)
        for t in _PROXY_TABS:
            self.tabs.addItem(t, t.upper())
        self.tabs.setCurrentItem(self._tab)
        self.tabs.currentItemChanged.connect(self._on_tab_changed)
        lay.addWidget(self.tabs)

        card = CardWidget(body)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        self.table = TableWidget(card)
        _init_table(
            self.table,
            ["Name", "Port / 域名", "Connections", "Traffic In",
             "Traffic Out", "ClientVersion", "Status", "本地", "操作"],
            {1: 110, 2: 90, 3: 96, 4: 96, 5: 100, 6: 80, 7: 92, 8: 220},
            stretch_col=0)
        self.table.setMinimumHeight(260)
        cl.addWidget(self.table, 1)
        lay.addWidget(card, 1)
        self._row_recs: dict = {}
        install_ops_links(self.table, self._on_proxy_ops_link)

        self.lbl_hint = _hint_label("显示 frps 服务端已注册的代理", body)
        lay.addWidget(self.lbl_hint)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(body)

        # all_proxies 覆盖全类型，proxies 只带 xtcp，两个信号都得接
        self._frps.all_proxies_changed.connect(lambda _d: self.refresh())
        self._frps.proxies_changed.connect(lambda _d: self.refresh())
        self._frps.channel_state_changed.connect(lambda _s: self.refresh())

    def _on_tab_changed(self, key):
        """切换代理类型页签并重绘。"""
        if key in _PROXY_TABS:
            self._tab = key
            self.refresh()

    def showEvent(self, event):
        """切回本页时重绘，补齐隐藏期间的感知更新。"""
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        """按当前类型与搜索词重绘代理表。"""
        snap_state = self._frps.snapshot().get("state")
        rows = self._frps.all_proxies().get(self._tab, [])
        kw = str(self.edit_kw.text() or "").strip().lower()
        if kw:
            rows = [r for r in rows if kw in r.get("name", "").lower()]
        self.table.setRowCount(0)
        self._row_recs.clear()
        for rec in rows:
            r = self.table.rowCount()
            self.table.insertRow(r)
            self._row_recs[r] = rec
            status = rec.get("status", "")
            if self._tab == "xtcp":
                state, _local = local_tunnel_state(self._mgr, rec.get("name", ""))
                loc_text, loc_color = self._LOCAL_CELL[state]
            else:
                loc_text, loc_color = "—", _C_MUTED
            values = (rec.get("name", ""), _proxy_port_text(rec),
                      str(rec.get("curConns", 0)),
                      _fmt_traffic_bytes(rec.get("todayTrafficIn", 0)),
                      _fmt_traffic_bytes(rec.get("todayTrafficOut", 0)),
                      self._frps.client_version(rec.get("clientID", "")) or "—",
                      status, loc_text)
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if col == 6:
                    item.setForeground(_C_SUCCESS if status == "online" else _C_DANGER)
                elif col == 7:
                    item.setForeground(loc_color)
                self.table.setItem(r, col, item)
            links = self._action_links(rec) if self._tab in ("xtcp", "tcp") else None
            if links:
                cell = QTableWidgetItem("")
                cell.setData(LINKS_ROLE, tuple(links))
                self.table.setItem(r, 8, cell)
        self.lbl_state.setText(
            f"{self._tab.upper()} 代理　{len(rows)} 条"
            + ("" if snap_state == "ok"
               else f"　{_CHANNEL_TEXT.get(snap_state, snap_state)}"))

    def _action_links(self, rec):
        """按页签类型和本地注册状态生成操作链接。"""
        name = str(rec.get("name", ""))
        links = []
        if self._tab == "xtcp":
            state, _local = local_tunnel_state(self._mgr, name)
            if state == "registered":
                links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
            elif state == "disabled":
                links += [("重连", "primary", "ssh"), ("删注册", "danger", "del_local")]
            else:
                links += [("＋ 注册并连", "primary", "reg_connect")]
        elif self._tab == "tcp":
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                links += [("SSH", "primary", "ssh"), ("SFTP", "primary", "sftp")]
                entry = f"{self._mgr.frps_server_addr()}:{port}"
                if entry not in load_tcp_servers():
                    links.append(("存服务器", "ghost", "save"))
        return links

    def _on_proxy_ops_link(self, row, _col, action):
        """代理表操作链接分发。"""
        rec = self._row_recs.get(row)
        if rec is None:
            return
        name = str(rec.get("name", ""))
        if action == "del_local":
            self._delete_local(name)
            return
        if action == "reg_connect":
            self._register_and_connect(name)
            return
        if action == "save":
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                self._save_server(f"{self._mgr.frps_server_addr()}:{port}")
            return
        if self._tab == "xtcp":
            _state, local = local_tunnel_state(self._mgr, name)
            self._connect_xtcp(name, action, str(local.get("tableId", "") or ""))
        else:
            port = (rec.get("conf") or {}).get("remotePort")
            if port:
                self._direct_connect(action, self._mgr.frps_server_addr(), port, name)

    def _connect_xtcp(self, name: str, kind: str, table_id: str = ""):
        """复用 open_session 一键打开 xtcp 会话。"""
        self._win._append_log(f"[frps 代理] {kind.upper()} 连接 {name}")
        self._mgr.open_session(kind, name, table_id, notifier=self._win)

    def _register_and_connect(self, name: str):
        """用默认参数补注册未登记的 xtcp 代理，随后直接开 SSH。"""
        try:
            self._mgr.register_visitor(name, bind_port=None, secret_key=None,
                                       source=SOURCE_SNK, table_id="")
            self._mgr.persist()
            if self._mgr.is_running():
                self._mgr.apply()
        except (OSError, RuntimeError, ValueError) as e:
            self._win._show_info_bar(f"注册失败：{e}", "error", duration=5000)
            return
        self.refresh()
        self._win._append_log(f"[frps 代理] 已注册 visitor {name}，发起 SSH 连接")
        self._mgr.open_session("ssh", name, "", notifier=self._win)

    def _delete_local(self, name: str):
        """确认后删除本地 visitor 注册，不动 frps 上的对端代理。"""
        box = MessageBox("删除本地注册",
                         f"将从本地注册表与持久化配置中彻底移除 {name}？\n"
                         "frps 上的代理由现场设备管理，不受影响；"
                         "如需重连可随时「注册并连」。", self._win)
        box.yesButton.setText("删除")
        box.cancelButton.setText("取消")
        if not box.exec():
            return
        try:
            self._mgr.delete_visitor(name)
        except (OSError, RuntimeError, ValueError) as e:
            self._win._show_info_bar(f"删除失败：{e}", "error", duration=5000)
            return
        self._win._show_info_bar(f"已删除本地注册 {name}", "success")
        self._win._append_log(f"[frps 代理] 删除本地注册 {name}")
        self.refresh()

    def _direct_connect(self, kind: str, addr: str, port, name: str):
        """不经 frpc 直接对 frps 地址和 remotePort 发起 TCP 直连。"""
        self._win._append_log(f"[frps 代理] TCP 直连 {addr}:{port}（{name}）")
        self._mgr.open_direct_session(kind, addr, int(port), name=name, notifier=self._win)

    def _save_server(self, entry: str):
        """把 frps 代理地址端口存入 tcp_servers。"""
        if save_tcp_server(entry):
            self._win._show_info_bar(f"已保存服务器 {entry}", "success")
            self._win._append_log(f"[frps 代理] 已保存服务器 {entry}")
        else:
            self._win._show_info_bar(f"{entry} 已在服务器列表", "info", duration=3000)
        self.refresh()


# ==================== 视图 4：隧道配置 ====================

class TunnelConfWork(QWidget):
    """隧道配置：frpc 服务器参数、frps 管理通道凭据与 frpc 运行日志。"""

    def __init__(self, win, hub, parent=None):
        """搭 frpc 接入点卡、管理通道卡和运行日志卡。"""
        super().__init__(parent)
        self.setObjectName("remoteTunnelConfWork")
        _transparent(self)
        self._win = win
        self._hub = hub
        self._mgr = get_session_manager()

        body = QWidget(self)
        body.setAutoFillBackground(False)
        set_transparent_bg(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(20, 8, 20, 12)
        lay.setSpacing(12)

        # frpc 服务器卡
        card = CardWidget(body)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        head = QHBoxLayout()
        head.addWidget(BodyLabel("frpc 服务器", card))
        head.addWidget(_hint_label("所有访客共用的接入点", card, wrap=False))
        head.addStretch(1)
        self.lbl_state = CaptionLabel("", card)
        head.addWidget(self.lbl_state)
        cl.addLayout(head)

        frpc = dict(self._win._load_settings().get("frpc_server", {}) or {})
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.edit_addr = LineEdit(card)
        self.edit_addr.setText(str(frpc.get("serverAddr", _FRPC_SERVER_DEFAULTS["serverAddr"])))
        self.edit_addr.setFixedWidth(200)
        self.spin_port = FittedSpinBox(card)
        self.spin_port.setRange(1, 65535)
        self.spin_port.setValue(int(frpc.get("serverPort", _FRPC_SERVER_DEFAULTS["serverPort"])))
        self.combo_auth = ComboBox(card)
        self.combo_auth.addItems(["token", "none"])
        self.combo_auth.setCurrentText(str(frpc.get("auth_method", "token") or "token"))
        self.combo_auth.setFixedWidth(120)
        self.edit_token = PasswordLineEdit(card)
        self.edit_token.setText(str(frpc.get("auth_token", "") or ""))
        self.edit_token.setPlaceholderText("认证 Token")
        self.edit_token.setFixedWidth(200)
        grid.addWidget(BodyLabel("serverAddr:", card), 0, 0)
        grid.addWidget(self.edit_addr, 0, 1)
        grid.addWidget(BodyLabel("serverPort:", card), 0, 2)
        grid.addWidget(self.spin_port, 0, 3, Qt.AlignLeft)
        grid.addWidget(BodyLabel("auth.method:", card), 1, 0)
        grid.addWidget(self.combo_auth, 1, 1, Qt.AlignLeft)
        grid.addWidget(BodyLabel("auth.token:", card), 1, 2)
        grid.addWidget(self.edit_token, 1, 3)
        grid.setColumnStretch(4, 1)
        cl.addLayout(grid)

        btns = QHBoxLayout()
        self.btn_save = PrimaryPushButton(FluentIcon.SAVE, "保存并重连", card)
        self.btn_save.setToolTip("写回 settings.frpc_server；frpc 运行中则按新配置重启")
        self.btn_save.clicked.connect(self._on_save)
        btns.addWidget(self.btn_save)
        self.btn_restart = PushButton(FluentIcon.SYNC, "重启 frpc", card)
        self.btn_restart.setToolTip("按当前配置重启 frpc")
        self.btn_restart.clicked.connect(self._on_restart)
        btns.addWidget(self.btn_restart)
        self.btn_stop = PushButton(FluentIcon.POWER_BUTTON, "优雅停止 frpc", card)
        self.btn_stop.setToolTip("等待 frpc 自行退出，必要时强制结束")
        self.btn_stop.clicked.connect(self._on_stop)
        btns.addWidget(self.btn_stop)
        btns.addStretch(1)
        from core import app_settings as _as0
        self.chk_autostart = CheckBox("开启时静默预连", card)
        self.chk_autostart.setChecked(_as0.get("frp_autostart", True) is not False)
        self.chk_autostart.setToolTip("启动时恢复隧道，后台常驻 frpc 进程")
        self.chk_autostart.clicked.connect(self._on_autostart_toggled)
        btns.addWidget(self.chk_autostart)
        cl.addLayout(btns)
        lay.addWidget(card)

        # 管理通道卡：frps_admin 口令走 credentials 域 DPAPI 加密，与上面的明文 token 分开
        mcard = CardWidget(body)
        ml = QVBoxLayout(mcard)
        ml.setContentsMargins(16, 14, 16, 14)
        ml.setSpacing(8)
        mhead = QHBoxLayout()
        mhead.addWidget(BodyLabel("管理通道", mcard))
        mhead.addWidget(_hint_label("frps 在线感知与通道自检", mcard, wrap=False))
        mhead.addStretch(1)
        self.lbl_channel = CaptionLabel("", mcard)
        mhead.addWidget(self.lbl_channel)
        ml.addLayout(mhead)

        from core import app_settings as _as
        fcfg = _as.get("frps_admin") or {}
        mgrid = QGridLayout()
        mgrid.setHorizontalSpacing(12)
        mgrid.setVerticalSpacing(8)
        self.edit_base = LineEdit(mcard)
        self.edit_base.setPlaceholderText("http://frps-host:7500")
        self.edit_base.setText(str(fcfg.get("base_url") or ""))
        self.edit_base.setFixedWidth(280)
        self.edit_user = LineEdit(mcard)
        self.edit_user.setPlaceholderText("webServer.user")
        self.edit_user.setText(str(fcfg.get("user") or ""))
        self.edit_user.setFixedWidth(160)
        self.edit_pwd = PasswordLineEdit(mcard)
        self.edit_pwd.setPlaceholderText("webServer.password")
        self.edit_pwd.setText(str(fcfg.get("password") or ""))
        self.edit_pwd.setFixedWidth(200)
        mgrid.addWidget(BodyLabel("frps 面板 URL:", mcard), 0, 0)
        mgrid.addWidget(self.edit_base, 0, 1)
        mgrid.addWidget(BodyLabel("用户:", mcard), 0, 2)
        mgrid.addWidget(self.edit_user, 0, 3, Qt.AlignLeft)
        mgrid.addWidget(BodyLabel("口令:", mcard), 1, 0)
        mgrid.addWidget(self.edit_pwd, 1, 1)
        mgrid.setColumnStretch(4, 1)
        ml.addLayout(mgrid)

        mbtns = QHBoxLayout()
        self.btn_ch_save = PrimaryPushButton(FluentIcon.SAVE, "保存感知配置", mcard)
        self.btn_ch_save.setToolTip("写入 credentials 域（口令 DPAPI 加密）并立即感知一次")
        self.btn_ch_save.clicked.connect(self._on_channel_save)
        mbtns.addWidget(self.btn_ch_save)
        self.btn_ch_test = PushButton(FluentIcon.SYNC, "测试连接", mcard)
        self.btn_ch_test.setToolTip("验证面板地址与账号是否可用")
        self.btn_ch_test.clicked.connect(self._on_channel_test)
        mbtns.addWidget(self.btn_ch_test)
        self.btn_frpc_health = PushButton(FluentIcon.INFO, "frpc 通道自检", mcard)
        self.btn_frpc_health.setToolTip("检查本机 frpc 管理通道是否正常")
        self.btn_frpc_health.clicked.connect(self._on_frpc_health)
        mbtns.addWidget(self.btn_frpc_health)
        mbtns.addStretch(1)
        ml.addLayout(mbtns)
        ml.addWidget(_hint_label(
            "需启用 frps 面板并配置访问账号；质量探测开关在「会话总览」表上方",
            mcard, wrap=False))
        lay.addWidget(mcard)

        # 运行日志卡
        out_card = CardWidget(body)
        ol = QVBoxLayout(out_card)
        ol.setContentsMargins(16, 14, 16, 14)
        ol.setSpacing(8)
        head2 = QHBoxLayout()
        head2.addWidget(CaptionLabel("frpc 运行日志:", out_card))
        head2.addStretch(1)
        btn_clear = ToolButton(FluentIcon.DELETE, out_card)
        btn_clear.setToolTip("清空日志显示")
        btn_clear.clicked.connect(lambda: self.log_view.clear())
        head2.addWidget(btn_clear)
        ol.addLayout(head2)
        self.log_view = _make_terminal(out_card, None)
        ol.addWidget(self.log_view, 1)
        lay.addWidget(out_card, 1)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(_make_scroll(body, self, hscroll=True, fit_content=True))

        self._frps = get_frps_client()
        self._test_armed = False
        self._mgr.log_message.connect(self._append_log)
        self._mgr.frpc_state_changed.connect(lambda _b: self._update_state())
        self._frps.channel_state_changed.connect(lambda _s: self._update_state())
        self._frps.refresh_finished.connect(self._on_channel_finished)
        self._update_state()

    def showEvent(self, event):
        """露出时刷新运行状态与通道状态。"""
        super().showEvent(event)
        self._update_state()

    def _update_state(self):
        """刷新状态灯、按钮可用性与管理通道文案。"""
        running = self._mgr.is_running()
        self.lbl_state.setText("● frpc 运行中" if running else "○ frpc 未启动")
        self.lbl_state.setTextColor(
            _C_SUCCESS if running else _C_MUTED, _C_SUCCESS if running else _C_MUTED)
        self.btn_stop.setEnabled(running)
        _active = any(not r.get("disabled") for r in self._mgr.records())
        self.btn_restart.setEnabled(running or _active)
        snap = self._frps.snapshot()
        ch_text = _CHANNEL_TEXT.get(snap["state"], snap["state"])
        if snap["state"] == "ok" and snap["age_sec"] is not None:
            ch_text += f"　{snap['age_sec']}s 前刷新"
        ch_text += f"　frpc 管理端口 {self._mgr.admin_port}"
        self.lbl_channel.setText(ch_text)
        _c = {"ok": _C_SUCCESS, "unconfigured": _C_MUTED}.get(snap["state"], _C_WARNING)
        self.lbl_channel.setTextColor(_c, _c)

    def _append_log(self, msg):
        """追加一行日志到只读终端，裁掉右端空白防抖动。"""
        self.log_view.append(str(msg).rstrip())

    def _collect_frpc(self):
        """合并表单四字段到 frpc_server，保留日志、TLS 等其余键。"""
        merged = dict(self._win._load_settings().get("frpc_server", {}) or {})
        merged.update({
            "serverAddr": self.edit_addr.text().strip(),
            "serverPort": int(self.spin_port.value()),
            "auth_method": self.combo_auth.currentText(),
            "auth_token": self.edit_token.text(),
        })
        return merged

    def _on_save(self):
        """保存 frpc 服务器参数，运行中且有隧道时按新参数重启。"""
        if not self.edit_addr.text().strip():
            self._win._show_info_bar("serverAddr 不能为空", "warning")
            return
        self._win._save_settings({"frpc_server": self._collect_frpc()})
        self._win._append_log("[远程] frpc 服务器配置已保存")
        if self._mgr.is_running() and self._mgr.records():
            self._apply_frpc("配置已保存，frpc 按新参数重启")
        else:
            self._win._show_info_bar("配置已保存（frpc 未运行，下次连接生效）", "success")

    def _on_restart(self):
        """按注册表重启 frpc，无注册记录时只提示不拉起空进程。"""
        if not self._mgr.records():
            self._win._show_info_bar("无已注册隧道，无需启动 frpc", "warning")
            return
        self._apply_frpc("frpc 已按注册表重启")

    def _apply_frpc(self, ok_msg):
        """统一调 apply 并把异常转成提示条。"""
        try:
            self._mgr.apply()
        except (OSError, RuntimeError) as e:
            self._win._show_info_bar(f"frpc 启动失败：{e}", "error", duration=6000)
            return
        self._win._show_info_bar(ok_msg, "success")

    def _on_stop(self):
        """确认后先断会话再走 /api/stop 优雅停 frpc，注册表保留。"""
        dlg = MessageBox("优雅停止 frpc",
                         "停止后所有隧道失效，已打开的 SSH/SFTP/RDP 会话将断开。\n"
                         "先经 /api/stop 让 frpc 自行收尾（端口干净释放），"
                         "2.5s 未退出才强杀。\n注册表保留，下次连接或重启 frpc 可恢复。"
                         "确定停止吗？", self)
        dlg.yesButton.setText("停止")
        dlg.cancelButton.setText("取消")
        if not dlg.exec():
            return
        self._mgr.close_all_sessions("手动停止 frpc")
        self._mgr.stop_frpc()
        self._update_state()
        self._win._show_info_bar("frpc 已停止（注册表保留）", "success")
        self._win._append_log("[远程] 手动优雅停止 frpc")

    def _on_autostart_toggled(self):
        """保存静默预连开关，当场勾选立即执行一次预连与预热。"""
        from core import app_settings as _as
        checked = self.chk_autostart.isChecked()
        _as.set("frp_autostart", bool(checked))
        self._win._append_log(f"[远程] 开机静默预连已{'开启' if checked else '关闭'}")
        if not checked:
            self._win._show_info_bar("已关闭：下次启动不再自动预连", "info")
            return
        result = self._mgr.autostart()
        if result in ("started", "restarted", "reloaded"):
            self._mgr.prewarm_when_ready()
            self._win._show_info_bar("已立即执行一次静默预连并预热打洞", "success")
        elif result == "skipped_running":
            self._win._show_info_bar("已开启；frpc 正在运行，无需重复启动", "info")
        else:
            self._win._show_info_bar(
                "已开启；当前无启用隧道可预连（已断开的隧道不自动复活，点 SSH/SFTP 即重连）"
                if result == "skipped_no_tunnel"
                else "已开启；本次预连未成功（详见 frpc 日志）", "warning")
        self._update_state()

    def _on_channel_save(self):
        """保存 frps 管理通道配置并重启感知定时器，清空 URL 即关闭感知。"""
        from core import app_settings
        base = self.edit_base.text().strip()
        if base and not base.startswith(("http://", "https://")):
            self._win._show_info_bar("frps 面板 URL 需以 http:// 开头", "warning")
            return
        ok = app_settings.set("frps_admin", {
            "base_url": base,
            "user": self.edit_user.text().strip(),
            "password": self.edit_pwd.text(),
        })
        if not ok:
            self._win._show_info_bar("感知配置保存失败", "error")
            return
        self._frps.restart_timer()
        self._update_state()
        self._win._show_info_bar(
            "感知配置已保存，正在后台感知…" if base else "已清空（感知关闭）", "success")

    def _on_channel_test(self):
        """手动测试管理通道，挂回执后触发一次感知。"""
        self._test_armed = True
        self._frps.request_refresh()
        self._win._show_info_bar("正在测试感知通道…", "info", duration=2000)

    def _on_channel_finished(self, state):
        """只在手动测试且页面可见时弹测试回执。"""
        if not self._test_armed:
            return
        self._test_armed = False
        if not self.isVisible():
            return
        snap = self._frps.snapshot()
        msg = _CHANNEL_TEXT.get(state, state)
        if state == "ok":
            msg += f"　名单 {len(snap['proxies'])} 条 xtcp proxy"
        self._win._show_info_bar(
            msg, "success" if state == "ok" else
            ("warning" if state == "unconfigured" else "error"), duration=5000)
        self._update_state()

    def _on_frpc_health(self):
        """后台检测本机 frpc 管理通道的 /healthz 与 /api/status。"""
        if not self._mgr.is_running():
            self._win._show_info_bar("frpc 未运行，无本机管理通道", "warning")
            return
        self._win._show_info_bar("正在检测 frpc 管理通道…", "info", duration=2000)
        admin_port = self._mgr.admin_port

        def _job():
            """后台探活并读状态，避免 HTTP 超时卡住 GUI。"""
            code, _body = self._mgr.ping_admin("/healthz")
            if code != 200:
                return ("fail", code)
            code2, body2 = self._mgr.ping_admin("/api/status")
            return ("ok", code2, body2)

        def _done(result):
            """回 GUI 线程弹自检结果。"""
            if result[0] == "fail":
                self._win._show_info_bar(
                    f"frpc 管理通道不可达（HTTP {result[1] or 'unreachable'}，"
                    f"端口 {admin_port}）", "error", duration=5000)
                return
            _tag, code2, body2 = result
            self._win._show_info_bar(
                f"frpc 通道正常 :{admin_port}　/api/status "
                + ("OK" if code2 == 200 else f"HTTP {code2 or 'unreachable'}")
                + (f" {body2[:60]}" if code2 == 200 and body2 else ""),
                "success", duration=5000)

        self._mgr._run_bg(_job, on_done=_done)


# ==================== RemoteHub 容器 ====================

class RemoteHub(PivotPage):
    """远程面板：会话总览（含质量）│ 连接 │ frps 代理 │ 隧道配置 四个子页。"""

    def __init__(self, parent=None):
        """构造四个视图并幂等启动 frps 感知与 RTT 探测单例。"""
        super().__init__(parent)
        self.setObjectName("remoteHub")
        self._win = parent

        # 视图一次建好只 show/hide，切换页签不丢未提交的表单输入
        self.session_work = SessionWork(self._win, self, self)
        self.visitor_work = VisitorWork(self._win, self, self)
        self.frps_proxies_work = FrpsProxiesWork(self._win, self, self)
        self.tunnel_conf_work = TunnelConfWork(self._win, self, self)

        self.addPage(self.session_work, "会话总览")
        self.addPage(self.visitor_work, "连接")
        self.addPage(self.frps_proxies_work, "frps 代理")
        self.addPage(self.tunnel_conf_work, "隧道配置")
        self.lock_pivot_width()
        self.switchTo(self.session_work)

        get_frps_client().start()
        get_prober().start()

    def _apply_table_smooth_all(self):
        """统一设置页平滑开关联动本页三张表。"""
        from core.perf import apply_table_smooth_mode
        for t in (self.session_work.table, self.visitor_work.tcp_table,
                  self.frps_proxies_work.table):
            apply_table_smooth_mode(t, panel="remote")
