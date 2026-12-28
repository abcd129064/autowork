# -*- coding: utf-8 -*-
"""§9.1 文案分隔符与 §9.2 操作指引规范局部回归。"""
import ast
import os
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication, QLabel, QWidget


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


def test_health_page_search_status_no_dot_and_spacing_on_grid(qapp):
    from windows.management.health_page import HealthPage

    class _P(HealthPage):
        def __init__(self):
            QWidget.__init__(self)
            self._fetch_worker = None
            self._health_worker = None
            self._mark_worker = None
            self._sync_worker = None
            self._rows = []
            self._last_fetch_ts = 0.0
            self._last_display_ts = 0.0
            self._sync_base_text = ""
            self._init_ui()

    page = _P()
    try:
        page._sync_base_text = "更新于 12:00:00"
        page._search_edit.setText("9-")
        text = page._lbl_sync.text()
        assert "搜索" in text and "·" not in text
        toolbar_lay = page._lbl_sync.parentWidget().layout()
        assert toolbar_lay.spacing() % 4 == 0
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()


def test_unresolved_card_subtitle_no_dot_or_click_guide(qapp):
    from windows.aftersale.records.page import RecordsPage

    lbl = QLabel()
    stub = SimpleNamespace(
        _card_unresolved=(None, None, None, lbl),
        _resolved_seg=SimpleNamespace(value=lambda: "否"),
    )
    RecordsPage._sync_unresolved_card_state(stub)
    assert lbl.text() == "筛选中"
    assert "点击" not in lbl.text() and "·" not in lbl.text()


def test_entry_progress_copy_ast_complies():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "windows", "aftersale", "entry.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    strs = []
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == "_update_required_progress":
            for sub in ast.walk(n):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    strs.append(sub.value)
    assert any("建议补解决方案" in s for s in strs)
    assert not any("·" in s for s in strs if "建议补解决方案" in s)


def test_video_enhance_hub_no_mid_dot_strings():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "windows", "tools", "video_enhance_hub.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    dots = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and "·" in n.value and len(n.value.strip()) > 1]
    assert dots == [], dots
