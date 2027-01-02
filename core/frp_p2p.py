"""管理 AutoWork 本地的 STUN 诊断和 XTCP 打洞统计。"""
from __future__ import annotations

import errno
import ipaddress
import math
import re
import socket
import time
from collections import deque
from dataclasses import dataclass


def port_bound(port: int) -> bool:
    """检查回环端口是否已被绑定，避免空连接触发访客打洞。"""
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", int(port)))
    except OSError as exc:
        return exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048
    return False


def stun_endpoint(value: str) -> str:
    """校验 STUN 主机和端口，留空时由 frpc 使用自身默认值。"""
    value = str(value or "").strip()
    if not value:
        return ""
    host, _, port = value.rpartition(":")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError("STUN 端口范围为 1 至 65535")
    if host.startswith("[") and host.endswith("]"):
        try:
            host = f"[{ipaddress.IPv6Address(host[1:-1])}]"
        except ValueError:
            raise ValueError("STUN IPv6 地址无效") from None
    elif not host or len(host) > 253 or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in host.split(".")):
        raise ValueError("STUN 地址应为主机名或 IP 加端口")
    elif re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError("STUN IPv4 地址无效") from None
    return f"{host}:{int(port)}"


def stun_result(output: str) -> tuple[bool, str]:
    """frpc discover 失败也可能正常退出，只提取诊断字段，不回显网络地址。"""
    fields = {}
    for line in output.splitlines():
        key, _, value = line.partition(":")
        if key in ("Your NAT type is", "Behavior is") and re.fullmatch(
                r"[A-Za-z0-9 _/-]{1,80}", value.strip()):
            fields[key] = value.strip()
    if "Your NAT type is" in fields:
        detail = "，".join(fields.values())
        return True, f"本机 STUN 可用，NAT 类型 {detail}"
    if "timeout" in output.lower():
        return False, "STUN 响应超时，请检查本机 UDP 网络或更换地址"
    if "not get enough addresses" in output.lower():
        return False, "STUN 返回的映射地址不足，无法判断 NAT 类型"
    return False, "STUN 探测失败，请检查地址和本机网络"


# 只认访客的打洞终态。打开数据流超时、SSH 失败和复用已有会话都不算新一次打洞。
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_RESULT = re.compile(
    r"\[([^\[\]\r\n]+)\]\s+(establishing nat hole connection successful\b"
    r"|make hole error:|nathole (?:precheck|prepare|exchange info) error:)", re.I)


@dataclass
class _Opening:
    started: float
    attempts: int = 0
    elapsed: float | None = None


class PunchHistory:
    """按 frpc 的实际事件统计打洞，按用户请求汇总首次和重试后结果。"""

    def __init__(self):
        self._events = deque(maxlen=500)
        self._completed = deque(maxlen=500)
        self._pending = {}
        self._partial = {}

    def begin(self, name):
        self._pending[name] = _Opening(time.monotonic())

    def finish(self, name):
        item = self._pending.pop(name, None)
        if item and item.attempts:
            self._completed.append((name, item))

    def reset_process(self):
        self._pending.clear()
        self._partial.clear()

    def cancel(self, name):
        self._pending.pop(name, None)

    def feed(self, channel, data: bytes, names) -> bool:
        """按流拼接 QProcess 可能截断的行，丢弃旧进程或无关访客的消息。"""
        lines = (self._partial.get(channel, b"") + data).split(b"\n")
        self._partial[channel] = lines.pop()[-8192:]
        changed = False
        for raw in lines:
            line = _ANSI.sub("", raw.decode("utf-8", errors="replace"))
            if "xtcp.go:" not in line:
                continue
            match = _RESULT.search(line)
            if not match or match[1] not in names:
                continue
            name = match[1]
            success = match[2].lower().startswith("establishing")
            self._events.append((name, success))
            changed = True
            item = self._pending.get(name)
            if item and item.elapsed is None:
                item.attempts += 1
                if success:
                    item.elapsed = (time.monotonic() - item.started) * 1000
        return changed

    def stats(self, name=None):
        attempts = [ok for sn, ok in self._events if name is None or sn == name]
        opened = [item for sn, item in self._completed if name is None or sn == name]
        times = sorted(item.elapsed for item in opened if item.elapsed is not None)
        return {
            "attempts": len(attempts), "success": sum(attempts),
            "requests": len(opened), "connected": len(times),
            "first": sum(it.attempts == 1 and it.elapsed is not None for it in opened),
            "avg_ms": sum(times) / len(times) if times else None,
            "p95_ms": times[math.ceil(.95 * len(times)) - 1] if times else None,
        }
