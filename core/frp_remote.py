# -*- coding: utf-8 -*-
"""统一远程会话中心：主窗口远程面板的手工 visitor。"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import QObject, QProcess, QTimer, Signal

_QProcessNotRunning = QProcess.ProcessState.NotRunning
_QProcessFailedToStart = QProcess.ProcessError.FailedToStart

# 可用性探测不执行模块：paramiko 导入链约 0.4s，本模块只查可用性、不调用 paramiko，启动期不该为它买单
PARAMIKO_AVAILABLE = importlib.util.find_spec("paramiko") is not None

from core.app_paths import get_app_dir
from core.conn_logger import conn_logger
from core.frp_p2p import PunchHistory, port_bound, stun_endpoint
from core.secrets import decrypt_settings
from core.utils import show_info_bar
from p2p import generate_random_port

# 统一 TOML，frpc 实际加载该文件，启动恢复也只回读该文件
_PANEL_TOML_NAME = "frpc_xtcp_panel.toml"
# disabledvisitor 侧车文件：断开保留注册的 visitor 不进 TOML 完整记录落此处，启动时合并回注册表
_DISABLED_NAME = "frpc_xtcp_disabled.json"
# 旧版持久化文件
_MAIN_TOML_NAME = "frpc_xtcp.toml"
_META_NAME = "frpc_xtcp_meta.json"

# frpc 服务器默认配置
_FRPC_SERVER_DEFAULTS = {
    "serverAddr": "49.235.34.253",
    "serverPort": 7900,
    "auth_method": "token",
    "auth_token": "",
}

# 首次打洞和 SSH 服务响应共用这段等待时间。
_PREWARM_TIMEOUT_MS = 8000
_KEEP_SECONDS = 15 * 60

# 隧道本地端口就绪轮询：frpc 冷启动/热重载后 bindPort 何时开始监听取决于登录 frps + visitor 注册速度，固定 2.5s 延时慢网赌输、快网白等
# 改为 200ms 间隔轮询，全部就绪立即回调，超过上限也回调
_PORT_READY_INTERVAL_MS = 200
_PORT_READY_DEADLINE_MS = 8000

# frpc 意外退出自愈：崩溃/被系统回收后注册表仍有启用隧道时按退避自动重启；到顶才放弃，回到「用户点 SSH 再拉起」的一期行为。上次进程健康运行 ≥60s 即清零失败计数，长跑一晚崩一次仍能从第一档秒级恢复
_RECOVER_DELAYS_MS = (5000, 30000, 120000)
_RECOVER_RESET_UPTIME_SEC = 60

# 静默预连瞬态失败有界重试：开机 6s 恰逢网络未就绪/frps 重启属瞬态，60s/120s 各重试一次；仍失败放弃到手动路径。只重试 autostart 一条链路，总开关/手动 apply 失败不自动重试
_AUTOSTART_RETRY_DELAYS_MS = (60000, 120000)

# frps 预检挂起的最长等待：回执丢失时不能让打开请求永久静默，超时按感知不可用 fail-open 续接
_PREFLIGHT_TIMEOUT_MS = 20000


def _session_bar_key(kind, snk, notifier=None):
    """一次会话打开链路共用的 InfoBar key：受理/就绪/失败只占一条提示。带 notifier 标识：双宿主下同一 snk 可能从两个窗口同时发起，模块级 _keyed_bars 不带宿主键会让它们共用一条提示。"""
    host = id(notifier) if notifier is not None else 0
    return f"session:{kind}:{snk}:{host}"

# frpc admin API：仅监听回环地址，端口/口令每次进程生成随机值
# 0.66.0 起 GET /api/reload 重读 TOML 并按 name+DeepEqual diff visitors，未变化的 visitor 完全不动；reload 不重读 common 配置这些变化仍需重启 frpc
_ADMIN_PORT_RANGE = (17500, 24999)   # 避开 generate_random_port 的常用端口集
_ADMIN_API_TIMEOUT_SEC = 3

# visitor 注册来源标识
SOURCE_MANUAL = "手工添加"
SOURCE_SNK = "snk 快捷"
SOURCE_TABLE = "球桌库"  # 远程面板「从球桌库选择」添加

# 面板 visitor 列表：连接时整组重建、写入 frpc_xtcp.toml 供恢复
_PANEL_SOURCES = (SOURCE_MANUAL, SOURCE_TABLE)


def _load_settings() -> dict:
    """读取配置门面合并视图，失败时返回空字典。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core import app_settings
        return app_settings.get_merged()
    except Exception:
        return {}


def table_id_from_server_name(server_name) -> str:
    """从会话别名提取球桌号前缀。全角、半角括号都认；server_name 本身可能就是裸球桌号或 snk 名，此时返回 strip 后的原串。SFTP 本地初始目录只按这个球桌号映射。"""
    sn = str(server_name or '')
    for sep in ('（', '('):
        if sep in sn:
            return sn.split(sep, 1)[0].strip()
    return sn.strip()


def resolve_sftp_local_dir(server_name, videos_dir=None) -> str | None:
    """按球桌号计算 videos_dir/{球桌号} 作为 SFTP 本地初始目录。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    table_id = table_id_from_server_name(server_name)
    vdir = str(videos_dir or '').strip()
    if table_id and vdir and os.path.isdir(vdir):
        return os.path.join(vdir, table_id)
    return None


def _now_str() -> str:
    return datetime.now().strftime("%m-%d %H:%M")


def _toml_str(value) -> str:
    """把字符串转成合法 TOML 基本字符串：普通文本输出与原先引号直拼一致，引号和反斜杠自动转义。"""
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


def _default_secret_from_settings() -> str:
    """模块级默认密钥读取，与 _default_secret_key 同口径，缺省回落 abc123。"""
    return str(_load_settings().get("xtcp_secret_key") or "abc123")


def _atomic_write_text(path: str, text: str):
    """先写临时文件再 os.replace 原子替换，避免中途异常留下半截 TOML 或侧车 JSON。"""
    tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
        # Windows 下目标文件若被杀毒或编辑器短暂占用可能抛 PermissionError，短重试几次
        last_err = None
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.05 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _meta_from_block(block: str) -> dict:
    """从单个 visitor 文本块里提取 # meta 注释 JSON，损坏时返回空字典。"""
    m_meta = re.search(r"^#\s*meta\s*=\s*(\{.*\})\s*$", block, re.M)
    if not m_meta:
        return {}
    try:
        meta = json.loads(m_meta.group(1))
        return meta if isinstance(meta, dict) else {}
    except ValueError:
        return {}


def _parse_visitors_toml(toml_path: str) -> list:
    """解析 frpc TOML 中的 [[visitors]] 段，返回 visitor 记录列表。每块末尾的 ``# meta = {...}`` 注释行携带注册表元数据；缺失时按未处理的手工 visitor 恢复。"""
    visitors = []
    if not os.path.exists(toml_path):
        return visitors
    try:
        with open(toml_path, "r", encoding="utf-8") as f:
            content = f.read()
    except OSError:
        return visitors

    default_key = _default_secret_from_settings()
    # 按文档顺序把每块的 meta 注释取出来，与 tomllib 解析出的 visitors 列表同序一一对应，
    # 不按 serverName 文本匹配，避免名称带转义引号时正则提取截断导致 meta 对不上
    raw_blocks = content.split("[[visitors]]")[1:]
    metas_in_order = [_meta_from_block(b) for b in raw_blocks]

    # 优先用标准库 tomllib 解析，密钥含转义字符或特殊格式时正则容易读错；解析失败再回退原正则兜底
    parsed_data = None
    try:
        import tomllib
        parsed_data = tomllib.loads(content)
    except Exception:
        parsed_data = None

    if isinstance(parsed_data, dict):
        raw_list = parsed_data.get("visitors")
        if isinstance(raw_list, list):
            for idx, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    continue
                sn = str(item.get("serverName") or "").strip()
                try:
                    port = int(item.get("bindPort") or 0)
                except (TypeError, ValueError):
                    port = 0
                if not sn or not port:
                    continue
                v = {
                    "serverName": sn,
                    "secretKey": str(item.get("secretKey") or default_key),
                    "bindPort": port,
                    "tableId": "",
                    "source": SOURCE_MANUAL,
                    "lastUsed": "",
                }
                meta = (metas_in_order[idx]
                        if idx < len(metas_in_order) else {})
                v["tableId"] = str(meta.get("tableId") or "")
                v["source"] = str(meta.get("source") or SOURCE_MANUAL)
                v["lastUsed"] = str(meta.get("lastUsed") or "")
                visitors.append(v)
            return visitors

    # tomllib 不可用或文件语法异常时的正则兜底路径，保持旧恢复口径
    for block in raw_blocks:
        m_server = re.search(r'serverName\s*=\s*"([^"]+)"', block)
        m_key = re.search(r'secretKey\s*=\s*"([^"]+)"', block)
        m_port = re.search(r'bindPort\s*=\s*(\d+)', block)
        if not (m_server and m_port):
            continue
        meta = _meta_from_block(block)
        visitors.append({
            "serverName": m_server.group(1),
            "secretKey": m_key.group(1) if m_key else default_key,
            "bindPort": int(m_port.group(1)),
            "tableId": str(meta.get("tableId") or ""),
            "source": str(meta.get("source") or SOURCE_MANUAL),
            "lastUsed": str(meta.get("lastUsed") or ""),
        })
    return visitors


@dataclass
class _TunnelRequest:
    target: tuple
    waiters: dict
    cancel: threading.Event = field(default_factory=threading.Event)


class RemoteSessionManager(QObject):
    """统一远程会话中心：单一 visitor 注册表 + 单一 frpc 进程/TOML。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    visitors_changed = Signal()       # visitor 注册表变化
    frpc_state_changed = Signal(bool)  # frpc 运行状态变化
    log_message = Signal(str)          # 运行日志
    visitor_removed = Signal(str)      # visitor 被「删除 snk」彻底移除
    tunnel_issue_changed = Signal(str, str)  # (snk, "lost"/"ok") 隧道失联/恢复
    tunnel_notice_requested = Signal(str, str)  # UI 层监听：给会话面板加/撤提示条
    punch_changed = Signal()
    _tunnel_ready = Signal(str, object, object)
    _prewarm_results = Signal(list)
    prewarmed = Signal(list)           # 预热成功的 snk 列表
    async_done = Signal(int, object)   # 后台任务完成（(序号, ("ok", 结果)|("err", 异常))）

    def __init__(self):
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        super().__init__()
        # 延迟重试沿用创建管理器时的目录，避免注册表读写和进程启动分属不同目录。
        self._app_dir = os.path.abspath(get_app_dir())
        self._frpc_process: QProcess | None = None
        # serverName -> {"serverName", "bindPort", "secretKey","tableId", "source", "lastUsed"}
        self._visitors: dict = {}
        self._session_window = None
        # 会话面板 UI 工厂：主窗口启动时注入，core 只按鸭子类型调用 create_*，不 import 任何 windows 模块
        self._session_ui = None
        # frpc admin API：随机端口 + 随机 BasicAuth 口令，仅监听 127.0.0.1，随进程存活；口令不落任何持久化文件
        self._admin_port = self._pick_admin_port()
        self._admin_user = "autowork"
        self._admin_password = secrets.token_urlsafe(24)
        # 上次成功应用时的 server/auth 配置快照：
        # reload 不重读 common 配置，快照变化必须走重启路径
        self._applied_signature: str | None = None
        # 自愈状态：意外退出退避计数 + 本次进程启动时刻
        self._recover_fails = 0
        self._frpc_started_at = 0.0
        # 隧道失联告警中的 snk 集合
        self._tunnel_issues: set = set()
        self._frps = self._prober = None
        self._quality_targets = {}
        self._active_names = set()
        self._recent_until = {}
        self._opening = {}
        self._punch = PunchHistory()
        self._tunnel_ready.connect(self._finish_tunnel)
        self._prewarm_results.connect(self._accept_prewarm)
        # 静默预连有界重试：autostart 瞬态失败的已重试次数
        self._autostart_retries = 0
        # 关窗标志：60/120s 的 QTimer.singleShot 没有句柄可取消，回调落地时靠它直接返回，避免关窗清理完成后又去重建 QProcess 抢 _frpc_process
        self._shutting_down = False
        # 预检挂起的打开请求与代次：超时兜底和正常回执靠 seq 互斥
        self._pending_open = None
        self._pending_seq = 0
        # 并发挂起的多个打开请求：seq -> (kind, snk, table_id, source, notifier)，互不覆盖
        self._pending_items: dict = {}
        self._preflight_round_before = None
        self._preflight_signal_connected = False
        # ：apply 热重载 HTTP 往返移后台线程的基建；async_done 从工作线程 emit，Qt 自动 queued 回 GUI 线程分发回调
        self._bg_seq = 0
        self._bg_cbs: dict = {}
        self._bg_inflight = False
        # 后台任务排队队列：并发请求串行在后台线程跑，不再像旧实现并发时在 GUI 线程同步跑 HTTP
        self._bg_queue: list = []
        # 生命周期代次：手动停止或全部断开时递增，作废之前排期还没落地的自愈/预连重试回调
        self._lifecycle_gen = 0
        # 健康观察序号：每次拉起 frpc 递增，用于 60s 后确认该实例健康存活才清零退避计数
        self._recover_watch = 0
        self.async_done.connect(self._on_bg_done)
        # P2-6/ 信号回接：预热标记 / 失联告警联动会话面板
        self.prewarmed.connect(self._mark_prewarmed)
        self.tunnel_issue_changed.connect(self.notify_tunnel_issue)
        self._load_registry()
        self._restore_recent()

    def _restore_recent(self):
        """注册表只保存月日和时分，跨年时按最近过去的时间解释。"""
        now = datetime.now()
        for name, rec in self._visitors.items():
            stamp = rec.get("lastUsed")
            if not stamp:
                continue
            for year in (now.year, now.year - 1):
                try:
                    used = datetime.strptime(f"{year}-{stamp}", "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                age = (now - used).total_seconds()
                if 0 <= age < _KEEP_SECONDS:
                    self._recent_until[name] = time.monotonic() + _KEEP_SECONDS - age
                    break

    # 会话 UI 工厂注入

    def set_session_ui(self, ui) -> None:
        """注入会话面板/窗口工厂。core 与 UI 的边界就落在这四个 create_* 方法上；测试注入 fake 即可在缺 qfluentwidgets 的解释器里跑 _do_open。"""
        self._session_ui = ui

    def _require_session_ui(self):
        """取已注入的 UI 工厂；未注入时抛错，由调用方转成 InfoBar 提示。不返回 None 让调用方判空：注入是启动期一次性接线，缺失说明有人绕过主窗口直接开了会话中心，越早暴露越好。"""
        ui = self._session_ui
        if ui is None:
            raise RuntimeError("会话 UI 未安装（应由 UI 层启动时注入）")
        return ui

    # visitor 注册表

    def _load_registry(self):
        """启动恢复 visitor 注册表。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        app_dir = self._app_dir
        panel_path = os.path.join(app_dir, _PANEL_TOML_NAME)
        if os.path.exists(panel_path):
            for v in _parse_visitors_toml(panel_path):
                self._visitors[v["serverName"]] = v
            # 合并「已断开」侧车：disabled visitor 不在 TOML 里断开口径重启后不复活隧道但保注册
            try:
                # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
                with open(os.path.join(app_dir, _DISABLED_NAME), "r",
                          encoding="utf-8") as f:
                    data = json.load(f)
                for v in (data or []):
                    if isinstance(v, dict) and v.get("serverName"):
                        v.pop("prewarmedAt", None)
                        self._visitors[v["serverName"]] = v
            except (OSError, ValueError):
                pass  # 侧车损坏：丢断开态注册可接受，绝不阻塞启动恢复
            return
        # 旧版本升级迁移
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(os.path.join(app_dir, _META_NAME), "r",
                      encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = None
        if isinstance(data, list):
            # meta 允许部分损坏：逐条校验，字段不全的条目跳过，不因为一条坏数据就放弃整个快照的恢复
            for v in data:
                if not isinstance(v, dict):
                    continue
                name = str(v.get("serverName") or "").strip()
                try:
                    port = int(v.get("bindPort") or 0)
                except (TypeError, ValueError):
                    port = 0
                if not name or not port:
                    continue
                self._visitors[name] = {
                    "serverName": name,
                    "bindPort": port,
                    "secretKey": str(v.get("secretKey") or "")
                    or self._default_secret_key(),
                    "tableId": str(v.get("tableId") or ""),
                    "source": str(v.get("source") or SOURCE_MANUAL),
                    "lastUsed": str(v.get("lastUsed") or ""),
                }
            # meta 恢复出内容就到此为止：TOML 回退只在 meta 完全不可用时兜底，两源混读反而会让旧的 TOML 数据覆盖新的 meta 快照
            if self._visitors:
                return
        # 回退：元数据缺失时按旧手工 TOML 恢复
        for v in _parse_visitors_toml(os.path.join(app_dir, _MAIN_TOML_NAME)):
            self._visitors[v["serverName"]] = v

    def _persist_registry(self):
        """落盘持久化文件。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        app_dir = self._app_dir
        self._write_toml(os.path.join(app_dir, _PANEL_TOML_NAME))
        disabled = [{k: val for k, val in v.items() if k != "prewarmedAt"}
                    for v in self._visitors.values() if v.get("disabled")]
        sidecar = os.path.join(app_dir, _DISABLED_NAME)
        try:
            if disabled:
                _atomic_write_text(sidecar, json.dumps(
                    disabled, ensure_ascii=False, indent=1))
            elif os.path.exists(sidecar):
                os.remove(sidecar)
        except OSError:
            pass  # 侧车写失败不影响主配置：重连后该隧道会自然回到 TOML

    def persist(self):
        """落盘持久化文件，供面板添加/删除 visitor 后调用：注册表与 frpc_xtcp_panel.toml 即时对齐，重启后不丢不复活。"""
        self._persist_registry()

    def register_visitor(self, server_name: str, bind_port: int | None = None,
                         secret_key: str | None = None, source: str = SOURCE_MANUAL,
                         table_id: str = "") -> tuple:
        """注册/更新 visitor，返回 (bindPort, 注册表是否变化)。同一 serverName 已注册则复用，不重复建隧道。显式指定的 bindPort 与其他 visitor 冲突时抛 RuntimeError。"""
        server_name = str(server_name or "").strip()
        if not server_name:
            raise ValueError("serverName 不能为空")
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        info = self._visitors.get(server_name)
        changed = False
        if info is None:
            # 新注册：显式端口先查范围与注册表内冲突；自动端口同时避开本机已被其它程序占用的端口
            port = None
            if bind_port:
                try:
                    port = int(bind_port)
                except (TypeError, ValueError):
                    port = None
            if port is not None:
                if not (1 <= port <= 65535):
                    raise ValueError(f"本地端口超出范围: {port}")
                owner = self._port_owner(port)
                if owner is not None:
                    raise RuntimeError(f"端口 {port} 已被 {owner} 使用")
            else:
                port = self._alloc_bind_port()
            self._visitors[server_name] = {
                "serverName": server_name,
                "bindPort": port,
                "secretKey": str(secret_key or self._default_secret_key()),
                "tableId": str(table_id or ""),
                "source": str(source or SOURCE_MANUAL),
                "lastUsed": "",
                "disabled": False,
            }
            changed = True
        else:
            # 已存在：仅更新显式传入且有变化的字段，未指定端口时保持原端口不变
            if bind_port:
                try:
                    port = int(bind_port)
                except (TypeError, ValueError):
                    # 非法端口不崩溃：保持原端口不变
                    port = info["bindPort"]
                if port != info["bindPort"]:
                    # 新端口越界或已被其他 visitor 占用则报错，防止写进 TOML 后起不来
                    if not (1 <= port <= 65535):
                        raise ValueError(f"本地端口超出范围: {port}")
                    owner = self._port_owner(port)
                    if owner is not None:
                        raise RuntimeError(f"端口 {port} 已被 {owner} 使用")
                    # 这段连续算出几个关键变量备用，后面几步直接引用结果
                    info["bindPort"] = port
                    changed = True
            if secret_key and str(secret_key) != info["secretKey"]:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                info["secretKey"] = str(secret_key)
                changed = True
            if table_id:
                info["tableId"] = str(table_id)
            info["source"] = str(source or info["source"])
            # 重新注册已断开的隧道视为「重新启用」：调用方语义都是要让这条隧道活起来
            if info.get("disabled"):
                info["disabled"] = False
                changed = True
        # changed 标志：仅注册表有实质变化时才发信号，让 UI 避免无谓刷新
        if changed:
            self._cancel_open(server_name)
            self._quality_targets.pop(server_name, None)
            self._visitors[server_name].pop("prewarmedAt", None)
            self.visitors_changed.emit()
        return self._visitors[server_name]["bindPort"], changed

    def ensure_visitor(self, snk: str, table_id: str = "",
                       source: str = SOURCE_SNK) -> tuple:
        """确保 snk 对应 visitor 已注册且 frpc 正在运行，返回 (bindPort, 是否冷启动)。"""
        snk = str(snk or "").strip()
        if not snk:
            raise ValueError("snk 不能为空")
        info = self._visitors.get(snk)
        # 已注册且 frpc 在运行：直接复用现有隧道，只刷新使用时间
        # 自愈：注册表有但本地端口没监听 = 该 visitor 从未进过进程，复用必被拒——补一次 apply 把端口真正拉起来再返回
        # disabled 不走复用：落下方注册+apply 路径，register_visitor 会把 disabled 清掉，等效「重新启用并连接」
        if info is not None and not info.get("disabled") and self.is_running():
            if not port_bound(info["bindPort"]):
                # 这一段连着处理结果通知和业务方法调用，前后顺序接起来看更清楚
                self.log_message.emit(
                    f"[远程会话] {snk} 端口 {info['bindPort']} 未监听，"
                    "热重载补齐")
                self.apply()
            self.mark_used(snk, table_id)
            return self._visitors[snk]["bindPort"], False
        # 否则注册并应用新配置：frpc 运行中走热重载，未运行则冷启动 frpc
        self.register_visitor(snk, source=source, table_id=table_id)
        result = self.apply()
        self.mark_used(snk, table_id)
        return self._visitors[snk]["bindPort"], result in ("started", "restarted")

    def ensure_visitor_async(self, snk: str, table_id: str = "",
                             source: str = SOURCE_SNK,
                             on_ready=None, on_error=None):
        """ensure_visitor 的异步包装：apply/热重载 HTTP 移后台。"""
        snk = str(snk or "").strip()
        if not snk:
            if on_error is not None:
                on_error(ValueError("snk 不能为空"))
            return
        info = self._visitors.get(snk)
        if info is not None and not info.get("disabled") and self.is_running():
            if port_bound(info["bindPort"]):
                self.mark_used(snk, table_id)
                if on_ready is not None:
                    on_ready(self._visitors[snk]["bindPort"], False)
                return
            self.log_message.emit(
                f"[远程会话] {snk} 端口 {info['bindPort']} 未监听，热重载补齐")

            def _reloaded(_result):
                if self._visitors.get(snk) is not info or info.get("disabled"):
                    return
                self.mark_used(snk, table_id)
                if on_ready is not None:
                    on_ready(self._visitors[snk]["bindPort"], False)

            self.apply_async(on_done=_reloaded, on_error=on_error)
            return
        # 注册并应用新配置：register_visitor 同步，apply 异步
        try:
            self.register_visitor(snk, source=source, table_id=table_id)
        except (OSError, RuntimeError, ValueError) as e:
            if on_error is not None:
                on_error(e)
            return

        registered = self._visitors[snk]

        def _applied(result):
            if self._visitors.get(snk) is not registered or registered.get("disabled"):
                return
            self.mark_used(snk, table_id)
            if on_ready is not None:
                on_ready(self._visitors[snk]["bindPort"],
                         result in ("started", "restarted"))

        self.apply_async(on_done=_applied, on_error=on_error)

    def mark_used(self, server_name: str, table_id: str = ""):
        """刷新 visitor 最近使用时间并通知 UI 刷新。"""
        info = self._visitors.get(str(server_name or "").strip())
        if info is None:
            return
        info["lastUsed"] = _now_str()
        self._recent_until[info["serverName"]] = time.monotonic() + _KEEP_SECONDS
        if table_id:
            info["tableId"] = str(table_id)
        self.visitors_changed.emit()

    def remove_visitor(self, server_name: str) -> bool:
        """移除指定 visitor。"""
        info = self._visitors.pop(str(server_name or "").strip(), None)
        if info is not None:
            self.visitors_changed.emit()
            return True
        return False

    def remove_visitors_by_source(self, source: str) -> int:
        """按来源批量移除 visitor。"""
        names = [sn for sn, v in self._visitors.items() if v["source"] == source]
        for sn in names:
            self._visitors.pop(sn, None)
        if names:
            self.visitors_changed.emit()
        return len(names)

    def _report_apply_error(self, error):
        conn_logger.exception("FRPC", "应用隧道变更失败", error)
        self.log_message.emit(f"[远程会话] 应用变更失败: {error}")

    def disconnect_visitor(self, server_name: str) -> str:
        """隧道面板「断开连接」：仅在 frpc 运行中生效，绝不自动启动 frpc。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        name = str(server_name or "").strip()
        info = self._visitors.get(name)
        if info is None:
            return "not_found"
        if info.get("disabled"):
            # 已是断开态：幂等，不重复关会话/apply
            return "ok"
        if not self.is_running():
            # frpc 未启动时隧道本未建立，无断开可做；千万不能在此 apply()，否则会带着剩余 visitor 自动拉起 frpc
            return "not_running"
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        self.close_sessions_on_port(info["bindPort"], reason=name)
        info["disabled"] = True
        self.visitors_changed.emit()
        try:
            self.apply()
        except (OSError, RuntimeError) as e:
            # 回滚断开标记，避免「UI 显示已断开但 frpc 仍在跑该隧道」的裂脑；apply 失败前已按 disabled 落过盘，回滚后立即重写对齐
            info["disabled"] = False
            self._persist_registry()
            self.visitors_changed.emit()
            self._report_apply_error(e)
            return "error"
        return "ok"

    def disconnect_visitor_async(self, server_name: str, on_done):
        """disconnect_visitor 的异步包装：apply 移后台，语义不变。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        name = str(server_name or "").strip()
        info = self._visitors.get(name)
        if info is None:
            on_done("not_found")
            return
        if info.get("disabled"):
            on_done("ok")
            return
        if not self.is_running():
            on_done("not_running")
            return
        # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
        self.close_sessions_on_port(info["bindPort"], reason=name)
        info["disabled"] = True
        self.visitors_changed.emit()

        def _ok(_result):
            on_done("ok")

        def _err(e):
            # 先把业务方法调用准备好，再接着处理结果通知，几步连着做完
            info["disabled"] = False
            self._persist_registry()
            self.visitors_changed.emit()
            self._report_apply_error(e)
            on_done("error")

        self.apply_async(on_done=_ok, on_error=_err)

    def delete_visitor(self, server_name: str) -> str:
        """隧道面板「删除 snk」：从注册表与持久化文件中彻底移除 visitor。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        name = str(server_name or "").strip()
        info = self._visitors.get(name)
        if info is None:
            return "not_found"
        if self.is_running():
            self.close_sessions_on_port(info["bindPort"], reason=name)
        # 先把业务方法调用准备好，再接着处理结果通知，几步连着做完
        self.remove_visitor(name)
        self.visitor_removed.emit(name)
        if self.is_running():
            try:
                self.apply()
            except (OSError, RuntimeError) as e:
                self._report_apply_error(e)
                return "error"
            return "ok"
        # frpc 未启动：仅移除并重写持久化文件，不启动 frpc
        self._persist_registry()
        return "ok"

    def delete_visitor_async(self, server_name: str, on_done):
        """delete_visitor 的异步包装：apply 移后台，语义不变。关会话、移除注册、发 visitor_removed 仍在 GUI 线程同步完成；on_done(result) 在 GUI 线程收到与同步版相同的结果串。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        name = str(server_name or "").strip()
        info = self._visitors.get(name)
        if info is None:
            on_done("not_found")
            return
        if self.is_running():
            self.close_sessions_on_port(info["bindPort"], reason=name)
        # 先把业务方法调用准备好，再接着处理结果通知，几步连着做完
        self.remove_visitor(name)
        self.visitor_removed.emit(name)
        if self.is_running():
            def _err(e):
                self._report_apply_error(e)
                on_done("error")

            self.apply_async(on_done=lambda _r: on_done("ok"), on_error=_err)
            return
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._persist_registry()
        on_done("ok")

    def records(self) -> list:
        """全部 visitor 记录。"""
        return [dict(v) for v in self._visitors.values()]

    def manual_visitors(self) -> list:
        """手工/球桌库来源的 visitor。"""
        return [{
            "serverName": v["serverName"],
            "bindPort": v["bindPort"],
            "secretKey": v["secretKey"],
            "tableId": v["tableId"],
            "source": v["source"],
        } for v in self._visitors.values() if v["source"] in _PANEL_SOURCES]

    def used_ports(self) -> set:
        return {v["bindPort"] for v in self._visitors.values()}

    def _alloc_bind_port(self) -> int:
        """挑一个注册表内不重复且本机 OS 层也没被占用的随机端口，最多试 32 次防死循环。"""
        from p2p import is_port_in_use
        exclude = set(self.used_ports())
        port = 0
        for _ in range(32):
            port = generate_random_port(exclude_ports=exclude)
            if not is_port_in_use(port):
                return port
            exclude.add(port)
        self.log_message.emit(
            f"[远程会话] 自动挑端口连续碰到本机占用，末次候选 {port} 交由 frpc 绑定验证")
        return port

    def _port_owner(self, port: int):
        # 反查端口归属：冲突报错时能明确告诉用户端口被哪个隧道占了
        for sn, v in self._visitors.items():
            if v["bindPort"] == int(port):
                return sn
        return None

    @staticmethod
    def _default_secret_key() -> str:
        return str(_load_settings().get("xtcp_secret_key") or "abc123")

    # frpc 进程 / TOML

    def is_running(self) -> bool:
        return self._frpc_process is not None

    @property
    def admin_port(self) -> int:
        """本机 frpc admin API 端口。"""
        return self._admin_port

    def ping_admin(self, path: str = "/healthz") -> tuple:
        """管理通道健康检查：返回 (状态码或 0=不可达, 响应体)。"""
        return self._request_admin_api(path)

    def stop_frpc(self):
        """作废所有未完成的打开和重载请求，再停止 frpc。"""
        self._lifecycle_gen += 1
        for snk in list(self._opening):
            self._cancel_open(snk)
        self._pending_seq += 1
        self._pending_items.clear()
        self._pending_open = None
        self._preflight_round_before = None
        self._disconnect_preflight_signal()
        self._bg_queue.clear()
        self._bg_cbs.clear()
        self._stop_frpc()

    def active_count(self) -> int:
        """启用中的隧道数——静默预连的必要性判定。"""
        return sum(1 for v in self._visitors.values() if not v.get("disabled"))

    def frps_server_addr(self) -> str:
        """frps 服务器地址——frps 代理视图 tcp 页签「直连」的目标主机。"""
        frpc_server = _load_settings().get("frpc_server") or {}
        return str(frpc_server.get("serverAddr")
                   or _FRPC_SERVER_DEFAULTS["serverAddr"])

    def schedule_autostart(self, callback):
        """开机延迟期间若用户已停止 frpc，取消本次预连。"""
        generation = self._lifecycle_gen

        def start_if_current():
            if not self._shutting_down and self._lifecycle_gen == generation:
                callback()

        QTimer.singleShot(6000, start_if_current)

    def autostart(self) -> str:
        """开机静默预连：后台自动拉起 frpc 并恢复启用中的全部隧道，让「点 SSH/SFTP 秒连」。"""
        if self.is_running():
            self._autostart_retries = 0
            return "skipped_running"
        if self.active_count() == 0:
            return "skipped_no_tunnel"
        try:
            result = self.apply()
        except (OSError, RuntimeError, ValueError) as e:
            # 现场无网/frps 不可达等瞬态失败静默：不打扰开机流程，有界重试后仍失败则放弃用户手动点 SSH 时仍会走原冷启动路径重试
            conn_logger.exception("FRPC", "静默预连失败", e)
            self.log_message.emit(f"[远程会话] 静默预连失败（将自动重试）: {e}")
            self._schedule_autostart_retry()
            return "failed"
        # 把传入的超时与重试保存到成员属性里，后续方法不用再问外面要
        self._autostart_retries = 0
        self.log_message.emit(
            f"[远程会话] 静默预连：frpc 已按注册表启动"
            f"（{self.active_count()} 条启用隧道）")
        return result

    def _schedule_autostart_retry(self):
        """autostart 瞬态失败的有界重试：60s/120s 各补一枪。"""
        if self._autostart_retries >= len(_AUTOSTART_RETRY_DELAYS_MS):
            self.log_message.emit(
                "[远程会话] 静默预连重试用尽，放弃（手动连接会重试）")
            return
        # 这一段连着处理中间变量计算和数值累计，前后顺序接起来看更清楚
        delay = _AUTOSTART_RETRY_DELAYS_MS[self._autostart_retries]
        self._autostart_retries += 1
        self.log_message.emit(
            f"[远程会话] {delay // 1000}s 后自动重试静默预连"
            f"（第 {self._autostart_retries}/{len(_AUTOSTART_RETRY_DELAYS_MS)} 次）")
        gen = self._lifecycle_gen
        QTimer.singleShot(delay, lambda g=gen: self._autostart_retry(g))

    def _autostart_retry(self, gen=None):
        """延迟重试回调：仍走 autostart 全套前置判定；代次不符说明期间已被手动停止或重排。"""
        if self._shutting_down:
            return  # 关窗后 singleShot 仍会落地，不能再拉起 frpc
        if gen is not None and gen != self._lifecycle_gen:
            self.log_message.emit("[远程会话] 预连重试已作废：期间用户已手动停止或变更")
            return
        result = self.autostart()
        if result in ("started", "reloaded", "restarted"):
            self.prewarm_async()  # 重试成功也补预热打洞

    def _bind_quality(self, frps, prober):
        """在主线程同步目标和告警，远程页隐藏时也处理失联。"""
        self._frps = frps
        self._prober = prober
        self.visitors_changed.connect(self._sync_quality)
        self.frpc_state_changed.connect(self._sync_quality)
        frps.proxies_changed.connect(self._sync_quality)
        frps.channel_state_changed.connect(self._sync_quality)
        prober.sample.connect(self._check_quality)
        prober.retrying.connect(self._retry_notice)
        self._sync_quality()

    def _sync_quality(self):
        """只探测启用的 SSH 访客，管理通道不可用时允许独立验证。"""
        targets = {}
        running = self.is_running() and not self._shutting_down
        self._tunnel_issues.intersection_update(self._visitors)
        for snk, rec in self._visitors.items():
            port = rec.get("bindPort")
            state = self._frps.online(snk) if self._frps is not None else None
            if rec.get("disabled") or not port or not running or state in ("offline", "unregistered"):
                rec.pop("prewarmedAt", None)
                if rec.get("disabled"):
                    self._tunnel_issues.discard(snk)
                elif running and state == "offline":
                    self.report_tunnel_issue(snk, True)
                continue

            # 失效后重建同名同端口隧道也要换标识，防止旧探测和预热回写。
            old = self._quality_targets.get(snk)
            if old is None and snk in self._opening:
                old = self._opening[snk].target
            targets[snk] = old if old and old[0] == port else (port, object())
        # 运行中的会话按质量探测间隔维护，关闭后再保活十五分钟。
        active = {name for name, target in targets.items() if self.sessions_on_port(target[0])}
        now = time.monotonic()
        for snk in self._active_names - active:
            self._recent_until[snk] = now + _KEEP_SECONDS
        self._active_names = active
        self._recent_until = {sn: until for sn, until in self._recent_until.items()
                              if sn in self._visitors and until > now}
        for snk, request in list(self._opening.items()):
            rec = self._visitors.get(snk)
            target = targets.get(snk)
            if (not running or not rec or rec.get("disabled") or rec["bindPort"] != request.target[0]
                    or (target and target != request.target)
                    or (not target and (snk in self._quality_targets
                                        or self._frps.online(snk) != "unregistered"))):
                self._cancel_open(snk)

        self._quality_targets = targets
        if self._prober is not None:
            recent = {sn: until for sn, until in self._recent_until.items() if sn in targets}
            self._prober.set_activity(active, recent)
            self._prober.set_targets(targets)

    def _cancel_open(self, snk):
        request = self._opening.pop(snk, None)
        if request:
            request.cancel.set()
            self._prober.reserve(request.target, False)
            self._punch.cancel(snk)

    def prepare_tunnel(self, snk, port, kind, on_ready, notifier=None):
        """让同一隧道的 SSH 和 SFTP 请求共用一次连通检查。"""
        if kind not in ("ssh", "sftp") or self._prober is None:
            on_ready()
            return
        rec = self._visitors.get(snk)
        if (not self.is_running() or self._shutting_down or not rec
                or rec.get("disabled") or rec["bindPort"] != port):
            self._notify("隧道未就绪", snk, error=True, notifier=notifier)
            return
        if self._frps.online(snk) == "offline":
            self._notify("设备未在线", snk, error=True, notifier=notifier)
            return

        self.mark_used(snk)
        request = self._opening.get(snk)
        if request:
            request.waiters.setdefault(kind, (on_ready, notifier))
            return

        # 未注册时仍允许用户手动连接，但不让这次尝试进入自动探测名单。
        target = self._quality_targets.get(snk, (port, object()))
        request = _TunnelRequest(target, {kind: (on_ready, notifier)})
        self._opening[snk] = request
        self._prober.reserve(target, True)
        self._punch.begin(snk)

        def prepare():
            ms = None
            try:
                ms = self._prober.prepare_ssh(snk, target, request.cancel)
            finally:
                if not request.cancel.is_set():
                    self._tunnel_ready.emit(snk, request, ms)

        threading.Thread(target=prepare, daemon=True, name="xtcp-open").start()

    def _retry_notice(self, snk, target, index):
        request = self._opening.get(snk)
        if request is None or target != request.target:
            return
        for kind, (_, notifier) in request.waiters.items():
            self._notify("正在重试连接", f"{snk} 尚未收到 SSH 响应，第 {index} 次重试",
                         notifier=notifier, key=_session_bar_key(kind, snk, notifier))

    def _finish_tunnel(self, snk, request, ms):
        self._sync_quality()
        if self._opening.get(snk) is not request:
            return
        self._opening.pop(snk)
        self._prober.reserve(request.target, False)
        self._punch.finish(snk)
        self.punch_changed.emit()
        self._prober.changed.emit()

        for kind, (open_panel, notifier) in request.waiters.items():
            if ms is not None:
                open_panel()
            else:
                self._notify("隧道未就绪", f"{snk} 重试后仍未收到 SSH 响应",
                             error=True, notifier=notifier,
                             key=_session_bar_key(kind, snk, notifier))

    def punch_stats(self, name=None):
        """只计算 frpc 返回明确打洞结果的请求。"""
        return self._punch.stats(name)

    def _report_process_loss(self):
        for snk, rec in self._visitors.items():
            if not rec.get("disabled"):
                self.report_tunnel_issue(snk, True)

    def _check_quality(self, snk, _ms):
        """用当前目标的最新样本更新告警，忽略已换端口的排队信号。"""
        if snk not in self._quality_targets:
            return
        st = self._prober.stats(snk)
        if not st["recent"] and not st["cold_timeout"]:
            return
        self._visitors[snk].pop("prewarmedAt", None)
        if st["verdict"] == "bad":
            self.report_tunnel_issue(snk, True)
        elif st["recent"] and st["recent"][-1] is not None:
            self.report_tunnel_issue(snk, False)

    def prewarm_async(self):
        """后台等待 SSH 版本行，预热不计入周期质量统计。"""
        from core.visitor_probe import ssh_response_ms

        self._sync_quality()
        targets = self._warm_targets()
        if not targets:
            return

        def _run():
            for snk, target in targets.items():
                if self._quality_targets.get(snk) != target:
                    continue
                ms = (self._prober.prewarm(snk, target) if self._prober is not None
                      else ssh_response_ms("127.0.0.1", target[0], _PREWARM_TIMEOUT_MS))
                if ms is not None:
                    self._prewarm_results.emit([(snk, target)])

        threading.Thread(target=_run, daemon=True, name="frp-prewarm").start()

    def _accept_prewarm(self, results):
        if self._shutting_down or not self.is_running():
            return
        names = []
        for snk, target in results:
            if self._quality_targets.get(snk) != target:
                continue
            # 预热和定时探测可能交错，迟到的预热结果不能覆盖最近一次失败。
            if self._prober is not None:
                st = self._prober.stats(snk)
                if st["cold_timeout"] or (st["recent"] and st["recent"][-1] is None):
                    continue
            names.append(snk)
        if names:
            self.log_message.emit(f"[远程会话] {names[0]} 收到 SSH 响应")
            self.prewarmed.emit(names)

    def _mark_prewarmed(self, snks: list):
        """记录本次 SSH 预热完成时间。"""
        now = time.strftime("%H:%M")
        changed = False
        for snk in snks:
            v = self._visitors.get(snk)
            if v is not None and not v.get("disabled"):
                v["prewarmedAt"] = now
                self.report_tunnel_issue(snk, False)
                changed = True
        if changed:
            self.visitors_changed.emit()

    def report_tunnel_issue(self, snk: str, lost: bool):
        """感知端上报隧道失联/恢复，翻转时发信号。"""
        if lost:
            if snk in self._tunnel_issues:
                return
            # 状态翻转时各写一次，连续探测失败不会淹没此前的连接记录。
            self._tunnel_issues.add(snk)
            conn_logger.error("FRPC", f"隧道失联，{snk}", error_type="TunnelLost")
            self.tunnel_issue_changed.emit(snk, "lost")
        else:
            if snk not in self._tunnel_issues:
                return
            self._tunnel_issues.remove(snk)
            conn_logger.info("FRPC", f"隧道已恢复，{snk}")
            self.tunnel_issue_changed.emit(snk, "ok")

    def notify_tunnel_issue(self, snk: str, state: str):
        """：把隧道失联/恢复转成 UI 信号。"""
        self.tunnel_notice_requested.emit(str(snk or ""), str(state or ""))

    def wait_ports_ready(self, ports, on_ready, on_deadline=None):
        """轮询本地隧道端口监听就绪：全部就绪立即回调，不空等。"""
        ports = [int(p) for p in ports if p]
        if not ports:
            on_ready()
            return
        generation = self._lifecycle_gen
        deadline = time.monotonic() + _PORT_READY_DEADLINE_MS / 1000.0

        def _poll():
            if self._shutting_down or generation != self._lifecycle_gen:
                return
            try:
                ready = all(port_bound(p) for p in ports)
            except Exception:
                ready = False
            if ready:
                on_ready()
                return
            if time.monotonic() >= deadline:
                (on_deadline or on_ready)()
                return
            QTimer.singleShot(_PORT_READY_INTERVAL_MS, _poll)

        _poll()

    def _warm_targets(self):
        if self._prober is None:
            return self._quality_targets.copy()
        return self._prober.warm_targets()

    def prewarm_when_ready(self):
        """等待可探测目标的本地端口就绪，超时后仍尝试预热。"""
        self._sync_quality()
        ports = [target[0] for target in self._warm_targets().values()]
        self.wait_ports_ready(ports, self.prewarm_async)

    def _pick_admin_port(self) -> int:
        """随机选一个本机空闲端口作为 frpc admin API 端口。"""
        from p2p import is_port_in_use
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        candidates = secrets.token_bytes(16)
        span = _ADMIN_PORT_RANGE[1] - _ADMIN_PORT_RANGE[0] + 1
        for i in range(len(candidates)):
            port = _ADMIN_PORT_RANGE[0] + candidates[i] % span
            if not is_port_in_use(port):
                return port
        return secrets.choice(range(_ADMIN_PORT_RANGE[0], _ADMIN_PORT_RANGE[1] + 1))

    def _common_config_lines(self, warn: bool = True) -> list:
        """server/auth 公共配置行。warn=False 用于纯签名计算，避免同一次 apply 重复弹 token 缺失警告。"""
        settings = _load_settings()
        frpc_server = settings.get("frpc_server") or dict(_FRPC_SERVER_DEFAULTS)
        server_addr = frpc_server.get("serverAddr", _FRPC_SERVER_DEFAULTS["serverAddr"])
        auth_method = frpc_server.get("auth_method", _FRPC_SERVER_DEFAULTS["auth_method"])
        auth_token = frpc_server.get("auth_token", "")
        try:
            server_port = int(frpc_server.get("serverPort",
                                              _FRPC_SERVER_DEFAULTS["serverPort"]))
        except (TypeError, ValueError):
            server_port = _FRPC_SERVER_DEFAULTS["serverPort"]
        if not (1 <= server_port <= 65535):
            server_port = _FRPC_SERVER_DEFAULTS["serverPort"]
        if not auth_token and warn:
            self.log_message.emit("[远程会话] 警告: frpc auth_token 未配置，"
                                  "请在 设置 → 认证 Token 中填写")
        stun = stun_endpoint(frpc_server.get("natHoleStunServer", ""))
        return [
            f'serverAddr = {_toml_str(server_addr)}\n',
            f'serverPort = {server_port}\n',
            f'auth.method = {_toml_str(auth_method)}\n',
            f'auth.token = {_toml_str(auth_token)}\n',
        ] + ([f'natHoleStunServer = {_toml_str(stun)}\n'] if stun else [])

    def apply(self):
        """按当前注册表应用配置；frpc 已在运行且公共配置未变时走热重载，不打断既有隧道。"""
        # 先落盘持久化文件，再处理 frpc 进程
        self._persist_registry()
        was_running = self.is_running()
        if not any(not v.get("disabled") for v in self._visitors.values()):
            # 没有启用中的隧道：停掉 frpc 并作废挂起的自愈/重试，disabled 注册保留，重连时再拉起
            self.stop_frpc()
            return "stopped"
        # 与 _persist_registry 写入 TOML 的公共段同源；warn=False 避免重复弹警告
        signature = "".join(self._common_config_lines(warn=False))
        if was_running and signature == self._applied_signature:
            status, body = self._reload_with_retry()
            if status == 200:
                self.log_message.emit("[远程会话] 已热重载 visitor 配置"
                                      "（现有隧道不中断）")
                return "reloaded"
            if 400 <= status < 500:
                # 配置非法：现有 frpc 与隧道保持原状，向调用方报错
                raise RuntimeError(f"frpc 热重载拒绝新配置: {body or status}")
            # 连不上/5xx：admin 通道不可用，回退重启路径
            self.log_message.emit("[远程会话] 热重载不可用"
                                  f"（HTTP {status or 'unreachable'}），重启 frpc 应用配置")
        self._restart_frpc(signature)
        return "restarted" if was_running else "started"

    # P0-2：apply/断开/删除的异步包装

    def _run_bg(self, job, on_done=None, on_error=None):
        """后台线程串行执行 job：并发请求进队列依次跑，绝不在 GUI 线程同步执行含 HTTP 的任务。"""
        self._bg_queue.append((job, on_done, on_error))
        self._start_next_bg()

    def _start_next_bg(self):
        """队列非空且当前空闲时启动下一个后台任务。"""
        if self._bg_inflight or not self._bg_queue:
            return
        job, on_done, on_error = self._bg_queue.pop(0)
        self._bg_inflight = True
        self._bg_seq += 1
        seq = self._bg_seq
        self._bg_cbs[seq] = (on_done, on_error)

        def _worker():
            try:
                payload = ("ok", job())
            except Exception as e:  # noqa: BLE001 - 后台线程统一抛回主线程处置
                payload = ("err", e)
            self.async_done.emit(seq, payload)

        threading.Thread(target=_worker, daemon=True,
                         name=f"frpc-bg-{seq}").start()

    def _on_bg_done(self, seq, payload):
        """后台任务完成分发：先清 inflight 再回调，最后接续队列里的下一个后台任务。"""
        self._bg_inflight = False
        on_done, on_error = self._bg_cbs.pop(seq, (None, None))
        try:
            kind, val = payload
            if kind == "ok":
                if on_done is not None:
                    on_done(val)
            elif on_error is not None:
                on_error(val)
            else:
                conn_logger.exception("FRPC", "后台任务失败", val)
                self.log_message.emit(f"[远程会话] 后台任务失败: {val}")
        finally:
            # 当前回调里若又提交了新任务也已入队，统一在这里接着后台跑
            self._start_next_bg()

    def apply_async(self, on_done, on_error=None):
        """apply 的异步包装：仅热重载分支真正后台。路径判定与停/重启 frpc 涉及 QProcess/QTimer，必须留在 GUI 线程。"""
        # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
        self._persist_registry()
        was_running = self.is_running()
        if not any(not v.get("disabled") for v in self._visitors.values()):
            self.stop_frpc()
            on_done("stopped")
            return
        signature = "".join(self._common_config_lines(warn=False))
        if was_running and signature == self._applied_signature:
            generation = self._lifecycle_gen
            process = self._frpc_process

            def _current():
                return (not self._shutting_down and self._lifecycle_gen == generation
                        and self._frpc_process is process)

            def _fin(status_body):
                if not _current():
                    return
                status, body = status_body
                if status == 200:
                    # 这一段连着处理结果通知和业务方法调用，前后顺序接起来看更清楚
                    self.log_message.emit("[远程会话] 已热重载 visitor 配置"
                                          "（现有隧道不中断）")
                    on_done("reloaded")
                elif 400 <= status < 500:
                    err = RuntimeError(f"frpc 热重载拒绝新配置: {body or status}")
                    if on_error is not None:
                        on_error(err)
                    else:
                        self._report_apply_error(err)
                else:
                    # 连不上/5xx：admin 通道不可用，回退重启路径
                    self.log_message.emit("[远程会话] 热重载不可用"
                                          f"（HTTP {status or 'unreachable'}），重启 frpc 应用配置")
                    self._restart_frpc(signature)
                    on_done("restarted" if was_running else "started")

            def _reload():
                if _current():
                    return self._reload_with_retry()
                return None

            self._run_bg(_reload, on_done=_fin, on_error=on_error)
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._restart_frpc(signature)
        on_done("restarted" if was_running else "started")

    def _reload_with_retry(self) -> tuple:
        """GET /api/reload，不可达时做有界重试。冷启动刚完成的短窗口内 webServer 可能还没监听；连接被拒是瞬态，重试 2 次仍失败才判定为 admin 通道不可用。4xx 为确定性结果，不重试。"""
        process = self._frpc_process
        status, body = self._request_admin_api("/api/reload")
        for _ in range(2):
            if status != 0 or not self.is_running():
                break
            # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
            time.sleep(0.5)
            if self._frpc_process is not process:
                break
            status, body = self._request_admin_api("/api/reload")
        return status, body

    def _restart_frpc(self, signature: str):
        """停旧起新：先等旧进程真正退出释放端口，再启动新进程，避免新旧 frpc 互抢 bindPort。"""
        app_dir = self._app_dir
        frpc_exe = os.path.join(app_dir, "frpc.exe")
        if not os.path.exists(frpc_exe):
            conn_logger.error("FRPC", "启动失败，找不到 frpc.exe", error_type="FileNotFoundError")
            raise OSError(f"frpc.exe 不存在: {frpc_exe}")
        # _stop_frpc 只是发出停止指令并挂了 2.5s 兜底强杀定时器，旧进程此时往往还活着占着端口
        old_proc = self._frpc_process
        self._stop_frpc()
        if old_proc is not None:
            self._wait_old_process_exit(old_proc)

        # 旧进程退出后再看 admin 端口是否仍被外部程序占用，占用了才重挑
        from p2p import is_port_in_use
        if is_port_in_use(self._admin_port):
            self._admin_port = self._pick_admin_port()
            self._persist_registry()  # 重写 TOML 用新端口
        # _persist_registry 已按当前注册表写出最新 TOML，直接复用该文件
        toml_path = os.path.join(app_dir, _PANEL_TOML_NAME)
        proc = QProcess(self)
        proc.setWorkingDirectory(app_dir)
        # 信号在 start 之前接好：frpc 可能在极短时间内退出，晚接会错过 finished 事件
        proc.readyReadStandardOutput.connect(self._on_frpc_output)
        proc.readyReadStandardError.connect(self._on_frpc_error)
        proc.finished.connect(self._on_frpc_finished)
        # FailedToStart 只发 errorOccurred 不发 finished，不接这个信号会出现永远清不掉的假运行状态
        proc.errorOccurred.connect(self._on_frpc_error_occurred)
        # Windows 上 FailedToStart 可能在 start 返回前同步发出。
        self._punch.reset_process()
        self._frpc_process = proc
        self._applied_signature = signature
        self._frpc_started_at = time.monotonic()  # 健康运行计时起点
        try:
            proc.start(frpc_exe, ["-c", toml_path])
        except (OSError, RuntimeError):
            self._frpc_process = None
            self._applied_signature = None
            raise
        if self._frpc_process is not proc:
            return
        self.frpc_state_changed.emit(True)
        self._schedule_recover_health_check()

    def _wait_old_process_exit(self, old_proc, timeout_ms: int = 2000):
        """有界等旧 QProcess 退出，超时未退则强杀并再等收尾，确保端口释放后再拉起。"""
        try:
            if old_proc.state() == _QProcessNotRunning:
                return
        except (AttributeError, RuntimeError):
            return
        try:
            if old_proc.waitForFinished(timeout_ms):
                return
            self.log_message.emit(
                f"[远程会话] 旧 frpc {timeout_ms}ms 内未退出，强杀后再启动新进程")
            old_proc.kill()
            old_proc.waitForFinished(1500)
        except (AttributeError, RuntimeError, OSError) as e:
            # 测试替身或对象已销毁时不阻塞后续启动
            self.log_message.emit(f"[远程会话] 等待旧 frpc 退出跳过: {e}")

    def _request_admin_api(self, path: str,
                           method: str = "GET") -> tuple:
        """请求本机 frpc admin API，返回 (HTTP 状态码或 0=不可达, 响应体前 200 字)。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        url = f"http://127.0.0.1:{self._admin_port}{path}"
        req = urllib.request.Request(url, method=method)
        token = base64.b64encode(
            f"{self._admin_user}:{self._admin_password}".encode()).decode()
        req.add_header("Authorization", f"Basic {token}")
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with opener.open(req,
                             timeout=_ADMIN_API_TIMEOUT_SEC) as resp:
                body = resp.read(200).decode("utf-8", errors="replace")
                return resp.status, body
        except urllib.error.HTTPError as e:
            try:
                body = e.read(200).decode("utf-8", errors="replace")
            except Exception:
                body = ""
            return e.code, body
        except (urllib.error.URLError, OSError, ValueError):
            return 0, ""

    def _stop_frpc(self):
        """停止 frpc：两段式优雅停止：先 POST /api/stop 让 frpc 自行关闭控制连接与监听端口——修复旧 kill 强杀的三类残留：本地隧道端口 TIME_WAIT 拖累下次启动、TOML 半写、窗口期竞态。"""
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        proc = self._frpc_process
        self._frpc_process = None
        self._applied_signature = None
        if proc is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 先摘掉常规回调：kill() 也会触发 finished 信号，若不清除会误走 _on_frpc_finished 的「意外退出」分支
                proc.readyReadStandardOutput.disconnect(self._on_frpc_output)
                proc.readyReadStandardError.disconnect(self._on_frpc_error)
                proc.finished.disconnect(self._on_frpc_finished)
            except (RuntimeError, TypeError):
                pass  # 信号未连接过时 disconnect 抛异常，忽略即可
            # 换成清理专用回调：进程真正结束后删除 QProcess 对象释放资源
            proc.finished.connect(self._on_stop_cleanup_done)
            status, _body = self._request_admin_api("/api/stop", method="POST")
            if status == 0:
                # admin 通道不可达：无从优雅停止，直接强杀
                proc.kill()
            else:
                # terminate = 进程级优雅终止⚠️ QProcess 没有 quit()
                proc.terminate()  # 尽力而为
                # 兜底：2.5s 后仍在运行才强杀
                def _force_kill(p=proc):
                    try:
                        if p.state() != QProcess.ProcessState.NotRunning:
                            # 把生命周期状态和结果通知放在一起做，处理完的结果直接给后面用
                            p.kill()
                            self.log_message.emit(
                                "[远程会话] frpc 优雅退出超时，已强制结束")
                    except RuntimeError:
                        pass  # 进程对象已被 Qt 销毁
                QTimer.singleShot(2500, _force_kill)
            self.frpc_state_changed.emit(False)

    def _on_stop_cleanup_done(self, *_args):
        """frpc 进程停止后的清理回调。"""
        proc = self.sender()
        if proc is not None:
            proc.deleteLater()

    def _on_frpc_finished(self, exit_code, _exit_status):
        """frpc 意外退出：清空进程引用；注册表仍有启用隧道时按退避自愈重启。"""
        # 只处理当前进程发来的退出：旧进程排队的 finished 迟到时若清掉新进程引用，会误报停机并多触发一次自愈
        sender = self.sender()
        if sender is not None and self._frpc_process is not sender:
            self.log_message.emit("[远程会话] 忽略已被替换旧进程的迟到退出信号")
            return
        proc = self._frpc_process
        self._frpc_process = None
        self._report_process_loss()
        self._applied_signature = None  # 进程已亡，热重载对比基线随之失效
        self._recover_watch += 1
        if proc is not None:
            # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
            proc.deleteLater()
            self.frpc_state_changed.emit(False)
            self.log_message.emit(f"[远程会话] frpc 已退出，退出码: {exit_code}")
        # 自愈判定
        if self.active_count() == 0:
            return  # 无启用隧道：本就是正常停机路径，无需恢复
        if not self._shutting_down:
            conn_logger.error("FRPC", f"frpc 意外退出，退出码 {exit_code}",
                              error_type="ProcessExit")
        # 健康运行够久→ 计数清零，下次仍从第一档秒级恢复
        if (self._frpc_started_at > 0
                and time.monotonic() - self._frpc_started_at
                >= _RECOVER_RESET_UPTIME_SEC):
            self._recover_fails = 0
        self._schedule_recover()

    def _on_frpc_error_occurred(self, error):
        """处理 frpc 进程错误：FailedToStart 不发 finished 信号，必须在这里清理假运行并触发自愈。"""
        if error != _QProcessFailedToStart:
            # 其它运行期错误（Crashed 等）进程结束后都会正常发 finished，统一交给 _on_frpc_finished 处理
            return
        sender = self.sender()
        if sender is not None and self._frpc_process is not sender:
            return
        proc = self._frpc_process
        if proc is None:
            return
        try:
            detail = proc.errorString()
        except Exception:
            detail = str(error)
        conn_logger.error("FRPC", f"frpc 启动失败，{detail}", error_type="FailedToStart")
        try:
            proc.finished.disconnect(self._on_frpc_finished)
        except (RuntimeError, TypeError):
            pass
        proc.deleteLater()
        self._frpc_process = None
        self._report_process_loss()
        self._applied_signature = None
        self._recover_watch += 1
        self.frpc_state_changed.emit(False)
        self.log_message.emit(
            f"[远程会话] frpc 启动失败（FailedToStart：{detail}），"
            "请检查 frpc.exe 是否完整、是否被安全软件拦截或无执行权限")
        if self._shutting_down or self.active_count() == 0:
            return
        self._schedule_recover()

    def _schedule_recover(self):
        """按退避档位调度一次自愈重启，定时器绑定当前生命周期代次。"""
        if self._recover_fails >= len(_RECOVER_DELAYS_MS):
            conn_logger.error("FRPC", "frpc 连续异常退出，已停止自动恢复",
                              error_type="RecoveryFailed")
            self.log_message.emit(
                "[远程会话] frpc 连续异常退出且自愈退避已用尽，放弃自动恢复"
                "（手动连接时会重新拉起）")
            return
        delay = _RECOVER_DELAYS_MS[self._recover_fails]
        self._recover_fails += 1
        self.log_message.emit(
            f"[远程会话] frpc 意外退出，{delay // 1000}s 后自动恢复"
            f"（第 {self._recover_fails}/{len(_RECOVER_DELAYS_MS)} 次重试）")
        gen = self._lifecycle_gen
        QTimer.singleShot(delay, lambda g=gen: self._recover_frpc(g))

    def _recover_frpc(self, gen=None):
        """延迟自愈回调：拉起 frpc 进入观察期，存活满 60s 才清零退避计数，防秒崩死循环。"""
        if self._shutting_down:
            return  # 120s 档恰好落在关窗之后时，不能与 shutdown 抢 QProcess
        if gen is not None and gen != self._lifecycle_gen:
            self.log_message.emit("[远程会话] 自愈重启已作废：期间用户已手动停止或重新启动")
            return
        if self.is_running():
            return  # 期间用户已手动拉起，无需恢复
        if self.active_count() == 0:
            return  # 期间隧道已全部断开/删除
        try:
            result = self.apply()
        except (OSError, RuntimeError, ValueError) as e:
            # 网络未恢复等瞬态原因：继续用剩余退避档重试
            conn_logger.exception("FRPC", "自动恢复失败", e)
            self.log_message.emit(f"[远程会话] 自动恢复失败: {e}")
            self._schedule_recover()
            return
        # QProcess.start 返回只代表进程拉起来了，不代表已稳定：不在此清零 _recover_fails，交给 60s 健康观察
        self._frpc_started_at = time.monotonic()
        self.log_message.emit(
            f"[远程会话] 已自动拉起 frpc（{result}），进入 60s 健康观察")
        self._schedule_recover_health_check()
        self.prewarm_async()  # 恢复后补预热打洞

    def _schedule_recover_health_check(self):
        """拉起进程后安排一次满 60s 的健康确认，到点仍存活才清零退避计数。"""
        self._recover_watch += 1
        watch = self._recover_watch
        QTimer.singleShot(_RECOVER_RESET_UPTIME_SEC * 1000,
                          lambda w=watch: self._confirm_recover_health(w))

    def _confirm_recover_health(self, watch):
        """60s 到点：当前仍是最新这次拉起的进程且还在运行才清零退避计数。"""
        if watch != self._recover_watch or not self.is_running():
            return
        if self._recover_fails:
            self.log_message.emit("[远程会话] frpc 已健康运行满 60s，自愈退避计数清零")
        self._recover_fails = 0

    def _read_frpc_log(self, proc, channel):
        if self.sender() is not None and self.sender() is not proc:
            return ""
        reader = proc.readAllStandardOutput if channel == "out" else proc.readAllStandardError
        data = reader().data()
        if self._punch.feed(channel, data, self._quality_targets.keys() | self._opening.keys()):
            self.punch_changed.emit()
        return data.decode("utf-8", errors="ignore")

    def _on_frpc_output(self):
        proc = self._frpc_process
        if proc is not None:
            output = self._read_frpc_log(proc, "out")
            if output.strip():
                # frpc 的错误也会写到标准输出，普通运行信息只留在隧道页。
                for line in output.splitlines():
                    if re.search(r"\[(?:E|F|ERROR|FATAL)\]", line, re.I):
                        conn_logger.error("FRPC", line, error_type="FrpcError")
                self.log_message.emit(f"[frpc] {output.strip()}")

    def _on_frpc_error(self):
        proc = self._frpc_process
        if proc is not None:
            error = self._read_frpc_log(proc, "err")
            if error.strip():
                conn_logger.error("FRPC", error.strip(), error_type="Stderr")
                self.log_message.emit(f"[frpc] {error.strip()}")

    def _write_toml(self, path: str):
        """生成统一 frpc xtcp 配置并原子写入，避免半路失败留下半截配置。"""
        lines = list(self._common_config_lines())
        lines.append("\n")
        lines.append('webServer.addr = "127.0.0.1"\n')
        lines.append(f'webServer.port = {self._admin_port}\n')
        lines.append(f'webServer.user = {_toml_str(self._admin_user)}\n')
        lines.append(f'webServer.password = {_toml_str(self._admin_password)}\n')
        lines.append('\n')
        _atomic_write_text(path, "".join(lines) + self._visitor_blocks_text())

    def _visitor_blocks_text(self) -> str:
        """渲染全部启用 visitor 块文本，块尾 # meta 注释内联注册表元数据。"""
        parts = []
        for sn, v in self._visitors.items():
            if v.get("disabled"):
                continue
            meta = {"tableId": v.get("tableId", ""),
                    "source": v.get("source", ""),
                    "lastUsed": v.get("lastUsed", "")}
            parts.append(
                "[[visitors]]\n"
                f'name = {_toml_str(sn)}\n'
                'type = "xtcp"\n'
                f'serverName = {_toml_str(sn)}\n'
                f'secretKey = {_toml_str(v["secretKey"])}\n'
                f'bindPort = {int(v["bindPort"])}\n'
                f"# meta = {json.dumps(meta, ensure_ascii=False)}\n\n")
        return "".join(parts)

    def _write_visitor_blocks(self, f):
        """把启用 visitor 块写进文件对象，保留旧签名兼容外部直接调用。"""
        f.write(self._visitor_blocks_text())

    # 对外入口

    def open_session(self, kind: str, snk: str, table_id: str,
                     notifier=None, source: str = SOURCE_SNK):
        """打开指定类型的远程会话：kind ∈ {'ssh', 'sftp', 'rdp'}。"""
        snk = str(snk or "").strip()
        if not snk:
            self._notify("无法远程", "该设备没有 snk 标识", error=True, notifier=notifier)
            return
        if kind in ("ssh", "sftp") and not PARAMIKO_AVAILABLE:
            self._notify("无法远程", "paramiko 未安装，无法建立 SSH/SFTP 会话",
                         error=True, notifier=notifier)
            return
        if kind == "rdp" and sys.platform != "win32":
            self._notify("无法远程", "远程桌面仅支持 Windows", error=True, notifier=notifier)
            return

        # ：受理即反馈——旧链路在预检/ensure 完成前无任何提示，用户会连点多次。同 key 让后续「隧道就绪 / 已打开 / 失败」就地更新这一条，不再堆叠
        bar_key = _session_bar_key(kind, snk, notifier)
        self._notify("正在建立远程连接", f"{table_id or snk} → {snk}：已受理，"
                     "正在准备隧道…", notifier=notifier, key=bar_key)

        # 二期 P0 连接预检：frps 权威离线 → 秒提示，不盲等打洞超时
        # 感知不可用一律放行回退一期路径；unregistered 也放行——visitor 注册先于设备上线是正常时序，只有确认 offline 才拦截，避免误伤
        try:
            from core.frps_admin import get_frps_client
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            state = get_frps_client().online(snk)
            stale = state is None and get_frps_client().configured()
        except Exception:
            state, stale = None, False
        if stale:
            # 缓存不可信时挂起本次打开等后台感知回执；多个请求可并存，后来的不再把先来的覆盖丢掉
            frps = get_frps_client()
            already_pending = bool(self._pending_items)
            self._pending_seq += 1
            seq = self._pending_seq
            item = (kind, snk, table_id, source, notifier)
            self._pending_items[seq] = item
            self._pending_open = item  # 兼容旧属性指向最近一条挂起请求
            self._disconnect_preflight_signal()
            frps.refresh_finished.connect(self._on_refresh_finished_resume)
            self._preflight_signal_connected = True
            QTimer.singleShot(_PREFLIGHT_TIMEOUT_MS,
                              lambda s=seq: self._resume_pending_on_timeout(s))
            if not already_pending:
                # 记下本轮之前已完成的感知轮次，用来过滤 request_refresh 在 _bg_busy 时立即空发的旧回执
                self._preflight_round_before = getattr(frps, "completed_round", None)
                frps.request_refresh()
            return
        if state == "offline":
            # 连续完成业务方法调用以及结果通知，每一步都在为下一句做铺垫
            self._notify("设备未在线",
                         f"{snk} 在 frps 上状态为 offline（设备断电/断网/现场 "
                         f"frpc 掉线），已跳过打洞等待。可稍后重试，或到"
                         f"球桌管理页核对现场状态。", error=True,
                         notifier=notifier, key=bar_key)
            self.log_message.emit(f"[远程会话] 预检拦截: {snk} frps offline，未发起打洞")
            return
        self._open_after_preflight(kind, snk, table_id, source, notifier)

    def _resume_pending_on_timeout(self, seq: int):
        """预检回执超时的兜底：按感知不可用放行该条挂起请求，只放行自己这一条不连坐其它挂起。"""
        items = getattr(self, "_pending_items", None)
        if isinstance(items, dict) and seq in items:
            pending = items.pop(seq)
            self._pending_open = next(iter(items.values()), None)
            if not items:
                self._disconnect_preflight_signal()
            kind, snk, table_id, source, notifier = pending
            self.log_message.emit(f"[远程会话] 预检回执超时，fail-open 续接: {snk}")
            self._open_after_preflight(kind, snk, table_id, source, notifier)
            return
        # 兼容旧外部直接写 _pending_open 的单槽调用方式
        if getattr(self, '_pending_seq', 0) != seq:
            return
        pending = getattr(self, '_pending_open', None)
        if not pending:
            return
        self._disconnect_preflight_signal()
        self._pending_open = None
        self._pending_seq = seq + 1
        kind, snk, table_id, source, notifier = pending
        self.log_message.emit(f"[远程会话] 预检回执超时，fail-open 续接: {snk}")
        self._open_after_preflight(kind, snk, table_id, source, notifier)

    def _disconnect_preflight_signal(self):
        """摘掉预检对感知回执信号的临时连接，只在确认连着时断开免刷 Qt 警告。"""
        if not getattr(self, "_preflight_signal_connected", True):
            return
        try:
            from core.frps_admin import get_frps_client
            get_frps_client().refresh_finished.disconnect(
                self._on_refresh_finished_resume)
        except (TypeError, RuntimeError):
            pass
        finally:
            self._preflight_signal_connected = False

    def _on_refresh_finished_resume(self, state: str):
        """感知回执到后整批续接所有挂起请求：后台忙立即空回执不消费，批内每台设备独立判在线态。"""
        items = getattr(self, "_pending_items", None)
        if isinstance(items, dict) and not items and not self._pending_open:
            return
        try:
            from core.frps_admin import get_frps_client
            frps = get_frps_client()
        except Exception:
            frps = None
        # _bg_busy 时 request_refresh 会立即把旧 _state 发出来当回执：若真实完成轮数还没变，说明在跑的 job 还没结束，继续等
        if frps is not None and self._pending_items:
            round_now = getattr(frps, "completed_round", None)
            if (round_now is not None
                    and self._preflight_round_before is not None
                    and round_now == self._preflight_round_before
                    and getattr(frps, "_awaiting_list", getattr(frps, "_bg_busy", False))):
                self.log_message.emit(
                    "[远程会话] 预检忽略后台忙期空回执，继续等待在跑感知结果")
                return
        self._disconnect_preflight_signal()

        if isinstance(items, dict) and items:
            batch = list(items.values())
            items.clear()
            self._pending_open = None
        elif self._pending_open:
            batch = [self._pending_open]
            self._pending_open = None
        else:
            return

        # 每条挂起请求用自己的 notifier 与 snk 独立判断：一台离线不影响另一台放行
        for kind, snk, table_id, source, notifier in batch:
            blocked = state == "offline"
            if state == "ok" and frps is not None:
                try:
                    if frps.online(snk) == "offline":
                        blocked = True
                except Exception:
                    pass
            if blocked:
                self._notify("设备未在线",
                             f"{snk} 在 frps 上状态为 offline（设备断电/断网/现场 "
                             f"frpc 掉线），已跳过打洞等待。可稍后重试，或到"
                             f"球桌管理页核对现场状态。", error=True,
                             notifier=notifier,
                             key=_session_bar_key(kind, snk, notifier))
                self.log_message.emit(f"[远程会话] 预检拦截: {snk} frps offline，未发起打洞")
                continue
            self._open_after_preflight(kind, snk, table_id, source, notifier)

    def _open_after_preflight(self, kind: str, snk: str, table_id: str,
                              source: str, notifier=None, _port_retry: bool = False):
        """预检放行后续接：ensure visitor→ 轮询端口就绪→ 开面板；端口超时会自动重试一次并给诊断原因。"""
        bar_key = _session_bar_key(kind, snk, notifier)

        def _on_deadline(port):
            """端口未监听超时：首轮自动再修一次隧道，二轮仍不通给具体诊断不再盲目开死面板。"""
            if self._shutting_down:
                return
            if not _port_retry:
                self.log_message.emit(
                    f"[远程会话] {snk} 本地端口 {port} 等待监听超时，自动重试一次隧道应用")
                self._open_after_preflight(
                    kind, snk, table_id, source, notifier, _port_retry=True)
                return
            self.log_message.emit(
                f"[远程会话] {snk} 重试后端口 {port} 仍未监听，正在检查 frpc 状态")

            def _diag():
                # 后台查本机 admin 健康口判断是进程死了还是端口没绑上
                code, _ = self._request_admin_api("/healthz")
                return self.is_running(), code

            def _show_diag(res):
                proc_alive, admin_code = res
                if not proc_alive:
                    reason = "frpc 进程未能保持运行（可能启动后退出或端口冲突）"
                elif admin_code != 200:
                    reason = "frpc 进程在运行但管理通道无响应，可能正卡在重启中"
                else:
                    reason = f"frpc 运行正常但该 visitor 未监听本地端口 {port}（可能端口被其它程序占用或配置未生效）"
                self.log_message.emit(f"[远程会话] 打开失败诊断 {snk}: {reason}")
                self._notify("隧道未就绪",
                             f"{snk} 连接未建立：{reason}。可到「隧道配置」页查看 frpc 运行日志。",
                             error=True, notifier=notifier, key=bar_key)

            self._run_bg(_diag, on_done=_show_diag)

        def _ready(port: int, _cold_start: bool):
            msg = f"{table_id or snk} → {snk}（本地端口 {port}）"
            if kind == "sftp" and table_id:
                videos_dir = str(_load_settings().get("videos_dir") or "").strip()
                if videos_dir and os.path.isdir(videos_dir):
                    msg += f"，本地目录 videos{os.sep}{table_id}"
            self._notify("正在建立远程连接", msg, notifier=notifier, key=bar_key)
            # 等待本地监听期间可能已切换端口、断开或删除目标。
            record = self._visitors.get(snk)

            def current():
                return (self._visitors.get(snk) is record and
                        (record is None or (not record.get("disabled") and record["bindPort"] == port)))

            self.wait_ports_ready(
                [port],
                lambda: current() and self.prepare_tunnel(
                    snk, port, kind, lambda: self._do_open(kind, snk, table_id, port, notifier), notifier),
                on_deadline=lambda: current() and _on_deadline(port))

        self.ensure_visitor_async(
            snk, table_id=table_id, source=source,
            on_ready=_ready,
            on_error=lambda e: self._notify("远程准备失败", str(e),
                                            error=True, notifier=notifier, key=bar_key))

    def open_direct_session(self, kind: str, host: str, port: int,
                            name: str = "", notifier=None,
                            username: str = None, password: str = None):
        """TCP 直连会话：对任意 host:port 打开 SSH/SFTP 面板。"""
        if kind in ("ssh", "sftp") and not PARAMIKO_AVAILABLE:
            self._notify("无法远程", "paramiko 未安装，无法建立 SSH/SFTP 会话",
                         error=True, notifier=notifier)
            return
        host = str(host or "").strip()
        if not host:
            self._notify("无法连接", "主机地址不能为空", error=True,
                         notifier=notifier)
            return
        try:
            port = int(port)
            if not 1 <= port <= 65535:
                raise ValueError
        except (TypeError, ValueError):
            self._notify("无法连接", f"端口非法: {port}", error=True,
                         notifier=notifier)
            return
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        title = str(name or "").strip() or f"{host}:{port}"
        self._notify("正在建立连接", f"{title} → {host}:{port}",
                     notifier=notifier)
        self.log_message.emit(f"[远程会话] TCP 直连: {title} ({host}:{port}, {kind})")
        self._do_open(kind, title, "", port, notifier=notifier, host=host,
                      username=username, password=password)

    def _build_session_panel(self, kind: str, host, port, username, password, *,
                             server_name="", start_dir="", direct=False,
                             default_remote_path=None, default_local_path=None):
        """经注入的 UI 工厂构造面板并接好双向跳转，不直接托管进标签页。双向跳转只在这一处接线，从 RemoteHub、球桌管理、TCP 直连、远程页按钮或会话恢复进来的面板都天然具备完整的互跳能力；面板无对应信号时静默跳过。"""
        ui = self._require_session_ui()
        if kind == "ssh":
            panel = ui.create_ssh_panel(
                host, port, username, password,
                log_callback=self.log_message.emit,
                server_name=server_name,
                start_dir=start_dir,
            )
        elif kind == "sftp":
            panel = ui.create_sftp_panel(
                host, port, username, password,
                server_name=server_name,
                log_callback=self.log_message.emit,
                default_remote_path=default_remote_path,
                default_local_path=default_local_path,
            )
        else:  # rdp 保持原有 else 分支口径
            panel = ui.create_rdp_panel(
                host, port, username, password,
                server_name=server_name,
                log_callback=self.log_message.emit,
            )

        # 直连也能使用回环地址，终端与文件面板互跳时保留连接来源。
        panel._frp_direct = direct
        target = (host, port, username, password, server_name, direct)
        if kind == "sftp":
            sig = getattr(panel, 'open_terminal_here', None)
            if sig is not None and hasattr(sig, 'connect'):
                sig.connect(lambda path, _t=target: self._open_terminal_from_sftp(_t, path))
        elif kind == "ssh":
            sig = getattr(panel, 'open_sftp_here', None)
            if sig is not None and hasattr(sig, 'connect'):
                sig.connect(lambda path, _t=target: self._open_sftp_from_terminal(_t, path))
        return panel

    def open_panel_session(self, kind: str, host, port, username=None, password=None, *,
                           server_name="", start_dir="", default_remote_path=None,
                           default_local_path=None, notifier=None, direct=False):
        """按指定目标打开面板，保留直连来源供会话恢复与互跳使用。"""
        settings = _load_settings()
        if username is None:
            username = settings.get("ssh_user", "")
        if password is None:
            password = settings.get("ssh_pass", "")
        try:
            panel = self._build_session_panel(
                kind, host, port, username, password,
                server_name=server_name, start_dir=start_dir, direct=direct,
                default_remote_path=default_remote_path,
                default_local_path=default_local_path)
        except Exception as e:
            self._notify("打开会话失败", str(e), error=True, notifier=notifier)
            return None
        self.ensure_session_window().add_session(panel, icon=self._session_icon(kind))
        return panel

    def _do_open(self, kind: str, snk: str, table_id: str, port: int,
                 notifier=None, host: str | None = None,
                 username: str = None, password: str = None):
        """隧道就绪后实际打开会话面板。凭据：显式传入优先，未传则取 settings ssh_user/ssh_pass。"""
        settings = _load_settings()
        if username is None:
            username = settings.get("ssh_user", "")
        if password is None:
            password = settings.get("ssh_pass", "")
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        direct = host is not None
        host = str(host or "").strip() or "127.0.0.1"
        title_snk = f"{table_id}（{snk}）" if table_id else snk
        default_remote_path = (settings.get("sftp_default_remote_path") or None
                               if kind == "sftp" else None)
        local_dir = (resolve_sftp_local_dir(title_snk, settings.get("videos_dir"))
                     if kind == "sftp" else None)
        try:
            panel = self._build_session_panel(
                kind, host, port, username, password,
                server_name=title_snk, direct=direct,
                default_remote_path=default_remote_path,
                default_local_path=local_dir)
        except Exception as e:
            self._notify("打开会话失败", str(e), error=True, notifier=notifier)
            return
        self.ensure_session_window().add_session(panel, icon=self._session_icon(kind))

    def _open_terminal_from_sftp(self, target, start_dir=''):
        """SFTP「终端」按钮的接收侧：同目标开 SSH 终端标签。"""
        host, port, username, password, server_name = target[:5]
        direct = len(target) > 5 and target[5]
        try:
            panel = self._build_session_panel(
                "ssh", host, port, username, password,
                server_name=server_name, start_dir=start_dir, direct=direct)
        except Exception as e:
            self._notify("打开终端失败", str(e), error=True)
            return
        # 这一段连着处理结果通知和业务方法调用，前后顺序接起来看更清楚
        self.log_message.emit(
            f"[远程会话] 在终端中打开目录 {start_dir or '~'}"
            f"（{server_name or f'{host}:{port}'}）")
        self.ensure_session_window().add_session(
            panel, icon=self._session_icon("ssh"))

    def _open_sftp_from_terminal(self, target, start_dir=''):
        """终端「在 SFTP 中打开」按钮的接收侧：同目标开定位到该目录的 SFTP 标签。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        host, port, username, password, server_name = target[:5]
        direct = len(target) > 5 and target[5]
        settings = _load_settings()
        default_path = start_dir or settings.get("sftp_default_remote_path") or None
        local_dir = resolve_sftp_local_dir(server_name, settings.get("videos_dir"))
        try:
            panel = self._build_session_panel(
                "sftp", host, port, username, password,
                server_name=server_name, default_remote_path=default_path, direct=direct,
                default_local_path=local_dir)
        except Exception as e:
            self._notify("打开 SFTP 失败", str(e), error=True)
            return
        # 把结果通知和业务方法调用放在一起做，处理完的结果直接给后面用
        self.log_message.emit(
            f"[远程会话] 在 SFTP 中打开目录 {start_dir or '默认'}"
            f"（{server_name or f'{host}:{port}'}）")
        self.ensure_session_window().add_session(
            panel, icon=self._session_icon("sftp"))

    @staticmethod
    def _session_icon(kind):
        """会话标签图标。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from qfluentwidgets import FluentIcon
            if kind == "ssh":
                return FluentIcon.COMMAND_PROMPT.qicon()
            if kind == "sftp":
                return FluentIcon.FOLDER.qicon()
            if kind == "rdp":
                return FluentIcon.VIDEO.qicon()
        except Exception:
            pass
        return None

    # 会话联动

    def _live_session_window(self):
        """获取仍存活且未处于关闭流程的全局会话窗口。"""
        win = self._session_window
        if win is None:
            return None
        if getattr(win, '_closing', False):
            self._session_window = None
            return None
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            win.isVisible()  # 探测 C++ 对象是否已销毁
            return win
        except RuntimeError:
            self._session_window = None
            return None

    def sessions_on_port(self, port) -> list:
        """指定本地端口上已打开的全部会话面板。"""
        win = self._live_session_window()
        if win is None:
            return []
        try:
            port = int(port)
        except (TypeError, ValueError):
            return []
        panels = []
        for p in list(getattr(win, "_panels", [])):
            try:
                if (getattr(p, "_frp_direct", False) is not True
                        and getattr(p, "_host", "") in ("127.0.0.1", "localhost", "::1")
                        and int(getattr(p, "_port", 0) or 0) == port):
                    panels.append(p)
            except (TypeError, ValueError):
                continue
        return panels

    def is_busy_on_port(self, port) -> bool:
        """指定端口上的会话是否有任务进行中。"""
        for p in self.sessions_on_port(port):
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            state = None
            fn = getattr(p, 'busy_state', None)
            if callable(fn):
                try:
                    state = fn()
                except Exception:
                    state = None
            if isinstance(state, tuple) and state and state[0]:
                return True
            # 兜底：无 busy_state 契约的面板/替身，退回传输 worker 判定
            if type(p).__name__ == "SFTPPanel":
                for info in getattr(p, "_transfer_workers", {}).values():
                    state = info.get("state") if isinstance(info, dict) else None
                    # 起状态机判定
                    if state in ("running", "paused", "queued"):
                        return True
                    worker = info.get("worker") if isinstance(info, dict) else None
                    if worker is not None and worker.isRunning():
                        return True
        return False

    def is_transferring_on_port(self, port) -> bool:
        """向后兼容别名：旧调用口径。"""
        return self.is_busy_on_port(port)

    def close_sessions_on_port(self, port, reason: str = "") -> int:
        """优雅关闭指定本地端口上的全部会话面板，返回关闭数量。隧道断开前调用，避免端口失效后会话窗口假死。"""
        panels = self.sessions_on_port(port)
        if not panels:
            return 0
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        win = self._live_session_window()
        closed = 0
        kinds = []
        for p in panels:
            kinds.append(type(p).__name__.replace("Panel", ""))
            # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
            try:
                # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
                win.remove_session(p)
                closed += 1
            except (RuntimeError, OSError):
                pass
        if closed:
            self.log_message.emit(
                f"[远程会话] 隧道 {reason or port} 已断开，"
                f"同步关闭 {closed} 个相关会话（{' / '.join(kinds)}）")
        return closed

    def close_tunnel_sessions(self, reason: str = "") -> int:
        """停止 frpc 时只关闭注册端口上的隧道会话。"""
        return sum(self.close_sessions_on_port(port, reason) for port in self.used_ports())

    def close_all_sessions(self, reason: str = "") -> int:
        """关闭全局会话窗口中的全部会话面板，返回关闭数量。"""
        win = self._live_session_window()
        if win is None:
            return 0
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        panels = list(getattr(win, "_panels", []))
        closed = 0
        for p in panels:
            # 这几步读写本地文件，包一层 try 防止磁盘或权限报错中断流程
            try:
                # 先把业务方法调用准备好，再接着处理数值累计，几步连着做完
                win.remove_session(p)
                closed += 1
            except (RuntimeError, OSError):
                pass
        if closed:
            self.log_message.emit(
                f"[远程会话] {reason or '全部隧道'}已断开，同步关闭 {closed} 个相关会话")
        return closed

    # 全局会话窗口

    def _on_session_window_destroyed(self, *args):
        self._session_window = None

    def ensure_session_window(self):
        """获取或创建全局唯一的远程会话标签容器窗口。存活复用直接走 _live_session_window()，不再重复写一份 isVisible 探活。"""
        win = self._live_session_window()
        if win is None:
            # 把中间变量计算和信号回调放在一起做，处理完的结果直接给后面用
            win = self._require_session_ui().create_session_window()
            win.destroyed.connect(self._on_session_window_destroyed)
            if hasattr(win, "sessions_changed"):
                win.sessions_changed.connect(self._sync_quality)
            self._session_window = win
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        win.show()
        win.raise_()
        win.activateWindow()
        return win

    # 生命周期

    def shutdown(self):
        """停止 frpc、作废延迟回调并关闭全局会话窗口。"""
        self._shutting_down = True
        self._recover_watch += 1
        self.stop_frpc()
        win = self._session_window
        self._session_window = None
        if win is not None:
            try:
                win.close()
            except (RuntimeError, OSError):
                pass

    # 提示

    def _notify(self, title: str, msg: str, error: bool = False,
                notifier=None, key=None):
        """InfoBar 提示；同 key 的多次状态更新复用同一条，不再堆叠。带 key 的进度提示给足 15s：首次 duration 决定自动关闭时间，后续就地更新不会重置定时器，太短会让用户在等待期看不到任何提示。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            parent = notifier
            if parent is None:
                from PySide6.QtWidgets import QApplication
                parent = QApplication.activeWindow()
            if error:
                show_info_bar(msg, "error", title=title, parent=parent,
                              duration=4000, key=key)
            else:
                show_info_bar(msg, "info", title=title, parent=parent,
                              duration=15000 if key else 2000, key=key)
        except Exception:
            pass


# 单例

_session_manager: RemoteSessionManager | None = None


def get_session_manager() -> RemoteSessionManager:
    """获取统一远程会话中心单例。"""
    global _session_manager
    if _session_manager is None:
        from core.frps_admin import get_frps_client
        from core.visitor_probe import get_prober
        _session_manager = RemoteSessionManager()
        prober = get_prober()
        _session_manager._bind_quality(get_frps_client(), prober)
        prober.start()
    return _session_manager


# 兼容层

class FrpRemoteBridge(QObject):
    """兼容薄包装：全部委托 RemoteSessionManager。历史上每个面板各自持有 FrpRemoteBridge 并自管 frpc 进程，导致同一设备从不同入口连接会各建隧道、重复占用本地端口；现统一由 manager 管理。"""

    def __init__(self, owner_window):
        # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
        super().__init__(owner_window)
        self._owner = owner_window

    def open_session(self, kind: str, snk: str, table_id: str, notifier=None):
        get_session_manager().open_session(kind, snk, table_id,
                                           notifier=notifier or self._owner)

    def shutdown(self):
        """兼容保留：frpc 生命周期现由主窗口 closeEvent 统一关闭 manager，单个面板关闭不再 shutdown，避免误杀其他入口仍在使用的隧道。"""
        pass
