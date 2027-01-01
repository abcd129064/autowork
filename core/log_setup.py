# -*- coding: utf-8 -*-
"""标准 logging 文件落地配置：补齐根 logger 无 Handler 时 INFO 全丢、WARNING 只进 stderr 的缺口。"""
import logging
from logging.handlers import RotatingFileHandler
import os
import re

from core import app_paths

_HANDLER_TAG = "_autowork_file_handler"
APP_LOG_NAME = "autowork.log"
ARCHIVE_COUNT = 3

# 连接串、认证头、配置字典都可能出现在异常消息和回溯里。
_URL_PASSWORD = re.compile(r"(://[^\s:/@]+:)[^/\s]+@")
_AUTH_HEADER = re.compile(r"""(?i)(\b(?:authorization|cookie|set-cookie)['"]?[ \t]*[:=][ \t]*)[^\r\n]+""")
_SECRET = re.compile(
    r"""(?i)(\b(?:[\w.-]{1,64}[_\-.])?(?:password|passwd|pwd|pass|token|secret(?:_?key)?|api_?key|密码|密钥)"""
    r"""['"]?[ \t]*[:=：][ \t]*)(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s,;&|}]+)""")


def redact_log_text(text: str) -> str:
    """写入日志和读取旧日志时隐藏常见凭据。"""
    if "://" in text:
        text = _URL_PASSWORD.sub(r"\1***@", text)
    return _SECRET.sub(r"\1***", _AUTH_HEADER.sub(r"\1***", text))


class _DiagnosticFormatter(logging.Formatter):
    def format(self, record):
        return redact_log_text(super().format(record))


def setup_logging(app_dir: str | None = None, level: int = logging.INFO) -> str:
    """把根 logger 接到 logs/autowork.log 轮转文件，返回日志文件路径；重复调用幂等。"""
    base = app_dir if app_dir is not None else app_paths.get_app_dir()
    path = os.path.abspath(os.path.join(base, "logs", APP_LOG_NAME))
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, _HANDLER_TAG, False):
            if getattr(h, "baseFilename", None) == path:
                root.setLevel(min(root.level, level) if root.level else level)
                return path
            root.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=ARCHIVE_COUNT,
                                  encoding="utf-8", errors="backslashreplace")
    handler.setFormatter(_DiagnosticFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    setattr(handler, _HANDLER_TAG, True)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    return path
