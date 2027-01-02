# -*- coding: utf-8 -*-
"""frps admin API 感知客户端——二期 P0。"""
from __future__ import annotations

import base64
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from PySide6.QtCore import QObject, QTimer, Signal

# frps 0.65 v1：xtcp proxy 列表端点
_PROXY_ENDPOINT = "/api/proxy/xtcp"
# frps 0.65 v1：服务端概览端点——v0.65.0 server/dashboard_api.go apiServerInfo
_SERVERINFO_ENDPOINT = "/api/serverinfo"
# frps 网页面板 Proxies 页同源端点：
# 全类型代理清单 / 客户端清单
_PROXY_TYPES = ("tcp", "udp", "http", "https", "tcpmux", "stcp", "sudp", "xtcp")
_CLIENTS_ENDPOINT = "/api/clients"
_DEFAULT_TIMEOUT_SEC = 2.5
_CIRCUIT_FAILS = 3          # 连续失败 N 次进入熔断
_CIRCUIT_COOLDOWN_SEC = 60  # 熔断静默时长
_CACHE_TTL_SEC = 90         # 缓存最长可信期，超期按未知


def _http_get(url: str, user: str, password: str,
              timeout: float) -> tuple:
    """GET + BasicAuth，返回 (HTTP 状态码或 0=不可达, body 文本)。"""
    req = urllib.request.Request(url, method="GET")
    # frps 面板用标准 BasicAuth；口令只在内存里拼这一次 header，不落日志、不进异常信息
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read(2_000_000).decode(
                "utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(400).decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return e.code, body
    except (urllib.error.URLError, OSError, ValueError):
        return 0, ""


def _to_int(v) -> int:
    """脏数值统一转 int，转不动给 0，不让单个字段把整份响应解析炸掉。"""
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _parse_proxies(body: str) -> dict | None:
    """解析 /api/proxy/xtcp 响应 → {proxyName: info}；结构异常返回 None。"""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    items = data.get("proxies") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    result = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        conf = it.get("conf") if isinstance(it.get("conf"), dict) else {}
        # status 统一小写便于比较；数值字段交 _to_int 夹逼，防止 null 或脏字符串抛 ValueError
        result[name] = {
            "status": str(it.get("status") or "").lower(),
            "curConns": _to_int(it.get("curConns")),
            "lastStartTime": str(it.get("lastStartTime") or ""),
            "todayTrafficIn": _to_int(it.get("todayTrafficIn")),
            "todayTrafficOut": _to_int(it.get("todayTrafficOut")),
            # 全类型清单复用：v1 响应本含 conf/clientID/user 一并保留供「frps 代理」视图 xtcp 页签展示端口/版本列
            "user": str(it.get("user") or ""),
            "clientID": str(it.get("clientID") or ""),
            "conf": conf,
        }
    return result


def _parse_serverinfo(body: str) -> dict | None:
    """解析 /api/serverinfo 响应 → 概览 dict；结构异常返回 None。"""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    # version 是 serverinfo 的必填字段，也用来区分「frps 正常响应」与反向代理/门户页返回的 HTML-JSON 混合体——缺它一律判为结构异常
    if not isinstance(data, dict) or "version" not in data:
        return None

    counts = data.get("proxyTypeCounts")
    return {
        "version": str(data.get("version") or ""),
        "bindPort": _to_int(data.get("bindPort")),
        "curConns": _to_int(data.get("curConns")),
        "clientCounts": _to_int(data.get("clientCounts")),
        "totalTrafficIn": _to_int(data.get("totalTrafficIn")),
        "totalTrafficOut": _to_int(data.get("totalTrafficOut")),
        "proxyTypeCounts": counts if isinstance(counts, dict) else {},
    }


def _parse_proxy_list(body: str) -> list | None:
    """解析 GET /api/proxy/{type} 响应 → list[dict]；结构异常返回 None。"""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    items = data.get("proxies") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    result = []
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        conf = it.get("conf") if isinstance(it.get("conf"), dict) else {}
        result.append({
            "name": name,
            "user": str(it.get("user") or ""),
            "clientID": str(it.get("clientID") or ""),
            "status": str(it.get("status") or "").lower(),
            "curConns": _to_int(it.get("curConns")),
            "lastStartTime": str(it.get("lastStartTime") or ""),
            "todayTrafficIn": _to_int(it.get("todayTrafficIn")),
            "todayTrafficOut": _to_int(it.get("todayTrafficOut")),
            "conf": conf,
        })
    return result


def _parse_clients(body: str) -> dict | None:
    """解析 GET /api/clients 响应 → {clientID: version}；结构异常返回 None。"""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    items = data.get("clients") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    result = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("clientID") or "").strip()
        if cid:
            result[cid] = str(it.get("version") or "")
    return result


def _load_config() -> dict:
    """读 frps_admin 配置。配置门面不可用或返回非 dict 时一律当空配置，让上层走「未配置」分支，而不是把异常抛给周期定时器。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        cfg = app_settings.get("frps_admin") or {}
    except Exception:
        cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def _load_quality() -> dict:
    """读感知刷新配置，间隔夹在 5–600 秒。上限 600 秒给「手动配了极大值」兜底：间隔再长，面板上的在线态就基本等于缓存快照；下限 5 秒防止把 frps 打成高频轮询。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        q = app_settings.get("frp_quality") or {}
    except Exception:
        q = {}
    q = q if isinstance(q, dict) else {}
    try:
        interval = int(q.get("interval_sec") or 30)
    except (TypeError, ValueError):
        interval = 30
    return {
        "enabled": bool(q.get("enabled", True)),
        "interval_sec": max(5, min(600, interval)),
    }


class FrpsAdminClient(QObject):
    """frps xtcp proxy 名单感知客户端。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    proxies_changed = Signal(dict)       # 名单刷新或失效，状态由 online 判定
    serverinfo_changed = Signal(object)  # dict|None 概览
    all_proxies_changed = Signal(dict)   # {type: [proxy,…]} 全类型清单
    channel_state_changed = Signal(str)  # ok|unreachable|unauthorized|error|unconfigured
    refresh_finished = Signal(str)       # request_refresh 完成回执（worker 线程
                                         # emit → queued 投递主线程，供 UI 一次性反馈）

    def __init__(self, parent=None):
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._lock = threading.Lock()    # 仅保护 _proxies/_ts 读写
        self._proxies: dict = {}
        self._serverinfo: dict | None = None  # /api/serverinfo 概览
        self._all_proxies: dict = {}     # {type: [proxy,…]} 网页面板同源清单
        self._clients: dict = {}         # {clientID: version}
        self._fetched_at: float = 0.0    # 最近一次成功拉取
        self._state = "unconfigured"
        self._fails = 0
        self._circuit_until = 0.0        # 熔断静默截止
        self._refreshing = False         # 防同步 refresh 重入
        self._timer = QTimer(self)
        self._timer.setInterval(_load_quality()["interval_sec"] * 1000)
        self._timer.timeout.connect(self.request_refresh)

        # 感知间隔可能长于缓存寿命。到期通知所有使用名单的页面和探测器。
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._expire_proxies)
        self.proxies_changed.connect(self._arm_expiry)
        self._awaiting_list = False
        self._running = False
        self._bg_busy = False           # 后台感知线程占用标记
        # 配置代次：restart_timer 改配置时递增，后台旧配置请求回来后比对不一致就丢弃，防污染新配置
        self._gen = 0
        # 真实完成过的权威感知轮数：预检用它分辨「后台忙立即空回执」和「真正拉完一轮」
        self._completed_round = 0
        # 改配置时旧后台 job 还在跑则置 True，当前 job 收尾后立刻补一轮新配置的感知，不等下个 30s 周期
        self._refresh_again = False

    # 生命周期

    def start(self):
        """启动周期感知。"""
        if self._running:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        cfg = _load_config()
        quality = _load_quality()
        if not cfg.get("base_url") or not quality["enabled"]:
            self._set_state("unconfigured")
            return
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._running = True
        self._timer.setInterval(quality["interval_sec"] * 1000)
        self._timer.start()
        # 页面构造即触发 start：首轮感知也走后台线程，绝不在 GUI 线程同步 GET
        self.request_refresh()

    def stop(self):
        """停周期感知。只停定时器、不清缓存：重新 start 后首轮请求落地前，旧缓存仍受 _CACHE_TTL_SEC 约束，不会被当成新鲜的。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._running = False
        self._timer.stop()

    def _arm_expiry(self):
        self._expiry.stop()
        if self._state == "ok" and self._fresh():
            remaining = _CACHE_TTL_SEC - (time.monotonic() - self._fetched_at)
            self._expiry.start(max(1, int(remaining * 1000)))

    def _expire_proxies(self):
        if self._state != "ok":
            return
        if self._fresh():
            self._arm_expiry()
        else:
            self.proxies_changed.emit({})

    def restart_timer(self):
        """配置面板改 URL/凭据/间隔后热生效。"""
        self._timer.stop()
        self._running = False
        with self._lock:
            self._gen += 1
            self._proxies = {}
            self._serverinfo = None
            self._all_proxies = {}
            self._clients = {}
            self._fetched_at = 0.0
        self._fails = 0
        self._circuit_until = 0.0
        self._set_state("unconfigured")
        if self._bg_busy:
            # 旧配置的后台请求还没回来，start 触发的 request_refresh 会被去重跳过；挂个补刷标记让它收尾后立刻拉新配置
            self._refresh_again = True
        self.start()   # start 内部已含 request_refresh

    # 感知

    @property
    def completed_round(self) -> int:
        """已完成真实权威请求尝试的轮次序号，供预检过滤并发空回执。"""
        return self._completed_round

    def request_refresh(self):
        """后台线程执行 refresh：定时器周期、UI「立即感知/测试连接」统一入口。周期感知绝不能在 GUI 线程同步 GET；完成/失败状态经 refresh_finished 信号 queued 回主线程，UI 据此给一次性回执。"""
        # 定时器与「立即感知」按钮可能撞在一起：同一时刻只允许一个后台线程，否则并发 GET 会让熔断计数与状态机互相覆盖
        if self._bg_busy:
            # 正在拉名单时共用即将到达的回执。只剩附加请求时可直接使用本轮结果。
            if not self._awaiting_list:
                self.refresh_finished.emit(self._state)
            return
        self._bg_busy = True
        self._awaiting_list = True

        def _job():
            state = self._state
            try:
                # 先只拉权威 xtcp 名单并立刻发回执，把 serverinfo 和其余七个类型清单挪到回执之后补拉，避免预检被无关端点超时拖死
                state, cfg, parsed = self._refresh_authoritative()
                self._awaiting_list = False
                self.refresh_finished.emit(state)
                if state == "ok" and parsed is not None:
                    self._refresh_extras(cfg, parsed)
            except Exception:
                if self._awaiting_list:
                    self._awaiting_list = False
                    self._on_fail("名单获取失败", state="error")
                    self.refresh_finished.emit(self._state)
            finally:
                self._bg_busy = False
                if self._refresh_again:
                    self._refresh_again = False
                    # 期间配置又改过（restart_timer），马上按新配置补一轮，不让新配置干等下个周期
                    self.request_refresh()
        threading.Thread(target=_job, daemon=True,
                         name="frps-admin-refresh").start()

    def refresh(self) -> str:
        """拉取 xtcp proxy 名单；返回通道状态。熔断静默期内直接返回当前状态不发请求；缓存是否可信由调用方经 _fresh() 判定，过期自动降级为不可用。"""
        state, cfg, parsed = self._refresh_authoritative()
        if state == "ok" and parsed is not None:
            self._refresh_extras(cfg, parsed)
        return state

    def _refresh_extras(self, cfg: dict, parsed: dict):
        """补拉 serverinfo 和全类型清单，best-effort 不计熔断，拉完各自发变更信号。"""
        gen = self._gen
        self._refresh_serverinfo(cfg, gen)
        self._refresh_all_proxies(cfg, parsed, gen)

    def _refresh_authoritative(self):
        """只拉权威 xtcp 名单并更新在线缓存，返回 (状态, cfg, 解析后的名单或 None)。"""
        cfg = _load_config()
        base_url = str(cfg.get("base_url") or "").strip()
        if not base_url:
            self._set_state("unconfigured")
            return self._state, cfg, None
        now = time.monotonic()
        if now < self._circuit_until:
            return self._state, cfg, None
        if self._refreshing:
            return self._state, cfg, None
        self._refreshing = True
        gen = self._gen
        try:
            url = base_url.rstrip("/") + _PROXY_ENDPOINT
            status, body = _http_get(
                url, str(cfg.get("user") or ""),
                str(cfg.get("password") or ""), _DEFAULT_TIMEOUT_SEC)
        finally:
            self._refreshing = False
        self._completed_round += 1
        if gen != self._gen:
            # 拉取途中 restart_timer 已经换了配置或清过熔断，这份旧配置结果直接作废
            return self._state, cfg, None
        if status == 200:
            parsed = _parse_proxies(body)
            if parsed is None:
                self._on_fail("响应结构异常")
                return self._state, cfg, None
            with self._lock:
                if gen != self._gen:
                    return self._state, cfg, None
                self._proxies = parsed
                self._fetched_at = time.monotonic()
            self._fails = 0
            self._set_state("ok")
            self.proxies_changed.emit(dict(parsed))
            return self._state, cfg, parsed
        if status in (401, 403):
            self._on_fail("凭据被拒", state="unauthorized")
        elif status == 0:
            self._on_fail("不可达")
        else:
            self._on_fail(f"HTTP {status}")
        return self._state, cfg, None

    def _on_fail(self, why: str, state: str = "unreachable"):
        """只在故障状态变化时记录原因，避免轮询期间反复写同一条错误。"""
        if self._state != state:
            logging.getLogger(__name__).error("frps 查询失败，%s", why)
        self._fails += 1
        if self._fails >= _CIRCUIT_FAILS:
            # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
            self._fails = 0
            self._circuit_until = time.monotonic() + _CIRCUIT_COOLDOWN_SEC
        self._set_state(state)

    def _refresh_serverinfo(self, cfg: dict, gen=None):
        """GET /api/serverinfo：概览卡数据源。"""
        info = None
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            base_url = str(cfg.get("base_url") or "").strip()
            if base_url:
                s, b = _http_get(
                    base_url.rstrip("/") + _SERVERINFO_ENDPOINT,
                    str(cfg.get("user") or ""),
                    str(cfg.get("password") or ""),
                    _DEFAULT_TIMEOUT_SEC)
                if s == 200:
                    info = _parse_serverinfo(b)
        except Exception:
            info = None
        if gen is not None and gen != self._gen:
            # extras 拉取途中配置被重置过，旧响应不写回也不发信号
            return
        with self._lock:
            self._serverinfo = info
        self.serverinfo_changed.emit(info)

    def _refresh_all_proxies(self, cfg: dict, xtcp_parsed: dict, gen=None):
        """GET /api/proxy/{type} ×7 + /api/clients。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        user = str(cfg.get("user") or "")
        password = str(cfg.get("password") or "")
        base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
        result: dict = {}
        if base_url:
            for ptype in _PROXY_TYPES:
                if ptype == "xtcp":
                    continue  # 权威名单已含，复用不重拉
                try:
                    s, b = _http_get(
                        f"{base_url}/api/proxy/{ptype}", user, password,
                        _DEFAULT_TIMEOUT_SEC)
                    if s == 200:
                        parsed = _parse_proxy_list(b)
                        if parsed is not None:
                            result[ptype] = parsed
                except Exception:
                    continue
        # _parse_proxies 已保留 conf/clientID/user，直接复用为清单行
        result["xtcp"] = [
            dict(i, name=n) for n, i in (xtcp_parsed or {}).items()]
        clients: dict = {}
        if base_url and result:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                s, b = _http_get(base_url + _CLIENTS_ENDPOINT, user, password,
                                 _DEFAULT_TIMEOUT_SEC)
                if s == 200:
                    clients = _parse_clients(b) or {}
            except Exception:
                clients = {}
        if gen is not None and gen != self._gen:
            # 配置已换，旧配置的全类型清单不写回
            return
        with self._lock:
            self._all_proxies = result
            self._clients = clients
        self.all_proxies_changed.emit(dict(result))

    def _set_state(self, state: str):
        """状态去重后再发信号。周期感知每 30 秒跑一次，若每次成功都无条件发 channel_state_changed，UI 会被同值信号反复唤醒重绘，等于凭空制造卡顿。"""
        if state != self._state:
            was_valid = self._state == "ok"
            self._state = state
            self.channel_state_changed.emit(state)
            if was_valid:
                self.proxies_changed.emit({})

    def _fresh(self) -> bool:
        """缓存是否仍在可信期内。超期即当「感知不可用」返回 None，而不是拿旧数据继续判在线——设备刚掉线时旧快照仍写 online，误放行比不显示更糟。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            return (self._fetched_at > 0
                    and time.monotonic() - self._fetched_at < _CACHE_TTL_SEC)

    # 查询

    def _resolve(self, snk: str) -> tuple:
        """精确名优先，只有唯一的带用户前缀名称可以代替裸名。"""
        snk = str(snk or "").strip()
        with self._lock:
            if (not snk or self._state != "ok" or not self._fetched_at
                    or time.monotonic() - self._fetched_at >= _CACHE_TTL_SEC):
                return None, None
            proxies = self._proxies

        info = proxies.get(snk)
        if info is None:
            suffix = "." + snk
            for name, candidate in proxies.items():
                if name.endswith(suffix):
                    if info is not None:
                        return None, None
                    info = candidate
        if info is None:
            return "unregistered", None
        state = info.get("status")
        return (state if state in ("online", "offline") else None), info

    def online(self, snk: str) -> str | None:
        """返回在线、离线或未注册，无法确认时返回 None。"""
        return self._resolve(snk)[0]

    def info(self, snk: str) -> dict | None:
        """名称不唯一时不展示其他设备的流量。"""
        return self._resolve(snk)[1]

    def serverinfo(self) -> dict | None:
        """frps 概览；未拉到/缓存过期返回 None。"""
        if self._state != "ok" or not self._fresh():
            return None
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            return self._serverinfo

    def all_proxies(self) -> dict:
        """全类型代理清单 {type: [proxy,…]}。"""
        if self._state != "ok" or not self._fresh():
            return {}
        # 返回深一层的副本：调用方会就地排序/裁剪，共享内部 list 会把展示顺序写回感知缓存
        with self._lock:
            return {k: list(v) for k, v in self._all_proxies.items()}

    def client_version(self, client_id: str) -> str:
        """proxy.clientID → frpc 版本。"""
        cid = str(client_id or "").strip()
        if not cid or self._state != "ok" or not self._fresh():
            return ""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            return self._clients.get(cid, "")

    def snapshot(self) -> dict:
        """UI 一次性快照。"""
        # 加锁保护这段临界区，避免多个线程同时改这份共享数据
        with self._lock:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            proxies = dict(self._proxies)
            serverinfo = self._serverinfo
        return {
            "state": self._state,
            "fresh": self._fresh(),
            "age_sec": (round(time.monotonic() - self._fetched_at, 1)
                        if self._fetched_at else None),
            "proxies": proxies,
            "serverinfo": serverinfo,
        }

    def configured(self) -> bool:
        """是否填了 base_url。只判「有没有配」，不判「通不通」——可达性由 channel_state 表达，两者混用会让配置页把网络故障误报成配置缺失。"""
        return bool(str(_load_config().get("base_url") or "").strip())


_instance: FrpsAdminClient | None = None


def get_frps_client() -> FrpsAdminClient:
    """进程级单例。"""
    global _instance
    if _instance is None:
        _instance = FrpsAdminClient()
    return _instance
