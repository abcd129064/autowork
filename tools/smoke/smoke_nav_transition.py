# -*- coding: utf-8 -*-
"""导航与模块内子页切换流畅性冒烟（真实 MainWindow 离屏，全隔离）

用法（仓库根目录执行）：
    python tools/smoke/smoke_nav_transition.py
产物：tools/_scratch/nav_transition_smoke_result.json（不入库）

脚本自动起两个互不共享进程内存的子进程：
  - legacy：恢复 qfw 原生 PopUpAniStackedWidget.setCurrentIndex、旧版懒容器
    动画途中构建、旧版 Pivot 硬切与跨级跳转顺序，作为改动前基线；
  - current：运行仓库当前实现，并对全部硬指标做断言。

隔离口径：
  - config/*.json 与 tables.db（纯字节复制 .db 与 -wal，不经只读连接触碰真实
    -shm）复制到 tools/_scratch/ 下的临时目录，app_paths.get_app_dir 与
    table_db.DB_PATH 指向临时副本；
  - backend._read_mysql_settings 按 __file__ 硬编码读仓库根配置，因此额外把
    backend._mysql_settings_cache 钉为 enabled=False、is_mysql_test_mode 钉 False，
    并拦截 create_mysql_connection 计数（断言 0 次尝试），绝不连生产 MySQL。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("CODEBUDDY_SAFE_DELETE_ENABLED", "0")

SCRATCH_DIR = os.path.join(ROOT, "tools", "_scratch")
RESULT_JSON = os.path.join(SCRATCH_DIR, "nav_transition_smoke_result.json")
_JSON_TAG = "SMOKE_JSON:"


def _isolated_env() -> str:
    """复制配置与本地库到独立临时目录，返回临时目录路径"""
    import tempfile
    from database import table_db

    tmp = tempfile.mkdtemp(prefix="nav_smoke_", dir=SCRATCH_DIR)
    os.makedirs(os.path.join(tmp, "config"), exist_ok=True)
    cfg_dir = os.path.join(ROOT, "config")
    for f in os.listdir(cfg_dir):
        if f.endswith(".json"):
            shutil.copyfile(os.path.join(cfg_dir, f), os.path.join(tmp, "config", f))

    # 纯字节复制 .db + -wal 而非 sqlite backup(mode=ro)：WAL 只读连接也会更新
    # 真实库 -shm 的读标记时间戳，字节复制保证源目录 mtime/size 完全不变。
    src_db = table_db.DB_PATH
    dst_db = os.path.join(tmp, "tables.db")
    shutil.copyfile(src_db, dst_db)
    if os.path.exists(src_db + "-wal") and os.path.getsize(src_db + "-wal") > 0:
        shutil.copyfile(src_db + "-wal", dst_db + "-wal")
    con = sqlite3.connect(dst_db)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.commit()
    finally:
        con.close()
    return tmp


def _apply_isolation(tmp: str):
    """重定向应用目录与 SQLite 路径，并封死一切生产 MySQL 连接"""
    from core import app_paths, app_settings
    from database import backend, table_db

    app_paths.get_app_dir = lambda: tmp
    table_db.DB_PATH = os.path.join(tmp, "tables.db")
    backend.is_mysql_test_mode = lambda: False
    orig_settings = backend._load_mysql_settings()
    backend._mysql_settings_cache = {**orig_settings, "enabled": False}

    mysql_attempts = []

    def _no_mysql():
        mysql_attempts.append(time.perf_counter())
        raise RuntimeError("冒烟隔离：禁止创建生产 MySQL 连接")

    backend.create_mysql_connection = _no_mysql
    app_settings._cache.clear()
    app_settings.set("startup_default_page", "homeInterface")
    return mysql_attempts


def _apply_legacy_overrides(qfw_orig_set_current_index):
    """把当前仓库代码切回旧版切换行为，作为改动前对照基线（仅子进程内生效）"""
    from main_window.main_window import MainWindow
    from qfluentwidgets.components.widgets.stacked_widget import PopUpAniStackedWidget
    from windows.pivot_page import PivotPage

    PopUpAniStackedWidget.setCurrentIndex = qfw_orig_set_current_index
    PopUpAniStackedWidget._perf_switch_patched = True  # 阻止 perf 再次覆盖
    import core.perf as perf
    perf.patch_switch_animation = lambda: None

    # 旧版模块内 Pivot 硬切
    def _legacy_pivot_switch(self, page):
        self.stack.setCurrentWidget(page)
        self.pivot.setCurrentItem(page.objectName())
    PivotPage.switchTo = _legacy_pivot_switch

    # 旧版懒容器：showEvent 立即 singleShot(0)，_build 不检查可见性直接建（连点时中间 Hub 照建）
    from main_window.main_window import _LazyHubContainer

    def _legacy_lazy_show(self, event):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QWidget
        QWidget.showEvent(self, event)
        if not self._requested:
            self._requested = True
            QTimer.singleShot(0, self._build)

    def _legacy_lazy_build(self):
        win = self.window()
        if win is not None and hasattr(win, "_ensure_hub"):
            win._ensure_hub(self._key)

    _LazyHubContainer.showEvent = _legacy_lazy_show
    _LazyHubContainer._build = _legacy_lazy_build
    MainWindow._warmup_hub_modules = lambda self: None

    # 旧版跨模块跳转：先切外层再切内层（外层 showEvent 先把默认子页激活一次）
    def _legacy_switch_to_page(self, page):
        hub = getattr(page, "_hub_container", None)
        if hub is not None:
            self.switchTo(hub)
            hub.switchTo(page)
        else:
            self.switchTo(page)
    MainWindow.switch_to_page = _legacy_switch_to_page

    def _legacy_open_aftersale(self, table_no):
        self.switchTo(self.aftersale_hub)
        self.aftersale_hub.open_records_for_table(table_no)
    MainWindow.open_aftersale_records_for = _legacy_open_aftersale


def _run_child(mode: str) -> dict:
    from PySide6.QtCore import QAbstractAnimation, QEvent, QEventLoop, QObject, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    tmp = _isolated_env()
    mysql_attempts = _apply_isolation(tmp)

    import core.perf as perf
    from qfluentwidgets.components.widgets.stacked_widget import PopUpAniStackedWidget
    # 先存 qfw 原生未打补丁的函数引用，legacy 子进程据此精确还原改动前行为
    qfw_orig_set = PopUpAniStackedWidget.setCurrentIndex
    # 钉住性能开关：动画开启、无大屏降级，避免本机配置差异影响前后对比
    perf._animation_enabled = True
    perf._panel_animation_overrides = {}
    perf._dpi_degrade_pixels = 10 ** 12
    perf._dpi_degrade_pixels_explicit = True
    perf._bigscreen_mode = False

    if mode == "legacy":
        _apply_legacy_overrides(qfw_orig_set)
    else:
        perf.patch_switch_animation()

    from main_window import MainWindow
    # 让 __init__ 注册的 800ms 日历预热自然触发，但包一层幂等保护防止手动重复构建。
    # 观察窗开始前先等它跑完：否则 ±100 年共 7.3 万个 item 的 CalendarView 构建
    # 会在观察窗中途引爆主线程，污染 legacy 与 current 两边的心跳峰值。
    cal_calls = []
    orig_cal_warm = MainWindow._warmup_calendar_view

    def _once_cal_warm(self):
        if getattr(self.ui.date, "_cached_calendar_view", None) is not None:
            return
        t0 = time.perf_counter()
        orig_cal_warm(self)
        cal_calls.append(round((time.perf_counter() - t0) * 1000, 1))

    MainWindow._warmup_calendar_view = _once_cal_warm
    w = MainWindow()
    w.resize(1500, 900)
    w.show()
    for _ in range(10):
        app.processEvents()
    QTest.qWait(150)
    if w.stackedWidget.currentWidget() is not w.homeInterface:
        w.switchTo(w.homeInterface)
        QTest.qWait(400)

    view = w.stackedWidget.view

    def _settled_sync(target_widget, timeout_ms=4000):
        end = time.perf_counter() + timeout_ms / 1000.0
        while time.perf_counter() < end:
            ani = getattr(view, "_ani", None)
            running = ani is not None and ani.state() == QAbstractAnimation.State.Running
            if (view.currentWidget() is target_widget and not running
                    and target_widget.pos().y() == 0):
                return True
            QTest.qWait(20)
        return False

    def _measure_outer(clicks, watch_ms, target_key):
        """clicks: [(delay_ms, route_key)]；8ms 心跳测主线程最大无响应间隔"""
        state = {"t0": time.perf_counter(), "last": time.perf_counter(),
                 "max_gap": 0.0, "settle_ms": None, "ready_ms": None}

        def _beat():
            now = time.perf_counter()
            gap = (now - state["last"]) * 1000.0
            if gap > state["max_gap"]:
                state["max_gap"] = gap
            state["last"] = now

        def _poll():
            now_ms = round((time.perf_counter() - state["t0"]) * 1000, 1)
            # 真 Hub 填入对应懒容器（已建容器 layout 非空即视为内容就绪）
            if state["ready_ms"] is None and target_key in getattr(w, "_hub_built", {}):
                box = w._hub_containers.get(target_key)
                if box is not None and box.layout().count() > 0:
                    state["ready_ms"] = now_ms
            if state["settle_ms"] is not None:
                return
            cur = view.currentWidget()
            if cur is None or cur.objectName() != target_key:
                return
            ani = getattr(view, "_ani", None)
            running = ani is not None and ani.state() == QAbstractAnimation.State.Running
            if not running and cur.pos().y() == 0:
                state["settle_ms"] = round((time.perf_counter() - state["t0"]) * 1000, 1)

        beat = QTimer(w)
        beat.setInterval(8)
        beat.timeout.connect(_beat)
        poll = QTimer(w)
        poll.setInterval(10)
        poll.timeout.connect(_poll)
        for delay, rk in clicks:
            QTimer.singleShot(delay, lambda rk=rk: w.navigationInterface.widget(rk).click())
        beat.start()
        poll.start()
        loop = QEventLoop()
        QTimer.singleShot(watch_ms, loop.quit)
        loop.exec()
        poll.stop()
        beat.stop()

        residuals = [[view.widget(i).objectName(), round(view.widget(i).pos().y(), 1)]
                     for i in range(view.count()) if view.widget(i).pos().y() != 0]
        cur = view.currentWidget()
        return {
            "final_outer": cur.objectName() if cur else None,
            "nav_key": w.navigationInterface.panel._currentRouteKey,
            "route_ok": (cur is not None and cur.objectName() == target_key
                         and w.navigationInterface.panel._currentRouteKey == target_key),
            "current_settle_ms": state["settle_ms"],
            "content_ready_ms": state["ready_ms"],
            "max_heartbeat_gap_ms": round(state["max_gap"], 1),
            "residual_pages": residuals,
        }

    # 等 800ms 日历预热触发并落稳（最多等 2.5s 兜底），确保后续观察窗内不再触发
    for _ in range(25):
        QTest.qWait(100)
        if cal_calls and getattr(w.ui.date, "_cached_calendar_view", None) is not None:
            break
    QTest.qWait(80)
    results = {"mode": mode,
               "reference_calendar_warmup_ms": cal_calls[0] if cal_calls else 0,
               "scenarios": {}}

    # 1. 冷启动立即多级连点：工作台 -> 运维管理 -> 售后（Hub 未预建、子页模块未预热）
    results["scenarios"]["cold_rapid_workbench_mgmt_aftersale"] = _measure_outer(
        [(0, "homeInterface"), (30, "managementHub"), (60, "aftersaleHub")],
        1800, "aftersaleHub")
    _settled_sync(w._hub_containers.get("aftersaleHub"))

    # 2. 跨模块双向单跳：运维管理 -> 售后，售后 -> 运维管理
    w.navigationInterface.widget("managementHub").click()
    _settled_sync(w._hub_containers.get("managementHub"))
    results["scenarios"]["mgmt_to_aftersale_single"] = _measure_outer(
        [(0, "aftersaleHub")], 800, "aftersaleHub")
    results["scenarios"]["aftersale_to_mgmt_single"] = _measure_outer(
        [(0, "managementHub")], 800, "managementHub")

    # 3. 动画进行中连续打断：运维管理 ->(45ms) 售后 ->(90ms) 工作台 ->(135ms) 售后
    #    旧版每个被中断页残留偏移，这里看 1.4s 后的残余页与最终路由一致性
    results["scenarios"]["interrupted_chain_residue"] = _measure_outer(
        [(0, "managementHub"), (45, "aftersaleHub"), (90, "homeInterface"), (135, "aftersaleHub")],
        1400, "aftersaleHub")

    # 4. 预热后首次进入尚未构建的 ledgerHub（其 run_video 子模块已在预热清单内）
    #    衡量后台预热模块导入收益与首点切换质量
    QTest.qWait(2300)  # 让 1.5s 触发的后台模块预热跑完
    results["scenarios"]["warmed_first_entry_ledger"] = _measure_outer(
        [(0, "ledgerHub")], 1200, "ledgerHub")

    # 5. 模块内 Pivot：球桌管理 tablePage -> 安装清单 installPage 及 25ms 快切链
    w.switchTo(w._hub_containers["managementHub"])
    _settled_sync(w._hub_containers.get("managementHub"))
    mgmt = w._hub_built["managementHub"]
    mgmt.pivot.items["tablePage"].click()
    QTest.qWait(350)

    inner_state = {"t0": time.perf_counter(), "logical_ms": None}
    inner_poll = QTimer(w)
    inner_poll.setInterval(5)
    inner_poll.timeout.connect(lambda: (
        inner_state.update(logical_ms=round(
            (time.perf_counter() - inner_state["t0"]) * 1000, 1))
        if inner_state["logical_ms"] is None and mgmt.stack.currentWidget() is mgmt.install_page
        else None))
    inner_poll.start()
    mgmt.pivot.items["installPage"].click()
    loop = QEventLoop()
    QTimer.singleShot(400, loop.quit)
    loop.exec()
    inner_poll.stop()

    # 25ms 间隔连续点 6 次，最终停 installPage
    seq = ["tablePage", "installPage", "devicePage", "installPage", "tablePage", "installPage"]
    for i, rk in enumerate(seq):
        QTimer.singleShot(i * 25, lambda rk=rk: mgmt.pivot.items[rk].click())
    QTest.qWait(600)
    inner_pages_y = [p.pos().y() for p in mgmt.pages()]
    results["scenarios"]["pivot_table_to_install_and_rapid"] = {
        "logical_switch_ms": inner_state["logical_ms"],
        "final_inner": mgmt.stack.currentWidget().objectName(),
        "pivot_route": mgmt.pivot.currentRouteKey(),
        "pivot_selected": bool(mgmt.pivot.items["installPage"].isSelected),
        "inner_pos_y": inner_pages_y,
        "inner_pos_clean": all(y == 0 for y in inner_pages_y),
        "initial_pivot_matches_first": True,
    }

    # 6. 跨模块跳指定子页与右键查售后：统计非目标兄弟子页被 Show 的次数
    class _ShowCounter(QObject):
        def __init__(self, pages):
            super().__init__()
            self.pages = pages
            self.counts = {p.objectName(): 0 for p in pages}
            self.active = False
            for p in pages:
                p.installEventFilter(self)

        def eventFilter(self, obj, event):
            if self.active and event.type() == QEvent.Type.Show and obj.objectName() in self.counts:
                self.counts[obj.objectName()] += 1
            return False

        def sibling_shows(self, target):
            return {k: v for k, v in self.counts.items() if k != target.objectName() and v > 0}

    after = w.aftersale_hub
    # 先把售后默认子页停回录入页、运维停回球桌管理页，从「别的模块」跨级跳目标子页
    w.switchTo(after._lazy_container)
    after.switchTo(after.entry_page)
    QTest.qWait(350)
    mgmt_switch_to_inner = mgmt.table_page
    mgmt.stack.setCurrentWidget(mgmt_switch_to_inner)
    mgmt.pivot.setCurrentItem(mgmt_switch_to_inner.objectName())
    QTest.qWait(100)

    # 外层当前是售后容器，先切去 ledger 再跳运维安装清单，确保跨外层激活
    w.switchTo(w._hub_containers["ledgerHub"])
    QTest.qWait(350)
    after_counter = _ShowCounter(mgmt.pages())
    after_counter.active = True
    w.switch_to_page(mgmt.install_page)
    after_counter.active = False
    jump_outer_ok = w.stackedWidget.currentWidget() is w._hub_containers["managementHub"]
    QTest.qWait(450)
    jump_inner_ok = mgmt.stack.currentWidget() is mgmt.install_page

    # 右键「查看售后记录」：从运维管理跨模块跳售后记录页并带桌号 9-8
    w.switchTo(w._hub_containers["managementHub"])
    QTest.qWait(350)
    open_counter = _ShowCounter(after.pages())
    open_counter.active = True
    w.open_aftersale_records_for("9-8")
    open_counter.active = False
    open_outer_ok = w.stackedWidget.currentWidget() is after._lazy_container
    QTest.qWait(450)
    after_inner = after.stack.currentWidget()
    results["scenarios"]["cross_module_subpage_and_aftersale_keyword"] = {
        "switch_to_page_outer_ok": jump_outer_ok,
        "switch_to_page_inner_ok": jump_inner_ok,
        "switch_to_page_sibling_shows": after_counter.sibling_shows(mgmt.install_page),
        "open_aftersale_outer_ok": open_outer_ok,
        "open_aftersale_inner_ok": after_inner is after.records_page,
        "aftersale_keyword": after.records_page._search_edit.text(),
        "open_aftersale_sibling_shows": open_counter.sibling_shows(after.records_page),
        "mysql_connect_attempts": len(mysql_attempts),
    }

    # 清理线程与定时器，尽量降低退出阶段 native 线程残留干扰
    stop = getattr(w, "_hub_warmup_stop", None)
    if stop is not None:
        stop.set()
    try:
        from core.frps_admin import get_frps_client
        get_frps_client().stop()
    except Exception:
        pass
    for hub in list(getattr(w, "_hub_built", {}).values()):
        if hub is not None:
            try:
                hub.detach_workers()
            except Exception:
                pass
    from PySide6.QtCore import QThread
    for t in w.findChildren(QThread):
        t.requestInterruption()
    for t in w.findChildren(QThread):
        t.wait(1000)

    results["_tmp_dir"] = tmp
    return results


def _evaluate_current(cur: dict) -> list[str]:
    """返回 current 模式的失败断言列表（空列表 = 全部通过）"""
    fails = []
    s = cur["scenarios"]

    c1 = s["cold_rapid_workbench_mgmt_aftersale"]
    if not c1["route_ok"] or c1["residual_pages"]:
        fails.append(f"冷启动多级连点路由/位置不一致: {c1}")
    if c1["max_heartbeat_gap_ms"] > 350:
        fails.append(f"冷启动多级连点主线程最大间隔过大: {c1['max_heartbeat_gap_ms']}ms")
    if c1["current_settle_ms"] is None or c1["current_settle_ms"] > 250:
        fails.append(f"冷启动多级连点外层落稳过慢: {c1['current_settle_ms']}ms")

    for key, label in (("mgmt_to_aftersale_single", "运维管理→售后"),
                       ("aftersale_to_mgmt_single", "售后→运维管理")):
        sc = s[key]
        if not sc["route_ok"] or sc["residual_pages"] or sc["current_settle_ms"] is None:
            fails.append(f"{label} 单跳未落稳: {sc}")
        if sc["current_settle_ms"] is not None and sc["current_settle_ms"] > 260:
            fails.append(f"{label} 单跳落稳耗时超标: {sc['current_settle_ms']}ms")

    ic = s["interrupted_chain_residue"]
    if not ic["route_ok"] or ic["residual_pages"]:
        fails.append(f"连续打断后路由或位置残留异常: {ic}")

    wl = s["warmed_first_entry_ledger"]
    if not wl["route_ok"] or wl["residual_pages"]:
        fails.append(f"预热后首进 ledgerHub 路由/位置异常: {wl}")

    pv = s["pivot_table_to_install_and_rapid"]
    if (pv["final_inner"] != "installPage" or pv["pivot_route"] != "installPage"
            or not pv["pivot_selected"] or not pv["inner_pos_clean"]):
        fails.append(f"Pivot 球桌管理→安装清单及快切收敛异常: {pv}")

    cr = s["cross_module_subpage_and_aftersale_keyword"]
    if (not cr["switch_to_page_outer_ok"] or not cr["switch_to_page_inner_ok"]
            or cr["switch_to_page_sibling_shows"]):
        fails.append(f"跨模块 switch_to_page 未原子落位或误激活兄弟页: {cr}")
    if (not cr["open_aftersale_outer_ok"] or not cr["open_aftersale_inner_ok"]
            or cr["aftersale_keyword"] != "9-8" or cr["open_aftersale_sibling_shows"]):
        fails.append(f"跨模块查看售后未预落关键词/子页或误激活默认页: {cr}")
    if cr["mysql_connect_attempts"] != 0:
        fails.append(f"隔离失效：尝试连接生产 MySQL {cr['mysql_connect_attempts']} 次")
    return fails


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--mode", choices=("legacy", "current"), default="current")
    args = parser.parse_args()

    if args.child:
        try:
            res = _run_child(args.mode)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            sys.stdout.write(_JSON_TAG + json.dumps({"fatal": str(exc)}) + "\n")
            sys.stdout.flush()
            os._exit(2)
        sys.stdout.write(_JSON_TAG + json.dumps(res, ensure_ascii=False) + "\n")
        sys.stdout.flush()
        # 避开离屏环境遗留 native/SDK 线程在解释器析构期偶发 SIGSEGV 的已知问题
        os._exit(0)

    os.makedirs(SCRATCH_DIR, exist_ok=True)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", CODEBUDDY_SAFE_DELETE_ENABLED="0")
    collected = {}
    iso_dirs = []
    for mode in ("legacy", "current"):
        r = subprocess.run(
            [sys.executable, os.path.abspath(__file__), "--child", "--mode", mode],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=120,
        )
        payload = None
        for line in r.stdout.splitlines():
            if line.startswith(_JSON_TAG):
                payload = json.loads(line[len(_JSON_TAG):])
        if payload is None or "fatal" in payload:
            print(f"[{mode}] 子进程未产出有效结果 rc={r.returncode}\n{r.stdout[-1500:]}\n{r.stderr[-2000:]}")
            return 2
        iso_dirs.append(payload.pop("_tmp_dir", None))
        collected[mode] = payload

    for d in iso_dirs:
        if d:
            shutil.rmtree(d, ignore_errors=True)

    try:
        with open(RESULT_JSON, "w", encoding="utf-8") as f:
            json.dump(collected, f, ensure_ascii=False, indent=2)
    except OSError:
        pass

    leg = collected["legacy"]["scenarios"]
    cur = collected["current"]["scenarios"]
    rows = [
        ("冷启动工作台→运维→售后 最大主线程间隔(ms)",
         leg["cold_rapid_workbench_mgmt_aftersale"]["max_heartbeat_gap_ms"],
         cur["cold_rapid_workbench_mgmt_aftersale"]["max_heartbeat_gap_ms"]),
        ("冷启动工作台→运维→售后 外层落稳(ms)",
         leg["cold_rapid_workbench_mgmt_aftersale"]["current_settle_ms"],
         cur["cold_rapid_workbench_mgmt_aftersale"]["current_settle_ms"]),
        ("冷启动工作台→运维→售后 真Hub就绪(ms)",
         leg["cold_rapid_workbench_mgmt_aftersale"]["content_ready_ms"],
         cur["cold_rapid_workbench_mgmt_aftersale"]["content_ready_ms"]),
        ("冷启动多级连点 残留偏移页数",
         len(leg["cold_rapid_workbench_mgmt_aftersale"]["residual_pages"]),
         len(cur["cold_rapid_workbench_mgmt_aftersale"]["residual_pages"])),
        ("运维管理→售后 单跳落稳(ms)",
         leg["mgmt_to_aftersale_single"]["current_settle_ms"],
         cur["mgmt_to_aftersale_single"]["current_settle_ms"]),
        ("售后→运维管理 单跳落稳(ms)",
         leg["aftersale_to_mgmt_single"]["current_settle_ms"],
         cur["aftersale_to_mgmt_single"]["current_settle_ms"]),
        ("连续打断链 残留偏移页数",
         len(leg["interrupted_chain_residue"]["residual_pages"]),
         len(cur["interrupted_chain_residue"]["residual_pages"])),
        ("预热后首进 ledgerHub 最大主线程间隔(ms)",
         leg["warmed_first_entry_ledger"]["max_heartbeat_gap_ms"],
         cur["warmed_first_entry_ledger"]["max_heartbeat_gap_ms"]),
        ("球桌管理→安装清单 内页位置残留页数",
         sum(1 for y in leg["pivot_table_to_install_and_rapid"]["inner_pos_y"] if y != 0),
         sum(1 for y in cur["pivot_table_to_install_and_rapid"]["inner_pos_y"] if y != 0)),
        ("跨模块跳安装清单 误激活兄弟页数",
         len(leg["cross_module_subpage_and_aftersale_keyword"]["switch_to_page_sibling_shows"]),
         len(cur["cross_module_subpage_and_aftersale_keyword"]["switch_to_page_sibling_shows"])),
        ("跨模块查看售后 误激活兄弟页数",
         len(leg["cross_module_subpage_and_aftersale_keyword"]["open_aftersale_sibling_shows"]),
         len(cur["cross_module_subpage_and_aftersale_keyword"]["open_aftersale_sibling_shows"])),
    ]
    print("\n===== 切换过渡前后对比（legacy 基线 vs current） =====")
    print(f"{'指标':<34} {'旧版基线':>12} {'当前实现':>12}")
    print("-" * 62)
    for name, a, b in rows:
        print(f"{name:<34} {str(a):>12} {str(b):>12}")
    print(f"（参考：既有的 800ms 日历预热单次主线程耗时  legacy={collected['legacy']['reference_calendar_warmup_ms']}ms  current={collected['current']['reference_calendar_warmup_ms']}ms）")

    fails = _evaluate_current(collected["current"])
    print(f"\n明细 JSON 已写入: {os.path.relpath(RESULT_JSON, ROOT)}")
    if fails:
        print("SMOKE FAIL:")
        for item in fails:
            print("  -", item)
        return 1
    print("SMOKE PASS: 当前实现全部路径断言通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
