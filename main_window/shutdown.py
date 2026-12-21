# -*- coding: utf-8 -*-
"""主窗口关闭清理（B4）。

从 main_window/main_window.py 的 closeEvent 下沉：Hub 子页 detach、弹出面板、
远程会话、三端进程、TCP/日志/NewLog worker、解码进程与上传收集 worker
按原顺序释放。只通过 host 属性/方法工作；MainWindow.closeEvent 保留
super().closeEvent(event) 与 Qt 事件链。

顺序是关闭路径的硬约束（尤其 _save_remote_sessions 必须在远程窗口 close
之前），修改前先读重构清单与本节注释。
"""

from PySide6.QtCore import QProcess, QThread


def shutdown_main_window(host) -> None:
    """执行主窗口关闭前的资源清理（不调用 super().closeEvent）。"""
    # -2. 先停全局单例的周期感知与质量探测：它们的 QTimer/daemon 线程
    # 独立于窗口生命周期，关窗后仍会每 30s 发射信号到已销毁的页面。
    # 只停源头，不去逐个 disconnect 远程页的 lambda——PySide6 为 Python
    # callable 建的代理 receiver 亲和 GUI 线程，信号会自动 queued。
    try:
        from core.frps_admin import get_frps_client
        get_frps_client().stop()
    except Exception:
        pass
    try:
        from core.visitor_probe import get_prober
        get_prober().stop()
    except Exception:
        pass
    # -1. 先停掉迁入侧边导航的业务子页后台线程
    # 运维/售后/跑视频/工作留痕各 Hub 子页的 worker 挂页面属性上，原先由各
    # FluentWindow 面板的 closeEvent 统一 detach；迁入主窗口后必须在此
    # 补上，否则关闭时线程仍在跑会报 QThread: Destroyed while running。
    # 懒构建后只 detach 已构建的 Hub：真实主窗口上 getattr(hub属性) 会
    # 触发按需构建，关窗不该把没打开过的面板全造出来；fake host（测试）
    # 没有 _hub_built，回退旧 getattr 路径保持兼容。
    built = getattr(host, "_hub_built", None)
    if built is not None:
        hubs = [h for h in built.values() if h is not None]
    else:
        hubs = [getattr(host, n, None) for n in
                ("management_hub", "aftersale_hub", "ledger_hub", "worklog_hub")]
    for hub in hubs:
        if hub is not None:
            try:
                hub.detach_workers()
            except Exception:
                pass
    # 弹出面板窗口一并关闭（先于 worker 等待，closeEvent 会各自 detach）
    for win in list(getattr(host, "_hub_popouts", {}).values()):
        try:
            win.close()
        except (RuntimeError, OSError):
            pass
    # 一次性短等待：给所有 worker 200ms 自行收尾。绝不在关闭路径上串行
    # wait（旧实现对每个运行中 worker 各 wait(2000)，是无事件循环线程的
    # 干等，累积出 ~2s 关闭卡顿的根因）
    try:
        QThread.msleep(200)
    except Exception:
        pass

    # 0. 关闭运维管理面板（独立窗口，不随主窗口自动销毁）
    panel = getattr(host, '_table_panel', None)
    if panel is not None:
        host._table_panel = None
        try:
            panel.close()
        except (RuntimeError, OSError):
            pass

    # 1. 关闭统一远程会话中心（单一 frpc 进程 + 全局隧道/会话窗口）
    try:
        from core.frp_remote import get_session_manager
        get_session_manager().shutdown()
    except (RuntimeError, OSError):
        pass

    # 2. 保存远程会话信息（在关闭窗口之前）
    # 必须先落盘再走第 3 步：_save_remote_sessions 是从 win._panels 提取会话的，
    # 而 win.close() 触发的 shutdown_all 会清空面板列表，顺序反了就存不到任何会话
    host._save_remote_sessions()

    # 3. 关闭远程会话标签容器（触发各面板 shutdown：SFTP/SSH/RDP）
    win = getattr(host, '_remote_session_window', None)
    if win is not None:
        host._remote_session_window = None
        try:
            win.close()  # closeEvent → shutdown_all()
        except (RuntimeError, OSError):
            pass

    # 4. 终止正在运行的 SnookerTracking 程序
    rp = getattr(host, 'running_process', None)
    if rp is not None:
        host.running_process = None
        try:
            rp.kill()
            rp.waitForFinished(1000)
        except (RuntimeError, OSError):
            pass

    # 5. 终止三端进程
    for attr in ('_tracking_process', '_backend_process', '_front_process'):
        p = getattr(host, attr, None)
        if p is not None:
            setattr(host, attr, None)
            try:
                if p.state() != QProcess.NotRunning:
                    p.kill()
                    p.waitForFinished(1000)
            except (RuntimeError, OSError):
                pass

    # 6. 清理 TCP worker
    tw = getattr(host, '_tcp_worker', None)
    if tw is not None:
        host._tcp_worker = None
        try:
            if tw.isRunning():
                # lambda 包装必须：PySide6 C++ 直连不持有 Python 引用
                tw.finished.connect(lambda w=tw: w.deleteLater())
            else:
                tw.deleteLater()
        except RuntimeError:
            pass

    # 7. 清理日志加载 worker
    lw = getattr(host, '_log_worker', None)
    if lw is not None:
        host._log_worker = None
        try:
            if lw.isRunning():
                lw.requestInterruption()
                lw.wait(1000)
        except RuntimeError:
            pass

    # 7b. 清理工具页 worker（批量整理 / 打包上传 / 单杆视频 / 视频修复体检与修复 /
    # 画质提升四路，中断并短等待）
    # 画质提升的四个属性名必须与 video_enhance_hub.WORKER_ATTRS、
    # hub_popout._BUSY_ATTRS 三处一致：漏登记这里，关窗后 ffmpeg 子进程还在跑，
    # 会一直占着 CPU 与输出文件句柄（worker 收到中断才会 _kill 子进程）
    for attr in ('_newlog_worker', '_newlog_upload_worker', '_single_video_worker',
                 '_video_probe_worker', '_video_repair_worker',
                 '_frame_extract_worker',
                 '_ve_enhance_worker', '_ve_probe_worker',
                 '_ve_env_worker', '_ve_cmp_worker'):
        nw = getattr(host, attr, None)
        if nw is not None:
            setattr(host, attr, None)
            try:
                if nw.isRunning():
                    nw.requestInterruption()
                    nw.wait(1000)
            except (RuntimeError, OSError):
                pass

    # 8. 终止异步解码进程
    dp = getattr(host, '_decode_process', None)
    if dp is not None:
        host._decode_process = None
        try:
            if dp.state() != QProcess.NotRunning:
                dp.kill()
                dp.waitForFinished(1000)
        except (RuntimeError, OSError):
            pass

    # 9. 等待上传收集 worker 结束（文件复制任务，短等待即可）
    for cw in list(getattr(host, '_upload_collect_workers', [])):
        try:
            if cw.isRunning():
                cw.wait(1500)
        except (RuntimeError, OSError):
            pass
    host._upload_collect_workers = []
