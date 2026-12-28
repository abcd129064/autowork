# -*- coding: utf-8 -*-
"""core 包：基础工具模块，公开符号按需惰性加载。"""

import importlib

_LAZY_ATTRS = {
    "get_app_dir": ("core.app_paths", "get_app_dir"),
    "ConnLogger": ("core.conn_logger", "ConnLogger"),
    "conn_logger": ("core.conn_logger", "conn_logger"),
    "qt_message_handler": ("core.conn_logger", "qt_message_handler"),
    "classify_conn_error": ("core.utils", "classify_conn_error"),
    "natural_sort_key": ("core.utils", "natural_sort_key"),
    "safe_close_transport": ("core.utils", "safe_close_transport"),
    "close_ssh_client": ("core.utils", "close_ssh_client"),
    "RETRYABLE_KEYWORDS": ("core.utils", "RETRYABLE_KEYWORDS"),
    "RETRY_MAX": ("core.utils", "RETRY_MAX"),
    "RETRY_DELAY": ("core.utils", "RETRY_DELAY"),
}

__all__ = list(_LAZY_ATTRS)


def __getattr__(name):
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        value = getattr(importlib.import_module(target[0]), target[1])
    else:
        try:
            value = importlib.import_module(f"{__name__}.{name}")
        except ImportError as exc:
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    globals()[name] = value
    return value
