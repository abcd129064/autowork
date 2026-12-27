# -*- coding: utf-8 -*-
"""视频修复 Worker，服务工具页「视频修复」工作区。"""
import os
import traceback

from PySide6.QtCore import QThread, Signal

# 体检结果只带帧统计字段：几千个偏移量本身不回传，界面用不上
_FRAME_KEYS = ("frame_count", "gop_count", "median_frame", "last_vop_tail",
               "last_frame_incomplete", "is_h264")


class VideoRepairWorker(QThread):
    """后台执行体检或修复的 Worker。注意不要把业务信号命名成 finished——那是 QThread 原生信号，遮蔽过会崩，本仓 NewLog 与售后 worker 都踩过。"""

    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    line = Signal(str)
    probed = Signal(object)
    finished_ok = Signal(object)
    cancelled = Signal()
    error = Signal(str)

    def __init__(self, stage, params, parent=None):
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        super().__init__(parent)
        self.stage = stage
        self.params = dict(params or {})

    def run(self):
        try:
            from core import video_repair as vr
        except ImportError as e:
            self.error.emit(f"无法加载视频修复模块: {e}")
            return
        try:
            if self.stage == "probe":
                self._probe(vr)
            else:
                self._repair(vr)
        except vr.RepairCancelled:
            self.cancelled.emit()
        except vr.RepairError as e:
            self.error.emit(str(e))
        except Exception as e:
            # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
            self.error.emit(f"视频修复异常: {e}")
            self.line.emit(traceback.format_exc())

    # 体检

    def _probe(self, vr):
        """体检损坏文件，必要时自动发现参考文件并校验其可用性。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        path = self.params.get("path") or ""
        broken = vr.probe_broken(path)
        boxes = broken.get("boxes") or {}
        frames = broken.get("frames") or {}
        result = {
            "path": path,
            "ok": bool(broken.get("ok")),
            "reason": broken.get("reason", ""),
            "file_size": boxes.get("file_size", 0),
            "has_moov": boxes.get("has_moov", False),
            "mdat_last": boxes.get("mdat_last", False),
            # 盒结构只回传可读摘要：完整列表在几百 MB 文件上可能有几十项
            "box_list": [f"{t} @0x{p:X} {s:,} B"
                         for t, p, s in (boxes.get("boxes") or [])[:12]],
            "payload_off": boxes.get("payload_off", 0),
            "payload_size": boxes.get("payload_size", 0),
            # 体检失败时后端不给帧统计：回传空 dict 而非全 None，界面靠真值判断有无
            "frames": {k: frames.get(k) for k in _FRAME_KEYS} if frames else {},
            "reference": "", "ref_info": None, "vol_bytes": 0, "discovered": False,
        }
        if self.isInterruptionRequested():
            return

        ref = self.params.get("reference") or ""
        # 用户没指定参考文件时才自动发现：手挑过的选择优先级高于同目录猜测
        if not ref and result["ok"]:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            ref = vr.discover_reference(path) or ""
            result["discovered"] = bool(ref)
        if ref:
            result["reference"] = ref
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                info = vr.probe_reference(ref)
                vol = vr.read_vol(ref)
                result["ref_info"] = info
                result["vol_bytes"] = len(vol or b"")
                if info["codec"] != "mpeg4":
                    # 这段连续算出几个关键变量备用，后面几步直接引用结果
                    result["ok"] = False
                    result["reason"] = f"参考文件编码是 {info['codec'] or '未知'}，需要 mpeg4"
                elif info["has_audio"]:
                    result["ok"] = False
                    result["reason"] = "参考文件含音轨，流拷贝会丢音轨，本工具不处理"
                elif not vol:
                    result["ok"] = False
                    result["reason"] = "参考文件里读不出 VOL 配置头，请换同机录制的正常文件"
            except vr.RepairError as e:
                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                result["ok"] = False
                result["reason"] = str(e)
        self.probed.emit(result)

    # 修复

    def _repair(self, vr):
        """执行修复；取消时删掉半成品输出，不给用户留一个打不开的残缺文件。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        p = self.params
        out = p.get("out") or ""
        try:
            report = vr.repair(
                p.get("broken") or "", p.get("reference") or "", out,
                fps=float(p.get("fps") or 25),
                cut_mode=p.get("cut_mode") or "auto",
                verify_decode=bool(p.get("verify_decode", True)),
                on_line=self.line.emit,
                should_stop=self.isInterruptionRequested)
        except vr.RepairCancelled:
            if out and os.path.isfile(out):
                try:
                    os.remove(out)
                except OSError:
                    pass
            raise
        self.finished_ok.emit(report)
