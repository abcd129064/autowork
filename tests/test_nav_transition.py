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
    return _ensure_qapp()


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

    yield w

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
        host.stackedWidget.setCurrentWidget(host.a)
        QTest.qWait(10)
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
