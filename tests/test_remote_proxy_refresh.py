"""离线验证代理清单的刷新合并、行复用和操作列。"""
from collections import Counter

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from database import backend
from windows.remote_session import remote_hub


class ProxyData(QObject):
    all_proxies_changed = Signal(dict)
    proxies_changed = Signal(dict)
    channel_state_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.calls = Counter()
        self.rows = [{"name": str(i), "conf": {"remotePort": i + 1}} for i in range(5)]
        self.saved = {"local:1"}

    def snapshot(self):
        return {"state": "ok"}

    def all_proxies(self):
        self.calls["refresh"] += 1
        return {"tcp": self.rows, "xtcp": self.rows, "udp": self.rows}

    def client_version(self, _):
        return ""

    def records(self):
        self.calls["records"] += 1
        return [{"serverName": "0"}, {"serverName": "1", "disabled": True}]

    def frps_server_addr(self):
        self.calls["addr"] += 1
        return "local"

    def servers(self):
        self.calls["servers"] += 1
        return self.saved

    def notify(self):
        self.proxies_changed.emit({})
        self.all_proxies_changed.emit({})
        self.channel_state_changed.emit("ok")
        QApplication.processEvents()


@pytest.fixture
def proxies(monkeypatch):
    # 构造页面前替换服务入口，避免读取配置或启动真实感知。
    app = QApplication.instance() or QApplication([])
    data = ProxyData()
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(remote_hub, "get_frps_client", lambda: data)
    monkeypatch.setattr(remote_hub, "get_session_manager", lambda: data)
    monkeypatch.setattr(remote_hub, "load_tcp_servers", data.servers)
    page = remote_hub.FrpsProxiesWork(None, None)
    page.setAttribute(Qt.WA_DontShowOnScreen)
    yield page, data
    page.hide()
    page.deleteLater()
    app.processEvents()


def _actions(page, row):
    return [link[2] for link in page.table.item(row, 8).data(remote_hub.LINKS_ROLE)]


def test_hidden_notifications_do_no_work_and_visible_signals_merge(proxies):
    page, data = proxies
    data.notify()
    assert not data.calls
    page.show()
    assert data.calls == {"refresh": 1, "addr": 1, "servers": 1}
    assert _actions(page, 0) == ["ssh", "sftp"]
    assert "save" in _actions(page, 1)

    # 只变动一行的连接数和保存状态，其余格子原样复用。
    unchanged = page.table.item(1, 0)
    data.rows[1] = dict(data.rows[1], curConns=3)
    data.saved.add("local:2")
    data.notify()
    assert data.calls == {"refresh": 2, "addr": 2, "servers": 2}
    assert page.table.item(1, 0) is unchanged
    assert page.table.item(1, 2).text() == "3"
    assert page._row_recs[1] is data.rows[1]
    assert "save" not in _actions(page, 1)

    data.proxies_changed.emit({})
    page.hide()
    data.notify()
    assert data.calls["refresh"] == 2
    page.show()
    assert data.calls["refresh"] == 3


def test_proxy_tabs_share_one_snapshot_and_clear_stale_links(proxies):
    page, data = proxies
    page.show()
    page._on_tab_changed("xtcp")
    assert data.calls["records"] == 1
    assert _actions(page, 0) == ["ssh", "sftp"]
    assert _actions(page, 1) == ["ssh", "del_local"]
    assert _actions(page, 2) == ["reg_connect"]

    # 行数相同时也要移除其它页签留下的操作，过滤后映射按新行号重建。
    page._on_tab_changed("udp")
    assert all(page.table.item(i, 8) is None for i in range(len(data.rows)))
    page.edit_kw.setText("2")
    page.refresh()
    assert page.table.rowCount() == 1
    assert page._row_recs == {0: data.rows[2]}
