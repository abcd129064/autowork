# -*- coding: utf-8 -*-
"""
视频画质提升 Worker：五类活儿都必须离开 UI 线程：ffprobe 探一个几百 MB 的录像要几十毫秒、批量增强是分钟级、minterpolate 补帧在 1080p 上能跑到 0.1x 实时速度。
- 注意不要把业务信号命名成 finished——那是 QThread 原生信号，遮蔽过会崩
"""
import os
import shutil
import tempfile
import time
import traceback
import uuid

from PySide6.QtCore import QThread, Signal

from core import video_enhance as ve

# stage 取值：
# probe：批量 ffprobe，填任务表的分辨率/帧率/时长/大小
# enhance：批量增强
# env：环境检测：ffmpeg 版本 + 编译进来的编码器/滤镜 + 逐个真编一帧试可用性
# metric：质量对比：VMAF / PSNR / SSIM 客观评分
# frame：质量对比：抽同一时间点的两帧 PNG 做左右并排
# preview：滤镜调参：同一时间点出「原帧 / 过完滤镜链的帧」两张 PNG，秒级
STAGES = ("probe", "enhance", "env", "metric", "frame", "preview")


class VideoEnhanceWorker(QThread):
    """按 stage 后台执行探测 / 增强 / 环境检测 / 评测 / 抽帧。"""

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    line = Signal(str)
    probed = Signal(int, object)
    progress = Signal(int, int, float)
    item_done = Signal(int, str, str)
    item_failed = Signal(int, str)
    env_ready = Signal(object)
    metric_ready = Signal(object)
    frames_ready = Signal(object)
    finished_ok = Signal(object)
    cancelled = Signal()
    error = Signal(str)

    def __init__(self, stage, params, parent=None):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self.stage = stage
        self.params = dict(params or {})

    def run(self):
        if self.stage not in STAGES:
            self.error.emit(f"未知任务类型: {self.stage}")
            return
        try:
            {"probe": self._probe, "enhance": self._enhance, "env": self._env,
             "metric": self._metric, "frame": self._frame,
             "preview": self._preview}[self.stage]()
        except ve.EnhanceCancelled:
            self.cancelled.emit()
        except ve.EnhanceError as e:
            self.error.emit(str(e))
        except Exception as e:
            # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
            self.error.emit(f"画质提升异常: {e}")
            self.line.emit(traceback.format_exc())

    # 公共小工具

    def _stopped(self):
        """取消检查；已请求中断就地抛出，各 stage 的循环里都会调。"""
        if self.isInterruptionRequested():
            raise ve.EnhanceCancelled()

    def _ffmpeg(self):
        ff = self.params.get("ffmpeg") or ""
        if not ff:
            raise ve.EnhanceError("ffmpeg 未定位到，请到「环境检测」页填路径或把它加进 PATH")
        return ff

    @staticmethod
    def _remove_partial(dst):
        """删掉半成品输出。"""
        if dst and os.path.isfile(dst):
            try:
                os.remove(dst)
            except OSError:
                pass

    # 探测

    def _probe(self):
        """批量 ffprobe，逐个回传。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        fp = self.params.get("ffprobe") or ""
        items = self.params.get("items") or []
        done = 0
        for i, src in enumerate(items):
            # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
            self._stopped()
            info = ve.probe(src, fp)
            self.probed.emit(i, info)
            done += 1
            if not info.get("ok"):
                self.line.emit(f"[探测失败] {os.path.basename(src)}: "
                               f"{info.get('reason') or '未知原因'}")
        self.finished_ok.emit({"total": len(items), "probed": done})

    # 批量增强

    def _enhance(self):
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        p = dict(self.params.get("params") or {})
        ff = self._ffmpeg()
        fp = self.params.get("ffprobe") or ""
        videos_dir = self.params.get("videos_dir") or ""
        items = self.params.get("items") or []
        infos = self.params.get("infos") or []
        if not items:
            raise ve.EnhanceError("任务列表是空的，先点「添加文件」")

        # passlog 必须唯一：两遍编码时两个任务用同一个前缀会互相覆盖统计文件，第二遍读到别人的码率分布，成品体积完全失控。放临时目录而不是输出目录，免得在用户的录像文件夹里留一堆 .log.mbtree
        passlog = os.path.join(tempfile.gettempdir(),
                               f"autowork_ve_{uuid.uuid4().hex[:12]}")
        total = len(items)
        ok = skipped = failed = 0
        t0 = time.time()
        self.line.emit(f"开始批量增强：{total} 个文件 · {ve.summarize_params(p)}")
        try:
            for i, src in enumerate(items):
                self._stopped()
                # UI 加文件时已经探过一遍，缓存能用就不重复探
                info = infos[i] if i < len(infos) else None
                if not (isinstance(info, dict) and info.get("ok")):
                    info = ve.probe(src, fp)
                if not info.get("ok"):
                    # 把数值累计和结果通知放在一起做，处理完的结果直接给后面用
                    failed += 1
                    self.item_failed.emit(i, info.get("reason") or "探测失败")
                    continue

                # 输出路径在循环里现算而不是开头批量算：同名不同目录的两条录像落到同一个输出目录时，后一条要能看到前一条已经写出来了，「跳过/加序号」策略才判得对
                dst = ve.resolve_output_path(src, p, info, videos_dir)
                if dst is None:
                    # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
                    skipped += 1
                    self.line.emit(f"[{i + 1}/{total}] 跳过，输出已存在: "
                                   f"{os.path.basename(src)}")
                    self.item_done.emit(i, src, "")
                    continue

                self.line.emit(f"[{i + 1}/{total}] {os.path.basename(src)}")
                try:
                    ve.run_enhance(
                        src, dst, p, ff, fp,
                        on_line=self.line.emit,
                        should_stop=self.isInterruptionRequested,
                        on_progress=lambda pct, speed, idx=i: self.progress.emit(
                            idx, int(round(pct)), float(speed)),
                        info=info, passlogfile=passlog)
                except ve.EnhanceCancelled:
                    self._remove_partial(dst)
                    raise
                except ve.EnhanceError as e:
                    # 这一段连着处理数值累计和业务方法调用，前后顺序接起来看更清楚
                    failed += 1
                    self._remove_partial(dst)
                    self.item_failed.emit(i, str(e))
                    continue

                # ffmpeg 最后一次 progress 报告停在 99%，这里补一发 100，否则进度条永远差一格
                self.progress.emit(i, 100, 0.0)
                ok += 1
                self.item_done.emit(i, src, dst)
        finally:
            ve.cleanup_passlog(passlog)

        # 这一段连着处理中间变量计算和结果通知，前后顺序接起来看更清楚
        elapsed = time.time() - t0
        summary = {"total": total, "ok": ok, "skipped": skipped, "failed": failed,
                   "elapsed": elapsed}
        self.line.emit(f"批量结束：成功 {ok} · 跳过 {skipped} · 失败 {failed} · "
                       f"用时 {int(elapsed // 60)}m{int(elapsed % 60):02d}s")
        self.finished_ok.emit(summary)

    # 环境检测

    def _env(self):
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        ff = self.params.get("ffmpeg") or ""
        cap = ve.detect_capabilities(ff)
        result = {
            "ffmpeg": ff, "ffprobe": self.params.get("ffprobe") or "",
            "ok": bool(cap.get("ok")), "reason": cap.get("reason", ""),
            "version": cap.get("version", ""), "build": cap.get("build", ""),
            "has_vmaf": bool(cap.get("has_vmaf")),
            "has_fruc": bool(cap.get("has_fruc")),
            "encoders": sorted(cap.get("encoders") or []),
            "filters": sorted(cap.get("filters") or []),
            "tests": {},
        }
        if not result["ok"]:
            # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
            self.line.emit(f"[环境] {result['reason']}")
            self.env_ready.emit(result)
            self.finished_ok.emit(result)
            return

        # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
        self.line.emit(f"[环境] ffmpeg {result['version']}")
        self.line.emit(f"[环境] 编码器 {len(result['encoders'])} 个 · "
                       f"滤镜 {len(result['filters'])} 个 · "
                       f"libvmaf {'可用' if result['has_vmaf'] else '不可用'}")
        # 「编译进来」不等于「这台机器上能跑」：*_nvenc 还要显卡和驱动，所以每个编码器都真编一帧黑场才算数
        for name in (self.params.get("encoders") or []):
            self._stopped()
            if name not in result["encoders"]:
                result["tests"][name] = [False, "这个 ffmpeg 构建里没有编译该编码器"]
            else:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                good, why = ve.test_encoder(ff, name)
                result["tests"][name] = [bool(good), why]
            # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
            good, why = result["tests"][name]
            self.line.emit(f"  {'✓' if good else '✗'} {name}"
                           + (f" — {why}" if why else ""))
        # GPU 光流插帧同样「编译进来 ≠ 能跑」：真跑一段极小片段验证硬件与驱动，选错 Vulkan 设备号或构建太旧都会在这里露馅，而不是让整批录像逐条失败
        self._stopped()
        if result["has_fruc"]:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            good, why = ve.test_fruc_vulkan(ff, self.params.get("gpu_index") or 0)
            result["fruc_test"] = [bool(good), why]
        else:
            result["fruc_test"] = [False, "这个 ffmpeg 构建没有 fruc_vulkan，"
                                          "需更新到 2026-09 之后的 master 构建"]
        # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
        good, why = result["fruc_test"]
        self.line.emit(f"  {'✓' if good else '✗'} GPU 光流插帧 fruc_vulkan"
                       + (f" — {why}" if why else ""))
        self.env_ready.emit(result)
        self.finished_ok.emit(result)

    # 质量评测

    def _metric(self):
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        src = self.params.get("src") or ""
        dst = self.params.get("dst") or ""
        ff = self._ffmpeg()
        fp = self.params.get("ffprobe") or ""
        kinds = self.params.get("kinds") or ["psnr", "ssim"]
        result = {"src": src, "dst": dst, "scores": {}, "reasons": {}}
        # libvmaf 的 JSON 日志要有落点；放临时目录，跑完连目录一起删
        log_dir = tempfile.mkdtemp(prefix="autowork_ve_metric_")
        try:
            for kind in kinds:
                # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
                self._stopped()
                log_path = os.path.join(log_dir, f"{kind}.json") if kind == "vmaf" else None
                self.line.emit(f"[评测] {kind} … 放大过的片子会先把参考源缩到同分辨率")
                try:
                    score = ve.run_metric(src, dst, kind, ff, fp,
                                          on_line=self.line.emit,
                                          should_stop=self.isInterruptionRequested,
                                          log_path=log_path)
                except ve.EnhanceCancelled:
                    raise
                except ve.EnhanceError as e:
                    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                    result["scores"][kind] = None
                    result["reasons"][kind] = str(e)
                    self.line.emit(f"[评测] {kind} 失败: {e}")
                    continue
                result["scores"][kind] = score
                if score is None:
                    result["reasons"][kind] = "ffmpeg 跑完了但解析不出分数"
                else:
                    self.line.emit(f"[评测] {kind} = {score:.4f}")
        finally:
            shutil.rmtree(log_dir, ignore_errors=True)
        # 把处理好的结果通过信号抛给监听方，这边不直接改别的控件
        self.metric_ready.emit(result)
        self.finished_ok.emit(result)

    # 抽帧对比

    def _frame(self):
        """在同一个时间点上各抽一帧，给「质量对比」页做左右并排。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        ff = self._ffmpeg()
        t = float(self.params.get("t") or 0.0)
        out_dir = self.params.get("out_dir") or ""
        if not out_dir:
            out_dir = tempfile.mkdtemp(prefix="autowork_ve_cmp_")
        # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
        os.makedirs(out_dir, exist_ok=True)
        result = {"t": t, "src_png": "", "dst_png": "", "reason": ""}
        for key, video in (("src_png", self.params.get("src") or ""),
                           ("dst_png", self.params.get("dst") or "")):
            self._stopped()
            if not video:
                result["reason"] = result["reason"] or "缺少源或输出文件路径"
                continue
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            png = os.path.join(out_dir, f"cmp_{key[:-4]}.png")
            good, why = ve.extract_frame(video, t, png, ff,
                                         self.isInterruptionRequested)
            if good:
                result[key] = png
            else:
                # 这一段连着处理中间变量计算和结果通知，前后顺序接起来看更清楚
                result["reason"] = result["reason"] or why
                self.line.emit(f"[抽帧] {os.path.basename(video)} 失败: {why}")
        # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
        self.frames_ready.emit(result)
        self.finished_ok.emit(result)

    # 单帧滤镜预览

    def _preview(self):
        """滤镜调参页的「抽一帧预览」：同一时间点出两张 PNG。与 _frame 的区别是第二张要过一遍当前的 -vf 链，且只跑一帧，所以是秒级而不是分钟级——用户拖动滑块后要能立刻看到效果，否则调参只能靠猜。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        ff = self._ffmpeg()
        src = self.params.get("src") or ""
        if not src:
            raise ve.EnhanceError("预览需要一个源文件，先在「增强任务」里选中一行")
        if not os.path.isfile(src):
            raise ve.EnhanceError(f"源文件不存在：{src}")
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        t = float(self.params.get("t") or 0.0)
        out_dir = self.params.get("out_dir") or ""
        if not out_dir:
            out_dir = tempfile.mkdtemp(prefix="autowork_ve_prev_")
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        os.makedirs(out_dir, exist_ok=True)
        p = dict(self.params.get("params") or {})
        info = self.params.get("info")
        result = {"t": t, "src_png": "", "dst_png": "", "reason": ""}
        raw = os.path.join(out_dir, "prev_src.png")
        good, why = ve.extract_frame(src, t, raw, ff, self.isInterruptionRequested)
        if good:
            result["src_png"] = raw
        else:
            # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
            result["reason"] = why
            self.line.emit(f"[预览] 抽原帧失败: {why}")
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        self._stopped()
        out = os.path.join(out_dir, "prev_dst.png")
        good, why = ve.extract_preview_frame(src, t, out, p, ff, info)
        if good:
            result["dst_png"] = out
        else:
            # 这一段连着处理中间变量计算和结果通知，前后顺序接起来看更清楚
            result["reason"] = result["reason"] or why
            self.line.emit(f"[预览] 过滤镜链失败: {why}")
        # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
        self.frames_ready.emit(result)
        self.finished_ok.emit(result)
