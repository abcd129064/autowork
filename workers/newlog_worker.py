# -*- coding: utf-8 -*-
"""NewLog 批量整理 Worker，将 core/newlog.py 收编进 GUI：后台线程运行 newlog.main，通过自定义 logging.Handler 捕获 newlog 模块日志，逐行转发到 GUI。"""

import logging
import traceback

from PySide6.QtCore import QThread, Signal


class _LineSignalHandler(logging.Handler):
    """将 logging 记录格式化后逐行转发为信号。"""

    def __init__(self, emit_line):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(level=logging.INFO)
        self._emit = emit_line
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record):
        try:
            self._emit(self.format(record))
        except Exception:
            pass


class NewLogWorker(QThread):
    """后台运行 newlog.main 的 Worker：line(str) 进度行、finished_ok(str) 全部成功、finished_partial(str,int,int) 部分成功、error(str) 整体失败。"""

    line = Signal(str)
    finished_ok = Signal(str)
    finished_partial = Signal(str, int, int)
    error = Signal(str)

    def __init__(self, target_name, parent=None):
        super().__init__(parent)
        self.target_name = str(target_name or "").strip()

    def run(self):
        newlog_logger = logging.getLogger("newlog")
        handler = _LineSignalHandler(self.line.emit)
        old_level = newlog_logger.level
        old_propagate = newlog_logger.propagate
        newlog_logger.addHandler(handler)
        newlog_logger.setLevel(logging.INFO)
        newlog_logger.propagate = False
        try:
            try:
                from core import newlog
            except ImportError as e:
                self.error.emit(f"无法加载 newlog 模块（请确认已安装 openpyxl）: {e}")
                return

            out_path, stats = newlog.main(
                target_name=self.target_name, interactive=False, return_stats=True)
            ok_n = int(stats.get("success") or 0)
            fail_n = int(stats.get("failed") or 0)
            if out_path and ok_n > 0 and fail_n == 0:
                self.finished_ok.emit(str(out_path))
            elif out_path and ok_n > 0:
                self.line.emit(f"⚠️ 部分记录处理失败（成功 {ok_n} 条、失败 {fail_n} 条），明细见上方输出")
                self.finished_partial.emit(str(out_path), ok_n, fail_n)
            else:
                reason = stats.get("reason") or "整理未完成：未产生有效归档文件"
                if fail_n:
                    reason = f"整理失败：{fail_n} 条记录全部处理失败（明细见上方输出）"
                self.error.emit(reason)
        except Exception as e:
            self.error.emit(f"整理任务异常: {e}")
            self.line.emit(traceback.format_exc())
        finally:
            newlog_logger.removeHandler(handler)
            newlog_logger.setLevel(old_level)
            newlog_logger.propagate = old_propagate
