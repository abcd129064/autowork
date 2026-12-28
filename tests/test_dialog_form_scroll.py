# -*- coding: utf-8 -*-
"""大表单弹窗滚动与尺寸跟随回归测试。

覆盖用户反馈的三类回归：
- 大窗口打开后再缩小窗口，底部按钮不能被裁切，放大后还能恢复
- 大窗口/全屏打开时卡片按表单自然高度展开，不锁死成固定小块高度
- 展开态打开后折叠导航（宿主宽度变化但主窗口不变），遮罩右侧不能留缺口
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

import core.app_paths
import core.app_settings as fas


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    """配置和数据库走临时目录，类别候选不启后台线程，保证离线快测。"""
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    fas.invalidate_cache()

    from windows.run_video.kind_loader import KindCandidateLoader
    monkeypatch.setattr(KindCandidateLoader, "load", lambda self, category: None)
    yield tmp_path
    fas.invalidate_cache()


def _pump(qapp, ms=80):
    qapp.processEvents()
    if ms <= 0:
        return
    from PySide6.QtTest import QTest
    QTest.qWait(ms)
    qapp.processEvents()


def _dlg_inside_host(dlg, host):
    """卡片和底部确认按钮都完整落在宿主可视矩形内。"""
    card_tl = dlg.widget.mapTo(host, QPoint(0, 0))
    yes_tl = dlg.yesButton.mapTo(host, QPoint(0, 0))
    card_r = card_tl + dlg.widget.rect().bottomRight()
    yes_r = yes_tl + dlg.yesButton.rect().bottomRight()
    host_w, host_h = host.width(), host.height()
    card_ok = (0 <= card_tl.x() and 0 <= card_tl.y()
               and card_r.x() <= host_w and card_r.y() <= host_h)
    yes_ok = (0 <= yes_tl.x() and 0 <= yes_tl.y()
              and yes_r.x() <= host_w and yes_r.y() <= host_h)
    return card_ok and yes_ok


def _form_overlaps(dlg):
    """表单内非容器兄弟控件不能互相压住，保证滚动区内也能正常点按。"""
    from PySide6.QtWidgets import QScrollBar
    root = dlg.form
    containers = ("QWidget", "EditLayer", "CardWidget", "_SectionCard")
    hits = []
    parents = [root] + [c for c in root.findChildren(QWidget)]
    for parent in parents:
        kids = [c for c in parent.children()
                if isinstance(c, QWidget) and c.parentWidget() is parent
                and c.isVisibleTo(root) and c.width() > 0 and c.height() > 0
                and not isinstance(c, QScrollBar)]
        for i, a in enumerate(kids):
            for b in kids[i + 1:]:
                if a.isAncestorOf(b) or b.isAncestorOf(a):
                    continue
                if type(a).__name__ in containers and type(b).__name__ in containers:
                    continue
                r = a.geometry() & b.geometry()
                if r.isValid() and r.width() >= 6 and r.height() >= 6:
                    hits.append((type(a).__name__, type(b).__name__))
    return hits


def _dialog_factories():
    from windows.aftersale.dialogs import EditRecordDialog
    from windows.run_video.records.dialogs import EditLedgerDialog
    return [
        ("aftersale", lambda host: EditRecordDialog(
            {}, host, title="新增售后记录", continuous=True)),
        ("ledger", lambda host: EditLedgerDialog({}, host, continuous=True)),
    ]


@pytest.mark.parametrize("kind", ["aftersale", "ledger"])
def test_open_large_then_shrink_keeps_buttons_and_recovers(qapp, isolated_env, kind):
    factory = dict(_dialog_factories())[kind]
    outer = QWidget()
    nav = QWidget(outer)
    nav.setFixedWidth(240)
    host = QWidget(outer)
    lay = QHBoxLayout(outer)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(nav)
    lay.addWidget(host, 1)
    outer.resize(1500, 900)
    outer.show()
    _pump(qapp, 40)

    dlg = factory(host)
    dlg.show()
    _pump(qapp, 120)
    try:
        # 大窗口下表单完整放下，纵向不需要滚动，卡片也没顶满整屏
        assert dlg._form_scroll.verticalScrollBar().maximum() == 0
        assert _dlg_inside_host(dlg, host)
        initial_h = dlg.widget.height()

        # host 是布局里的子控件，直接改 outer 尺寸模拟真实主窗口缩小
        outer.resize(1000, 600)
        _pump(qapp, 120)
        assert dlg.width() == host.width() and dlg.height() == host.height()
        assert _dlg_inside_host(dlg, host)
        # 缩小后表单靠滚动区容纳，滚到底部和顶部都不许重叠
        vbar = dlg._form_scroll.verticalScrollBar()
        assert vbar.maximum() > 0
        for val in (0, vbar.maximum()):
            vbar.setValue(val)
            _pump(qapp, 40)
            assert _form_overlaps(dlg) == []

        outer.resize(1600, 980)
        _pump(qapp, 120)
        assert _dlg_inside_host(dlg, host)
        assert dlg._form_scroll.verticalScrollBar().maximum() == 0
        assert abs(dlg.widget.height() - initial_h) <= 4
    finally:
        dlg.close()
        outer.close()
        _pump(qapp, 150)


@pytest.mark.parametrize("kind", ["aftersale", "ledger"])
def test_fullscreen_fits_form_without_fixed_tiny_height(qapp, isolated_env, kind):
    factory = dict(_dialog_factories())[kind]
    host = QWidget()
    host.resize(1871, 989)
    host.show()
    _pump(qapp, 40)
    dlg = factory(host)
    dlg.show()
    _pump(qapp, 120)
    try:
        assert dlg._form_scroll.verticalScrollBar().maximum() == 0
        # 卡片高度来自表单自然高度而不是 QScrollArea 默认固定小尺寸，也不是撑满全屏
        assert dlg.widget.height() < host.height() - 100
        assert _dlg_inside_host(dlg, host)
        assert _form_overlaps(dlg) == []
    finally:
        dlg.close()
        host.close()
        _pump(qapp, 150)


@pytest.mark.parametrize("kind", ["aftersale", "ledger"])
def test_collapse_nav_after_open_leaves_no_mask_gap(qapp, isolated_env, kind):
    factory = dict(_dialog_factories())[kind]
    outer = QWidget()
    nav = QWidget(outer)
    nav.setFixedWidth(240)
    host = QWidget(outer)
    lay = QHBoxLayout(outer)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(nav)
    lay.addWidget(host, 1)
    outer.resize(1500, 900)
    outer.show()
    _pump(qapp, 40)

    dlg = factory(host)
    dlg.show()
    _pump(qapp, 120)
    try:
        nav.setFixedWidth(48)
        _pump(qapp, 120)
        dlg_tl = dlg.mapTo(outer, QPoint(0, 0))
        host_tl = host.mapTo(outer, QPoint(0, 0))
        assert (dlg_tl.x(), dlg_tl.y()) == (host_tl.x(), host_tl.y())
        assert dlg.width() == host.width() and dlg.height() == host.height()
        # 遮罩本体和半透明黑底 windowMask 都得铺满宿主，右侧不能露出一条亮边
        assert dlg.windowMask.width() == host.width()
        assert dlg.windowMask.height() == host.height()
        assert _dlg_inside_host(dlg, host)
    finally:
        dlg.close()
        outer.close()
        _pump(qapp, 150)
