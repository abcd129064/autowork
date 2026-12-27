# -*- coding: utf-8 -*-
"""windows 包：独立对话框窗口。"""

# 属性名 → 所属模块
_LAZY_EXPORTS = {
    "SFTPWindow": ".remote_session.sftp_window",
    "SSHTerminalWindow": ".remote_session.ssh_terminal",
    "RDPWindow": ".remote_session.rdp_window",
}


def __getattr__(name):
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module
    value = getattr(import_module(target, __name__), name)
    globals()[name] = value          # 缓存，后续访问走普通属性查找
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
