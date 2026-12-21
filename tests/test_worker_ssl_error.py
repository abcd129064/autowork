# -*- coding: utf-8 -*-
"""SSL 证书失败文案回归：证书过期不得误报「请检查网络」。

背景（2026-12-21）：旧 wechat2-billiard.newbv.cn 证书过期，SSLError 是
ConnectionError 子类，旧实现落进「网络连接失败，请检查网络」分支，
把排查方向带偏到本机网络。现 SSLError 单独先捕获，报证书真实原因。
球桌接口当日已迁至 xqzg.newbv.cn:15082（明文 HTTP），SSL 分支保留
作未来切回 HTTPS 的防御。
"""
import requests

from workers import table_worker as tw


def _capture(worker):
    """同步执行 run()（不起线程），收集 error 信号文案"""
    errs = []
    worker.error.connect(errs.append)
    worker.run()
    return errs


def test_table_fetch_ssl_expired_message(monkeypatch):
    """证书过期：报「证书已过期」+ 域名，不得出现「请检查网络」"""
    def boom(*a, **k):
        raise requests.exceptions.SSLError(
            "HTTPSConnectionPool(host='wechat2-billiard.newbv.cn', port=443): "
            "Max retries exceeded (Caused by SSLError(SSLCertVerificationError(1, "
            "'[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
            "certificate has expired (_ssl.c:1032)')))")
    monkeypatch.setattr(tw.requests, "get", boom)
    errs = _capture(tw.TableFetchWorker())
    assert len(errs) == 1
    assert "证书已过期" in errs[0] and "xqzg.newbv.cn:15082" in errs[0]
    assert "请检查网络" not in errs[0]


def test_table_fetch_plain_connection_error_keeps_network_hint(monkeypatch):
    """普通连接失败（非 SSL）仍走原网络提示，不被新分支误吞"""
    def boom(*a, **k):
        raise requests.exceptions.ConnectionError("Connection aborted")
    monkeypatch.setattr(tw.requests, "get", boom)
    errs = _capture(tw.TableFetchWorker())
    assert errs == ["网络连接失败，请检查网络"]


def test_ssl_error_msg_branches():
    """过期 / 其他校验失败 / 其余 SSL 错误三分支各有可辨识文案"""
    assert "证书已过期" in tw._ssl_error_msg(Exception("certificate has expired"), "h")
    assert "校验失败" in tw._ssl_error_msg(
        Exception("[SSL: CERTIFICATE_VERIFY_FAILED] self signed certificate"), "h")
    assert "SSL 连接失败" in tw._ssl_error_msg(Exception("handshake failure"), "h")


def test_login_test_ssl_expired_message(monkeypatch):
    """登录测试同口径：api1 证书过期报 xqzg 域名而非网络问题"""
    def boom(*a, **k):
        raise requests.exceptions.SSLError("certificate has expired")
    # api1 走 Session.post（不是模块级 requests.post），必须补丁到类方法
    monkeypatch.setattr(tw.requests.Session, "post", boom)
    w = tw.LoginTestWorker("api1", username="u", password="p")
    errs = _capture(w)
    assert len(errs) == 1
    assert "证书已过期" in errs[0] and "xqzg.newbv.cn" in errs[0]