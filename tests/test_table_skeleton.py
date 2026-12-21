# -*- coding: utf-8 -*-
"""数据层骨架屏回归（2026-12-21 启动优化批次的查询在途占位）

锁定 windows/table_skeleton.py 的行为契约：
- 延迟显示：begin 后 150ms 内不出现，快查询 begin→end 永不闪；
- 不盖数据：有数据行时 begin 空转；结果绕过 end 填行时绘制兜底让位；
- 隐藏期不漏：表格未可见时定时器烧完仍保留 pending，Show 后补显示；
- end 立即收起；覆盖区跟随 viewport 尺寸。
接线契约（球桌/设备/售后记录三页）用源码级断言：begin 在查询发起处、
end 在结果与错误回调处——这两页构造太重，既有测试也从未整体构造过。
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QTableWidgetItem
from qfluentwidgets import TableWidget

from windows.table_skeleton import TableSkeleton

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


def _wait_ms(ms):
    """跑真实事件循环 ms 毫秒：延迟定时器必须靠事件循环触发，不能假时钟"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _make_table(qapp, rows=0):
    t = TableWidget()
    t.setColumnCount(3)
    t.setHorizontalHeaderLabels(["甲", "乙", "丙"])
    for i, w in enumerate((120, 200, 150)):
        t.setColumnWidth(i, w)
    t.verticalHeader().setDefaultSectionSize(40)
    if rows:
        t.setRowCount(rows)
        for r in range(rows):
            t.setItem(r, 0, QTableWidgetItem("r%d" % r))
    t.resize(600, 400)
    return t


# ==================== 助手行为 ====================

def test_delayed_show_on_empty_table(qapp):
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=150)
    try:
        sk.begin()
        # 延迟窗口内绝不出现：快查询在这个窗口里返回就永远看不到骨架
        _wait_ms(60)
        assert not sk.isVisible()
        _wait_ms(200)
        assert sk.isVisible()
        assert sk.geometry() == t.viewport().rect()
    finally:
        sk.end()
        t.close()


def test_fast_query_end_before_delay_never_shows(qapp):
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=150)
    try:
        sk.begin()
        sk.end()  # 模拟 150ms 内返回的快查询
        _wait_ms(250)
        assert not sk.isVisible()
        assert not sk._timer.isActive()
    finally:
        t.close()


def test_existing_rows_not_covered(qapp):
    t = _make_table(qapp, rows=3)
    t.show()
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        assert not sk.isVisible()  # 有旧数据：骨架空转，不盖用户正在看的行
    finally:
        sk.end()
        t.close()


def test_end_hides_after_shown(qapp):
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        assert sk.isVisible()
        sk.end()
        assert not sk.isVisible()
        assert sk._pending is False
    finally:
        t.close()


def test_paint_guard_hides_when_rows_bypass_end(qapp):
    """结果绕过 end 直接填行：下一次绘制必须让位，不能盖住新数据"""
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        assert sk.isVisible()
        t.setRowCount(1)
        t.setItem(0, 0, QTableWidgetItem("新数据"))
        sk.repaint()  # 强制走一次 paintEvent 触发兜底
        assert not sk.isVisible()
        assert sk._pending is False
    finally:
        sk.end()
        t.close()


def test_hidden_table_shows_on_later_show(qapp):
    """懒构建场景：定时器在页面展开前烧完，Show 事件必须补显示"""
    t = _make_table(qapp)  # 不 show
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        assert not sk.isVisible()
        assert sk._pending is True  # 隐藏期不放弃
        t.show()
        qapp.processEvents()
        assert sk.isVisible()
    finally:
        sk.end()
        t.close()


def test_resize_follows_viewport(qapp):
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        assert sk.isVisible()
        t.resize(800, 500)
        qapp.processEvents()
        assert sk.geometry() == t.viewport().rect()
    finally:
        sk.end()
        t.close()


def test_paint_smoke_grab(qapp):
    """offscreen 绘制冒烟：grab 不崩、尺寸对齐 viewport（只验几何不验像素）"""
    t = _make_table(qapp)
    t.show()
    sk = TableSkeleton(t, delay_ms=80)
    try:
        sk.begin()
        _wait_ms(200)
        pm = sk.grab()
        assert not pm.isNull()
        assert pm.width() == t.viewport().width()
        assert pm.height() == t.viewport().height()
    finally:
        sk.end()
        t.close()


# ==================== 三页接线契约（源码级） ====================

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
        return f.read()


def _func_src(text, name):
    """截取方法源码：到下一个同级 def 为止（页内方法都是 4 空格缩进）"""
    m = re.search(r"\n    def %s\(" % re.escape(name), text)
    assert m, "找不到方法 %s" % name
    rest = text[m.end():]
    nxt = re.search(r"\n    def ", rest)
    return rest[:nxt.start()] if nxt else rest


def test_table_page_wiring_contract():
    text = _read("windows/management/table_page.py")
    assert "self._skeleton = TableSkeleton(self._table)" in text
    assert "self._skeleton.begin()" in _func_src(text, "_load_local")
    assert "self._skeleton.end()" in _func_src(text, "_on_query_finished")
    assert "self._skeleton.end()" in _func_src(text, "_on_query_error")
    # 错误信号必须接到收骨架的槽，不能只弹提示
    assert "error.connect(self._on_query_error)" in _func_src(text, "_load_local")


def test_device_page_wiring_contract():
    text = _read("windows/management/device_page.py")
    assert "self._skeleton = TableSkeleton(self._table)" in text
    assert "self._skeleton.begin()" in _func_src(text, "_load_local")
    assert "self._skeleton.end()" in _func_src(text, "_on_query_finished")
    assert "self._skeleton.end()" in _func_src(text, "_on_query_error")
    assert "error.connect(self._on_query_error)" in _func_src(text, "_load_local")


def test_records_page_loading_branch_contract():
    text = _read("windows/aftersale/records/page.py")
    assert "self._skeleton = TableSkeleton(self._table)" in text
    refresh = _func_src(text, "_refresh_table_state")
    # 进入任何状态先收骨架；加载且无行 → 表格 + begin，不再用纯文本占位
    assert refresh.index("self._skeleton.end()") < refresh.index("has_rows")
    assert "self._skeleton.begin()" in refresh
    assert "正在加载记录" not in refresh