# -*- coding: utf-8 -*-
"""MainWindow 的进程管理 Mixin：单端播放、三端启动、detect.json 解码、暂停恢复。状态全挂在宿主窗口实例上，本类不定义 __init__；宿主必须先把这些属性初始化好，否则方法会直接抛 AttributeError。"""

import os
import sys
import json
import ctypes

from PySide6.QtCore import QProcess, QTimer, Slot
from qfluentwidgets import setCustomStyleSheet

from core.app_paths import get_app_dir
from core.conn_logger import conn_logger
from workers.collect_worker import FileCopyWorker
from .ui.workbench import style_play_button

if sys.platform == 'win32':
    from win_api.windows_api import (
        DEVMODE, _EnumDisplaySettingsW, _ChangeDisplaySettingsW,
        ENUM_CURRENT_SETTINGS, CDS_UPDATEREGISTRY, CDS_FULLSCREEN,
        DISP_CHANGE_SUCCESSFUL, DM_BITSPERPEL, DM_PELSWIDTH, DM_PELSHEIGHT,
        DM_DISPLAYFREQUENCY, win_suspend_process, win_resume_process,
    )


class ProcessMixin:
    """把 QProcess 的生命周期与界面状态绑在一起的一组方法。约定：进程引用一律挂到 self 上，不放局部变量。Qt 的进程对象一旦被 GC 回收就再也发不出退出信号，界面会永远停在「结束」态。"""

    # “结束”状态红底样式；深色主题用更亮的红，浅色主题压深一档，保证两种背景下白字都够对比
    _END_BTN_QSS_DARK = (
        "QPushButton#start { background-color: #d13438; color: white; }"
        "QPushButton#start:pressed { background-color: #a1282b; }"
        "QPushButton#start:hover { background-color: #e04b4e; }"
    )
    # 浅色主题必须单独一套：直接复用深色那套会偏亮，白字对比也不足
    _END_BTN_QSS_LIGHT = (
        "QPushButton#start { background-color: #c42b1c; color: white; }"
        "QPushButton#start:pressed { background-color: #9a2115; }"
        "QPushButton#start:hover { background-color: #d63c2e; }"
    )

    def _lock_start_btn_width(self):
        """把播放按钮锁死在可容纳最宽文案「取消启动」的宽度，避免准备阶段切文案推挤流式工具栏相邻按钮。"""
        btn = self.ui.start
        if getattr(btn, "_play_w_locked", False):
            return
        fm = btn.fontMetrics()
        cur_w = btn.sizeHint().width()
        overhead = max(0, cur_w - fm.horizontalAdvance(btn.text() or "播放"))
        btn.setFixedWidth(max(cur_w, fm.horizontalAdvance("取消启动") + overhead))
        btn._play_w_locked = True

    def _update_play_btn(self, running):
        """在「播放」与红底「结束」两种外观之间切换。命中样式写成自定义样式表而不是改全局 QSS：同一个按钮还要跟随 Fluent 主题，全局覆盖后切主题就不再变。"""
        self._lock_start_btn_width()
        # 两套结束样式一起注册，播放过程中切换主题也能同步。
        if running:
            # 先把显示文案准备好，再接着处理中间变量计算，几步连着做完
            self.ui.start.setText("结束")
            setCustomStyleSheet(self.ui.start, self._END_BTN_QSS_LIGHT, self._END_BTN_QSS_DARK)
        else:
            self.ui.start.setText("播放")
            style_play_button(self.ui.start)

    # 启动阶段状态机
    # 启动识别端不是瞬时动作：detect.json 解码/复制可能持续数十秒。界面必须把「准备中」和「运行中」分开，否则按钮已红成「结束」、状态栏写「运行中」时程序其实还没起来，失败后也找不到可操作的出口

    def _play_phase(self):
        """当前启动阶段：preparing/ running / idle。只从挂起路径与进程引用派生，不读按钮文字：文字会被其他流程改写。"""
        if getattr(self, "_pending_exe_path", None):
            return "preparing"
        if getattr(self, "running_process", None) is not None:
            return "running"
        return "idle"

    def _set_pause_enabled(self, enabled):
        """暂停按钮只在识别端真正运行时可用；禁用时用 tooltip 说明原因。"""
        # 这一段连着处理中间变量计算和控件状态，前后顺序接起来看更清楚
        btn = self.ui.pause_btn
        btn.setEnabled(bool(enabled))
        btn.setToolTip("暂停/恢复识别端进程" if enabled
                       else "仅在识别端运行时可用")

    def _apply_play_phase(self):
        """按当前阶段统一刷新播放/暂停按钮，状态只从 _play_phase 派生。"""
        self._lock_start_btn_width()
        phase = self._play_phase()
        if phase == "preparing":
            # 准备中不套红底「结束」：程序尚未启动，红底会让人以为已在运行
            self.ui.start.setText("取消启动")
            style_play_button(self.ui.start)
            self._set_pause_enabled(False)
        elif phase == "running":
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self._update_play_btn(True)
            self._set_pause_enabled(True)
        else:
            # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
            self._update_play_btn(False)
            self._set_pause_enabled(False)
            self._process_suspended = False
            self.ui.pause_btn.setText("暂停")

    def _abort_pending_start(self, message):
        """准备阶段失败/取消的统一收尾：清挂起态、释放占位进程并复位界面。_start_program 在准备开始前就建了 running_process 占位，不释放的话按钮会一直停在可结束状态，再点「结束」还会提示「程序已终止」。"""
        # 先把文件路径和运行字段收进实例字段，后面的方法直接读这些成员
        self._pending_exe_path = None
        self._pending_detect_json = None
        self.running_process = None
        self._process_suspended = False
        self._update_status_idle()
        self._apply_play_phase()
        if message:
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log(f"[播放] {message}")
            self._show_info_bar(message, "error", duration=4000)

    def _cancel_pending_start(self):
        """准备阶段点「取消启动」：丢弃挂起启动并终止解码进程。迟到的 decode finished / copy_finished 回调靠 sender 与当前引用比对丢弃，避免取消后马上重新启动时，上一轮回调被当成新一轮的结果。"""
        # 先把文件路径和运行字段收进实例字段，后面的方法直接读这些成员
        self._append_log("\n[播放] 已取消启动")
        self._pending_exe_path = None
        self._pending_detect_json = None
        proc = getattr(self, "_decode_process", None)
        if proc is not None:
            self._decode_process = None
            try:
                proc.disconnect(self)
            except (RuntimeError, TypeError):
                pass
            try:
                proc.kill()
            except RuntimeError:
                pass
        worker = getattr(self, "_file_copy_worker", None)
        if worker is not None:
            self._file_copy_worker = None
            try:
                worker.disconnect(self)
            except (RuntimeError, TypeError):
                pass
            try:
                worker.requestInterruption()
            except RuntimeError:
                pass
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self.running_process = None
        self._process_suspended = False
        self._update_status_idle()
        self._apply_play_phase()
        self._show_info_bar("已取消启动", "info", duration=2000)

    @Slot()
    def on_start_clicked(self):
        """播放/结束/取消启动三态切换按钮。用阶段判断而不是读按钮文字：准备中点它是取消，运行中点它是结束，空闲点它才是启动。"""
        phase = self._play_phase()
        if phase == "preparing":
            self._cancel_pending_start()
        elif phase == "running":
            self.on_end_clicked()
        else:
            self._start_program()

    def _start_program(self):
        """启动工具栏选中的识别端程序，必要时先等 detect.json 就绪。拆成「先备配置、再起进程」两段：detect.json 解码是异步的，没等它落盘就启动，程序会读到上一台设备的标定。"""
        exe_name = self.ui.choose_exe.currentText()
        if not exe_name:
            self._show_info_bar("请先选择程序！", "warning")
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        exe_dir = self.exe_dir
        exe_path = os.path.join(exe_dir, exe_name)
        if not os.path.exists(exe_path):
            self._show_info_bar(f"程序不存在: {exe_path}", "warning")
            return
        # 不挂父对象：进程归本窗口独占管理，挂进 Qt 父子树反而可能在窗口重建时被连带析构
        self.running_process = QProcess()
        self.running_process.setWorkingDirectory(exe_dir)
        self.running_process.readyReadStandardOutput.connect(self._on_program_output)
        self.running_process.readyReadStandardError.connect(self._on_program_error)
        self.running_process.finished.connect(self._on_program_finished)
        self.running_process.errorOccurred.connect(self._on_program_error_occurred)
        # 先记待启动路径：解码/复制是异步的，回调里只能靠它知道要启动谁
        self._pending_exe_path = exe_path
        self._apply_play_phase()
        # 三种返回：'decode'/'copy' 需等回调，False 表示可以直接启动
        need_decode = self._prepare_detect_json()
        if need_decode == 'decode':
            # 连续完成日志和用户提示以及业务方法调用，每一步都在为下一句做铺垫
            self._append_log(f"\n[播放] 等待 detect.json 解码完成后启动...")
            self._update_status_preparing("正在解码配置…")
        elif need_decode == 'copy':
            # 先把日志和用户提示准备好，再接着处理业务方法调用，几步连着做完
            self._append_log(f"\n[播放] 等待 detect.json 复制完成后启动...")
            self._update_status_preparing("正在复制配置…")
        else:
            self._launch_program(exe_path, exe_name, exe_dir)

    def _on_program_error_occurred(self, error):
        """QProcess 启动失败：复位并明确报错，不再静默。被 kill 触发的 Crashed 等错误由 finished 链路收尾，这里只处理 FailedToStart，否则主动结束会被误报成启动失败。"""
        if error != QProcess.ProcessError.FailedToStart:
            return
        proc = self.sender()
        if proc is not None and proc is not getattr(self, "running_process", None):
            return
        exe_name = self.ui.choose_exe.currentText()
        conn_logger.error("PROCESS", f"识别端启动失败，{exe_name}", error_type="FailedToStart",
                          detail=proc.errorString() if proc is not None else None)
        self._append_log(f"[错误] 识别端程序启动失败: {exe_name}")
        self._abort_pending_start(f"识别端程序启动失败: {exe_name}")

    def _on_program_output(self):
        """把识别端 stdout 转发到日志区。逐块读取而非按行切：QProcess 不保证按行到达，按行处理会把半行日志拆成两条。"""
        if self.running_process:
            # 识别端是 C++ 程序，控制台固定 GB2312；ignore 是为了不让个别乱码字节把整段日志吞掉
            output = self.running_process.readAllStandardOutput().data().decode('gb2312', errors='ignore')
            if output.strip():
                self._append_log(output.strip())

    def _on_program_error(self):
        """把识别端 stderr 转发到日志区。加 [程序错误] 前缀：stdout 与 stderr 混在同一屏，不标记就分不清哪句是异常。"""
        if self.running_process:
            # stderr 同样按 GB2312 解，个别非 GBK 字节直接丢弃
            error = self.running_process.readAllStandardError().data().decode('gb2312', errors='ignore')
            if error.strip():
                conn_logger.error("PROCESS", "识别端错误输出", error_type="Stderr",
                                  detail=error.strip())
                self._append_log(f"[程序错误] {error.strip()}")

    def _on_program_finished(self, exit_code, exit_status):
        """程序自然退出后把界面复位到空闲态。不复用 on_end_clicked：那条路径是用户主动结束，会写「已强制终止」并弹提示；自然退出只需静默清状态。"""
        proc = self.sender()
        if proc is not None and proc is not getattr(self, "running_process", None):
            return  # 已由「结束/启动失败」链路收尾的进程，迟到的 finished 不再重复复位
        if exit_code or exit_status == QProcess.ExitStatus.CrashExit:
            conn_logger.error("PROCESS", f"识别端异常退出，退出码 {exit_code}",
                              error_type="ProcessExit")
        self._append_log(f"\n[程序结束] 退出码: {exit_code}")
        # 先清引用再刷界面：_apply_play_phase 只认实际进程，残留引用会让按钮卡住
        self.running_process = None
        self._process_suspended = False
        self._apply_play_phase()
        self._update_status_idle()

    @Slot()
    def on_end_clicked(self):
        """用户主动结束识别端，并把界面复位到空闲态。先 kill 再清引用：窗口销毁时若还握着运行中的进程，退出后会留下孤儿进程继续占着摄像头。"""
        if self.running_process is None:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log("\n[提示] 没有正在运行的程序")
            self._show_info_bar("没有正在运行的程序", "warning")
            return
        self._append_log("\n[结束] 正在终止程序...")
        # 用 kill 而非 terminate：识别端跑长任务时可能不响应温和退出，terminate 会留下一个窗口还在、取流已停的僵尸进程
        proc, self.running_process = self.running_process, None
        proc.kill()
        self._append_log("[结束] 程序已强制终止")
        self._show_info_bar("程序已终止", "info")
        self._process_suspended = False
        self._apply_play_phase()
        self._update_status_idle()

    # 三端启动

    @Slot()
    def on_start_three_clicked(self):
        """启动三端/关闭三端切换入口。开关语义由 _three_running 决定，按钮文字只是它的显示，不作为状态源。"""
        if self._three_running:
            self._stop_three_programs()
        else:
            self._start_three_programs()

    def _start_three_programs(self):
        """依次启动识别端/后端/前端，启动前捕获分辨率供关闭时恢复。"""
        exe_name = self.ui.choose_exe.currentText()
        if not exe_name:
            self._show_info_bar('请先在工具栏“程序”下拉框中选择识别端程序！', "warning")
            return
        tracking_path = os.path.join(self.exe_dir, exe_name)
        # 顺序即启动顺序：识别端先起，前后端依赖它的输出
        programs = [
            ("识别端", tracking_path),
            ("后端", self.backend_exe),
            ("前端", self.front_exe),
        ]
        # 三个路径全先校验再启动：中途才发现缺文件会留下半套进程难以收拾
        missing = [(name, path) for name, path in programs if not os.path.exists(path)]
        if missing:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            detail = "\n".join(f"  • {name}: {path}" for name, path in missing)
            self._append_log(f"[警告] 以下程序路径不存在：\n{detail}")
            self._show_info_bar("部分程序路径不存在，无法启动", "warning")
            return
        # 启动前先存一份显示模式：三端可能改分辨率，关闭时要能还原
        self._three_saved_mode = self._capture_current_resolution()
        if self._three_saved_mode:
            # 连续完成中间变量计算以及日志和用户提示，每一步都在为下一句做铺垫
            _, (w, h, freq, bits) = self._three_saved_mode
            self._append_log(f"[启动三端] 已捕获当前分辨率: {w}x{h} @ {freq}Hz, {bits}bit（关闭时将自动恢复）")
        # 置 False 让识别端跳过硬件就绪检查，否则三端会卡在等待设备
        self._set_skip_ready_check(False)
        self._three_running = True
        self.ui.start_three_btn.setText("关闭三端")
        interval_ms = 3000
        attr_names = ["_tracking_process", "_backend_process", "_front_process"]
        self._append_log("\n[启动三端] 将依次启动（每个间隔 3 秒）：")
        for i, ((name, path), attr) in enumerate(zip(programs, attr_names)):
            delay = i * interval_ms
            # 用默认参数把本轮的值绑进 lambda：直接闭包会全部指向最后一次循环
            QTimer.singleShot(delay, lambda checked=False, n=name, p=path, a=attr:
                              self._start_one_program(n, p, a))
            self._append_log(f"  {i + 1}. {name}: {path}（{delay // 1000} 秒后启动）")
        self._show_info_bar("三端程序将依次启动（间隔 3 秒）", "success")

    def _stop_three_programs(self):
        """逐个结束三端进程，恢复启动前分辨率并还原 skip_ready_check。"""
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._three_running = False
        self.ui.start_three_btn.setText("启动三端")
        self._append_log("\n[关闭三端] 正在结束三端程序...")
        for attr, name in [("_tracking_process", "识别端"),
                           ("_backend_process", "后端"),
                           ("_front_process", "前端")]:
            process = getattr(self, attr, None)
            if process is not None:
                if process.state() != QProcess.NotRunning:
                    process.kill()
                    # 最多等 1 秒：被 kill 的进程通常立刻退出，久等会冻住界面
                    process.waitForFinished(1000)
                    self._append_log(f"  已结束 {name}")
                setattr(self, attr, None)
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        self._set_skip_ready_check(True)
        saved = self._three_saved_mode
        self._three_saved_mode = None
        if saved:
            _, (w, h, freq, bits) = saved
            # 延迟 500ms 再改分辨率：先让被 kill 的进程把显示模式占位释放掉
            QTimer.singleShot(500, lambda checked=False, m=saved: self._restore_resolution(m))
            self._append_log(f"[关闭三端] 0.5 秒后恢复分辨率为 {w}x{h} @ {freq}Hz")
        self._show_info_bar("三端程序已关闭", "success")

    def _start_one_program(self, name, path, attr_name):
        """启动三端中的一个进程，并把引用挂到 attr_name 指定的属性。属性名以字符串传入，是因为定时器回调里不便再持有宿主状态；由本方法统一落地，避免三处重复写 setattr。"""
        # 用户可能在 3 秒间隔内取消：定时器已经排好，回调里必须复查开关
        if not self._three_running:
            return
        process = QProcess(self)
        # 工作目录必须是 exe 所在目录：三端都按相对路径读同级的 cfg 与资源
        process.setWorkingDirectory(os.path.dirname(path))
        # 先登记进程，再接收可能同步到达的启动失败。旧进程迟到的信号不影响新进程。
        def finished(code, status):
            if getattr(self, attr_name, None) is process:
                self._on_three_process_finished(name, attr_name, code, status)

        def failed(error):
            if error == QProcess.ProcessError.FailedToStart:
                finished(None, None)

        process.finished.connect(finished)
        process.errorOccurred.connect(failed)
        setattr(self, attr_name, process)
        process.start(path)
        if getattr(self, attr_name, None) is process:
            self._append_log(f"[启动三端] 已启动 {name}: {path}")

    def _on_three_process_finished(self, name, attr_name, exit_code, exit_status):
        """三端进程退出回调：区分「用户主动关闭」与「意外退出」。主动关闭时 _stop_three_programs 已清过引用并复位过界面，这里直接返回，否则会重复弹提示、重复恢复分辨率。"""
        # 区分主动关闭与意外退出：_stop_three_programs 会先把 _three_running 置 False 再 kill，所以这里仍为 True 说明进程是自己退出的，属于意外退出
        if not self._three_running:
            return  # 用户主动关闭，_stop_three_programs 已处理
        proc = getattr(self, attr_name, None)
        if proc is None or self.sender() not in (None, proc):
            return
        if exit_code is None:
            message = f"{name}启动失败，{proc.errorString()}"
            kind = "FailedToStart"
        else:
            message = f"{name}意外退出，退出码 {exit_code}"
            kind = "CrashExit" if exit_status == QProcess.ExitStatus.CrashExit else "ProcessExit"
        conn_logger.error("PROCESS", message, error_type=kind)
        setattr(self, attr_name, None)
        self._append_log(f"[警告] {message}")
        self._show_info_bar(message, "warning", duration=4000)
        # 三端全部退出 → 复位按钮状态并恢复分辨率
        if all(getattr(self, a, None) is None
               for a in ("_tracking_process", "_backend_process", "_front_process")):
            # 把传入的运行字段和状态标记保存到成员属性里，后续方法不用再问外面要
            self._three_running = False
            self.ui.start_three_btn.setText("启动三端")
            self._append_log("[启动三端] 三端程序已全部退出，按钮已复位")
            self._set_skip_ready_check(True)
            saved = self._three_saved_mode
            self._three_saved_mode = None
            if saved:
                QTimer.singleShot(500, lambda checked=False, m=saved: self._restore_resolution(m))

    # 分辨率捕获/恢复
    # 三端可能把显示器切到别的模式：启动前存快照、关闭后按三级回退恢复，避免用户回到桌面时发现分辨率被改坏

    def _capture_current_resolution(self):
        """捕获当前显示器分辨率快照，用于三端关闭后自动恢复。"""
        if sys.platform != 'win32':
            return None
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            dm = DEVMODE()
            # dmSize 必须由调用方填好：Windows 靠它判断结构体版本
            dm.dmSize = ctypes.sizeof(DEVMODE)
            if _EnumDisplaySettingsW(None, ENUM_CURRENT_SETTINGS, ctypes.byref(dm)) == 0:
                self._append_log("[分辨率] 读取当前显示模式失败")
                return None
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            snapshot = ctypes.string_at(ctypes.addressof(dm), ctypes.sizeof(DEVMODE))
            info = (dm.dmPelsWidth, dm.dmPelsHeight, dm.dmDisplayFrequency, dm.dmBitsPerPel)
            return (snapshot, info)
        except Exception as e:
            self._append_log(f"[分辨率] 捕获失败: {e}")
            return None

    def _restore_resolution(self, mode):
        """将显示器分辨率恢复到 _capture_current_resolution 捕获的状态。优先使用原始 snapshot 精确恢复；若失败则枚举支持模式寻找最佳匹配；最终回退到仅设置宽高 + 系统默认刷新率。"""
        # 为什么需要多级回退：三端程序可能改过显示模式，驱动不一定接受原样回写，逐级降级保证至少能恢复到相近分辨率，不至于留在错误分辨率上
        if sys.platform != 'win32' or not mode:
            return
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            snapshot, (width, height, freq, bits) = mode
            dm = DEVMODE()
            ctypes.memmove(ctypes.addressof(dm), snapshot, ctypes.sizeof(DEVMODE))
            dm.dmSize = ctypes.sizeof(DEVMODE)
            # CDS_UPDATEREGISTRY 把结果写进注册表，否则下次开机又跳回旧模式
            ret = _ChangeDisplaySettingsW(ctypes.byref(dm), CDS_UPDATEREGISTRY | CDS_FULLSCREEN)
            if ret == DISP_CHANGE_SUCCESSFUL:
                self._append_log(f"[分辨率] 已恢复为 {width}x{height} @ {freq}Hz")
                return
            # 连续完成日志和用户提示以及中间变量计算，每一步都在为下一句做铺垫
            self._append_log(f"[分辨率] 完整模式恢复返回 {ret}，尝试枚举支持模式寻找最佳匹配...")
            best = self._find_best_mode(width, height, bits, freq)
            if best is not None:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                best.dmSize = ctypes.sizeof(DEVMODE)
                ret = _ChangeDisplaySettingsW(ctypes.byref(best), CDS_UPDATEREGISTRY | CDS_FULLSCREEN)
                if ret == DISP_CHANGE_SUCCESSFUL:
                    self._append_log(f"[分辨率] 已恢复为 {best.dmPelsWidth}x{best.dmPelsHeight} "
                                     f"@ {best.dmDisplayFrequency}Hz（最佳匹配）")
                    return
                self._append_log(f"[分辨率] 最佳匹配模式恢复返回 {ret}")
            # 前两级失败多为刷新率不被驱动接受，最后只设宽高让驱动自选刷新率
            dm2 = DEVMODE()
            dm2.dmSize = ctypes.sizeof(DEVMODE)
            dm2.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_BITSPERPEL
            dm2.dmPelsWidth = width
            dm2.dmPelsHeight = height
            dm2.dmBitsPerPel = bits
            ret = _ChangeDisplaySettingsW(ctypes.byref(dm2), CDS_UPDATEREGISTRY | CDS_FULLSCREEN)
            if ret == DISP_CHANGE_SUCCESSFUL:
                self._append_log(f"[分辨率] 已恢复为 {width}x{height}（刷新率为驱动默认）")
                return
            self._append_log(f"[分辨率] 恢复返回 {ret}，尝试恢复系统默认模式...")
            # 传 None 表示回到注册表里的默认模式，是最后一道兜底
            _ChangeDisplaySettingsW(None, CDS_UPDATEREGISTRY | CDS_FULLSCREEN)
        except Exception as e:
            self._append_log(f"[分辨率] 恢复失败: {e}")

    def _find_best_mode(self, width, height, bits, freq):
        """在显示器支持的模式中，查找与目标宽高率/色深最接近的显示模式。按刷新率差值最小、刷新率最高优先排序；返回 DEVMODE 或 None。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            best = None
            best_score = None
            i = 0
            # 按索引递增枚举直到返回 0：Win32 没有「模式总数」接口，只能这样把整张模式表走完
            while True:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                dm = DEVMODE()
                dm.dmSize = ctypes.sizeof(DEVMODE)
                if _EnumDisplaySettingsW(None, i, ctypes.byref(dm)) == 0:
                    break
                i += 1
                if dm.dmPelsWidth != width or dm.dmPelsHeight != height:
                    continue
                if bits and dm.dmBitsPerPel != bits:
                    continue
                # 按刷新率差值最小优先，同差值时取更高刷新率，元组比较直接定胜负
                score = (abs(dm.dmDisplayFrequency - freq), -dm.dmDisplayFrequency)
                if best_score is None or score < best_score:
                    # 这段连续算出几个关键变量备用，后面几步直接引用结果
                    best_score = score
                    best = dm
            return best
        except Exception as e:
            self._append_log(f"[分辨率] 枚举显示模式失败: {e}")
            return None

    def _set_skip_ready_check(self, value):
        """改写识别端 cfg.json 的 sys.skip_ready_check 开关。三端启动前置 False 跳过硬件就绪检查：不跳过的话识别端会一直等到摄像头全部就绪，而前端早已超时报错。"""
        cfg_path = os.path.join(self.exe_dir, "cfg.json")
        if not os.path.exists(cfg_path):
            self._append_log(f"[警告] cfg.json 不存在: {cfg_path}")
            return
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(cfg_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            # 三端启动依赖识别端跳过硬件就绪检查，置 False 避免卡在等待；关闭时恢复 True
            cfg.setdefault("sys", {})["skip_ready_check"] = value
            # indent=2 与识别端自己写出的格式保持一致，避免整文件 diff 让人工排查配置变更时看不出真正改了哪一行
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            self._append_log(f"[配置] cfg.json skip_ready_check 已设为 {str(value).lower()}")
        except Exception as e:
            self._append_log(f"[错误] 修改 skip_ready_check 失败: {e}")

    # detect.json / cfg.json
    # 识别端配置有两个来源：设备的 detect.bin 与程序目录的 cfg.json；下面一组方法负责把前者搬到后者，并写入本次要播放的视频与起始帧

    def _prepare_detect_json(self):
        """准备 detect.json：根据文件存在情况决定是否从 detect.bin 异步解码。"""
        # 未选设备就没有目标目录，直接放行：播放旧视频时并不需要 detect.json
        if not self.ui.id_list.currentItem():
            self._append_log("[detect] 未选中设备，跳过 detect.json 处理")
            return False
        device_code = self.ui.id_list.currentItem().text()
        # 设备目录按设备号命名，detect.bin 与 detect.json 都落在该目录下
        device_dir = os.path.join(self.videos_dir, device_code)
        detect_json_path = os.path.join(device_dir, "detect.json")
        detect_bin_path = os.path.join(device_dir, "detect.bin")
        json_exists = os.path.exists(detect_json_path)
        bin_exists = os.path.exists(detect_bin_path)
        need_decode = False
        if not json_exists:
            if not bin_exists:
                self._append_log(f"[detect] 警告: {device_code} 下既没有 detect.json 也没有 detect.bin")
                return False
            # 这一段连着处理日志和用户提示和中间变量计算，前后顺序接起来看更清楚
            self._append_log("[detect] detect.json 不存在，将从 detect.bin 解码")
            need_decode = True
        elif bin_exists:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            bin_mtime = os.path.getmtime(detect_bin_path)
            json_mtime = os.path.getmtime(detect_json_path)
            if bin_mtime > json_mtime:
                # json 比 bin 旧说明配置已过期，必须重新解码，否则识别端拿过期配置跑偏
                self._append_log("[detect] detect.bin 比 detect.json 更新，重新解码")
                need_decode = True
            else:
                self._append_log("[detect] detect.json 已是最新，无需重新解码")
        if need_decode:
            # 解码工具是外部 exe，缺了只能放弃自动解码，不能假装配置已就绪
            cipher_tool = self.cipher_tool
            if not os.path.exists(cipher_tool):
                self._append_log(f"[detect] 警告: 解码工具不存在: {cipher_tool}")
                return False
            # 记下解码输出的 detect.json 路径，等异步解码/复制完成后由回调接力启动
            self._pending_detect_json = detect_json_path
            cmd = [cipher_tool, detect_bin_path, detect_json_path]
            self._append_log(f"[detect] 正在异步解码: {' '.join(cmd)}")
            # 解码进程同样挂实例：局部变量出作用域即被回收，finished 永远不到
            self._decode_process = QProcess()
            self._decode_process.readyReadStandardOutput.connect(self._on_decode_output)
            self._decode_process.readyReadStandardError.connect(self._on_decode_error)
            self._decode_process.finished.connect(self._on_decode_finished)
            self._decode_process.start(cmd[0], cmd[1:])
            return 'decode'
        self._start_detect_copy(detect_json_path)
        return 'copy'

    def _on_decode_output(self):
        """把解码工具的 stdout 转发到日志区。解码可能持续数十秒，没有输出用户会以为程序卡死。"""
        if self._decode_process:
            output = self._decode_process.readAllStandardOutput().data().decode('gb2312', errors='ignore')
            if output.strip():
                self._append_log(f"[detect] {output.strip()}")

    def _on_decode_error(self):
        """把解码工具的 stderr 转发到日志区。解码失败时真正的报错只在 stderr 里，stdout 通常只有进度信息。"""
        if self._decode_process:
            error = self._decode_process.readAllStandardError().data().decode('gb2312', errors='ignore')
            if error.strip():
                self._append_log(f"[detect] {error.strip()}")

    def _on_detect_copy_finished(self):
        """detect.json 复制完成：清掉 worker 引用并启动等待中的程序。复制走 FileCopyWorker 而不是 shutil：目标目录可能在另一块盘上，同步复制会卡住 UI 线程。"""
        worker = self.sender()
        if worker is not None and worker is not getattr(self, "_file_copy_worker", None):
            return  # 已取消/被替换的旧复制任务，迟到的完成回调不能再触发启动
        # 构造时把文件路径存到 self 上，整个对象生命周期都能用
        self._file_copy_worker = None
        target_path = os.path.join(self.exe_dir, "detect.json")
        self._append_log(f"[detect] 已更新 detect.json -> {target_path}")
        self._do_launch_after_detect()

    def _on_detect_copy_error(self, err):
        """detect.json 复制失败：记录原因后仍然启动程序。不中断启动：程序会退回读自己目录下的旧 detect.json，比完全不起更容易让用户看出问题出在配置上。"""
        worker = self.sender()
        if worker is not None and worker is not getattr(self, "_file_copy_worker", None):
            return
        # 先把文件路径收进实例字段，后面的方法直接读这些成员
        self._file_copy_worker = None
        self._append_log(f"[detect] 复制失败: {err}")
        self._do_launch_after_detect()

    def _on_decode_finished(self, exit_code, exit_status):
        """解码完成：失败复位待启动状态；成功则把 detect.json 复制到程序目录后启动。"""
        proc = self.sender()
        # 取消后立刻重新启动时，上一轮解码进程迟到的 finished 不能动新一轮状态
        if proc is not None and proc is not getattr(self, "_decode_process", None):
            return
        self._decode_process = None
        # 路径在发起解码时已记下：这里不能重算，期间用户可能换了选中设备
        detect_json_path = self._pending_detect_json
        if not self._pending_exe_path or not detect_json_path:
            # 用户已取消启动：挂起路径被清空，这里只做收尾，不弹错误
            self._abort_pending_start("")
            return
        if exit_code != 0:
            # 先把日志和用户提示准备好，再接着处理业务方法调用，几步连着做完
            self._append_log(f"[detect] 解码失败，退出码: {exit_code}")
            self._abort_pending_start(
                f"detect.json 解码失败（退出码 {exit_code}），程序未启动")
            return
        if not os.path.exists(detect_json_path):
            # 先把日志和用户提示准备好，再接着处理业务方法调用，几步连着做完
            self._append_log("[detect] 警告: 解码后未生成 detect.json")
            self._abort_pending_start("detect.json 解码后未生成，程序未启动")
            return
        self._start_detect_copy(detect_json_path)

    def _start_detect_copy(self, detect_json_path):
        """后台把 detect.json 复制到目标目录，结果走 copy_finished/error 回调。"""
        # 先把中间变量计算准备好，再接着处理信号回调，几步连着做完
        target_path = os.path.join(self.exe_dir, "detect.json")
        worker = FileCopyWorker(detect_json_path, target_path)
        worker.copy_finished.connect(self._on_detect_copy_finished)
        worker.error.connect(self._on_detect_copy_error)
        self._file_copy_worker = worker
        worker.start()

    def _do_launch_after_detect(self):
        """detect.json 就绪后启动先前挂起的程序。解码与复制两条异步路径都汇到这里，保证「写配置」与「起进程」只有一份实现，不会一处改了另一处忘。"""
        # 把传入的文件路径和运行字段保存到成员属性里，后续方法不用再问外面要
        exe_path = self._pending_exe_path
        self._pending_exe_path = None
        self._pending_detect_json = None
        # 没有待启动路径说明上次启动已被取消或失败复位，静默返回即可
        if not exe_path:
            return
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        exe_name = os.path.basename(exe_path)
        exe_dir = os.path.dirname(exe_path)
        self._launch_program(exe_path, exe_name, exe_dir)

    def _launch_program(self, exe_path, exe_name, exe_dir):
        """启动识别端程序。启动前将当前视频路径和起始帧写入 cfg.json，然后通过 QProcess.start 启动 exe 并更新 UI 状态。"""
        # 只有选了视频且知道当前帧才写 cfg：否则会用空值覆盖程序里已有的配置
        if self.current_video and self.current_frame is not None:
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            video_start_frame = self._compute_video_start_frame(self.current_frame)
            self._update_cfg_json(self.current_video, video_start_frame)
        # 连续完成日志和用户提示以及业务方法调用，每一步都在为下一句做铺垫
        self.running_process.start(exe_path)
        self._append_log(f"\n[播放] 已启动程序: {exe_name}")
        self._append_log(f"  - 工作目录: {exe_dir}")
        self._show_info_bar(f"已启动程序: {exe_name}", "success")
        self._apply_play_phase()
        self._update_status_running(exe_name)

    def _update_cfg_json(self, video_path, frame):
        """更新程序目录下的 cfg.json，写入当前视频路径和起始帧。"""
        cfg_path = os.path.join(self.exe_dir, "cfg.json")
        if not os.path.exists(cfg_path):
            self._append_log(f"[警告] cfg.json 不存在: {cfg_path}")
            return False
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(cfg_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            # 只更新已存在的 cap.file 段：结构缺失时硬插会写出程序不认的配置
            if 'cap' in cfg and 'file' in cfg['cap']:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                cfg['cap']['file']['path'] = video_path
                cfg['cap']['file']['video_start_frame'] = frame
            # 旧版本把这两个字段写在顶层，残留会被三端程序误读覆盖新配置，必须删掉
            if 'path' in cfg:
                del cfg['path']
            if 'video_start_frame' in cfg:
                del cfg['video_start_frame']
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(cfg_path, 'w', encoding='utf-8') as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[配置] 已更新 cfg.json")
            self._append_log(f"  - 视频: {video_path}")
            self._append_log(f"  - 帧数: {frame}")
            return True
        except Exception as e:
            self._append_log(f"[错误] 更新 cfg.json 失败: {str(e)}")
            import traceback
            self._append_log(traceback.format_exc())
            return False

    # 暂停/恢复
    # 挂起走 Win32 的 SuspendThread/ResumeThread：QProcess 没有跨平台挂起接口，而识别端被挂起时，它的取流线程也会一起停住

    @Slot()
    def _on_pause_clicked(self):
        """暂停/恢复按钮的入口。只做转发不判断状态：挂起是否成功要以 Win32 API 的返回值为准，按钮文字不是可靠的状态源。"""
        self._toggle_process_suspend()

    def _toggle_process_suspend(self):
        """切换识别端进程的挂起/恢复状态。通过 Windows API SuspendThread/ResumeThread 对进程所有线程执行挂起或恢复操作，并同步更新暂停按钮文字和状态栏。"""
        phase = self._play_phase()
        if phase == "preparing":
            # 准备阶段线程还没起来，点暂停只会静默无效；明确告诉用户还要等
            self._show_info_bar("程序正在准备中，就绪后才能暂停", "info",
                                duration=2000)
            return
        if self.running_process is None:
            self._show_info_bar("当前没有正在运行的程序", "info", duration=2000)
            return
        state = self.running_process.state()
        # 只在真正运行时允许挂起：Starting 阶段线程还没起来，挂起会留下死锁
        if state != QProcess.Running:
            self._show_info_bar("程序尚未就绪，请稍候再试", "info", duration=2000)
            return
        # processId 返回 qint64，转成 int 才能传给 ctypes 封装的 Win32 API
        pid = int(self.running_process.processId())
        if self._process_suspended:
            if win_resume_process(pid):
                # 连续完成日志和用户提示以及实例字段赋值，每一步都在为下一句做铺垫
                self._process_suspended = False
                self.ui.pause_btn.setText("暂停")
                self._append_log("[播放] 程序已恢复")
                self._show_info_bar("程序已恢复", "info", duration=2000)
                exe_name = self.ui.choose_exe.currentText()
                self._update_status_running(exe_name)
            else:
                # 把当前结果反馈给用户并记进日志，出了问题好回溯
                self._append_log("[警告] 恢复进程失败")
                self._show_info_bar("恢复进程失败", "warning", duration=3000)
        else:
            if win_suspend_process(pid):
                # 把日志和用户提示和实例字段赋值放在一起做，处理完的结果直接给后面用
                self._process_suspended = True
                self.ui.pause_btn.setText("恢复")
                self._append_log("[播放] 程序已暂停")
                self._show_info_bar("程序已暂停")
                exe_name = self.ui.choose_exe.currentText()
                self._update_status_paused(exe_name)
            else:
                # 把当前结果反馈给用户并记进日志，出了问题好回溯
                self._append_log("[警告] 暂停进程失败")
                self._show_info_bar("暂停进程失败", "warning", duration=3000)
