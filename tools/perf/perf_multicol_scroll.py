# -*- coding: utf-8 -*-
"""多列表格上下滚动流畅度对比 harness（支持低性能 CPU 争用模拟）

测量口径（全部在真实 Qt 事件循环内用 PreciseTimer 驱动）：
- 输入模型：1.2s 内每 16ms 注入一档连续向下滚轮（angleDelta=-120），随后停止注入；
  表格造 600 行压力数据，保证测量期间不触底/触顶截断。
- 指标：
  1. 真实 FPS / 帧间隔 P50、P95 / >33.3ms 卡顿帧占比（直接统计 viewport QPaintEvent）；
  2. 松手尾长与尾滑距离：停止注入滚轮后滚动条继续滑行的毫秒数与像素数；
  3. 本进程实测 CPU 时间占比（time.process_time() / wall）：用于验证低性能模拟档位是否真实生效。

低性能模拟原理（不用 sleep 假延迟，不碰系统电源计划，不依赖 JobObject CpuRate）：
- 把本进程钉在指定逻辑核（--pin-core，默认 20），并在同一逻辑核上启动 N 个同优先级
  纯 CPU 争用子进程（--cpu-contenders N）。Windows 调度器让同优先级同核进程轮转时间片，
  本进程真实可用单核吞吐随之降为约 1/(N+1)（实测 process_time 占比自证）：
    N=0：满核（开发基准机 Ryzen 9 9950X 单核 ~5.7GHz）；
    N=1：约 50% 单核吞吐 ≈ i5-8700 满睿频单核（4.6GHz Coffee Lake）或 i3-8100 空闲机；
    N=2：约 28%~33% 单核吞吐 ≈ i3-8100（3.6GHz 无睿频）叠加办公后台抢占后的有效算力。
- 配合 --scale 1.25（办公机常见 125% 缩放）放大逻辑像素光栅面积（×1.56）。
- 边界声明：该模拟削减的是 CPU 算力；iGPU（UHD 630）的 DWM 硬件合成差异与内存带宽差异
  不能靠 CPU 争用完全复现，离线/沙箱结果仅作相对趋势对照，真机仍需复核。

对照档位（仅内存切换，绝不写 config/database）：
- ``before``：模拟修复前——普通 qfw ``TableItemDelegate``（旧 ``_ReadOnlySelectDelegate``
  未重写 paint，绘制与之一致）；平滑开时恢复库原生 ``LINEAR`` FixedStep 队列；blit 关。
- ``after``：当前生产代码——管理只读委托（继承 ``LeanTableDelegate``）/ 轻量委托
  + ``core.perf.apply_table_smooth_mode``（统一时间驱动单目标引擎，blit 默认关）。

用法（仓库根目录）：
  python tools/perf/perf_multicol_scroll.py --cpu-contenders 0 --scale 1.0
  python tools/perf/perf_multicol_scroll.py --cpu-contenders 1 --scale 1.25
  python tools/perf/perf_multicol_scroll.py --cpu-contenders 2 --scale 1.25
  python tools/perf/perf_multicol_scroll.py --platform offscreen --cols 12,24
产物：tools/_scratch/perf_multicol_scroll_<platform>_cc<N>_s<scale>.txt（gitignore）
"""
import os
import os as _os
import sys
import argparse
import subprocess
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# ---- Qt 运行时引导（须在 import PySide6 前） ----
import importlib.util as _qt_iu
_qt_handles = []
try:
    _qt_spec = _qt_iu.find_spec("PySide6")
    if _qt_spec is not None:
        _qt_locs = list(getattr(_qt_spec, "submodule_search_locations", None) or [])
        if _qt_locs:
            _qt_pkg = _qt_locs[0]
            for _d in (_qt_pkg, _os.path.dirname(_qt_pkg),
                       _os.path.join(_os.environ.get("SystemRoot", r"C:\Windows"), "System32")):
                if _os.path.isdir(_d):
                    try:
                        _qt_handles.append(_os.add_dll_directory(_d))
                    except OSError:
                        pass
            _os.environ["QT_PLUGIN_PATH"] = _os.path.join(_qt_pkg, "plugins")
            _os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH",
                                   _os.path.join(_qt_pkg, "plugins", "platforms"))
except Exception:
    pass

_ap = argparse.ArgumentParser()
_ap.add_argument("--platform", default="windows", choices=["windows", "offscreen"],
                 help="windows=真实桌面/字体/DWM 口径；offscreen=纯软件离线口径")
_ap.add_argument("--scale", type=float, default=1.0,
                 help="QT_SCALE_FACTOR（在系统缩放之外叠加的像素缩放倍率）")
_ap.add_argument("--win", default="1500x850", help="窗口逻辑尺寸 WxH")
_ap.add_argument("--cols", default="12,24,40,60", help="通用表列数扫描列表")
_ap.add_argument("--duration", type=float, default=1.2, help="每轮连续滚轮注入时长（秒）")
_ap.add_argument("--cpu-contenders", type=int, default=0,
                 help="同逻辑核纯 CPU 争用进程数：0=不降速，1≈50%%单核吞吐，2≈30%%单核吞吐")
_ap.add_argument("--pin-core", type=int, default=20,
                 help="--cpu-contenders > 0 时把测试进程与负载进程共同钉在该逻辑核号上")
_args = _ap.parse_args()

if _args.platform == "offscreen":
    _os.environ["QT_QPA_PLATFORM"] = "offscreen"
else:
    _os.environ.pop("QT_QPA_PLATFORM", None)
_os.environ["QT_SCALE_FACTOR"] = str(_args.scale)

# tools/perf/ → 上溯三层 = 仓库根
ROOT = _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

OUT_DIR = _os.path.join(ROOT, "tools", "_scratch")
APP_DIR = _os.path.join(OUT_DIR, "perf_mcol_appdir")
_os.makedirs(APP_DIR, exist_ok=True)

# 争用负载进程代码：先自钉核并打印 READY 再进入计算循环；最长存活 300s 自毁兜底，
# 防止父进程异常退出时留下孤儿进程长期占用 CPU。禁止用纯 pass 空循环（部分环境不计 load）。
_WORKER_CODE = (
    "import sys, time, ctypes, ctypes.wintypes as wt\n"
    "k = ctypes.windll.kernel32\n"
    "k.SetProcessAffinityMask.argtypes = [wt.HANDLE, ctypes.c_size_t]\n"
    "k.GetCurrentProcess.restype = wt.HANDLE\n"
    "k.SetProcessAffinityMask(k.GetCurrentProcess(), 1 << int(sys.argv[1]))\n"
    "print('READY', flush=True)\n"
    "t_end = time.perf_counter() + 300.0\n"
    "while time.perf_counter() < t_end:\n"
    "    x = 0\n"
    "    for i in range(10000):\n"
    "        x += i * i\n"
)


def calibrate_throughput(core, seconds=0.35):
    """在当前已设置的 CPU 亲和性下测纯整数循环吞吐（次/秒），标定争用前后真实算力比"""
    t0 = time.perf_counter()
    n = 0
    while time.perf_counter() - t0 < seconds:
        x = 0
        for i in range(2000):
            x += i * i
        n += 2000
    return n / max(1e-6, time.perf_counter() - t0)


def start_cpu_contention(n_contenders, core):
    """把当前进程与 N 个争用子进程共同钉到 core，返回子进程列表（由调用方负责清理）"""
    import ctypes
    import ctypes.wintypes as wt
    procs = []
    try:
        for _ in range(n_contenders):
            p = subprocess.Popen([sys.executable, "-c", _WORKER_CODE, str(core)],
                                 stdout=subprocess.PIPE, text=True)
            procs.append(p)
        # 等所有子进程都就绪（打印 READY）再启动基准，保证从第一帧起就有争用
        for p in procs:
            line = p.stdout.readline().strip()
            if line != "READY":
                raise RuntimeError(f"CPU 争用子进程启动异常: {line!r}")
        k = ctypes.windll.kernel32
        k.SetProcessAffinityMask.argtypes = [wt.HANDLE, ctypes.c_size_t]
        k.GetCurrentProcess.restype = wt.HANDLE
        if not k.SetProcessAffinityMask(k.GetCurrentProcess(), 1 << core):
            raise RuntimeError("设置本进程 CPU 亲和性失败")
        return procs
    except Exception:
        for p in procs:
            p.terminate()
        raise


def stop_cpu_contention(procs):
    for p in procs:
        try:
            p.terminate()
        except OSError:
            pass
    for p in procs:
        try:
            p.wait(timeout=5)
        except Exception:
            pass


_contenders = []
_throughput_note = "未启用 CPU 争用（满速）"
if _args.cpu_contenders > 0 and _args.platform != "offscreen":
    import ctypes as _ct
    import ctypes.wintypes as _wt
    _k = _ct.windll.kernel32
    _k.SetProcessAffinityMask.argtypes = [_wt.HANDLE, _ct.c_size_t]
    _k.GetCurrentProcess.restype = _wt.HANDLE
    _k.SetProcessAffinityMask(_k.GetCurrentProcess(), 1 << _args.pin_core)
    _solo_rate = calibrate_throughput(_args.pin_core)
    _contenders = start_cpu_contention(_args.cpu_contenders, _args.pin_core)
    _busy_rate = calibrate_throughput(_args.pin_core)
    _ratio = _busy_rate / _solo_rate if _solo_rate > 0 else 0.0
    _throughput_note = (
        f"CPU 吞吐标定（核心 #{_args.pin_core}）：无争用 {_solo_rate/1e6:.2f}M ops/s → "
        f"争用后 {_busy_rate/1e6:.2f}M ops/s = 满核的 {_ratio*100:.1f}%（降速 {_solo_rate/max(1.0,_busy_rate):.2f}x）")

from PySide6.QtCore import Qt, QPoint, QObject, QEvent, QTimer, QEventLoop, Signal  # noqa: E402
from PySide6.QtGui import QWheelEvent, QCursor, QFont, QColor  # noqa: E402
from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QTableWidgetItem,  # noqa: E402
                              QLabel, QAbstractItemView)

# ---- 数据与配置隔离：不连 MySQL、不碰真实 tables.db、不写 config/*.json ----
from database import backend, table_db  # noqa: E402
backend._mysql_settings_cache = {"enabled": False}
table_db.DB_PATH = _os.path.join(APP_DIR, "perf_mcol.db")
table_db._conn = None

import core.app_paths  # noqa: E402
core.app_paths.get_app_dir = lambda: APP_DIR

import core.app_settings as app_settings  # noqa: E402
app_settings.get_domain = lambda name: {}
app_settings.set = lambda *a, **k: None
app_settings.set_value = lambda *a, **k: None
app_settings.remove = lambda *a, **k: None
app_settings.get = lambda *a, **k: None
app_settings.update_domain = lambda *a, **k: True

app = QApplication(sys.argv)
app.setFont(QFont("Microsoft YaHei", 9))

import core.perf as perf  # noqa: E402
perf.patch_table_hover_repaint()
perf.patch_lean_table_delegate()
perf._table_blit_enabled = False
perf.patch_table_scroll_blit()

from qfluentwidgets import TableWidget, SmoothMode  # noqa: E402
from qfluentwidgets.components.widgets.table_view import TableItemDelegate  # noqa: E402
from core.lean_table_delegate import LeanTableDelegate  # noqa: E402
from windows.management.common import _ReadOnlySelectDelegate  # noqa: E402


class _DummyWorker(QObject):
    """阻断后台 DB/网络 Worker：只满足构造期 connect 与 isRunning 调用"""

    result_ready = Signal(object)
    error = Signal(str)

    def __init__(self, *a, **k):
        super().__init__()

    def start(self):
        pass

    def isRunning(self):
        return False

    def requestInterruption(self):
        pass


class _PaintMon(QObject):
    def __init__(self, vp):
        super().__init__(vp)
        self.ts = []
        vp.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if obj is self.parent() and ev.type() == QEvent.Type.Paint:
            self.ts.append(time.perf_counter())
        return False


def _loop_ms(ms):
    lp = QEventLoop()
    QTimer.singleShot(int(ms), lp.quit)
    lp.exec()


def set_smooth_before(table, smooth_on):
    """恢复修复前非售后平滑行为：库原生 LINEAR / NO_SMOOTH（不挂实例级 wheelEvent）"""
    import types
    from qfluentwidgets.common.smooth_scroll import SmoothScroll
    mode = SmoothMode.LINEAR if smooth_on else SmoothMode.NO_SMOOTH
    for attr in ("verticalSmoothScroll", "horizonSmoothScroll"):
        ss = getattr(table.scrollDelagate, attr, None)
        if ss is None:
            continue
        ss.setSmoothMode(mode)
        ss.wheelEvent = types.MethodType(SmoothScroll.wheelEvent, ss)


def measure(table, before, smooth_on, duration_s=None):
    """单向连续滚轮输入测真实帧率，松手后采样 sb 测尾长与过冲滑距，并记录 CPU 时间占比"""
    dur = duration_s or _args.duration
    if before:
        set_smooth_before(table, smooth_on)
    else:
        perf._table_smooth_enabled = bool(smooth_on)
        perf._panel_table_overrides = {}
        perf._acrylic_enabled = True
        perf._animation_enabled = True
        perf._lean_delegate_enabled = True
        perf.apply_table_smooth_mode(table, panel="management")
    perf._table_blit_enabled = False

    sb = table.verticalScrollBar()
    vp = table.viewport()
    sb.setValue(0)
    vp.repaint()
    _loop_ms(140)
    pos = QPoint(min(240, vp.width() // 3), min(180, vp.height() // 3))
    if _args.platform != "offscreen":
        QCursor.setPos(vp.mapToGlobal(pos))
    _loop_ms(80)
    sb.setValue(0)
    _loop_ms(60)

    mon = _PaintMon(vp)
    t0 = time.perf_counter()
    c0 = time.process_time()
    samples = [(t0, sb.value())]
    timer = QTimer()
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(16)
    stopped = [False]

    def on_tick():
        now = time.perf_counter()
        samples.append((now, sb.value()))
        if stopped[0]:
            return
        ev = QWheelEvent(pos, vp.mapToGlobal(pos), QPoint(0, 0), QPoint(0, -120),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                         Qt.ScrollPhase.ScrollUpdate, False)
        QApplication.sendEvent(vp, ev)

    timer.timeout.connect(on_tick)
    timer.start()
    lp = QEventLoop()
    QTimer.singleShot(int(dur * 1000), lp.quit)
    lp.exec()
    stop_ts = time.perf_counter()
    stopped[0] = True
    val_at_stop = sb.value()

    tail_deadline = stop_ts + 2.5
    last_move_t = stop_ts
    prev_v = sb.value()
    while time.perf_counter() < tail_deadline:
        _loop_ms(10)
        v = sb.value()
        now = time.perf_counter()
        samples.append((now, v))
        if v != prev_v:
            prev_v = v
            last_move_t = now
        elif now - last_move_t >= 0.08:
            break
    timer.stop()
    _loop_ms(40)
    mon.deleteLater()

    wall_main = stop_ts - t0
    cpu_share = (time.process_time() - c0) / wall_main if wall_main > 0 else 1.0
    ts = sorted(x for x in mon.ts if t0 <= x <= t0 + dur)
    ivs = [(ts[i + 1] - ts[i]) * 1000.0 for i in range(len(ts) - 1)]
    ivs_s = sorted(ivs) if ivs else [999.0]
    p50 = ivs_s[len(ivs_s) // 2]
    p95 = ivs_s[min(len(ivs_s) - 1, int(len(ivs_s) * 0.95))]
    jank = sum(1 for x in ivs if x > 33.3) / max(1, len(ivs))
    # 输入期实际移动时间占比（衡量「手在滚但画面不动」的冻结时间）
    tail_ms = max(0.0, (last_move_t - stop_ts) * 1000.0)
    coast_px = max(0, sb.value() - val_at_stop)
    return {
        "fps": len(ts) / dur, "p50": p50, "p95": p95, "jank": jank,
        "tail_ms": tail_ms, "coast_px": coast_px, "cpu_share": cpu_share,
        "moved_px_in_input": max((v for t_, v in samples if t_ <= t0 + dur), default=0),
    }


def make_generic(cols, col_w, w, h):
    host = QWidget()
    if _args.platform != "offscreen":
        host.setWindowFlags(host.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
    host.setStyleSheet("background: #202022;")
    lay = QVBoxLayout(host)
    lay.setContentsMargins(8, 8, 8, 8)
    lay.setSpacing(4)
    bar = QLabel("工具栏区域模拟")
    bar.setFixedHeight(30)
    lay.addWidget(bar)
    t = TableWidget(host)
    t.setRowCount(600)
    t.setColumnCount(cols)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(36)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
    lay.addWidget(t, 1)
    for r in range(600):
        for c in range(cols):
            t.setItem(r, c, QTableWidgetItem(f"球房{c} 备注文本 {r} 行内容"))
            t.setColumnWidth(c, col_w)
    host.resize(w, h)
    host.move(120, 80)
    host.show()
    app.processEvents()
    return host, t


_LINES = []


def out(s=""):
    print(s, flush=True)
    _LINES.append(s)


def print_row(tag, m):
    out(f"  {tag:22s} | FPS {m['fps']:5.1f} | P50 {m['p50']:5.1f}ms | P95 {m['p95']:6.1f}ms | "
        f">33ms {m['jank']*100:3.0f}% | 输入期位移 {m['moved_px_in_input']:5.0f}px | "
        f"松手尾 {m['tail_ms']:4.0f}ms/再滑 {m['coast_px']:5.0f}px")


def main():
    lines = _LINES

    w, h = (int(x) for x in _args.win.lower().split("x"))
    out(f"platform={_args.platform} scale={_args.scale} win={w}x{h} "
        f"screen_dpr={app.primaryScreen().devicePixelRatio()} duration={_args.duration}s "
        f"cpu_contenders={_args.cpu_contenders} pin_core={_args.pin_core if _contenders else 'none'}")
    out("CPU 档位：" + _throughput_note)
    out("输入模型：持续时间内每 16ms 注入一档向下滚轮(angleDelta=-120)，随后停止注入观察滑停尾长与尾滑距离。")
    out("before = 修复前（qfw TableItemDelegate + 库原生 LINEAR/NO_SMOOTH，blit 关）；"
        "after = 修复后生产代码（轻量缓存委托 + 时间驱动平滑引擎，blit 默认关）。")

    import windows.management.common as mg_common
    mg_common._DBQueryWorker = _DummyWorker
    import windows.management.table_page as tp_mod
    tp_mod._DBQueryWorker = _DummyWorker
    tp_mod.TableFetchWorker = _DummyWorker
    tp_mod.SnookerOmFetchWorker = _DummyWorker

    samples_text = [
        "289-01", "华东旗舰台球俱乐部（人民广场店）", "运行中",
        "备注：3号台相机偶有偏移，需周五巡检确认水平仪与标定板状态", "CamPass@2026",
        "88012345", "19755", "SNK-2026-00891", "DEV-SH-00992381", "200070-20061-100836",
        "在线", "操作",
    ]
    out("\n[1] 球桌页 TablePage 全链（可见列同时铺满视口）")
    for keep_cols in (3, 12):
        fit_w = max(90, int((w - 160) / keep_cols))
        for smooth_on in (True, False):
            out(f"  -- 可见 {keep_cols} 列（列宽 {fit_w}px）/ 平滑 {'开' if smooth_on else '关'} --")
            for before in (True, False):
                page = tp_mod.TablePage()
                if _args.platform != "offscreen":
                    page.setWindowFlags(page.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
                t = page._table
                t.setItemDelegate(TableItemDelegate(t) if before else _ReadOnlySelectDelegate(t))
                t.blockSignals(True)
                t.setRowCount(600)
                for c in range(t.columnCount()):
                    t.setColumnWidth(c, fit_w)
                for r in range(600):
                    for c in range(t.columnCount()):
                        it = QTableWidgetItem(samples_text[c % len(samples_text)])
                        if c == 2:
                            it.setForeground(QColor("#107c10" if r % 3 else "#d13438"))
                        t.setItem(r, c, it)
                for c in range(t.columnCount()):
                    t.setColumnHidden(c, c >= keep_cols)
                t.blockSignals(False)
                page.resize(w, h)
                page.move(120, 80)
                page.show()
                app.processEvents()
                m = measure(t, before, smooth_on)
                print_row(f"{'before' if before else 'after '} {keep_cols}列", m)
                page.close()
                page.deleteLater()
                app.processEvents()

    out("\n[2] 通用 qfw TableWidget 列数压力扫描（全部列同时可见，列宽缩放适配视口）")
    cols_list = [int(x) for x in _args.cols.split(",") if x.strip()]
    for ncols in cols_list:
        col_w = max(24, int((w - 120) / max(1, ncols)))
        for smooth_on in (False, True):
            out(f"  -- {ncols} 列（单列宽 {col_w}px）/ 平滑 {'开' if smooth_on else '关'} --")
            for before in (True, False):
                host, t = make_generic(ncols, col_w, w, h)
                t.setItemDelegate(TableItemDelegate(t) if before else LeanTableDelegate(t))
                m = measure(t, before, smooth_on)
                print_row(f"{'before' if before else 'after(Lean)'} {ncols}列", m)
                host.close()
                host.deleteLater()
                app.processEvents()

    dst = _os.path.join(
        OUT_DIR,
        f"perf_multicol_scroll_{_args.platform}_cc{_args.cpu_contenders}_s{_args.scale:g}.txt")
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    out(f"结果已写入 {dst}")


if __name__ == "__main__":
    try:
        main()
    finally:
        stop_cpu_contention(_contenders)
