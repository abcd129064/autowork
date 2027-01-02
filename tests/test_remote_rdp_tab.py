# -*- coding: utf-8 -*-
"""远程面板页签精简与能力保留回归。

2026-12-27 页签由六项合并为四项：会话总览 │ 连接 │ frps 代理 │ 隧道配置。
- 原「连接质量」并入「会话总览」：补 P95/成功率列、质量良好/超时统计卡与探测开关；
- 原「RDP」预留说明页撤下：操作列本就无 RDP，原因说明并入总览底部提示；
- 「连接」页底部重复的 visitor 注册表移除，统一在「会话总览」查看。

本文件守住的不变量：
1. 会话总览操作列链接不含 RDP，仍只保留 SSH/SFTP/断开/删除；
2. `_on_ops_link` 仍接受 'rdp'，3389 隧道落地后恢复入口零改动；
3. Pivot 页签与弹出窗口 nav_icons 键集严格一致；
4. 合并后质量查看/探测开关/双击开 SSH 可用，信息不丢。
"""
import ast
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QWidget
from qfluentwidgets import isDarkTheme

import windows.remote_session.remote_hub as rh
from core.ops_link_delegate import LINKS_ROLE
from core.theme_qss import ink_pair
from core.visitor_probe import VisitorProber

_RECORDS = [
    {"serverName": "snk_11601", "bindPort": 14687, "tableId": "116-01",
     "source": "snk", "lastUsed": "2026-12-27 10:00"},
    {"serverName": "snk_4008", "bindPort": 12547, "tableId": "40-08",
     "source": "snk", "prewarmedAt": "2026-10-04 10:00", "lastUsed": ""},
    {"serverName": "snk_12006", "bindPort": 26600, "tableId": "",
     "source": "snk", "disabled": True, "lastUsed": "2026-12-26 09:00"},
]

_EXPECT_TABS = ["会话总览", "连接", "frps 代理", "隧道配置"]


class _FakeWin(QWidget):
    """主窗口替身：RemoteHub 与 TunnelConfWork 构造期就要读宿主接口。"""

    def __init__(self):
        super().__init__()
        self.logs = []
        self.bars = []

    def _load_settings(self):
        return {}

    def _save_settings(self, _patch):
        return None

    def _append_log(self, msg):
        self.logs.append(msg)

    def _show_info_bar(self, msg, kind, duration=4000):
        self.bars.append((msg, kind))


@pytest.fixture
def qapp():
    yield QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def hub(qapp, monkeypatch, tmp_path):
    """真实 RemoteHub，manager 与 frps 感知换替身，绝不联网启停 frpc。"""
    import core.app_paths as _ap
    import core.app_settings as _fas
    monkeypatch.setattr(_ap, "get_app_dir", lambda: str(tmp_path))
    _fas.invalidate_cache()
    monkeypatch.setattr(_fas, "_migrated", True)
    monkeypatch.setattr(_fas, "_recover_done", True)
    mgr = MagicMock()
    mgr.records.return_value = [dict(r) for r in _RECORDS]
    mgr.is_running.return_value = False
    mgr.sessions_on_port.return_value = []
    mgr.is_busy_on_port.return_value = False
    mgr.frps_server_addr.return_value = "127.0.0.1:7000"
    mgr.admin_port = 7400

    frps = MagicMock()
    frps.snapshot.return_value = {
        "proxies": {}, "state": "unconfigured", "age_sec": None, "fresh": False}
    frps.all_proxies.return_value = {}
    frps.serverinfo.return_value = None
    frps.online.return_value = None
    frps.info.return_value = None
    frps.client_version.return_value = None

    prober = VisitorProber()
    prober.start = lambda: None   # 掐掉周期线程，用例不碰网络

    monkeypatch.setattr(rh, "get_session_manager", lambda: mgr)
    monkeypatch.setattr(rh, "get_frps_client", lambda: frps)
    monkeypatch.setattr(rh, "get_prober", lambda: prober)

    win = _FakeWin()
    h = rh.RemoteHub(win)
    h._win = win
    for page in h.pages():
        page._win = win
    try:
        yield h
    finally:
        _fas.invalidate_cache()


def _row_links(work, row):
    item = work.table.item(row, rh.OPS_COL)
    assert item is not None, f"第 {row} 行操作列没有委托数据"
    return [link[0] for link in item.data(LINKS_ROLE)]


# ---------------- 不变量 1：操作列无 RDP、rdp 路由能力保留 ----------------


def test_session_ops_links_have_no_rdp(hub):
    work = hub.session_work
    work._refresh_now()
    assert work.table.rowCount() == len(_RECORDS)
    for row in range(work.table.rowCount()):
        assert "RDP" not in _row_links(work, row)


def test_session_ops_links_shape(hub):
    work = hub.session_work
    work._mgr.is_running.return_value = False
    work._refresh_now()
    assert _row_links(work, 0) == ["SSH", "SFTP", "删除"]
    work._mgr.is_running.return_value = True
    work._refresh_now()
    assert _row_links(work, 0) == ["SSH", "SFTP", "断开", "删除"]
    assert _row_links(work, 2) == ["SSH", "SFTP", "删除"]


def test_ops_link_handler_routes_rdp_and_ssh(hub):
    work = hub.session_work
    for row, proto, target in (
            (0, "rdp", ("rdp", "snk_11601", "116-01")),
            (1, "ssh", ("ssh", "snk_4008", "40-08"))):
        work._refresh_now()
        work._mgr.open_session.reset_mock()
        work._on_ops_link(row, rh.OPS_COL, proto)
        work._mgr.open_session.assert_called_once_with(
            *target, notifier=work._win)


# ---------------- 不变量 2：合并后的四页签与弹出导航一致 ----------------


def test_pivot_tabs_merged_to_four(hub):
    labels = [text for _page, text, _icon in hub._page_meta]
    assert labels == _EXPECT_TABS
    assert len(hub.pages()) == 4
    names = [page.objectName() for page in hub.pages()]
    assert len(set(names)) == len(names)
    assert not hasattr(hub, "quality_work")
    assert not hasattr(hub, "rdp_work")


def test_popout_nav_icons_cover_all_tabs(hub):
    src = Path(rh.__file__).resolve().parents[2] / "main_window" / "main_window.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    keys = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for k, v in zip(node.keys, node.values):
            if (isinstance(k, ast.Constant) and k.value == "remoteHub"
                    and isinstance(v, ast.Dict)):
                keys = {kk.value for kk in v.keys if isinstance(kk, ast.Constant)}
    labels = {text for _page, text, _icon in hub._page_meta}
    assert keys == labels


def test_table_smooth_targets_existing_tables(hub):
    hub._apply_table_smooth_all()


def test_popout_window_left_nav_and_jump(qapp, monkeypatch, tmp_path):
    """弹窗左侧导航形态：四个页签全部挂上，总览「新建隧道」仍能跳到连接页。"""
    import core.app_paths as _ap
    import core.app_settings as _fas
    monkeypatch.setattr(_ap, "get_app_dir", lambda: str(tmp_path))
    _fas.invalidate_cache()
    monkeypatch.setattr(_fas, "_migrated", True)
    monkeypatch.setattr(_fas, "_recover_done", True)
    mgr = MagicMock()
    mgr.records.return_value = []
    mgr.is_running.return_value = False
    mgr.sessions_on_port.return_value = []
    frps = MagicMock()
    frps.snapshot.return_value = {"proxies": {}, "state": "unconfigured"}
    frps.all_proxies.return_value = {}
    prober = VisitorProber()
    prober.start = lambda: None
    monkeypatch.setattr(rh, "get_session_manager", lambda: mgr)
    monkeypatch.setattr(rh, "get_frps_client", lambda: frps)
    monkeypatch.setattr(rh, "get_prober", lambda: prober)

    from main_window.hub_popout import HubPopoutWindow
    win = _FakeWin()
    pop = HubPopoutWindow(
        rh.RemoteHub, win, "远程面板",
        nav_icons={t: rh.FluentIcon.HOME for t in _EXPECT_TABS})
    try:
        assert len(pop.hub.pages()) == 4
        # 弹窗把各视图挂到了窗口 stackedWidget 上，hub 内嵌栈被摘空
        assert pop.stackedWidget.count() == 4
        assert pop.hub.stack.count() == 0
        pop.hub.switchTo(pop.hub.visitor_work)
        assert pop.stackedWidget.currentWidget() is pop.hub.visitor_work
    finally:
        pop.close()
        pop.deleteLater()
        _fas.invalidate_cache()


# ---------------- 不变量 3：原「连接质量」能力完整并入总览 ----------------


def _fake_stats(sn):
    table = {
        "snk_11601": {"avg_ms": 40.0, "p95_ms": 80.0, "grade": "good",
                      "samples": 10, "ok": 10, "recent": [30, 40, 50, 40]},
        "snk_4008": {"avg_ms": None, "p95_ms": None, "grade": "bad",
                     "samples": 10, "ok": 3, "recent": [None] * 10},
    }
    return table.get(sn, {"avg_ms": None, "p95_ms": None, "grade": "unknown",
                          "samples": 0, "ok": 0, "recent": []})


def test_quality_columns_and_cards_merged(hub, monkeypatch):
    work = hub.session_work
    monkeypatch.setattr(work._prober, "stats", _fake_stats)
    work._mgr.is_running.return_value = True
    work._refresh_now()

    headers = [work.table.horizontalHeaderItem(i).text()
               for i in range(work.table.columnCount())]
    assert headers == ["状态", "frps 在线", "serverName", "关联球桌", "本地端口",
                       "SSH 响应", "P95", "成功率", "今日流量", "来源", "操作"]
    assert work.table.item(0, 5).text().startswith("40ms 优")
    assert work.table.item(0, 6).text() == "80ms"
    assert work.table.item(0, 7).text() == "100%"
    assert work.table.item(1, 6).text() == "—"
    assert work.table.item(1, 7).text() == "30%"
    # 成功率未满 100% 标警告色，没样本不显示 0%
    warning = QColor(ink_pair(rh._C_WARNING)[isDarkTheme()])
    assert work.table.item(1, 7).foreground().color() == warning
    assert work.num_good.text() == "1"
    assert work.num_bad.text() == "1"
    assert work.num_rtt.text() == "40ms"
    assert work.lbl_frpc.text() == "frpc 运行中　2 条启用　1 条已断开"
    assert work.table.item(1, 0).text() == "隧道异常"


@pytest.mark.parametrize("state,running,label", [
    ("unregistered", True, "未注册"), ("offline", True, "设备离线"),
    ("online", False, "未启动"),
])
def test_stale_quality_hidden_for_ineligible_rows(hub, monkeypatch, state, running, label):
    work = hub.session_work
    work._mgr.is_running.return_value = running
    work._frps.online.return_value = state
    monkeypatch.setattr(work._prober, "stats", _fake_stats)
    work._refresh_now()
    for row in range(3):
        expected = label if row < 2 else "已断开"
        assert work.table.item(row, 0).text() == expected
        assert [work.table.item(row, i).text() for i in (5, 6, 7)] == ["—"] * 3
    assert work.num_good.text() == work.num_bad.text() == "0"
    assert work.num_rtt.text() == "—"


def test_even_median_and_unknown_frps_with_verified_ssh(hub, monkeypatch):
    work = hub.session_work
    work._mgr.is_running.return_value = True
    work._frps.online.return_value = None
    values = {"snk_11601": 12, "snk_4008": 81}
    monkeypatch.setattr(work._prober, "stats",
                        lambda sn: dict(_fake_stats("snk_11601"), avg_ms=values[sn]))
    work._refresh_now()
    assert work.num_rtt.text() == "46.5ms"
    assert work.table.item(0, 0).text() == "可连接"
    assert work.table.item(1, 0).text() == "可连接"
    assert work.table.item(2, 5).text() == "—"
    assert work.num_good.text() == "2"


def test_no_ssh_response_is_not_connected(hub):
    work = hub.session_work
    work._mgr.is_running.return_value = True
    work._frps.online.return_value = "online"
    work._refresh_now()
    assert work.table.item(0, 0).text() == "待探测"
    assert work.table.item(1, 0).text() == "已预热"
    assert work.table.item(2, 0).text() == "已断开"


def test_last_used_kept_in_servername_tooltip(hub):
    work = hub.session_work
    work._refresh_now()
    assert "2026-12-27 10:00" in work.table.item(0, 2).toolTip()


def test_probe_controls_on_overview(hub):
    work = hub.session_work
    calls = []
    fake_prober = SimpleNamespace(
        running=True,
        stop=lambda: (calls.append("stop"), setattr(fake_prober, "running", False)),
        start=lambda: (calls.append("start"), setattr(fake_prober, "running", True)),
    )
    work._prober = fake_prober
    work._update_probe_labels()
    assert work.btn_probe_toggle.text() == "暂停质量探测"
    work._on_toggle_probe()
    assert calls == ["stop"]
    assert work.btn_probe_toggle.text() == "启动质量探测"
    work._on_toggle_probe()
    assert calls == ["stop", "start"]
    assert work.btn_probe_toggle.text() == "暂停质量探测"


def test_double_click_opens_ssh_but_skips_ops_col(hub):
    work = hub.session_work
    work._refresh_now()
    work.table.cellDoubleClicked.emit(1, rh.OPS_COL)
    assert work._mgr.open_session.call_count == 0
    work.table.cellDoubleClicked.emit(1, 2)
    work._mgr.open_session.assert_called_once_with(
        "ssh", "snk_4008", "40-08", notifier=work._win)


def test_frps_refresh_receipt_fires_once(hub, monkeypatch):
    work = hub.session_work
    monkeypatch.setattr(work, "isVisible", lambda: True)
    work.bars_before = len(work._win.bars)
    work._on_frps_refresh()
    work._frps.snapshot.return_value = {"proxies": {"a": {}}}
    work._on_refresh_finished("ok")
    after_first = len(work._win.bars)
    assert after_first == work.bars_before + 2   # 受理提示 + 完成回执各一条
    assert "名单 1 条" in work._win.bars[-1][0]
    work._on_refresh_finished("ok")
    assert len(work._win.bars) == after_first    # 周期刷新不重复弹


# ---------------- 不变量 4：连接页去重复注册表、RDP 说明有落点 ----------------


def test_visitor_page_drops_duplicate_registry(hub):
    work = hub.visitor_work
    assert not hasattr(work, "visitor_card")
    assert not hasattr(work, "refresh")
    assert work.tcp_table is not None and work.add_card is not None
    work.mode_seg.setCurrentItem("tcp")
    assert work.tcp_card.isVisibleTo(work) or not work.tcp_card.isHidden()
    assert work.add_card.isHidden()


def test_mode_seg_fixed_height_and_gap_across_switches(hub):
    """分段条高度锁死不拉伸，且与两张表单卡间距恒为正不重叠。"""
    def _pump(rounds=15):
        # layoutRequest 与 QScrollArea 调整 body 尺寸的 resize 分属不同事件批次，多跑几趟落位
        for _ in range(rounds):
            QApplication.processEvents()

    top = hub.window()
    top.resize(1400, 960)
    top.show()
    hub.show()
    work = hub.visitor_work
    hub.switchTo(work)
    _pump(30)
    seg = work.mode_seg
    seg_h = seg.height()
    try:
        assert work.isVisible()
        assert seg.minimumHeight() == seg.maximumHeight() == seg_h
        assert seg_h < 60
        for _ in range(3):
            seg.setCurrentItem("tcp")
            _pump()
            assert seg.height() == seg_h
            assert work.tcp_card.y() - (seg.y() + seg_h) == work.add_card.parentWidget().layout().spacing()
            seg.setCurrentItem("xtcp")
            _pump()
            assert seg.height() == seg_h
            assert work.add_card.height() > 220
            assert work.add_card.y() - (seg.y() + seg_h) == work.add_card.parentWidget().layout().spacing()
    finally:
        top.hide()


def test_visitor_register_still_persists_and_clears_form(hub):
    work = hub.visitor_work
    work.edit_name.setText("snk_new_1")
    work.edit_table_id.setText("116-01")
    assert work._register() == "snk_new_1"
    work._mgr.register_visitor.assert_called_once()
    work._mgr.persist.assert_called_once()
    assert work.edit_name.text() == ""
    assert work.edit_table_id.text() == ""


def test_rdp_explanation_and_session_window_entry(hub):
    work = hub.session_work
    work._refresh_now()
    assert "RDP" in work.lbl_hint.text()
    # RDP 页原有的「打开会话中心」能力由总览「会话窗口」按钮承担
    btns = [b for b in work.findChildren(type(work.btn_frp_toggle))
            if b.text() == "会话窗口"]
    assert len(btns) == 1
    btns[0].click()
    work._mgr.ensure_session_window.assert_called_once()


def test_punch_stats_are_optional_and_independent_of_quality(hub):
    work = hub.session_work
    work._mgr.punch_stats.return_value = dict(
        attempts=4, success=3, first=1, requests=3, connected=2, avg_ms=501, p95_ms=902)
    assert work.lbl_punch.isHidden()
    work.btn_punch.click()
    assert not work.lbl_punch.isHidden()
    text = work.lbl_punch.text()
    assert "3/4" in text and "1/3" in text and "2/3" in text
    assert "501 ms" in text and "902 ms" in text
    work.btn_punch.click()
    assert work.lbl_punch.isHidden()


def test_stun_invalid_input_does_not_save_or_start(hub, monkeypatch):
    page = hub.tunnel_conf_work
    save = MagicMock()
    monkeypatch.setattr(page._win, "_save_settings", save)
    proc = MagicMock()
    monkeypatch.setattr(rh, "QProcess", proc)
    page.edit_stun.setText("bad:123456")
    page.btn_stun.click()
    page._on_save()
    proc.assert_not_called()
    save.assert_not_called()
    assert page._win.bars[-1][1] == "warning"


def test_stun_check_does_not_change_settings_or_interrupt_frpc(hub, monkeypatch):
    page = hub.tunnel_conf_work
    save = MagicMock()
    monkeypatch.setattr(page._win, "_save_settings", save)
    proc = MagicMock()
    monkeypatch.setattr(rh, "QProcess", proc)
    page.edit_stun.setText("stun.example.org:3478")
    page.btn_stun.click()
    runner = proc.return_value
    assert runner.start.call_args.args[1] == [
        "nathole", "discover", "--nat_hole_stun_server", "stun.example.org:3478"]
    assert not page.btn_stun.isEnabled()
    page._stun_timeout()
    runner.kill.assert_called_once()
    assert page.btn_stun.isEnabled()
    save.assert_not_called()
    page._mgr.stop_frpc.assert_not_called()
    page._mgr.apply.assert_not_called()
