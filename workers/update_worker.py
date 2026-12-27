# -*- coding: utf-8 -*-
"""自动更新后台 Worker：纯逻辑在 core/updater.py，本文件只做线程与信号适配。"""

import logging

from PySide6.QtCore import QThread, Signal

from core import updater

logger = logging.getLogger(__name__)


class UpdateCheckWorker(QThread):
    """检查更新：拉 latest.json 比对本地版本。found(entry) —— 有新版本 up_to_date(v) —— 已是最新，v 为远端版本号 error(msg) —— 网络/格式异常。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    found = Signal(dict)
    up_to_date = Signal(str)
    error = Signal(str)

    def __init__(self, base_url: str, local_version: str,
                 channel: str = updater.CHANNEL_AUTOWORK, parent=None):
        # 把传入的连接地址和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._base_url = base_url
        self._local = local_version
        self._channel = channel

    def run(self):
        try:
            entry = updater.check_update(self._base_url, self._local,
                                         self._channel)
        except Exception as e:
            # 先把日志和用户提示准备好，再接着处理结果通知，几步连着做完
            logger.warning("检查更新失败: %s", e)
            self.error.emit(f"{type(e).__name__}: {e}")
            return
        if entry is None:
            # check_update 返回 None 表示不更新；远端版本另拉一次仅用于提示
            try:
                remote = str(updater.fetch_latest(
                    self._base_url, self._channel).get("version") or self._local)
            except Exception:
                remote = self._local
            self.up_to_date.emit(remote)
        else:
            self.found.emit(entry)


class UpdateDownloadWorker(QThread):
    """下载 + 校验 + 解压 staging。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    stage = Signal(str)
    progress = Signal(int, int)   # done_bytes, total_bytes
    ready = Signal(dict)
    error = Signal(str)
    cancelled = Signal()

    def __init__(self, base_url: str, entry: dict, app_dir: str,
                 main_exe: str = "", local_version: str = "", parent=None):
        # 把传入的连接地址和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._base_url = base_url
        self._entry = entry or {}
        self._app_dir = app_dir
        self._main_exe = main_exe
        self._local_version = local_version

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # min_version 不满足时 resolve_mode 会把 incremental 降级为 full，这里读 resolve 后的结果，避免 UI 文案与实际模式不一致
            mode = updater.resolve_mode(self._entry, self._local_version)
            if mode == "incremental":
                self.stage.emit("正在比对本地文件差异…")
            else:
                # 连续完成中间变量计算以及结果通知，每一步都在为下一句做铺垫
                size = int((self._entry.get("package") or {}).get("size") or 0)
                self.stage.emit("正在下载更新包…" + (
                    f"（{size / 1048576:.0f} MB）" if size else ""))
            # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
            info = updater.prepare_update(
                self._base_url, self._entry, self._app_dir,
                main_exe=self._main_exe,
                local_version=self._local_version,
                progress_cb=self._on_progress,
                should_stop=self.isInterruptionRequested)
            self.stage.emit("正在校验并解压…")
            self.ready.emit(info)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as e:
            # 把日志和用户提示和结果通知放在一起做，处理完的结果直接给后面用
            logger.warning("下载更新失败: %s", e, exc_info=True)
            self.error.emit(f"{type(e).__name__}: {e}")

    def _on_progress(self, done, total):
        # 分片回调频率高，按 256KB 粒度节流发信号
        if not hasattr(self, "_last_emit"):
            self._last_emit = 0
        if done - self._last_emit < 262144 and done != total:
            return
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._last_emit = done
        self.progress.emit(int(done), int(total or 0))
