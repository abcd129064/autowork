# -*- coding: utf-8 -*-
"""SSH/SFTP 连接统一文件日志 + Qt 消息处理器。不复用标准 logging：连接问题要能单独打开一个文件看完整时间线，混进业务日志里就没法快速定责。"""

import os
import threading
import traceback
from datetime import datetime

from . import app_paths
from .log_setup import ARCHIVE_COUNT, redact_log_text

LOG_NAME = 'autowork_conn.log'


class ConnLogger:
    """SSH/SFTP 连接统一文件日志：每条日志立即 flush 落盘，即使进程崩溃也不丢失关键信息。安全：禁止记录密码等敏感信息。"""
    _MAX_BYTES = 2 * 1024 * 1024  # 单文件超过 2MB 时轮转
    _MAX_ARCHIVES = ARCHIVE_COUNT

    def __init__(self):
        # 首次真正写日志时再开文件：import core 阶段就建目录占句柄，会让测试 monkeypatch get_app_dir 失效并往真实目录写日志
        self._lock = threading.Lock()
        self._file = None
        self._path = ''

    def _ensure_open_locked(self):
        """惰性打开当前 app_dir 对应的日志文件；路径变更或打不开后换目录时自动重开。返回是否可用。"""
        target = os.path.join(app_paths.get_app_dir(), 'logs', LOG_NAME)
        if self._file is not None and self._path == target:
            return True
        if self._path != target:
            try:
                if self._file is not None:
                    self._file.close()
            except Exception:
                pass
            self._file = None
            self._path = ''
        # 目录可能只在启动或轮转时临时被占用，下条记录仍需尝试打开。
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            self._file = open(target, 'a', encoding='utf-8', errors='backslashreplace')
            self._path = target
            return True
        except Exception:
            self._file = None
            return False

    def _rotate(self):
        """归档轮转：当前文件改名为 .1，已有归档依次后移，超出 _MAX_ARCHIVES 的最老归档删除。任何一步失败都不抛异常。"""
        try:
            # 先放掉旧句柄：Windows 下文件仍被占用时 os.replace 会直接失败
            self._file.close()
        except Exception:
            pass
        # 置空后再改名：即使后面整段失败，_write 也会短路，而不是写已关闭的句柄
        self._file = None
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            oldest = f'{self._path}.{self._MAX_ARCHIVES}'
            if os.path.exists(oldest):
                # 必须先删最老的归档，否则后面的 os.replace 会撞上已存在的 .3
                os.remove(oldest)
            # 从最老往最新倒着改名，正着改会让 .1 先覆盖 .2 再被 .2 覆盖
            for i in range(self._MAX_ARCHIVES - 1, 0, -1):
                src = f'{self._path}.{i}'
                if os.path.exists(src):
                    os.replace(src, f'{self._path}.{i + 1}')
            if os.path.exists(self._path):
                os.replace(self._path, f'{self._path}.1')
        except Exception:
            pass
        try:
            self._file = open(self._path, 'a', encoding='utf-8', errors='backslashreplace')
        except Exception:
            self._file = None

    def _write(self, level, op, msg, host=None, port=None, user=None,
               error_type=None, detail=None):
        """写一条日志，返回是否实际落盘，供调用方决定是否走备用日志路径。"""
        with self._lock:
            try:
                if not self._ensure_open_locked():
                    return False
                if self._file.tell() > self._MAX_BYTES:
                    self._rotate()
                    if self._file is None:
                        return False
                ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
                target = ''
                if host:
                    target = f' {host}:{port}'
                    if user:
                        target += f' user={user}'
                etype = f' | {error_type}' if error_type else ''
                line = f'{ts} | {level} | [{op}]{target}{etype} | {msg}'
                if detail:
                    line += '\n' + '\n'.join(f'    {dl}' for dl in str(detail).rstrip().splitlines())
                self._file.write(redact_log_text(line) + '\n')
                self._file.flush()
                return True
            except Exception:
                # 磁盘或句柄恢复后让下一次写入重新打开文件。
                handle, self._file = self._file, None
                if handle is not None:
                    try:
                        handle.close()
                    except Exception:
                        pass
                return False

    def info(self, op, msg, **kw):
        """记录 INFO 级日志。"""
        self._write('INFO', op, msg, **kw)

    def error(self, op, msg, **kw):
        """记录 ERROR 级日志。"""
        self._write('ERROR', op, msg, **kw)

    def exception(self, op, msg, exc=None, **kw):
        """记录异常详情，用于严重错误落盘。"""
        # exc 允许为空：调用方常常只有消息没有异常对象，此时仍要落一条 ERROR
        detail = None
        if isinstance(exc, BaseException):
            detail = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        elif exc is not None:
            detail = str(exc)
        self._write('ERROR', op, msg,
                    error_type=type(exc).__name__ if exc else 'Exception',
                    detail=detail, **kw)


# 模块级单例导入即创建：各模块直接 from ... import conn_logger，不必自己管生命周期
conn_logger = ConnLogger()


def qt_message_handler(msg_type, context, message):
    """Qt 消息处理器：将 Qt 内部 warning/critical/fatal 消息落盘。qFatal 在调用 abort()之前会先调用本处理器，因此崩溃的真正原因能被记录下来，用于事后定位。本处理器自身绝不能抛异常。"""
    try:
        from PySide6.QtCore import QtMsgType
        # Qt 把枚举按 C++ 侧的值传进来，直接与成员比较最稳；顺便映射出可读级别名
        _levels = {
            QtMsgType.QtDebugMsg: 'DEBUG',
            QtMsgType.QtInfoMsg: 'INFO',
            QtMsgType.QtWarningMsg: 'WARN',
            QtMsgType.QtCriticalMsg: 'CRITICAL',
            QtMsgType.QtFatalMsg: 'FATAL',
        }
        level = _levels.get(msg_type, 'UNKNOWN')
        # 仅落盘 warning 及以上级别，避免 debug 信息淹没日志
        if msg_type in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
            # context 在个别 Qt 版本里可能是 None 或不是完整对象，取属性必须防护
            loc = ''
            try:
                if context is not None and getattr(context, 'file', None):
                    loc = f' ({context.file}:{context.line})'
            except Exception:
                loc = ''
            # 走底层 _write 而不调 info/error：本处理器运行在崩溃路径上，少一层调用少一个风险点
            conn_logger._write('QT-' + level, 'QT', f'{message}{loc}')
    # 整体包在 try 里：qFatal 之后进程马上就要 abort，此时再抛异常只会掩盖真正的错误
    except Exception:
        pass
