# -*- coding: utf-8 -*-
"""SSH 会话录像与命令行重组（纯 Python，零 Qt，可在后台线程独立工作）。

把原先跑在 GUI 线程里的三件事搬出事件循环：
1. ANSI 转义剥离（CSI/OSC/字符集设计符正则）；
2. 全屏应用下 \\r → \\n 的日志换行归一化；
3. 磁盘写入与 flush（后台线程按批合并 flush，空闲时单条即时落盘，崩溃前数据不丢）。

会话日志目录清理由写入线程在建文件前执行，避免开标签时 GUI 同步遍历几百个文件。
文件句柄只由写入线程打开与关闭，``close()`` 投递关闭哨兵后 join 等待其收尾，
不会跨线程竞争写同一个文件对象。
"""

from __future__ import annotations

import os
import queue
import re
import threading
from datetime import datetime

__all__ = ["ANSI_RE", "strip_ansi", "CommandLineTracker", "SessionLogRecorder"]

# 终止字节按 VT 规范取 0x40-0x7E 而非只看字母：否则漏 \x1b[1P 这类序列；
# 字符集设计符（\x1b(0 / \x1b(B）是三字节，必须单独吃掉，否则会漏一个 'B' 混进日志。
ANSI_RE = re.compile(
    r'\x1b\[[0-9;?<>=]*[ -/]*[@-~]'          # CSI：参数 + 中间字节 + 终止字节
    r'|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?'   # OSC：BEL 或 ST 终止
    r'|\x1b[()*+\-./][0-9A-Za-z]'            # 字符集设计符 / 指定
    r'|\x1b[ -~]'                            # 其它两字节转义（ESC 7 / ESC = 等）
)

_TAG_SAFE_RE = re.compile(r'[\\/:*?"<>|\s]+')


def strip_ansi(text: str) -> str:
    """剥离 ANSI 控制序列；换行是否归一化交给调用方按是否全屏决定。"""
    return ANSI_RE.sub('', text)


class CommandLineTracker:
    """把用户原始键流重组成「按回车时确认的命令行」，滤掉方向键与转义序列。

    四态小解析机：0 普通态、1 刚见 ESC、2 CSI/OSC 内部、3 三字节序列（SS3/字符集）
    还差最后一字节。只重组字符串，不发信号也不碰文件，纯同步可单测。
    """

    def __init__(self):
        self._buf: list[str] = []
        self._esc = 0

    def reset(self) -> None:
        self._buf.clear()
        self._esc = 0

    def feed(self, data: str) -> list[str]:
        """喂入一段上行键流，返回本段内完成的非空命令行列表。"""
        done: list[str] = []
        buf = self._buf
        for ch in data:
            esc = self._esc
            if esc == 1:
                if ch in '([)*+-./#%O':
                    self._esc = 3
                elif ch in '[]':
                    self._esc = 2
                else:
                    self._esc = 0
                continue
            if esc == 2:
                if ch == '\x1b':
                    self._esc = 1
                elif ch == '\x07' or '\x40' <= ch <= '\x7e':
                    self._esc = 0
                continue
            if esc == 3:
                self._esc = 0
                continue
            if ch == '\x1b':
                self._esc = 1
            elif ch == '\r':
                line = ''.join(buf).strip()
                if line:
                    done.append(line)
                buf.clear()
            elif ch in ('\x7f', '\b'):
                if buf:
                    buf.pop()
            elif ch in ('\x03', '\x15'):  # Ctrl+C / Ctrl+U 清掉当前未提交行
                buf.clear()
            elif ch.isprintable():
                buf.append(ch)
        return done


class SessionLogRecorder:
    """异步写盘的 SSH 会话记录器：一次 open_session 对应一段会话日志文件。"""

    def __init__(self, log_dir: str, retention_days: int = 30,
                 max_files: int = 500, log_fn=None):
        self.log_dir = log_dir
        self.retention_days = int(retention_days)
        self.max_files = int(max_files)
        # log_fn 由调用方注入（如 conn_logger.info），本模块因此不依赖 Qt/日志单例
        self._log_fn = log_fn
        self._lock = threading.Lock()
        self._queue: queue.Queue | None = None
        self._thread: threading.Thread | None = None
        self._closed = True
        self._path = None

    @property
    def path(self):
        """本次会话日志文件路径（open_session 后立即返回，不必等后台建文件）。"""
        return self._path

    @property
    def is_open(self) -> bool:
        return not self._closed

    def open_session(self, tag: str, target_line: str, cleanup: bool = True) -> str:
        """开启新会话日志：先收尾旧记录器，立即算好路径并启动写入线程建文件。

        文件命名与头部格式与历史版本保持一致：{YYYYMMDD_HHMMSS}_{tag}.log。
        """
        self.close("结束")
        now = datetime.now()
        safe_tag = _TAG_SAFE_RE.sub('_', tag or '').strip('_') or 'ssh'
        os.makedirs(self.log_dir, exist_ok=True)
        self._path = os.path.join(
            self.log_dir, f"{now:%Y%m%d_%H%M%S}_{safe_tag}.log")
        header = (
            "================ SSH 会话开始 ================\n"
            f"时间 : {now:%Y-%m-%d %H:%M:%S}\n"
            f"目标 : {target_line}\n\n"
        )
        q: queue.Queue = queue.Queue()
        with self._lock:
            self._queue = q
            self._closed = False
            t = threading.Thread(
                target=self._worker,
                args=(q, self._path, header, bool(cleanup)),
                name='ssh-session-log', daemon=True)
            self._thread = t
        t.start()
        return self._path

    def write_output(self, text: str, alt_screen: bool = False) -> None:
        """投递一段终端原始输出；alt_screen 在调用线程读取后作为布尔快照传入。"""
        if not text:
            return
        # q.put 在锁内完成（无界队列 O(1)）：与 close 的哨兵严格保序，杜绝关闭后落字节
        with self._lock:
            if self._closed or self._queue is None:
                return
            self._queue.put(('out', text, bool(alt_screen)))

    def write_command(self, line: str) -> None:
        """投递一条已重组完成的命令（落盘为 '> cmd\\n'）。"""
        if not line:
            return
        with self._lock:
            if self._closed or self._queue is None:
                return
            self._queue.put(('cmd', line, False))

    def close(self, reason: str = "结束") -> None:
        """写结束标记并关闭日志文件（幂等；会等写入线程把队列刷完）。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            q = self._queue
            t = self._thread
            if q is not None:
                q.put((None, reason, False))
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        self._thread = None

    def _info(self, msg: str) -> None:
        if self._log_fn is None:
            return
        try:
            self._log_fn(msg)
        except Exception:
            pass

    def _worker(self, q: queue.Queue, path: str, header: str, cleanup: bool) -> None:
        """独占文件句柄的后台写入循环：按批合并写盘与 flush。"""
        from core.utils import cleanup_log_dir
        f = None
        try:
            if cleanup:
                try:
                    removed = cleanup_log_dir(
                        self.log_dir, max_files=self.max_files,
                        max_age_days=self.retention_days, suffix='.log')
                    if removed:
                        self._info(f'会话日志闭环清理: 删除 {removed} 个历史文件')
                except Exception:
                    pass
            try:
                # newline='' 禁止 Windows 把 \n 翻译成 \r\n：否则普通 shell 的 \r\n
                # 会被写成 \r\r\n；换行符完全由上面的 alt_screen 归一化逻辑决定
                f = open(path, 'a', encoding='utf-8', errors='replace', newline='')
            except Exception:
                f = None
            if f is not None:
                try:
                    f.write(header)
                    f.flush()
                except Exception:
                    pass

            while True:
                item = q.get()
                batch = [item]
                # 首元素本身就是关闭哨兵时必须直接收尾退出；若漏判会写完 footer 后再
                # 次阻塞在 q.get() 上，导致 close() 每次卡满 join 超时并泄漏线程与句柄
                stop_after_batch = item[0] is None
                # 合并队列里已经排队的后续块，减少小碎块写盘次数；遇关闭标记立刻收尾
                while not stop_after_batch:
                    try:
                        nxt = q.get_nowait()
                    except queue.Empty:
                        break
                    batch.append(nxt)
                    if nxt[0] is None:
                        stop_after_batch = True

                if f is not None:
                    pieces = []
                    footer_reason = None
                    for kind, text, alt in batch:
                        if kind == 'out':
                            s = strip_ansi(text)
                            # 全屏应用靠裸 \r 定位，普通 shell 靠 \r 原地刷新，两者策略相反
                            if alt:
                                s = s.replace('\r\n', '\n').replace('\r', '\n')
                            pieces.append(s)
                        elif kind == 'cmd':
                            pieces.append(f'> {text}\n')
                        elif kind is None:
                            footer_reason = text
                    try:
                        if pieces:
                            f.write(''.join(pieces))
                        if footer_reason is not None:
                            f.write(
                                f"\n================ 会话{footer_reason} "
                                f"{datetime.now():%Y-%m-%d %H:%M:%S} ================\n")
                        f.flush()
                    except Exception:
                        pass

                if stop_after_batch:
                    break
        except Exception:
            # 后台线程绝不把异常抛穿到解释器钩子
            pass
        finally:
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
