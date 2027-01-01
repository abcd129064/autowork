"""记录 Python 异常，并在下次启动时找回未正常结束的运行记录。"""

import atexit
import faulthandler
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import app_paths
from .conn_logger import conn_logger


def _report(op, message, typ, value, tb):
    try:
        detail = ''.join(traceback.format_exception(typ, value, tb))
        conn_logger._write('FATAL' if op != 'UNRAISABLE' else 'ERROR', op, message,
                           error_type=typ.__name__, detail=detail)
    except Exception:
        pass


def _main_error(typ, value, tb):
    _report('MAIN', '主线程未捕获异常', typ, value, tb)
    sys.__excepthook__(typ, value, tb)


def _thread_error(args):
    if args.exc_type is not SystemExit:
        name = args.thread.name if args.thread else '?'
        _report('THREAD', f'线程 {name} 未捕获异常',
                args.exc_type, args.exc_value, args.exc_traceback)
    threading.__excepthook__(args)


def _unraisable_error(args):
    _report('UNRAISABLE', args.err_msg or '清理或回调时发生异常',
            args.exc_type, args.exc_value, args.exc_traceback)
    sys.__unraisablehook__(args)


def _lock(handle):
    """进程退出后系统自动释放锁，多开时跳过仍在运行的实例。"""
    handle.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _recover(directory):
    for path in directory.glob('autowork_run_*.pending'):
        suffix = path.stem.removeprefix('autowork_run_')
        if path.is_symlink() or len(suffix) != 32 or any(c not in '0123456789abcdef' for c in suffix):
            continue
        try:
            with path.open('r+b') as handle:
                _lock(handle)
                header = handle.readline(256).decode('utf-8', 'replace').strip()
                if header:
                    # 强制结束可能没有任何堆栈。时间戳只能代表发现时间。
                    stack = handle.read(512 * 1024).decode('utf-8', 'replace').strip()
                    if not conn_logger._write(
                            'FATAL', 'APP', f'检测到上次运行异常退出，{header}',
                            error_type='AbnormalExit',
                            detail=stack or '未获取到调用栈，退出时间和原因未知'):
                        continue
                    handle.truncate(0)
            path.unlink(missing_ok=True)
        except OSError:
            continue


_run_file = None
_owns_fault_handler = False


def finish_run():
    """正常退出和更新程序接管时撤销本次运行标记。"""
    global _run_file, _owns_fault_handler
    handle = _run_file
    if handle is None:
        return
    _run_file = None
    if _owns_fault_handler:
        faulthandler.disable()
        _owns_fault_handler = False
    try:
        with handle:
            handle.truncate(0)
        Path(handle.name).unlink(missing_ok=True)
    except OSError:
        pass


def install_runtime_diagnostics():
    """在加载 Qt 前安装异常钩子，日志不可用时仍允许启动。"""
    global _run_file, _owns_fault_handler
    sys.excepthook = _main_error
    threading.excepthook = _thread_error
    sys.unraisablehook = _unraisable_error
    if _run_file is not None:
        return

    # 原生崩溃时无法再调用 Python 日志函数，提前把文件描述符交给 faulthandler。
    try:
        directory = Path(app_paths.get_app_dir()) / 'logs'
        directory.mkdir(exist_ok=True, parents=True)
        _recover(directory)
        path = directory / f'autowork_run_{uuid4().hex}.pending'
        handle = path.open('x+b', buffering=0)
        try:
            _lock(handle)
            header = f'启动于 {datetime.now():%Y-%m-%d %H:%M:%S}，PID {os.getpid()}\n'
            handle.write(header.encode('utf-8'))
        except OSError:
            handle.close()
            raise
        _run_file = handle
        atexit.register(finish_run)
        if not faulthandler.is_enabled():
            faulthandler.enable(file=handle, all_threads=True)
            _owns_fault_handler = True
    except (OSError, RuntimeError, ValueError) as exc:
        conn_logger.exception('APP', '启动异常退出诊断失败', exc)
