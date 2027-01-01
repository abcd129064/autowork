# -*- coding: utf-8 -*-
"""导航与模块内子页切换过渡回归（2026-12-24）

覆盖两层内容：
1. 纯 Qt 层：PageStackTransition / PopUpAniStackedWidget 补丁与 PivotPage，
   验证单次切换统一过渡、快速连切合并直切、被中断页位置归零、外部 finished
   监听不被断开、动画开关与 degrade 生效、初始 Pivot 选中态、detach_workers
   跳过非线程属性。
2. 真实 MainWindow 离屏集成（config / tables.db 全部复制到 tmp_path 隔离，
   backend.is_mysql_test_mode 强制 False 不打生产 MySQL）：
   - 快速多级连点「工作台 → 运维管理 → 售后」（多轮 20~40ms 间隔）
   - 跨模块「运维管理 → 售后」及反向
   - 模块内「球桌管理 → 安装清单」及连续 Pivot 点击
   - 跨模块跳指定子页 switch_to_page / open_aftersale_records_for

注意：PopUpAniStackedWidget 补丁对全局类生效且幂等，单测中通过显式开关
perf._animation_enabled / perf._dpi_degrade_pixels 控制是否走动画分支。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import time
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QAbstractAnimation, QThread, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QStackedWidget, QWidget

import core.perf as perf


def _theme_snapshot():
    from PySide6.QtGui import QColor
    from qfluentwidgets import qconfig

    return qconfig.get(qconfig.themeMode), QColor(qconfig.get(qconfig.themeColor))


def _restore_theme_snapshot(snap):
    from qfluentwidgets import setTheme, setThemeColor

    setTheme(snap[0], save=False)
    setThemeColor(snap[1], save=False, lazy=False)
from core.nav_transition import (
    COALESCE_WINDOW_MS,
    PageStackTransition,
    TRANSITION_DURATION_MS,
)

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    snap = _theme_snapshot()
    try:
        yield _ensure_qapp()
    finally:
        _restore_theme_snapshot(snap)
        _ensure_qapp().processEvents()


@pytest.fixture(autouse=True)
def _stable_perf_flags(monkeypatch):
    """隔离性能配置缓存：默认动画开、不触发大屏像素降级"""
    monkeypatch.setattr(perf, "_animation_enabled", True)
    monkeypatch.setattr(perf, "_panel_animation_overrides", {})
    monkeypatch.setattr(perf, "_dpi_degrade_pixels", 10 ** 12)
    monkeypatch.setattr(perf, "_bigscreen_mode", False)
    perf.patch_switch_animation()


def _pump(qapp, ms: int) -> None:
    """推进 Qt 事件循环 ms 毫秒（QTest.qWait 内让定时器与动画正常调度）"""
    QTest.qWait(ms)


def _wait_no_running(ani_getter, timeout_ms: int = 3000) -> None:
    """等待动画自然结束（墙钟超时兜底，适配慢机器/离屏渲染）"""
    end = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < end:
        ani = ani_getter()
        if ani is None or ani.state() != QAbstractAnimation.State.Running:
            return
        QTest.qWait(10)


# ==================== PageStackTransition 单元测试 ====================


def test_single_switch_animates_and_lands_at_exact_origin(qapp):
    from qfluentwidgets.components.widgets.stacked_widget import (
        PopUpAniStackedWidget,
    )
    win = QWidget()
    win.resize(1200, 800)
    stack = PopUpAniStackedWidget(win)
    pages = [QWidget() for _ in range(3)]
    for p in pages:
        stack.addWidget(p)
    win.show()
    qapp.processEvents()

    stack.setCurrentIndex(1)
    assert stack.currentIndex() == 1  # 逻辑索引立即更新
    assert stack._ani is not None
    assert stack._ani.state() == QAbstractAnimation.State.Running
    assert stack._ani.duration() == TRANSITION_DURATION_MS
    # 起始帧已预置在终点下方固定偏移处（不会先画终点再瞬移）
    assert stack.currentWidget().pos().y() >= 0

    _pump(qapp, TRANSITION_DURATION_MS + 120)
    assert stack.currentWidget().pos().y() == 0
    assert pages[1].pos().y() == 0
    win.close()
    win.deleteLater()


def test_rapid_chain_direct_cuts_and_leaves_zero_position_residue(qapp):
    from qfluentwidgets.components.widgets.stacked_widget import (
        PopUpAniStackedWidget,
    )
    win = QWidget()
    win.resize(1200, 800)
    stack = PopUpAniStackedWidget(win)
    pages = [QWidget() for _ in range(4)]
    for p in pages:
        stack.addWidget(p)
    win.show()
    qapp.processEvents()

    # 同一事件循环回合内连续切换（零事件泵间隔，100% 处于上一段动画 Running 态）：
    # 首跳起动画，后续全部合并直切，所有页位置保持/归零为 0。
    stack.setCurrentIndex(1)
    assert stack.currentIndex() == 1 and stack._ani.state() == QAbstractAnimation.State.Running
    for target in (2, 3, 1, 2, 0, 3):
        stack.setCurrentIndex(target)
        assert stack.currentIndex() == target
        for p in pages:
            assert p.pos().y() == 0
    assert stack._ani is None or stack._ani.state() != QAbstractAnimation.State.Running

    # 让首跳自然播完验证落点，再单跳一次并在中途无事件泵地打断，验证被中断页位置归零
    _pump(qapp, COALESCE_WINDOW_MS + 60)
    stack.setCurrentIndex(0)
    assert stack._ani is not None and stack._ani.state() == QAbstractAnimation.State.Running
    stack.setCurrentIndex(2)  # 无 processEvents，必然打断在途动画
    assert stack.currentIndex() == 2
    for p in pages:
        assert p.pos().y() == 0

    win.close()
    win.deleteLater()


def test_interrupted_animation_does_not_disconnect_external_listeners(qapp):
    from qfluentwidgets.components.widgets.stacked_widget import (
        PopUpAniStackedWidget,
    )
    win = QWidget()
    win.resize(1000, 700)
    stack = PopUpAniStackedWidget(win)
    for _ in range(3):
        stack.addWidget(QWidget())
    win.show()
    qapp.processEvents()

    stack.setCurrentIndex(1)
    ani = stack._ani
    hits = []
    ani.finished.connect(lambda: hits.append(1))

    # 中途切走打断 ani：外部 finished 槽连接必须保留
    _pump(qapp, 20)
    stack.setCurrentIndex(2)
    assert stack.currentIndex() == 2
    _pump(qapp, COALESCE_WINDOW_MS + 80)
    stack.setCurrentIndex(0)  # 复用同一个 ani 自然播完
    _wait_no_running(lambda: stack._ani)
    _pump(qapp, 30)
    assert hits, "被中断后复用动画，外部 finished 监听应仍在且能触发"
    for i in range(3):
        assert stack.widget(i).pos().y() == 0
    win.close()
    win.deleteLater()


def test_animation_switch_off_and_degrade_force_direct_cut(qapp, monkeypatch):
    from qfluentwidgets.components.widgets.stacked_widget import (
        PopUpAniStackedWidget,
    )
    win = QWidget()
    win.resize(1000, 700)
    stack = PopUpAniStackedWidget(win)
    stack.addWidget(QWidget())
    stack.addWidget(QWidget())
    win.show()
    qapp.processEvents()

    monkeypatch.setattr(perf, "_animation_enabled", False)
    stack.setCurrentIndex(1)
    assert stack.currentIndex() == 1 and stack._ani is None

    monkeypatch.setattr(perf, "_animation_enabled", True)
    stack.setAnimationEnabled(False)
    stack.setCurrentIndex(0)
    assert stack.currentIndex() == 0 and stack._ani is None

    stack.setAnimationEnabled(True)
    # 真实 _over_dpi_degrade 路径：显式阈值调为 1 触发超阈值直切
    monkeypatch.setattr(perf, "_dpi_degrade_pixels", 1)
    monkeypatch.setattr(perf, "_dpi_degrade_pixels_explicit", True)
    monkeypatch.setattr(perf, "_bigscreen_mode", False)
    stack.setCurrentIndex(1)
    assert stack.currentIndex() == 1 and stack._ani is None
    win.close()
    win.deleteLater()


def test_patch_idempotent_and_plain_qstackedwidget_supported(qapp):
    from qfluentwidgets.components.widgets.stacked_widget import (
        PopUpAniStackedWidget,
    )
    perf.patch_switch_animation()
    first = PopUpAniStackedWidget.setCurrentIndex
    perf.patch_switch_animation()
    assert PopUpAniStackedWidget.setCurrentIndex is first

    stack = QStackedWidget()
    for _ in range(3):
        stack.addWidget(QLabel("p"))
    ctl = PageStackTransition(stack)
    with pytest.raises(ValueError):
        ctl.switch(99, invalid_raise=True)
    ctl.switch(99, invalid_raise=False)  # 不抛异常
    ctl.switch(2, invalid_raise=False, duration=0)  # duration=0 强制直切
    assert stack.currentIndex() == 2
    assert stack.currentWidget().pos().y() == 0
    stack.deleteLater()


# ==================== PivotPage 单元测试 ====================


def _make_pivot_hub():
    from windows.pivot_page import PivotPage
    hub = PivotPage(None)
    hub.setObjectName("managementHub")
    hub.pages_list = []
    for i in range(3):
        p = QLabel(f"page{i}", hub)
        p.setObjectName(f"sub{i}")
        hub.addPage(p, f"标签{i}")
        hub.pages_list.append(p)
    hub.lock_pivot_width()
    return hub


def test_pivot_initial_selection_matches_first_page(qapp):
    hub = _make_pivot_hub()
    try:
        assert hub.stack.currentWidget() is hub.pages_list[0]
        assert hub.pivot.currentRouteKey() == "sub0"
        selected = [k for k, it in hub.pivot.items.items() if it.isSelected]
        assert selected == ["sub0"]
    finally:
        hub.deleteLater()


def test_pivot_switch_guards_sync_and_rapid_convergence(qapp):
    hub = _make_pivot_hub()
    hub.resize(1200, 800)
    from PySide6.QtWidgets import QVBoxLayout
    host = QWidget()
    host.resize(1200, 800)
    QVBoxLayout(host).addWidget(hub)
    host.show()
    qapp.processEvents()
    try:
        # 未注册页面与 None 安全忽略
        hub.switchTo(None)
        hub.switchTo(QWidget())
        assert hub.stack.currentWidget() is hub.pages_list[0]

        # 正常切换：内页与 Pivot 同步
        hub.switchTo(hub.pages_list[1])
        assert hub.stack.currentWidget() is hub.pages_list[1]
        assert hub.pivot.currentRouteKey() == "sub1"

        # 模拟快速连续点击多个 Pivot item
        for i in (2, 0, 1, 2, 0, 1, 2):
            hub.pivot.items[f"sub{i}"].click()
            qapp.processEvents()
        assert hub.stack.currentWidget() is hub.pages_list[2]
        assert hub.pivot.currentRouteKey() == "sub2"
        _pump(qapp, TRANSITION_DURATION_MS + 100)
        for p in hub.pages_list:
            assert p.pos().y() == 0
        assert not hub._stack_transition.is_running()
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_pivot_detach_workers_tolerates_non_thread_attr(qapp):
    from PySide6.QtCore import QThread

    class _DummyThread(QThread):
        pass

    hub = _make_pivot_hub()
    try:
        t = _DummyThread(hub)
        hub.pages_list[0]._real_worker = t
        # 同名函数属性（旧实现会在这里抛 AttributeError 并中断后续页清理）
        hub.pages_list[0]._helper_worker = lambda: None
        t2 = _DummyThread(hub)
        hub.pages_list[2]._real_worker = t2
        hub.detach_workers()
        # requestInterruption 对未 start 的 QThread 设置中断标志，不抛错即通过
    finally:
        hub.deleteLater()


def test_warmup_hub_modules_only_starts_background_import(qapp):
    from main_window.main_window import MainWindow
    fake = types.SimpleNamespace()
    MainWindow._warmup_hub_modules(fake)
    stop = fake._hub_warmup_stop
    assert stop is not None
    stop.set()


# ==================== 真实 MainWindow 集成测试（全隔离） ====================


def _copy_sqlite(src: str, dst: str) -> None:
    # 不用 sqlite3 只读连接源库：WAL 模式下即便是 mode=ro 也会改写 -shm 读标记
    # 导致源库目录 mtime 变化。改为纯字节复制 .db 与 -wal 到临时目录（不复制
    # -shm，让临时副本首次打开时自行恢复 WAL 索引），再 checkpoint 成独立库。
    shutil.copyfile(src, dst)
    wal_src = src + "-wal"
    if os.path.exists(wal_src) and os.path.getsize(wal_src) > 0:
        shutil.copyfile(wal_src, dst + "-wal")
    d = sqlite3.connect(dst)
    try:
        d.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        d.commit()
    finally:
        d.close()


@pytest.fixture(scope="module")
def isolated_main_window(tmp_path_factory):
    """构造一个完全隔离的 MainWindow：所有配置/DB 写临时目录，禁 MySQL"""
    from core import app_paths, app_settings
    from database import backend, table_db

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    tmp = str(tmp_path_factory.mktemp("nav_main_iso"))
    os.makedirs(os.path.join(tmp, "config"), exist_ok=True)
    for f in os.listdir(os.path.join(root, "config")):
        if f.endswith(".json"):
            shutil.copy2(os.path.join(root, "config", f),
                         os.path.join(tmp, "config", f))
    _copy_sqlite(os.path.join(root, "database", "tables.db"),
                 os.path.join(tmp, "tables.db"))

    orig_app_dir = app_paths.get_app_dir
    orig_db_path = table_db.DB_PATH
    orig_mysql_flag = backend.is_mysql_test_mode
    cache_backup = dict(app_settings._cache)
    theme_snap = _theme_snapshot()

    app_paths.get_app_dir = lambda: tmp
    table_db.DB_PATH = os.path.join(tmp, "tables.db")
    backend.is_mysql_test_mode = lambda: False
    app_settings._cache.clear()
    app_settings.set("startup_default_page", "homeInterface")

    from main_window import MainWindow
    w = MainWindow()
    w.resize(1500, 900)
    w.show()
    app = QApplication.instance()
    for _ in range(10):
        app.processEvents()
    _pump(app, 100)
    # 若启动默认页仍切到了别的 Hub，归位到工作台作为测试起点
    if w.stackedWidget.currentWidget() is not w.homeInterface:
        w.switchTo(w.homeInterface)
        _pump(app, 100)

    try:
        yield w
    finally:
            # 清理：先停预热与全局周期源，再停所有子页 worker 与 QThread，最后关窗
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
        for t in w.findChildren(QThread):
            t.requestInterruption()
        for t in w.findChildren(QThread):
            t.wait(1200)
        # 走完整 closeEvent -> shutdown_main_window：补停 visitor_probe 等独立全局
        # 周期源，并销毁窗口释放 Qt 对象，避免解释器退出阶段析构触发 0xC0000409
        try:
            w.close()
            app.processEvents()
            w.deleteLater()
            app.processEvents()
        except Exception:
            pass

        app_paths.get_app_dir = orig_app_dir
        table_db.DB_PATH = orig_db_path
        backend.is_mysql_test_mode = orig_mysql_flag
        app_settings._cache.clear()
        app_settings._cache.update(cache_backup)
        _restore_theme_snapshot(theme_snap)
        app.processEvents()


def _click_nav(win, route_key: str) -> None:
    win.navigationInterface.widget(route_key).click()


def _wait_outer_settled(win, expected_key: str, timeout_ms: int = 3000) -> None:
    """等待外层切到目标页且所有外层容器 pos.y 归零（无在途外层动画）"""
    end = time.perf_counter() + timeout_ms / 1000.0
    view = win.stackedWidget.view

    def _settled():
        cur = view.currentWidget()
        if cur is None or cur.objectName() != expected_key:
            return False
        # 在途动画的 targetObject 是 view 的子页且 state 为 Running 时等它结束
        ani = view._ani
        if ani is not None and ani.state() == QAbstractAnimation.State.Running:
            return False
        return all(view.widget(i).pos().y() == 0 for i in range(view.count()))

    while time.perf_counter() < end and not _settled():
        QTest.qWait(15)
    assert _settled(), f"外层未在超时内落稳到 {expected_key}: cur={view.currentWidget().objectName()}, pos.y={cur.pos().y()}"


def _wait_hub_built(win, key: str, timeout_ms: int = 4000):
    """等待懒容器合并构建窗口结束、真 Hub 填入占位容器后返回真 Hub"""
    end = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < end:
        hub = win._hub_built.get(key)
        box = win._hub_containers.get(key)
        if hub is not None and (box is None or box.layout().count() > 0):
            return hub
        QTest.qWait(20)
    raise AssertionError(f"懒 Hub {key} 未在 {timeout_ms}ms 内完成延迟构建")


def _assert_route_consistent(win, expected_outer_key: str, inner_page=None):
    if expected_outer_key in win._hub_containers:
        _wait_hub_built(win, expected_outer_key)
    cur = win.stackedWidget.currentWidget()
    assert cur.objectName() == expected_outer_key
    assert win.navigationInterface.panel._currentRouteKey == expected_outer_key
    view = win.stackedWidget.view
    for i in range(view.count()):
        assert view.widget(i).pos().y() == 0
    hub = win._hub_built.get(expected_outer_key)
    if hub is not None and hasattr(hub, "pivot"):
        inner_cur = hub.stack.currentWidget()
        assert inner_cur is not None
        assert hub.pivot.currentRouteKey() == inner_cur.objectName()
        if inner_page is not None:
            assert inner_cur is inner_page
            assert hub.pivot.items[inner_page.objectName()].isSelected is True
        for p in hub.pages():
            assert p.pos().y() == 0


def test_main_rapid_workbench_mgmt_aftersale_multi_rounds(qapp, isolated_main_window):
    w = isolated_main_window
    # 首轮（含两个 Hub 冷构建）在工作台→运维管理→售后之间快速点击
    _click_nav(w, "homeInterface")
    QTest.qWait(30)
    _click_nav(w, "managementHub")
    _click_nav(w, "aftersaleHub")  # 无等待连点：后一跳在前一跳返回后立即触发
    assert w.stackedWidget.currentWidget().objectName() == "aftersaleHub"
    _wait_outer_settled(w, "aftersaleHub")
    # 零等待连点跳过中间页管理 Hub 构建、只建最终停留的售后 Hub（合并策略契约）
    _assert_route_consistent(w, "aftersaleHub")

    # 模拟真实鼠标事件经事件循环派发：定时器以 30ms 间隔连发多级点击
    for _ in range(5):
        keys = ("homeInterface", "managementHub", "aftersaleHub")
        for i, k in enumerate(keys):
            QTimer.singleShot(i * 30, lambda k=k: _click_nav(w, k))
        # 用 16ms 心跳定时器监测主线程最长无响应间隔（连续点击+动画全程）
        max_gap = [0]
        last_t = [time.perf_counter()]
        beat = QTimer(w)
        beat.setInterval(16)
        def _on_beat():
            now = time.perf_counter()
            gap = (now - last_t[0]) * 1000
            if gap > max_gap[0]:
                max_gap[0] = gap
            last_t[0] = now
        beat.timeout.connect(_on_beat)
        beat.start()
        QTest.qWait(420)
        beat.stop()
        _wait_outer_settled(w, "aftersaleHub")
        _assert_route_consistent(w, "aftersaleHub")
        assert max_gap[0] < 200, f"快速多级连点出现主线程长阻塞: {max_gap[0]:.1f}ms"

        # 再点回工作台确认末次点击后的下一次点击即时响应
        t0 = time.perf_counter()
        _click_nav(w, "homeInterface")
        click_ms = (time.perf_counter() - t0) * 1000
        assert click_ms < 100 and w.stackedWidget.currentWidget() is w.homeInterface
        _wait_outer_settled(w, "homeInterface")


def test_main_mgmt_to_aftersale_and_back(qapp, isolated_main_window):
    w = isolated_main_window
    _click_nav(w, "homeInterface")
    _wait_outer_settled(w, "homeInterface")
    _click_nav(w, "managementHub")
    _wait_outer_settled(w, "managementHub")
    mgmt = _wait_hub_built(w, "managementHub")
    _assert_route_consistent(w, "managementHub", mgmt.table_page)

    _click_nav(w, "aftersaleHub")
    _wait_outer_settled(w, "aftersaleHub")
    after = _wait_hub_built(w, "aftersaleHub")
    _assert_route_consistent(w, "aftersaleHub", after.entry_page)

    _click_nav(w, "managementHub")
    _wait_outer_settled(w, "managementHub")
    _assert_route_consistent(w, "managementHub")


def test_main_inner_pivot_table_to_install_and_rapid(qapp, isolated_main_window):
    w = isolated_main_window
    _click_nav(w, "managementHub")
    _wait_outer_settled(w, "managementHub")
    mgmt = _wait_hub_built(w, "managementHub")

    mgmt.pivot.items["tablePage"].click()
    _wait_outer_settled(w, "managementHub")
    QTest.qWait(180)
    mgmt.pivot.items["installPage"].click()
    assert mgmt.stack.currentWidget() is mgmt.install_page  # 立即落子页
    assert mgmt.pivot.currentRouteKey() == "installPage"
    QTest.qWait(200)
    assert mgmt.install_page.pos().y() == 0
    _assert_route_consistent(w, "managementHub", mgmt.install_page)

    # 连续快速点模块内 Pivot 子页（30ms 事件队列间隔），末次停在 install_page
    for i, rk in enumerate(("tablePage", "installPage", "devicePage", "installPage")):
        QTimer.singleShot(i * 30, lambda rk=rk: mgmt.pivot.items[rk].click())
    QTest.qWait(350)
    _assert_route_consistent(w, "managementHub", mgmt.install_page)


def test_main_cross_module_switch_to_specific_subpage(qapp, isolated_main_window):
    w = isolated_main_window
    _click_nav(w, "managementHub")
    _wait_outer_settled(w, "managementHub")

    # 从运维管理跨模块跳售后记录页（switch_to_page 路径）
    after = w.aftersale_hub
    w.switch_to_page(after.records_page)
    assert w.stackedWidget.currentWidget().objectName() == "aftersaleHub"
    _wait_outer_settled(w, "aftersaleHub")
    _assert_route_consistent(w, "aftersaleHub", after.records_page)

    # 跨模块跳运维管理安装清单页
    mgmt = w.management_hub
    w.switch_to_page(mgmt.install_page)
    assert w.stackedWidget.currentWidget().objectName() == "managementHub"
    _wait_outer_settled(w, "managementHub")
    _assert_route_consistent(w, "managementHub", mgmt.install_page)

    # 已在外层 Hub 内时只切内页，不重触发外层切换
    outer_cur = w.stackedWidget.currentWidget()
    w.switch_to_page(mgmt.table_page)
    assert w.stackedWidget.currentWidget() is outer_cur
    assert mgmt.stack.currentWidget() is mgmt.table_page

    # 球桌管理右键「查看售后记录」跨模块路径
    w.open_aftersale_records_for("9-8")
    _wait_outer_settled(w, "aftersaleHub")
    _assert_route_consistent(w, "aftersaleHub", after.records_page)
    assert after.records_page._search_edit.text() == "9-8"


def test_lazy_hub_coalesces_rapid_clicks_and_skips_intermediate(qapp):
    """60ms 合并窗内连切 A→B：A 划走不建，只有最终停留的 B 构建一次"""
    from PySide6.QtWidgets import QVBoxLayout
    from main_window.main_window import _LazyHubContainer

    class _Host(QWidget):
        def __init__(self):
            super().__init__()
            self.calls = []
            self.stackedWidget = QStackedWidget(self)
            self.a = _LazyHubContainer("aHub")
            self.b = _LazyHubContainer("bHub")
            self.stackedWidget.addWidget(self.a)
            self.stackedWidget.addWidget(self.b)
            lay = QVBoxLayout(self)
            lay.addWidget(self.stackedWidget)

        def _ensure_hub(self, key):
            self.calls.append(key)
            target = self.a if key == "aHub" else self.b
            target.layout().addWidget(QLabel(f"hub-{key}"))

    host = _Host()
    host.resize(800, 600)
    host.show()
    try:
        # 同一同步回合内连切 A→B（中间不 qWait）：Qt 定时器只在事件循环里触发，
        # 同步语句执行期间 A 的 60ms 构建定时器不可能抢跑；不依赖墙钟睡眠，高负载下不抖动
        host.stackedWidget.setCurrentWidget(host.a)
        host.stackedWidget.setCurrentWidget(host.b)  # A 在合并窗内被切走隐藏
        QTest.qWait(200)
        assert host.calls == ["bHub"]
        assert host.a.layout().count() == 0
        assert host.b.layout().count() == 1

        # 切回 A 停留超过合并窗：正常构建 A，且切回已建好的 B 不重复构建
        host.stackedWidget.setCurrentWidget(host.a)
        QTest.qWait(200)
        assert host.calls == ["bHub", "aHub"]
        host.stackedWidget.setCurrentWidget(host.b)
        QTest.qWait(120)
        assert host.calls == ["bHub", "aHub"]
    finally:
        host.close()
        host.deleteLater()


def test_payment_hub_sidebar_install_and_popout(qapp, isolated_main_window, monkeypatch, tmp_path, formal_meta):
    """从主窗口实际点击收款入口，核对导航、历史预填、弹出面板和返回路径。"""
    from datetime import date
    from core.payment_ledger import Binding, HISTORY, Ledger
    from windows.payment import common, hub as payment, login
    from workers.payment_worker import LeaseGrant
    from main_window.hub_pages import SettingsHubPage
    from qfluentwidgets import ComboBox

    # 即使只有历史数据，打开时也应定位到系统当月。
    monkeypatch.setattr(common, "date", types.SimpleNamespace(today=lambda: date(2027, 1, 1)))
    # 给收款页单独指定临时快照，测试过程中不能回退到用户桌面。
    row = Binding(2, "甲球房", "01", "001", "B1", "小王", "试用", "生效中", "普通",
                  {month: "已付" for month in HISTORY})
    unpaid = Binding(3, "甲球房", "01", "002", "B2", "小王", "月收", "生效中", "普通",
                     {month: "未付" for month in HISTORY})
    unknown = Binding(4, "甲球房", "01", "003", "B3", "小王", "月收", "生效中", "普通",
                      {month: "/" for month in HISTORY})
    cache = tmp_path / "payments.json"
    Ledger([row, unpaid, unknown], table_meta=formal_meta(unpaid)).save(cache)
    session_class = payment.PaymentSession
    monkeypatch.setattr(payment, "PaymentSession",
                        lambda parent, *_: session_class(parent, cache, tmp_path / "absent.xlsx"))
    monkeypatch.setattr(login, "saved_account", lambda: {"username": "offline", "password": "secret"})
    monkeypatch.setattr(login, "captcha", lambda: ("", b""))
    monkeypatch.setattr(login, "authenticate", lambda *a, **kw: LeaseGrant("offline", time.time() + 600))

    w = isolated_main_window
    key = "paymentHub"
    item = w.navigationInterface.widget(key)
    assert item.text() == "设备收款" and item.isVisible()
    assert key not in w._hub_built
    item.click()
    _wait_outer_settled(w, key)
    hub = _wait_hub_built(w, key)
    _assert_route_consistent(w, key)
    qapp.processEvents()
    assert hub is w.payment_hub and hub.isVisible() and not hub.isWindow()
    assert hub.window() is w and hub.objectName() == key

    # 等待线程池读完快照，核对三张业务页和仅作用于明细的支付状态卡。
    tables, rooms, trials = hub.pages()
    assert [label for _, label, _ in hub._page_meta] == ["逐桌明细", "催款球房", "已付仍试用"]
    end = time.monotonic() + 2
    while not hub.session.login_dialog and time.monotonic() < end:
        qapp.processEvents()
    form = hub.session.login_dialog
    assert form is not None and hub.isVisible() and tables.isVisible()
    assert form.isVisible() and tables.placeholder.isVisible() and not tables.content.isVisible()
    assert not hub.session.task and not hub.session.ledger.bindings
    end = time.monotonic() + 3
    while form.task and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    form.yesButton.click()
    end = time.monotonic() + 3
    while not hub.session.ledger.bindings and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    _assert_route_consistent(w, key, tables)
    assert all(p.month.currentText() == "2027-01" for p in hub.pages())
    tables.set_period("2026-11")
    assert tables.table.rowCount() == 3
    assert not tables.sync.isEnabled()
    assert [card.number.text() for card in tables.cards] == ["3", "1", "1", "1"]
    assert not rooms.cards and not trials.cards
    for i, number in ((1, "001"), (2, "002"), (3, "003"), (2, "002")):
        tables.cards[i].click()
        assert tables.table.rowCount() == 1 and tables.table.item(0, 1).text() == number
        _assert_route_consistent(w, key, tables)

    hub.pivot.items[payment.ROOMS].click()
    _wait_no_running(lambda: hub._stack_transition._ani)
    _assert_route_consistent(w, key, rooms)
    assert rooms.table.rowCount() == 1
    rooms.after.click()
    assert all(p.month.currentText() == "2026-12" and p.sync.isEnabled() for p in hub.pages())
    assert tables.model.payment(row, "2026-12") == "待同步"
    assert tables.cards[2].number.text() == "—" and rooms.table.rowCount() == 0
    hub.pivot.items[payment.TRIALS].click()
    _wait_no_running(lambda: hub._stack_transition._ani)
    _assert_route_consistent(w, key, trials)
    assert trials.table.rowCount() == 1

    # 新面板沿用当前子页，账期从当月开始，弹窗内改条件不影响主窗口。
    hub.btn_popout.click()
    popout = w._hub_popouts[key]
    assert popout.windowTitle() == "设备收款"
    assert popout.hub.session is hub.session and not popout.hub.btn_popout.isVisible()
    assert popout.stackedWidget.currentWidget() is popout.hub.trial_page
    assert all(p.month.currentText() == "2027-01" for p in popout.hub.pages())
    assert trials.month.currentText() == "2026-12"
    popout.navigationInterface.widget(payment.TABLES).click()
    _wait_outer_settled(popout, payment.TABLES)
    other = popout.hub.tables_page
    other.set_period("2026-11")
    other.cards[1].click()
    assert other.table.rowCount() == 1 and tables.status_index == 2
    assert all(c.isVisible() and c.title.height() and c.number.height() for c in other.cards)
    # 再次打开只激活已存在的面板，不能把主窗口的试用页和账期覆盖过来。
    hub.btn_popout.click()
    assert w._hub_popouts[key] is popout and popout.stackedWidget.currentWidget() is other
    assert other.month.currentText() == "2026-11" and other.status_index == 1
    assert other.table.rowCount() == 1 and other.table.item(0, 1).text() == "001"
    hub.session.lock()
    qapp.processEvents()
    assert other.placeholder.isVisible() and trials.placeholder.isVisible()
    assert not any(p.table.isVisible() for p in hub.pages() + popout.hub.pages())
    assert sum(d.isVisible() for host in (w, popout) for d in host.findChildren(login.LeaseLogin)) == 1
    hub.session.login_dialog.reject()
    popout.close()
    qapp.processEvents()
    hub.btn_popout.click()
    reopened = w._hub_popouts[key]
    assert reopened.stackedWidget.currentWidget() is reopened.hub.trial_page
    assert all(p.month.currentText() == "2027-01" for p in reopened.hub.pages())
    reopened.close()
    page = w.management_hub.install_page
    w.switch_to_page(page)
    _wait_outer_settled(w, "managementHub")
    assert page._payment_btn.isVisible()
    page._payment_btn.click()
    _wait_outer_settled(w, key)
    _assert_route_consistent(w, key)
    assert w.payment_hub is hub and hub.stack.currentWidget() is trials
    assert all(p.month.currentText() == "2027-01" for p in hub.pages())
    assert not hasattr(page, "_payment_window")

    group = SettingsHubPage._group_startup(types.SimpleNamespace(_win=w), w)
    combo = group.findChild(ComboBox)
    assert ("设备收款", key) in [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]
    group.deleteLater()
    _click_nav(w, "homeInterface")
    _wait_outer_settled(w, "homeInterface")


def test_standalone_payment_panel_uses_own_pivot_and_performance_scope(qapp, tmp_path, monkeypatch):
    from core import perf
    from PySide6.QtCore import Qt
    from database import backend
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    from windows.payment_panel import PaymentWindow
    from windows.pivot_page import PivotPage
    from qfluentwidgets.window.fluent_window import FluentWidget

    window = PaymentWindow(cache=tmp_path / "empty.json", source=tmp_path / "absent.xlsx")
    try:
        assert isinstance(window, PivotPage) and window.isWindow()
        assert isinstance(window, FluentWidget)
        assert window.layout().contentsMargins().top() >= window.titleBar.height()
        assert window.objectName() == "paymentHub" and window.btn_popout.isHidden()
        assert [p.objectName() for p in window.pages()] == ["paymentTables", "paymentRooms", "paymentTrials"]
        assert all(p.testAttribute(Qt.WidgetAttribute.WA_StyledBackground) for p in [window, *window.pages()])
        assert perf._window_panel_key(window.tables_page.table) == "payment"
        assert perf._PANEL_TABLE_KEYS["payment"] == "perf_table_smooth_payment"
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_payment_cards_keep_labels_under_business_qss(qapp, theme):
    """全局原生按钮样式不能将收款卡压到普通按钮的高度。"""
    from pathlib import Path
    from core.design_tokens import UI_V2
    from windows.payment.summary import Summary
    from PySide6.QtWidgets import QVBoxLayout

    parent = QWidget()
    try:
        card = Summary(2, parent)
        card.count(383)
        QVBoxLayout(parent).addWidget(card)
        parent.show()
        path = Path(__file__).resolve().parents[1] / "styles" / f"{theme}.qss"
        parent.setStyleSheet(path.read_text(encoding="utf-8"))
        qapp.processEvents()
        assert card.height() == UI_V2["size"]["overview_card"]
        for label in (card.title, card.number, card.detail):
            assert label.isVisible() and label.height() >= label.fontMetrics().height()
            assert card.rect().contains(label.geometry())
    finally:
        parent.close()
        parent.deleteLater()


def test_lazy_hub_switch_immediate_then_deferred_build(qapp, isolated_main_window):
    """真实 MainWindow 懒 Hub：switchTo 立即切到骨架容器，随后合并窗内构建填入"""
    w = isolated_main_window
    key = next((k for k in ("worklogHub", "toolHub", "ledgerHub", "cameraHub")
                if k in w._hub_containers and k not in w._hub_built), None)
    if key is None:
        pytest.skip("候选业务 Hub 均已构建")
    container = w._hub_containers[key]
    t0 = time.perf_counter()
    w.switchTo(container)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    # 外层同步切到占位容器立即生效，不在点击回调里同步建真 Hub
    assert w.stackedWidget.view.currentWidget() is container
    assert elapsed_ms < 100
    _wait_outer_settled(w, key)
    _assert_route_consistent(w, key)

    end = time.perf_counter() + 3.0
    while time.perf_counter() < end and key not in w._hub_built:
        QTest.qWait(30)
    assert key in w._hub_built and container.layout().count() == 1


# ==================== 代码审查补充回归 ====================

def test_switch_patch_controller_lives_on_stack_and_is_released(qapp):
    """控制器挂在 stack 实例上复用，栈销毁后控制器与 Python 包装一并释放。"""
    import gc
    import weakref
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication, QLabel
    from core import perf_patch_switch
    from qfluentwidgets.components.widgets.stacked_widget import PopUpAniStackedWidget

    assert not hasattr(perf_patch_switch, "_CONTROLLERS"), "不应再用模块级全局控制器字典"
    perf_patch_switch.apply_switch_animation_patch(lambda w: False)
    assert getattr(PopUpAniStackedWidget, "_perf_switch_patched", False)

    def _run_lifecycle(app):
        # 独立函数作用域隔离局部引用（避免 pytest assert 中间值在当前栈帧里保活）
        st = PopUpAniStackedWidget()
        p1 = QLabel("A", st)
        p2 = QLabel("B", st)
        st.addWidget(p1)
        st.addWidget(p2)
        st.setCurrentWidget(p2)
        ctrl = getattr(st, perf_patch_switch._CTRL_ATTR, None)
        assert ctrl is not None
        st.setCurrentWidget(p1)
        assert getattr(st, perf_patch_switch._CTRL_ATTR) is ctrl, "同栈切换须复用同一控制器"
        cr = weakref.ref(ctrl)
        sr = weakref.ref(st)
        st.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        return cr, sr

    app = QApplication.instance()
    ctrl_ref, stack_ref = _run_lifecycle(app)
    for _ in range(3):
        gc.collect()
    assert ctrl_ref() is None, "栈销毁后控制器仍被引用（泄漏未修复）"
    assert stack_ref() is None, "stack Python 包装仍被外部引用"


def test_cold_lazy_skeleton_skips_slide_until_built(qapp):
    """未填入真 Hub 的骨架直切不起滑入动画；填入后恢复 150ms 滑入。"""
    from PySide6.QtWidgets import QLabel, QStackedWidget
    from core.nav_transition import PageStackTransition
    from main_window.main_window import _LazyHubContainer

    host = QStackedWidget()
    p0 = QWidget(host)
    c = _LazyHubContainer("coldHub")
    host.addWidget(p0)
    host.addWidget(c)

    t = PageStackTransition(
        host, over_degrade=lambda w: False, anim_enabled=lambda panel: True)
    try:
        assert c._skip_switch_transition is True
        t._last_switch_ts = -1e9
        t.switch(1)
        assert host.currentIndex() == 1
        assert not t.is_running()
        t.stop_and_reset()

        c.layout().addWidget(QLabel("hub-body", c))
        assert c._skip_switch_transition is False
        t._last_switch_ts = -1e9
        t.switch(0)
        assert host.currentIndex() == 0
        assert t.is_running(), "已构建的普通子页切回应播放滑入动画"
    finally:
        t.stop_and_reset()
        host.close()
        host.deleteLater()


def test_popout_window_panel_key_matches_inner_pivot(qapp):
    """HubPopoutWindow 外层导航与内层 Pivot 解析到同一面板动画覆盖键。"""
    from types import SimpleNamespace
    from core.perf import _window_panel_key

    class HubPopoutWindow(QWidget):
        pass

    class PlainWindow(QWidget):
        pass

    win = HubPopoutWindow()
    child = QWidget(win)
    try:
        for hub_name, expected in (("aftersaleHub", "aftersale"),
                                   ("ledgerHub", "video"),
                                   ("managementHub", "management")):
            win.hub = SimpleNamespace(objectName=lambda n=hub_name: n)
            assert _window_panel_key(win) == expected
            assert _window_panel_key(child) == expected, "子控件沿父链应找到弹出窗面板键"

        win.hub = None
        assert _window_panel_key(win) is None
        assert _window_panel_key(PlainWindow()) is None
    finally:
        win.close()
        win.deleteLater()
