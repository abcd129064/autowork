"""媒体进程即使没有输出也能响应取消和超时。"""
from contextlib import contextmanager
import subprocess
import threading
import time


@contextmanager
def media_process(cmd, should_stop=None, timeout=3600, **kwargs):
    done = threading.Event()
    deadline = time.monotonic() + timeout
    reason = []
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                          **kwargs) as proc:
        def monitor():
            while not done.wait(0.15):
                if proc.poll() is not None:
                    return
                if should_stop and should_stop():
                    reason.append(InterruptedError("任务已取消"))
                elif time.monotonic() >= deadline:
                    reason.append(subprocess.TimeoutExpired(cmd, timeout))
                else:
                    continue
                proc.kill()
                return

        watcher = threading.Thread(target=monitor, daemon=True)
        watcher.start()
        try:
            yield proc
        finally:
            done.set()
            watcher.join()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if reason:
                raise reason[0]
