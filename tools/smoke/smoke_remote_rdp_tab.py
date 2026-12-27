# -*- coding: utf-8 -*-
"""远程面板四页签精简与能力保留 offscreen 冒烟。

页签精简为：会话总览 │ 连接 │ frps 代理 │ 隧道配置（原连接质量并入总览，原 RDP 说明页撤下）。

构建真实 RemoteHub（manager / frps 感知换替身，探测线程掐掉不碰网络），断言：
  1. Pivot 页签恰为四项，objectName 唯一；
  2. 会话总览操作列不含 RDP、链接形状不变，P95/成功率/统计卡已并入；
  3. 连接页不再重复展示 visitor 注册表，XTCP/TCP 表单切换正常；
  4. 弹出面板 nav_icons 键集覆盖全部页签（AST 静态校验）。
并给四个页签各截一张图到 tools/_scratch/ 作为视觉证据。

运行：
    QT_QPA_PLATFORM=offscreen python tools/smoke/smoke_remote_rdp_tab.py
"""
import ast
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import importlib.util as _iu
try:
    _spec = _iu.find_spec('PySide6')
    if _spec is not None:
        for _d in (list(_spec.submodule_search_locations or []) +
                   [os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                                 'System32')]):
            if _d and os.path.isdir(_d):
                try:
                    os.add_dll_directory(_d)
                except OSError:
                    pass
except Exception:
    pass

from unittest.mock import MagicMock                              # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase                   # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

import windows.remote_session.remote_hub as rh                   # noqa: E402
from core.ops_link_delegate import LINKS_ROLE                     # noqa: E402
from core.visitor_probe import VisitorProber                      # noqa: E402

_SCRATCH = os.path.join(PROJECT_ROOT, "tools", "_scratch")
os.makedirs(_SCRATCH, exist_ok=True)

_RECORDS = [
    {"serverName": "snk_11601", "bindPort": 14687, "tableId": "116-01",
     "source": "snk", "lastUsed": "2026-12-27 10:00"},
    {"serverName": "snk_4008", "bindPort": 12547, "tableId": "40-08",
     "source": "snk", "prewarmedAt": "2026-10-04 10:00", "lastUsed": ""},
    {"serverName": "snk_12006", "bindPort": 26600, "tableId": "",
     "source": "snk", "disabled": True, "lastUsed": "2026-12-26 09:00"},
]
_EXPECT_TABS = ["会话总览", "连接", "frps 代理", "隧道配置"]


class _Host(QWidget):
    """宿主窗口替身，构造期提供 _load_settings 等接口。"""

    def __init__(self):
        super().__init__()
        self.logs = []
        self.bars = []

    def _load_settings(self):
        return {"frpc_server": {"serverAddr": "49.235.34.253", "serverPort": 7000,
                                "auth_method": "token", "auth_token": "demo-token"},
                "ssh_user": "newbv"}

    def _save_settings(self, _patch):
        return None

    def _append_log(self, msg):
        self.logs.append(msg)

    def _show_info_bar(self, msg, kind, duration=4000):
        self.bars.append((msg, kind))


mgr = MagicMock()
mgr.records.return_value = [dict(r) for r in _RECORDS]
mgr.is_running.return_value = True
mgr.sessions_on_port.side_effect = lambda port: ["s"] if port == 14687 else []
mgr.is_busy_on_port.return_value = False
mgr.frps_server_addr.return_value = "49.235.34.253"
mgr.admin_port = 7400

frps = MagicMock()
frps.snapshot.return_value = {"proxies": {"snk_11601": {"status": "online"}},
                              "state": "ok", "age_sec": 6.7, "fresh": True}
frps.all_proxies.return_value = {
    "tcp": [{"name": "tcp_ssh_demo", "conf": {"remotePort": 6001}, "curConns": 2,
             "todayTrafficIn": 10240, "todayTrafficOut": 2048, "clientID": "c1",
             "status": "online"}],
    "xtcp": [{"name": "snk_11601", "conf": {}, "curConns": 1,
              "todayTrafficIn": 5120, "todayTrafficOut": 1024, "clientID": "c1",
              "status": "online"}],
}
frps.serverinfo.return_value = {"version": "0.65.0", "clientCounts": 12, "curConns": 5,
                                "totalTrafficIn": 5 * 1048576, "totalTrafficOut": 2 * 1048576,
                                "proxyTypeCounts": {"xtcp": 39}}
frps.online.return_value = "online"
frps.info.return_value = {"curConns": 1, "lastStartTime": "2026-12-27 08:00",
                          "todayTrafficIn": 1048576, "todayTrafficOut": 2097152}
frps.client_version.return_value = "0.65.0"

prober = VisitorProber()
prober.start = lambda: None
_stats = {
    "snk_11601": {"avg_ms": 32.0, "p95_ms": 58.0, "grade": "good",
                  "samples": 12, "ok": 12, "recent": [40, 36, 30, 28, 35, 32]},
    "snk_4008": {"avg_ms": 86.0, "p95_ms": 120.0, "grade": "nice",
                 "samples": 12, "ok": 12, "recent": [80, 90, 85, 88, 92, 86]},
}
prober.stats = lambda sn: _stats.get(
    sn, {"avg_ms": None, "p95_ms": None, "grade": "unknown",
         "samples": 0, "ok": 0, "recent": []})
prober.verdict = lambda _sn: "ok"

rh.get_session_manager = lambda: mgr
rh.get_frps_client = lambda: frps
rh.get_prober = lambda: prober

app = QApplication([])
for _f in (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyh.ttf",
           r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simsun.ttc"):
    if os.path.exists(_f):
        QFontDatabase.addApplicationFont(_f)
app.setFont(QFont("Microsoft YaHei", 9))

host = _Host()
host.resize(1680, 940)
lay = QVBoxLayout(host)
lay.setContentsMargins(0, 0, 0, 0)
hub = rh.RemoteHub(host)
lay.addWidget(hub)
host.show()


def _pump(cond, timeout=10.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def _row_links(work, row):
    item = work.table.item(row, rh.OPS_COL)
    assert item is not None, f"第 {row} 行操作列没有委托数据"
    return [link[0] for link in item.data(LINKS_ROLE)]


# 1) 页签集合
labels = [text for _page, text, _icon in hub._page_meta]
assert labels == _EXPECT_TABS, f"页签集合异常：{labels}"
names = [page.objectName() for page in hub.pages()]
assert len(set(names)) == len(names), f"objectName 重复：{names}"
print(f"[1] Pivot 页签 {len(labels)} 项 {labels}")

# 2) 会话总览：链接形状不变，质量列与卡片已并入
work = hub.session_work
work._refresh_now()
assert _pump(lambda: work.table.rowCount() == len(_RECORDS)), "会话总览未出数据"
links_by_row = [_row_links(work, r) for r in range(work.table.rowCount())]
assert links_by_row[0] == ["SSH", "SFTP", "断开", "删除"], links_by_row[0]
assert links_by_row[2] == ["SSH", "SFTP", "删除"], links_by_row[2]
assert work.table.item(0, 6).text() == "58ms"
assert work.table.item(0, 7).text() == "100%"
assert work.num_good.text() == "2" and work.num_bad.text() == "0"
print(f"[2] 会话总览 {work.table.rowCount()} 行 操作列={links_by_row[0]} P95=58ms 成功率=100%")

shots = []


def _settle(sec=0.7):
    # offscreen 下 Pivot 指示条与栈动画靠事件循环推进，跑满动画时长再抓图
    t_end = time.time() + sec
    while time.time() < t_end:
        app.processEvents()
        time.sleep(0.01)


for i, page in enumerate(hub.pages()):
    hub.switchTo(page)
    _settle()
    assert hub.pivot.currentRouteKey() == page.objectName(), (
        page.objectName(), hub.pivot.currentRouteKey())
    if page is hub.visitor_work:
        page.mode_seg.setCurrentItem("tcp")
        _settle(0.5)
        p = os.path.join(_SCRATCH, f"smoke_remote_tab_{i}_tcp.png")
        host.grab().save(p)
        shots.append(os.path.basename(p))
        page.mode_seg.setCurrentItem("xtcp")
    p = os.path.join(_SCRATCH, f"smoke_remote_tab_{i}.png")
    host.grab().save(p)
    shots.append(os.path.basename(p))

# 3) 连接页无重复注册表，TCP 表单正常切换
vis = hub.visitor_work
assert not hasattr(vis, "visitor_card")
vis.mode_seg.setCurrentItem("tcp")
assert vis.add_card.isHidden() and not vis.tcp_card.isHidden()
vis.mode_seg.setCurrentItem("xtcp")
assert not vis.add_card.isHidden() and vis.tcp_card.isHidden()
print("[3] 连接页注册表去重与双模切换 OK")

# 4) nav_icons 覆盖
_src = Path(rh.__file__).resolve().parents[2] / "main_window" / "main_window.py"
_keys = set()
for _node in ast.walk(ast.parse(_src.read_text(encoding="utf-8"))):
    if not isinstance(_node, ast.Dict):
        continue
    for _k, _v in zip(_node.keys, _node.values):
        if (isinstance(_k, ast.Constant) and _k.value == "remoteHub"
                and isinstance(_v, ast.Dict)):
            _keys = {_kk.value for _kk in _v.keys if isinstance(_kk, ast.Constant)}
assert _keys == set(labels), f"nav_icons {sorted(_keys)} != 页签 {labels}"
print(f"[4] nav_icons 覆盖 {len(_keys)} 键 {sorted(_keys)}")

print("SMOKE_OK", f"tabs={len(labels)}", f"ops_links={links_by_row[0]}",
      f"shots={shots}")
