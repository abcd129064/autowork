# -*- coding: utf-8 -*-
"""多列表格上下滚动性能修复回归（core/lean_table_delegate、core/perf 平滑/委托开关、管理只读委托）

覆盖：
1. 管理页只读委托改用轻量绘制后：双击只读编辑器与禁写回能力不变、缓存命中与直绘一致；
2. 全局「轻量委托」开关不再把业务自定义委托子类替换成裸 Lean/TableItemDelegate；
3. 各面板平滑滚动统一走时间驱动单目标引擎（首帧立即响应、150ms 级收尾、无库队列长尾），
   关闭时回 NO_SMOOTH；Ctrl+滚轮不被平滑劫持；全局刷新覆盖无主窗口钩子的表；
4. 轻量委托整格缓存：同列同内容跨行共享位图、分数 dpr（1.5）奇数宽像素逐字节等价、
   浅色按压选中 alpha 对齐库原生、带图标格回退原生绘制不丢图标。
"""
import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import Qt, QPoint, QPointF, QTimer, QEventLoop, QRect  # noqa: E402
from PySide6.QtGui import QWheelEvent, QImage, QPainter, QPixmap, QColor  # noqa: E402
from PySide6.QtWidgets import (QApplication, QTableWidgetItem, QStyleOptionViewItem,  # noqa: E402
                              QTextEdit, QWidget)

import core.perf as perf  # noqa: E402
from core.lean_table_delegate import LeanTableDelegate  # noqa: E402
from qfluentwidgets import SmoothMode, TableWidget  # noqa: E402
from qfluentwidgets.components.widgets.table_view import TableItemDelegate  # noqa: E402
from windows.management.common import _ReadOnlySelectDelegate  # noqa: E402


def _qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def _no_config_io(monkeypatch):
    """禁止任何性能开关测试写穿真实 config/perf.json，也禁止读用户真实 perf 配置"""
    monkeypatch.setattr(perf, "_persist", lambda *a, **k: None)
    monkeypatch.setattr(perf, "_load_perf_settings", lambda: None)
    monkeypatch.setattr(perf, "_load_panel_table_overrides", lambda: None)
    monkeypatch.setattr(perf, "_table_smooth_enabled", False)
    monkeypatch.setattr(perf, "_panel_table_overrides", {})
    monkeypatch.setattr(perf, "_lean_delegate_enabled", True)
    yield


def _make_table(rows=60, cols=12, parent=None):
    t = TableWidget(parent)
    t.setRowCount(rows)
    t.setColumnCount(cols)
    for r in range(rows):
        for c in range(cols):
            t.setItem(r, c, QTableWidgetItem(f"内容 {r}-{c} 测试文本"))
    t.resize(1200, 700)
    return t


def _send_wheel(table, dy, modifiers=Qt.KeyboardModifier.NoModifier):
    vp = table.viewport()
    pos = QPointF(vp.width() / 3, vp.height() / 3)
    ev = QWheelEvent(pos, vp.mapToGlobal(pos.toPoint()), QPoint(0, dy), QPoint(0, dy),
                     Qt.MouseButton.NoButton, modifiers,
                     Qt.ScrollPhase.ScrollUpdate, False)
    QApplication.sendEvent(vp, ev)


def _pump_until(ms, step=15):
    t0 = time.perf_counter()
    while (time.perf_counter() - t0) * 1000 < ms:
        loop = QEventLoop()
        QTimer.singleShot(step, loop.quit)
        loop.exec()


def _paint_one(d, t, r, c, w=120, h=38, dpr=1.0):
    pm = QPixmap(int(w * dpr) + 2, int(h * dpr) + 2)
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor(64, 64, 64))
    p = QPainter(pm)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, w, h)
    d.paint(p, opt, t.model().index(r, c))
    p.end()
    return pm.toImage().convertToFormat(QImage.Format.Format_ARGB32)


# ==================== 1. 只读委托继承与开关保护 ====================

def test_readonly_delegate_uses_lean_and_keeps_readonly_editor():
    qapp = _qapp()
    host = QWidget()
    t = _make_table(10, 4, host)
    d = _ReadOnlySelectDelegate(t)
    t.setItemDelegate(d)
    host.show()
    qapp.processEvents()

    assert isinstance(d, LeanTableDelegate)
    assert isinstance(d, TableItemDelegate)

    idx = t.model().index(2, 1)
    opt = QStyleOptionViewItem()
    opt.rect = QRect(0, 0, 120, 36)
    editor = d.createEditor(host, opt, idx)
    try:
        assert isinstance(editor, QTextEdit) and editor.isReadOnly()
        d.setEditorData(editor, idx)
        assert editor.toPlainText() == t.item(2, 1).text()
        before = t.item(2, 1).text()
        editor.setPlainText("试图篡改内容")
        d.setModelData(editor, t.model(), idx)
        assert t.item(2, 1).text() == before, "setModelData 不得把编辑器内容写回模型"
    finally:
        editor.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_global_lean_switch_preserves_custom_delegate_subclass():
    qapp = _qapp()
    host = QWidget()
    t = _make_table(10, 4, host)
    d = _ReadOnlySelectDelegate(t)
    t.setItemDelegate(d)
    plain = _make_table(10, 4, host)
    host.show()
    qapp.processEvents()
    try:
        # 自定义委托子类在开/关两态下都不被替换；精确的基础 TableItemDelegate 正常切换
        perf._lean_delegate_enabled = False
        perf.apply_lean_delegate_globally()
        assert t.itemDelegate() is d
        assert type(plain.itemDelegate()).__name__ == "TableItemDelegate" or \
            isinstance(plain.itemDelegate(), TableItemDelegate)
        assert type(plain.itemDelegate()) is TableItemDelegate

        perf._lean_delegate_enabled = True
        perf.apply_lean_delegate_globally()
        assert t.itemDelegate() is d
        assert type(plain.itemDelegate()) is LeanTableDelegate
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


# ==================== 2. 跨面板平滑滚动统一时间驱动引擎 ====================

@pytest.mark.parametrize("panel", ["management", "remote", "video", "aftersale", None])
def test_smooth_mode_uses_time_controller_across_panels(panel, monkeypatch):
    qapp = _qapp()
    monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: True)
    t = _make_table(80, 8)
    t.show()
    apply_panel = panel
    try:
        perf.apply_table_smooth_mode(t, panel=apply_panel)
        vs = t.scrollDelagate.verticalSmoothScroll
        assert vs.smoothMode == SmoothMode.LINEAR
        assert t._aw_smooth_panel == panel
        ctl = t._aw_smooth_v
        assert ctl.enabled is True
        assert vs.wheelEvent.__self__ is ctl

        # 平滑关闭：回 NO_SMOOTH 且停止在途动画
        monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: False)
        perf.apply_table_smooth_mode(t, panel=apply_panel)
        assert vs.smoothMode == SmoothMode.NO_SMOOTH
        assert ctl.enabled is False
        assert perf.is_table_smooth_animating(t) is False
    finally:
        t.close()
        t.deleteLater()
        qapp.processEvents()


def test_management_smooth_on_first_frame_and_short_tail(monkeypatch):
    qapp = _qapp()
    monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: True)
    t = _make_table(80, 12)
    t.resize(1100, 560)
    t.show()
    perf.apply_table_smooth_mode(t, panel="management")
    qapp.processEvents()
    sb = t.verticalScrollBar()
    try:
        sb.setValue(0)
        qapp.processEvents()
        v0 = sb.value()
        _send_wheel(t, -120)
        first = sb.value()
        assert first > v0 + 10, f"首帧未立即推进: {v0} -> {first}"

        # 连续滚动 5 档（模拟滚轮连击）后松手：总位移不得出现库 FixedStep 那种数倍飞冲
        for _ in range(4):
            _pump_until(30)
            _send_wheel(t, -120)
        _pump_until(320)
        v_end = sb.value()
        assert perf.is_table_smooth_animating(t) is False
        assert t._aw_smooth_v.target_value is None
        assert sb.value() == v_end, "松手 320ms 后不得还在滑行"
        # 5 档单目标合并后位移有界（每档 ~108px，连击接管不会叠加成上千像素）
        assert 0 < v_end - v0 <= 5 * 120, (v0, v_end)
    finally:
        t.close()
        t.deleteLater()
        qapp.processEvents()


def test_smooth_controller_passes_ctrl_wheel_through(monkeypatch):
    qapp = _qapp()
    monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: True)
    t = _make_table(80, 8)
    t.show()
    perf.apply_table_smooth_mode(t, panel="management")
    qapp.processEvents()
    try:
        t.verticalScrollBar().setValue(100)
        qapp.processEvents()
        v0 = t.verticalScrollBar().value()
        _send_wheel(t, -120, Qt.KeyboardModifier.ControlModifier)
        assert perf.is_table_smooth_animating(t) is False, "Ctrl+滚轮不得启动平滑动画"
        assert t.verticalScrollBar().value() != v0, "Ctrl+滚轮应照常走原生滚动处理"
    finally:
        t.close()
        t.deleteLater()
        qapp.processEvents()


def test_apply_smooth_globally_reaches_unhooked_tables(monkeypatch):
    qapp = _qapp()
    # 放在一个没有任何 _apply_smooth_mode / _apply_table_smooth_all 钩子的普通窗口里
    host = QWidget()
    t = _make_table(40, 6, host)
    t.setObjectName("unhooked_tbl")
    perf.apply_table_smooth_mode(t, panel="management")
    assert t._aw_smooth_v.enabled is False
    monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: True)
    try:
        perf.apply_table_smooth_globally()
        assert t._aw_smooth_v.enabled is True, "全局开关未刷新到无窗口钩子的表"
        assert t.scrollDelagate.verticalSmoothScroll.wheelEvent.__self__ is t._aw_smooth_v
    finally:
        monkeypatch.setattr(perf, "get_table_smooth", lambda p=None: False)
        perf.apply_table_smooth_globally()
        host.close()
        host.deleteLater()
        qapp.processEvents()


# ==================== 3. 轻量委托缓存共享与边界 ====================

def test_identical_cells_across_rows_share_pixmap_entry():
    qapp = _qapp()
    t = _make_table(20, 4)
    t.setAlternatingRowColors(False)
    for r in range(20):
        t.setItem(r, 2, QTableWidgetItem("运行中"))
    d = LeanTableDelegate(t)
    t.setItemDelegate(d)
    renders = [0]
    orig_render = d._render_cell_pixmap

    def _count_render(*a, **k):
        renders[0] += 1
        return orig_render(*a, **k)

    d._render_cell_pixmap = _count_render
    for r in range(20):
        _paint_one(d, t, r, 2)
    # 20 行相同内容在键不含行号后只渲染一次、只占一个缓存位
    assert renders[0] == 1, f"相同内容跨行应共享缓存，实际渲染 {renders[0]} 次"
    assert len(d._cell_pm_cache) == 1


def test_fractional_dpr_odd_width_cached_matches_direct():
    """缓存命中与直绘在 dpr=1.5 奇数宽下逐字节一致（各画在独立干净位图上，禁止叠画）"""
    qapp = _qapp()
    t = _make_table(8, 4)
    t.item(1, 1).setForeground(QColor(200, 30, 30))
    d = LeanTableDelegate(t)
    t.setItemDelegate(d)
    d.hoverRow = 3
    d.selectedRows = {1}
    orig_from_cache = d._paint_from_cache

    def _render_cell_once(r, c, w, force_direct):
        pm = QPixmap(int(w * 1.5) + 4, int(38 * 1.5) + 4)
        pm.setDevicePixelRatio(1.5)
        pm.fill(QColor(64, 64, 64))
        p = QPainter(pm)
        if force_direct:
            d._paint_from_cache = lambda *a, **k: False
        opt = QStyleOptionViewItem()
        opt.rect = QRect(0, 0, w, 38)
        d.paint(p, opt, t.model().index(r, c))
        d._paint_from_cache = orig_from_cache
        p.end()
        return bytes(pm.toImage().convertToFormat(QImage.Format.Format_ARGB32).constBits())

    try:
        for r, c in ((0, 0), (0, 1), (1, 1), (3, 2)):
            for w in (119, 121):
                ref = _render_cell_once(r, c, w, True)
                _render_cell_once(r, c, w, False)  # 暖缓存（画在废弃位图上）
                hit = _render_cell_once(r, c, w, False)  # 命中（干净新位图）
                assert ref == hit, f"({r},{c}) w={w} dpr=1.5 命中与直绘不等价"
    finally:
        d._paint_from_cache = orig_from_cache
        d.hoverRow = -1


def test_bg_alpha_matches_qfw_light_and_dark():
    assert LeanTableDelegate._bg_alpha(True, True, False, False, False) == 9
    assert LeanTableDelegate._bg_alpha(True, True, False, False, True) == 15


def test_icon_cell_falls_back_to_native_paint():
    qapp = _qapp()
    from PySide6.QtGui import QIcon, QColor
    from PySide6.QtGui import QPixmap as _PM
    t = _make_table(4, 3)
    icon_pm = _PM(16, 16)
    icon_pm.fill(QColor(255, 0, 0))
    t.item(1, 1).setData(Qt.ItemDataRole.DecorationRole, QIcon(icon_pm))
    d = LeanTableDelegate(t)
    t.setItemDelegate(d)

    # 先缓存同列、同行底色、同文本的无图标格，图标格仍应走原生绘制。
    t.item(3, 1).setText(t.item(1, 1).text())
    _paint_one(d, t, 3, 1)
    assert len(d._cell_pm_cache) == 1

    pm_a = QPixmap(120, 38); pm_a.fill(QColor(64, 64, 64))
    pa = QPainter(pm_a)
    oa = QStyleOptionViewItem(); oa.rect = QRect(0, 0, 120, 38)
    TableItemDelegate.paint(d, pa, oa, t.model().index(1, 1))
    pa.end()

    pm_b = QPixmap(120, 38); pm_b.fill(QColor(64, 64, 64))
    pb = QPainter(pm_b)
    ob = QStyleOptionViewItem(); ob.rect = QRect(0, 0, 120, 38)
    d.paint(pb, ob, t.model().index(1, 1))
    pb.end()

    ia = pm_a.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    ib = pm_b.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    assert bytes(ia.constBits()) == bytes(ib.constBits()), "图标格必须与库原生绘制完全一致"
