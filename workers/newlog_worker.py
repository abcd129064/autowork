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
    """后台运行 newlog.main 的 Worker。Signals:line(str): 进度输出 finished_ok(str): 成功完成，携带输出结果目录路径 error(str): 失败/错误信息。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    line = Signal(str)
    finished_ok = Signal(str)
    error = Signal(str)

    def __init__(self, target_name, parent=None):
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        super().__init__(parent)
        self.target_name = str(target_name or "").strip()

    def run(self):
        # newlog 模块级 logger，挂临时 Handler 捕获输出
        newlog_logger = logging.getLogger("newlog")
        handler = _LineSignalHandler(self.line.emit)
        old_level = newlog_logger.level
        newlog_logger.addHandler(handler)
        newlog_logger.setLevel(logging.INFO)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            try:
                from core import newlog
            except ImportError as e:
                self.error.emit(f"无法加载 newlog 模块（请确认已安装 openpyxl）: {e}")
                return

            out_path = newlog.main(target_name=self.target_name)
            if out_path:
                self.finished_ok.emit(str(out_path))
            else:
                self.error.emit("整理未完成：Excel 不存在或未找到匹配署名的记录（详见上方输出）")
        except Exception as e:
            # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
            self.error.emit(f"整理任务异常: {e}")
            self.line.emit(traceback.format_exc())
        finally:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            newlog_logger.removeHandler(handler)
            newlog_logger.setLevel(old_level)
