# -*- coding: utf-8 -*-
"""多视频批量切帧 Worker：一键流水线：每个视频 -> 均匀粗抽 2K 帧 -> 遮挡过滤->内容去重保留 K 张 -> <输出根>/<视频名>/train_0001.jpg...。"""
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import closing

from core.media_process import media_process
from collections import deque

import numpy as np
from PySide6.QtCore import QThread, Signal

# 本地绿色版 ffmpeg 兜底目录；PATH 与环境变量优先
_FALLBACK_DIR = r"D:\ffmpeg-7.0.1-essentials_build\bin"
# 一键模式固定参数：粗抽 2K 再过滤+去重到 K，给筛选留丢弃空间
_COARSE_RATIO = 2
# 遮挡判定阈值。真机实测分布：
# 干净帧最大连通域长边 <= 62，漏网的手+杆连通域 >= 83，细长条阈值取 75 居中；实心块 600/0.45 兜底大手/衣物
# 三颗非红球紧连的极端场景会误杀，属可接受代价
_OCCLUDE_SOLID_AREA = 600
_OCCLUDE_SOLID_FILL = 0.45
_OCCLUDE_ELONG_DIM = 75
# 绿色覆盖率低于此值说明帧里根本没有台呢，分类器失去前提，此时跳过过滤全保留，宁滥勿缺
_MIN_GREEN_COVERAGE = 0.20
# 行/列绿占比超过此值才算桌面行/列
_TABLE_PROFILE_FRAC = 0.30
# 分析框相对绿区判定线向内收缩的像素：木库边抗锯齿渗色约 4px，取 3 倍余量
_BOX_INSET = 12
# 外来像元判定：与台呢中位色的欧氏距离阈值。实测本机素材 baulk 标线 ~69、球影 ~94、阴影杆身 ~106、白球 ~350
_FOREIGN_DIST = 95
# 内容指纹网格；从全分辨率点采样，无需二次解码
_VEC_GRID = 32
_VEC_STEP_SCALE = 3  # 全分辨率通常是 960x542，约 1/3 网格密度采样


def _find_tool(name):
    """定位 ffmpeg/ffprobe；找不到抛 RuntimeError 由 UI 层提示。"""
    env = os.environ.get("AUTOWORK_" + name.upper())
    if env:
        return env
    found = shutil.which(name)
    if found:
        return found
    fallback = os.path.join(_FALLBACK_DIR, name + ".exe")
    if os.path.isfile(fallback):
        return fallback
    raise RuntimeError(f"找不到 {name}，请确认 ffmpeg 已安装或设置 AUTOWORK_{name.upper()}")


def probe_duration(ffprobe, video, should_stop=None):
    """读取视频时长，拒绝无效时间戳。"""
    import json
    import math
    cmd = [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", video]
    with media_process(cmd, should_stop, timeout=30, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE) as proc:
        out, err = proc.communicate()
        if proc.returncode:
            raise ValueError(err[:200].decode("utf-8", "replace"))
    duration = float(json.loads(out)["format"]["duration"])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("无效的视频时长")
    return duration


def uniform_extract(ffmpeg, ffprobe, video, outdir, n, prefix="img_", should_stop=None):
    """全程均匀抽取候选帧。"""
    os.makedirs(outdir, exist_ok=True)
    dur = probe_duration(ffprobe, video, should_stop)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", video,
           "-vf", f"fps={n}/{dur}", "-q:v", "2", "-frames:v", str(n),
           "-start_number", "1", os.path.join(outdir, prefix + "%03d.jpg")]
    with media_process(cmd, should_stop, stderr=subprocess.PIPE) as proc:
        error = proc.stderr.read(1024)
        for _ in iter(lambda: proc.stderr.read(65536), b""):
            pass
        if proc.wait():
            raise ValueError(error[:200].decode("utf-8", "replace"))
    return sorted(f for f in os.listdir(outdir) if f.startswith(prefix))


def _decode_sequence(ffmpeg, directory, names, should_stop):
    """按图片序号逐帧读取 RGB，一段视频只启动一次解码。"""
    if not names:
        return
    w, h = _jpeg_size(os.path.join(directory, names[0]))
    cmd = [ffmpeg, "-v", "error", "-start_number", "1", "-i",
           os.path.join(directory, "img_%03d.jpg"), "-vf", "scale=iw:ih",
           "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    with media_process(cmd, should_stop, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        for name in names:
            if should_stop():
                raise InterruptedError("任务已取消")
            buf = proc.stdout.read(w * h * 3)
            if len(buf) != w * h * 3:
                raise ValueError(f"解码失败: {name}")
            yield name, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
        if proc.stdout.read(1) or proc.wait():
            raise ValueError("图片序列解码异常")


def decode_rgb(ffmpeg, path):
    """解码原始分辨率 RGB24 rawvideo，返回 (H, W, 3) uint8 数组。"""
    import json
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    r = subprocess.run(
        [ffmpeg, "-v", "error", "-i", path,
         "-vf", "scale=iw:ih", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True, timeout=30)
    buf = r.stdout
    # 尺寸不能靠猜：从 JPEG 头解析宽高，校验缓冲区长度
    w, h = _jpeg_size(path)
    if r.returncode != 0 or len(buf) != w * h * 3:
        raise ValueError(f"解码失败: {path}")
    arr = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    return arr


def _jpeg_size(path):
    """从 JPEG SOF 段读宽高。"""
    import struct
    # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
    with open(path, "rb") as f:
        data = f.read(64 * 1024)
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        if marker == 0xD8 or 0xD0 <= marker <= 0xD9 or marker == 0x01:
            i += 2
            continue
        # 先把中间变量计算准备好，再接着处理数值累计，几步连着做完
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + seg_len
    raise ValueError(f"无法解析 JPEG 尺寸: {path}")


def analyze_frame(arr):
    """全分辨率遮挡分析。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    h, w = arr.shape[:2]
    px = arr.astype(np.int16)
    r = px[..., 0]
    g = px[..., 1]
    b = px[..., 2]
    green = (g > r + 15) & (g > b + 10)
    red = (r > g + 90) & (r > b + 60)
    vec = _sample_vec(arr)
    coverage = float(green.mean())
    if coverage < _MIN_GREEN_COVERAGE:
        return True, vec

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    row_idx = np.where(green.mean(axis=1) > _TABLE_PROFILE_FRAC)[0]
    col_idx = np.where(green.mean(axis=0) > _TABLE_PROFILE_FRAC)[0]
    if len(row_idx) == 0 or len(col_idx) == 0:
        return True, vec

    # 台呢参考色：绿像元中位数；采样 2 万点足够
    gy, gx = np.nonzero(green)
    if len(gy) > 20000:
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        sel = np.linspace(0, len(gy) - 1, 20000).astype(int)
        gy, gx = gy[sel], gx[sel]
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    cloth = np.median(px[gy, gx], axis=0)
    dist = np.sqrt(((px - cloth) ** 2).sum(axis=2))

    foreign = (dist > _FOREIGN_DIST) & ~red & ~(g > r + 25)

    # 红球掩膜膨胀 2 圈，暗红过渡带随饱和红一并豁免
    dil = red.copy()
    for _ in range(2):
        # 把这几项的统计值一起累加起来，后面统一取总数
        d = dil.copy()
        d[1:, :] |= dil[:-1, :]
        d[:-1, :] |= dil[1:, :]
        d[:, 1:] |= dil[:, :-1]
        d[:, :-1] |= dil[:, 1:]
        dil = d
    foreign &= ~dil

    # 台面框向内收缩 _BOX_INSET：绿区判定线处木库边还有数像素抗锯齿渗色，机位拉近时会在框边连成上百像素长的暗色细条，被误判成球杆
    y0 = row_idx[0] + _BOX_INSET
    y1 = row_idx[-1] - _BOX_INSET
    x0 = col_idx[0] + _BOX_INSET
    x1 = col_idx[-1] - _BOX_INSET
    if y1 - y0 < 60 or x1 - x0 < 60:
        return True, vec
    foreign[:y0, :] = False
    foreign[y1 + 1:, :] = False
    foreign[:, :x0] = False
    foreign[:, x1 + 1:] = False

    # 膨胀 1 圈桥接细杆抗锯齿断点，再稀疏 BFS
    f = foreign.copy()
    f[1:, :] |= foreign[:-1, :]
    f[:-1, :] |= foreign[1:, :]
    f[:, 1:] |= foreign[:, :-1]
    f[:, :-1] |= foreign[:, 1:]

    if _foreign_block_exists(f, (x0, x1, y0, y1)):
        return False, vec
    return True, vec


def _foreign_block_exists(foreign, box):
    """稀疏连通域判定：实心块或细长条即遮挡。外来像元通常 <1 万，纯 BFS 足够。box 为台面外接框；四个袋口角是暗色中性块，但它们必然紧贴框角且尺寸有限——贴角小分量按袋口豁免。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    minx, maxx, miny, maxy = box
    ys, xs = np.nonzero(foreign)
    if len(ys) == 0:
        return False
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    pts = set(zip(ys.tolist(), xs.tolist()))
    seen = set()
    for start in pts:
        if start in seen:
            continue
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        area = 0
        min_y = max_y = start[0]
        min_x = max_x = start[1]
        queue = deque((start,))
        seen.add(start)
        while queue:
            # 这一段连着处理中间变量计算和数值累计，前后顺序接起来看更清楚
            y, x = queue.popleft()
            area += 1
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            for ny in (y - 1, y, y + 1):
                for nx in (x - 1, x, x + 1):
                    if (nx != x or ny != y) and (ny, nx) in pts and (ny, nx) not in seen:
                        # 这一段按顺序调用相关方法，把数据一步步处理到位
                        seen.add((ny, nx))
                        queue.append((ny, nx))
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        bw = max_x - min_x + 1
        bh = max_y - min_y + 1
        max_dim = max(bw, bh)
        # 贴框角的小分量 = 袋口，豁免
        near_left = min_x <= minx + 45
        near_right = max_x >= maxx - 45
        near_top = min_y <= miny + 45
        near_bottom = max_y >= maxy - 45
        if (near_left or near_right) and (near_top or near_bottom) and max_dim <= 70:
            continue
        fill = area / (bw * bh)
        # 细长条：长边超大即拦，不看填充率
        if max_dim >= _OCCLUDE_ELONG_DIM:
            return True
        # 实心块：大面积且紧凑；相邻两三颗球 fill 低不会命中
        if area >= _OCCLUDE_SOLID_AREA and fill >= _OCCLUDE_SOLID_FILL:
            return True
    return False


def _sample_vec(arr):
    """全分辨率点采样成 32x32 灰度指纹。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    h, w = arr.shape[:2]
    step_y = max(1, h // (_VEC_GRID * _VEC_STEP_SCALE))
    step_x = max(1, w // (_VEC_GRID * _VEC_STEP_SCALE))
    small = arr[::step_y, ::step_x]
    gray = (small[..., 0].astype(np.uint16) * 299
            + small[..., 1].astype(np.uint16) * 587
            + small[..., 2].astype(np.uint16) * 114) // 1000
    ys = np.linspace(0, gray.shape[0] - 1, _VEC_GRID).astype(int)
    xs = np.linspace(0, gray.shape[1] - 1, _VEC_GRID).astype(int)
    return gray[np.ix_(ys, xs)].astype(np.uint8).tobytes()


def fps_select(vecs, k):
    """最远点采样：返回 k 个下标，帧间内容差异最大化。种子取与其他帧平均距离最大者，避免从时间起点偏向片头。"""
    n = len(vecs)
    if k <= 0:
        return []
    if n <= k:
        return list(range(n))
    dist = [[0.0] * n for _ in range(n)]
    for i in range(n):
        vi = vecs[i]
        for j in range(i + 1, n):
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            vj = vecs[j]
            s = 0
            for a, b in zip(vi, vj):
                # 连续完成中间变量计算以及数值累计，每一步都在为下一句做铺垫
                d = a - b
                s += d * d
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            s = s ** 0.5
            dist[i][j] = dist[j][i] = s
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    seed = max(range(n), key=lambda i: sum(dist[i]))
    selected = [seed]
    min_d = dist[seed][:]
    min_d[seed] = -1
    while len(selected) < k:
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        nxt = max(range(n), key=lambda i: min_d[i])
        selected.append(nxt)
        min_d[nxt] = -1
        for i in range(n):
            if dist[nxt][i] < min_d[i]:
                min_d[i] = dist[nxt][i]
    return sorted(selected)


def safe_stem(video_path):
    """视频文件名净化为安全目录名：中文保留，非法字符换 _。"""
    stem = os.path.splitext(os.path.basename(video_path))[0]
    return re.sub(r'[\\/:*?"<>|]+', "_", stem).strip() or "video"


def _publish_frames(staged, root, stem):
    """完整生成后才发布，已有结果保留在原目录。"""
    stem = stem.rstrip(" .") or "video"
    index = 1
    while True:
        name = stem if index == 1 else f"{stem}_{index}"
        dest = os.path.join(root, name)
        if not os.path.lexists(dest):
            try:
                os.rename(staged, dest)
                return dest
            except FileExistsError:
                pass
        index += 1


class FrameExtractWorker(QThread):
    """逐个视频跑「粗抽 2K -> 遮挡过滤 -> 去重 K」流水线，按视频名分文件夹。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    line = Signal(str)
    video_done = Signal(str, str, int)
    finished_ok = Signal(str)
    error = Signal(str)

    def __init__(self, videos, out_root, keep=50, parent=None):
        # 构造时把运行字段和文件路径存到 self 上，整个对象生命周期都能用
        super().__init__(parent)
        self._videos = list(videos)
        self._out_root = out_root
        self._keep = keep
        self._cancelled = False

    def cancel(self):
        """停止当前解码，保留已发布的成品。"""
        self._cancelled = True

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            ffmpeg = _find_tool("ffmpeg")
            ffprobe = _find_tool("ffprobe")
        except RuntimeError as e:
            self.error.emit(str(e))
            return
        # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
        try:
            os.makedirs(self._out_root, exist_ok=True)
        except OSError as exc:
            self.error.emit(str(exc))
            return
        ok = fail = 0
        for idx, video in enumerate(self._videos, 1):
            if self._cancelled:
                self.line.emit("■ 已取消：剩余视频不再处理")
                break
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            stem = safe_stem(video)
            tmp_dir = None
            self.line.emit(f"[{idx}/{len(self._videos)}] {os.path.basename(video)} 切帧中 ...")
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                tmp_dir = tempfile.mkdtemp(prefix="frames-", dir=self._out_root)
                def stopped():
                    return self._cancelled or self.isInterruptionRequested()

                names = uniform_extract(ffmpeg, ffprobe, video, tmp_dir,
                                        self._keep * _COARSE_RATIO, should_stop=stopped)
                clean = []
                blocked = 0
                with closing(_decode_sequence(ffmpeg, tmp_dir, names, stopped)) as sequence:
                    for name, rgb in sequence:
                        is_clean, vec = analyze_frame(rgb)
                        if is_clean:
                            clean.append((name, vec))
                        else:
                            blocked += 1
                self.line.emit(f"  遮挡过滤: {len(names)} -> {len(clean)} 张干净"
                               f"（剔除 {blocked} 张人/球杆入画）")
                if not clean:
                    raise ValueError("没有一帧画面干净（无台呢或全程遮挡）")
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                vecs = [v for _, v in clean]
                keep_idx = fps_select(vecs, self._keep)
                staged = os.path.join(tmp_dir, "result")
                os.mkdir(staged)
                for rank, i in enumerate(keep_idx, 1):
                    shutil.copyfile(os.path.join(tmp_dir, clean[i][0]),
                                    os.path.join(staged, f"train_{rank:04d}.jpg"))
                if stopped():
                    raise InterruptedError("任务已取消")
                final_dir = _publish_frames(staged, self._out_root, stem)
                kept = len(keep_idx)
                if kept < self._keep:
                    self.line.emit(f"  ⚠ 干净帧不足 {self._keep} 张，实际保留 {kept} 张")
                # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
                self.video_done.emit(os.path.basename(video), final_dir, kept)
                self.line.emit(f"  ✔ {stem}: 保留 {kept} 张")
                ok += 1
            except InterruptedError:
                self.line.emit("已取消切帧")
                break
            except Exception as e:
                # 单个视频失败不拖垮整批：记录后继续下一个
                fail += 1
                self.line.emit(f"  ✘ {stem}: {e}")
            finally:
                if tmp_dir:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
        # 先把中间变量计算准备好，再接着处理结果通知，几步连着做完
        summary = f"完成: 成功 {ok} 个视频, 失败 {fail} 个 -> {self._out_root}"
        self.line.emit(f"✔ {summary}")
        if ok == 0:
            self.error.emit(summary)
        else:
            self.finished_ok.emit(self._out_root)
