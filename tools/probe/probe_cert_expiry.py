# -*- coding: utf-8 -*-
"""生产域名 HTTPS 证书到期只读巡检（无需登录服务器，任何能上公网的机器可跑）。

用法：
    python tools/probe/probe_cert_expiry.py             # 默认球房相关四域名
    python tools/probe/probe_cert_expiry.py a.com b.com # 自定义域名

判定：EXPIRED=已过期 / WARNING=剩余不足 14 天 / MISMATCH=证书域名不匹配 /
OK=正常；退出码 0=全部 OK，1=存在异常（可挂定时任务）。
背景：2026-12-21 wechat2-billiard 证书过期致小程序扫码失败，服务器不在
我方手上——本脚本用于随时取证，以及对方换证后复核是否恢复。
"""
import datetime
import socket
import ssl
import sys

from cryptography import x509

DEFAULT_DOMAINS = (
    "wechat2-billiard.newbv.cn",   # 小程序后端（2026-12-21 过期事故主角）
    "miniapp-billiard.newbv.cn",
    "admin-billiard.newbv.cn",
    "xqzg.newbv.cn",
)
WARN_DAYS = 14
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))


def _name_match(host: str, name: str) -> bool:
    """通配符只认最左一层：*.a.com 匹配 b.a.com，不匹配 a.com 或 b.c.a.com"""
    if name.startswith("*."):
        suffix = name[1:]
        return host.endswith(suffix) and "." not in host[:-len(suffix)]
    return host == name


def check(host: str, port: int = 443, timeout: float = 15.0) -> dict:
    """取回证书并解析。刻意跳过校验：过期/不匹配的证书也要能读出来取证。"""
    ctx = ssl._create_unverified_context()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            der = tls.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)
    try:
        sans = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        sans = []
    nb = cert.not_valid_before_utc.astimezone(TZ_CN)
    na = cert.not_valid_after_utc.astimezone(TZ_CN)
    days = (na - datetime.datetime.now(TZ_CN)).total_seconds() / 86400
    issues = []
    if days < 0:
        issues.append("EXPIRED")
    elif days < WARN_DAYS:
        issues.append("WARNING")
    if not any(_name_match(host, n) for n in (sans or [cert.subject.rfc4514_string()])):
        issues.append("MISMATCH")
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "serial": format(cert.serial_number, "X"),
        "not_before": nb.strftime("%Y-%m-%d %H:%M:%S"),
        "not_after": na.strftime("%Y-%m-%d %H:%M:%S"),
        "days": days,
        "status": "+".join(issues) if issues else "OK",
    }


def main() -> int:
    # Windows 控制台默认 GBK，中文输出先转 utf-8 防乱码
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    hosts = sys.argv[1:] or list(DEFAULT_DOMAINS)
    bad = 0
    for host in hosts:
        print(f"\n=== {host} ===")
        try:
            info = check(host)
        except Exception as e:
            print(f"  连接/解析失败: {type(e).__name__}: {e}")
            bad += 1
            continue
        print(f"  证书主体 : {info['subject']}")
        print(f"  颁发者   : {info['issuer']}")
        print(f"  有效期   : {info['not_before']} ~ {info['not_after']}（北京时间）")
        print(f"  剩余     : {info['days']:.2f} 天  →  {info['status']}")
        print(f"  序列号   : {info['serial']}")
        if info["status"] != "OK":
            bad += 1
    print(f"\n汇总: {len(hosts)} 个域名，{bad} 个异常")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())