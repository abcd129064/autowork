# -*- coding: utf-8 -*-
"""标准 logging 文件落地配置：补齐根 logger 无 Handler 时 INFO 全丢、WARNING 只进 stderr 的缺口。"""
import logging
from logging.handlers import RotatingFileHandler
import os

from core import app_paths

_HANDLER_TAG = "_autowork_file_handler"


def setup_logging(app_dir: str | None = None, level: int = logging.INFO) -> str:
    """把根 logger 接到 logs/autowork.log 轮转文件，返回日志文件路径；重复调用幂等。"""
    base = app_dir if app_dir is not None else app_paths.get_app_dir()
    path = os.path.abspath(os.path.join(base, "logs", "autowork.log"))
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
    handler = RotatingFileHandler(path, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    setattr(handler, _HANDLER_TAG, True)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.captureWarnings(True)
    return path
