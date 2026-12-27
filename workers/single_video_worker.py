# -*- coding: utf-8 -*-
"""单杆视频生成 Worker：后台线程运行 core.single_video_tool.generate_json，通过自定义 logging.Handler 捕获"SingleShotVideo" 模块日志逐行转发到 GUI。"""

import logging
import traceback
from PySide6.QtCore import QThread, Signal


class _LineSignalHandler(logging.Handler):
    """将 logging 记录格式化后逐行转发为信号。"""

    def __init__(self, emit_line):
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        super().__init__(level=logging.INFO)
        self._emit = emit_line
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record):
        try:
            self._emit(self.format(record))
        except Exception:
            pass


class SingleVideoWorker(QThread):
    """后台执行单杆视频生成的 Worker。Signals:line(str): 进度输出 finished_ok(str): 成功完成，携带生成的视频文件路径 error(str): 失败/错误信息。"""

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    line = Signal(str)
    finished_ok = Signal(str)
    error = Signal(str)

    def __init__(self, params: dict, parent=None):
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        super().__init__(parent)
        self.params = dict(params)

    def run(self):
        # 单杆模块级 logger，挂临时 Handler 捕获输出
        single_logger = logging.getLogger("SingleShotVideo")
        handler = _LineSignalHandler(self.line.emit)
        old_level = single_logger.level
        single_logger.addHandler(handler)
        single_logger.setLevel(logging.INFO)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            try:
                from core.single_video_tool import generate_json
            except ImportError as e:
                self.error.emit(
                    f"无法加载单杆视频模块（请确认已安装 opencv-python、numpy、Pillow）: {e}")
                return

            result = generate_json(**self.params)
            if result and isinstance(result, tuple):
                # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
                _, video_path, _ = result
                self.finished_ok.emit(str(video_path))
            else:
                self.error.emit("单杆视频生成失败，详见上方输出")
        except Exception as e:
            # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
            self.error.emit(f"单杆视频生成异常: {e}")
            self.line.emit(traceback.format_exc())
        finally:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            single_logger.removeHandler(handler)
            single_logger.setLevel(old_level)
