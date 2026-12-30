"""离屏验证跨模块切页、连切和隐藏模块时的动画与布局开销。"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QAbstractAnimation
from PySide6.QtWidgets import QApplication, QLineEdit, QStackedWidget, QWidget

from core import perf
from core.nav_transition import PageStackTransition, TRANSITION_OFFSET_Y
from windows.pivot_page import PivotPage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def stack(app, monkeypatch):
    # 测试只用内存中的动画策略，不从本机读取显示设置。
    monkeypatch.setattr(perf, "_animation_enabled", True)
    monkeypatch.setattr(perf, "_panel_animation_overrides", {})
    monkeypatch.setattr(perf, "_bigscreen_mode", False)
    monkeypatch.setattr(perf, "_dpi_degrade_pixels", 0)
    monkeypatch.setattr(perf, "_dpi_degrade_pixels_explicit", True)
    host = QStackedWidget()
    host.addWidget(QWidget())
    yield host
    host.close()
    host.deleteLater()
    app.processEvents()


@pytest.fixture
def hub(stack):
    hub = PivotPage()
    hub.setObjectName("aftersaleHub")
    stack.addWidget(hub)
    for i in range(3):
        page = QLineEdit()
        page.setObjectName(f"sub{i}")
        hub.addPage(page, f"页签{i}")
    hub.lock_pivot_width()
    stack.show()
    return hub


def _assert_settled(hub, idx):
    assert hub.stack.currentIndex() == idx
    assert hub.pivot.currentRouteKey() == f"sub{idx}"
    assert not hub._stack_transition.is_running()
    assert hub.pivot.slideAni.state() == QAbstractAnimation.State.Stopped
    assert hub.pivot.slideAni.geometry == hub.pivot.currentIndicatorGeometry()


def test_preselect_hidden_pivot_only_animates_outer_stack(stack, hub):
    assert hub.pivot.slideAni.state() == QAbstractAnimation.State.Stopped
    hub.switchTo(hub.pages()[2])
    _assert_settled(hub, 2)
    outer = PageStackTransition(stack)
    outer.switch(1)
    assert outer.is_running()
    assert hub.y() == TRANSITION_OFFSET_Y
    _assert_settled(hub, 2)
    outer.stop_and_reset()


def test_pivot_clicks_leave_no_trailing_animation(stack, hub):
    stack.setCurrentWidget(hub)
    hub.pivot.items["sub1"].click()
    assert hub._stack_transition.is_running()
    assert hub.pivot.slideAni.state() == QAbstractAnimation.State.Running
    hub.pivot.items["sub2"].click()
    _assert_settled(hub, 2)


def test_hiding_hub_stops_both_animations_and_restores_position(stack, hub):
    stack.setCurrentWidget(hub)
    page = hub.pages()[1]
    hub.switchTo(page)
    assert hub._stack_transition.is_running()
    start_y = page.y()
    stack.setCurrentIndex(0)
    assert not hub._stack_transition.is_running()
    assert hub.pivot.slideAni.state() == QAbstractAnimation.State.Stopped
    assert page.y() == start_y - TRANSITION_OFFSET_Y
    stack.setCurrentWidget(hub)
    _assert_settled(hub, 1)


@pytest.mark.parametrize("policy", ["panel", "dpi"])
def test_pivot_indicator_honors_page_animation_policy(stack, hub, monkeypatch, policy):
    stack.setCurrentWidget(hub)
    if policy == "panel":
        monkeypatch.setattr(perf, "_panel_animation_overrides", {"aftersale": False})
    else:
        monkeypatch.setattr(perf, "_dpi_degrade_pixels", 1)
    hub.switchTo(hub.pages()[1])
    _assert_settled(hub, 1)


@pytest.mark.parametrize("policy", ["zero", "disabled", "skeleton"])
def test_direct_switch_skips_layout_and_dpi_probes(stack, monkeypatch, policy):
    page = QLineEdit()
    stack.addWidget(page)
    stack.setContentsMargins(5, 9, 7, 11)
    stack.show()
    page._skip_switch_transition = policy == "skeleton"
    monkeypatch.setattr(perf, "_animation_enabled", policy != "disabled")

    # 记录 Python 主动发起的布局和性能查询，Qt 自己的布局周期不受影响。
    calls = []
    original = stack.layout
    monkeypatch.setattr(stack, "layout", lambda: calls.append("layout") or original())
    ctl = PageStackTransition(stack, over_degrade=lambda w: calls.append("dpi"))
    ctl.switch(1, duration=0 if policy == "zero" else None)
    assert calls == []
    assert stack.currentWidget() is page
    assert page.x() == stack.contentsRect().left()


def test_dynamic_removal_does_not_animate_replacement_at_same_index(stack):
    old, replacement = QWidget(), QWidget()
    stack.addWidget(old)
    stack.addWidget(replacement)
    stack.show()

    def remove_old(index):
        if stack.currentWidget() is old:
            stack.removeWidget(old)

    stack.currentChanged.connect(remove_old)
    ctl = PageStackTransition(stack)
    ctl.switch(1)
    assert stack.currentIndex() == 1
    assert stack.currentWidget() is replacement
    assert not ctl.is_running()
