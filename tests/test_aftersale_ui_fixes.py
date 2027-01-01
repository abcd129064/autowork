# -*- coding: utf-8 -*-
"""售后审查第一批（界面呈现与交互体验 A1–A9）回归测试

全部 offscreen 运行；DB 查询与配置读写均 monkeypatch 隔离，不碰真实 config/ 与 tables.db。
"""
import os
import sys
from datetime import date

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QPoint, QDate, Qt
from PySide6.QtWidgets import QApplication

from database import aftersale_db, backend
from windows.aftersale.common import TABLE_COLUMNS, _COL_CHECK
from windows.aftersale.records import query_state as qs
from windows.aftersale.records.page import RecordsPage
from windows.aftersale.records.table_adapter import cell_for
from windows.aftersale.rank import RankPage
from windows.aftersale.entry import EntryPage


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication(sys.argv[:1])
    yield app


def _sample_rows(n=3):
    return [{
        "id": i + 1, "created_at": "2026-12-23 20:49:00", "creator": "贺勤",
        "occurred_at": "2026-12-23", "issue_type": "操作问题",
        "room_name": "甲球房", "region": "四川", "table_no": "01",
        "problem": "售后呼叫", "cause": "乱扣分", "solution": "调相机",
        "resolved": "是", "is_our_problem": "是" if i == 0 else "否",
        "is_initiative": "否", "is_important": 0, "resolver": "张峻涛",
        "response_time": "2026-12-23 21:00",
    } for i in range(n)]


def _make_records_page(monkeypatch):
    monkeypatch.setattr(RecordsPage, "_load", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_load_cycles_then_data", lambda self: None)
    monkeypatch.setattr(RecordsPage, "_auto_refresh_tick", lambda self: None)
    monkeypatch.setattr(aftersale_db, "auto_refresh_enabled", lambda: False)
    page = RecordsPage()
    page._auto_timer.stop()
    return page


def test_overview_actions_keep_filter_and_selection_in_sync(qapp, monkeypatch):
    from PySide6.QtTest import QTest

    # 用记录页自己的概览卡和筛选控件，跳过弹窗与数据库查询。
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    opened = []
    monkeypatch.setattr(RecordsPage, "_on_total_card_clicked", lambda self: opened.append(self))
    page = _make_records_page(monkeypatch)
    try:
        page._update_overview({"total": 120, "resolved": 103, "unresolved": 17})
        QTest.mouseClick(page._card_total[0], Qt.LeftButton)
        assert opened == [page]

        # 快捷筛选和高级筛选共用同一状态，清空后卡片也要取消提示。
        card, _, value, detail = page._card_unresolved
        assert card.focusPolicy() == Qt.StrongFocus
        QTest.keyClick(card, Qt.Key_Space)
        assert page._resolved_seg.value() == "否"
        assert value.text() == "17" and detail.text() == "筛选中"
        page._clear_filters()
        assert not detail.text() and page._resolved_seg.value() == ""
        QTest.mouseClick(card, Qt.RightButton)
        assert page._resolved_seg.value() == ""
        QTest.mouseClick(card, Qt.LeftButton)
        assert page._resolved_seg.value() == "否" and detail.text() == "筛选中"
        QTest.mouseClick(card, Qt.LeftButton)
        assert not detail.text() and page._resolved_seg.value() == ""
    finally:
        page.deleteLater()


def test_overview_keeps_four_cards_and_stacked_counts(qapp, monkeypatch):
    from qfluentwidgets import CardWidget

    # 改变窗口宽度时，四卡始终等宽，分项和分母留在数字下方。
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    page = _make_records_page(monkeypatch)
    try:
        page._update_overview({"total": 186, "resolved": 169, "unresolved": 17,
                               "initiative": 62, "our_problem": 39})
        cards = (page._card_total, page._card_unresolved, page._card_initiative,
                 page._card_our_problem)
        assert all(isinstance(card, CardWidget) for card, *_ in cards)
        assert page._card_total[3].text() == "已解决 169　未解决 17"
        assert page._card_initiative[3].text() == "62 / 186 条"
        page.show()
        for width in (1500, 956, 1500):
            page.resize(width, 700)
            qapp.processEvents()
            widths = [card.width() for card, *_ in cards]
            assert max(widths) - min(widths) <= 1
            assert page._lbl_overview.geometry().bottom() < page._card_total[0].y()
            assert page._cycle_combo.geometry().right() < page._search_edit.x()
            for card, _, value, detail in cards:
                assert detail.width() >= detail.sizeHint().width()
                assert value.width() >= value.sizeHint().width()
                assert detail.y() > value.geometry().bottom()
        page._update_overview({"total": 186, "resolved": 186, "unresolved": 0})
        assert page._card_unresolved[2].styleSheet() == page._card_total[2].styleSheet()
    finally:
        page.close()
        page.deleteLater()


def test_a1_footer_total_uses_filtered_total_not_stats_total(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        rows = _sample_rows(27)[:3]
        # 模拟筛选「未解决」后真实列表 27 条，而概览 stats.total 是未收窄的 1155
        page._on_loaded((27, _sample_rows(27),
                         {"total": 1155, "resolved": 1128, "unresolved": 27,
                          "initiative": 1, "our_problem": 1}), seq=None)
        assert page._total == 27
        assert page._lbl_stats.text() == "共 27 条"
        assert page._lbl_page.text() == "1 / 1"
        # 概览标题保持「概览」（兼容既有契约），但 tooltip 说明口径
        assert page._lbl_overview.text() == "概览"
        assert "不随" in page._lbl_overview.toolTip()
    finally:
        page.setParent(None)
        page.deleteLater()


def test_a2_rate_percentage_and_denominator_subtitle(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        page._on_loaded((8, _sample_rows(8),
                         {"total": 8, "resolved": 8, "unresolved": 0,
                          "initiative": 0, "our_problem": 1}), seq=None)
        # 1/8 = 12.5%，不再被 Python round 舍成 12%
        assert page._card_our_problem[2].text() == "12.5%"
        assert page._card_our_problem[3].text() == "1 / 8 条"
        assert page._card_initiative[2].text() == "0%"
        # 纯函数边界：0% 与 100% 不带小数，大样本半进位
        assert qs.format_rate_pct(0, 8) == "0%"
        assert qs.format_rate_pct(8, 8) == "100%"
        assert qs.format_rate_pct(1, 3) == "33.3%"
        assert qs.format_rate_pct(1, 40) == "3%"   # 2.5% 半进位为 3%，不被舍成 2%
    finally:
        page.setParent(None)
        page.deleteLater()


def test_a3_a5_column_label_and_compact_visibility(qapp, monkeypatch):
    labels = {k: h for k, h, _w in TABLE_COLUMNS}
    assert labels["is_our_problem"] == "我方问题"

    saved = []
    monkeypatch.setattr(aftersale_db, "load_hidden_table_columns",
                        lambda: ["problem", "response_time"])
    monkeypatch.setattr(aftersale_db, "default_hidden_table_columns",
                        lambda: ["problem", "response_time"])
    monkeypatch.setattr(aftersale_db, "save_hidden_table_columns",
                        lambda keys: saved.append(list(keys)))

    page = _make_records_page(monkeypatch)
    try:
        t = page._table
        # 列总数与逻辑索引不变
        assert t.columnCount() == len(TABLE_COLUMNS) + 1
        col_prob = _COL_CHECK + 1 + [k for k, _h, _w in TABLE_COLUMNS].index("problem")
        col_resp = _COL_CHECK + 1 + [k for k, _h, _w in TABLE_COLUMNS].index("response_time")
        col_ops = _COL_CHECK + 1 + [k for k, _h, _w in TABLE_COLUMNS].index("ops")
        assert t.isColumnHidden(col_prob) is True
        assert t.isColumnHidden(col_resp) is True
        assert t.isColumnHidden(col_ops) is False

        # 默认可见列总宽控制在 1230px 内（窗口宽 ≥1230 时无需横向滚动即可见操作列）
        visible_w = sum(t.columnWidth(c) for c in range(t.columnCount())
                        if not t.isColumnHidden(c))
        assert visible_w <= 1230, visible_w

        page._show_all_columns()
        assert all(not t.isColumnHidden(c) for c in range(t.columnCount()))
        assert saved[-1] == []

        page._on_column_action("problem", False)
        assert t.isColumnHidden(col_prob) is True
        assert saved[-1] == ["problem"]

        page._reset_default_columns()
        assert t.isColumnHidden(col_prob) is True
        assert t.isColumnHidden(col_resp) is True
        assert saved[-1] == ["problem", "response_time"]
    finally:
        page.setParent(None)
        page.deleteLater()


def test_a4_badge_cell_pure_foreground_no_cell_bg(qapp):
    spec = cell_for("resolved", {"resolved": "是"}, None)
    assert spec.text == "是"
    assert spec.bg is None, "徽章「是」不应再铺整格半透明底，避免盖掉行高亮与绕过缓存"
    assert spec.fg is not None
    spec_no = cell_for("resolved", {"resolved": "否"}, None)
    assert spec_no.bg is None


def test_a6_a7_rank_row_alignment_and_recent_col_width(qapp, monkeypatch):
    monkeypatch.setattr(RankPage, "_load_options", lambda self: None)
    monkeypatch.setattr(RankPage, "_load", lambda self: None)
    rp = RankPage()
    try:
        rp.resize(1080, 760)
        rp.show()
        rows = [{
            "rank": i + 1, "name": "甲球房%d" % i, "room_name": "甲球房%d" % i,
            "table_no": "", "total": 20 - i, "share": 2, "unresolved": 0,
            "our_problem": 1, "initiative": 0, "last_occurred": "2026-12-23",
        } for i in range(10)]
        rp._on_loaded({"rows": rows, "summary": {"total": 100}}, seq=None)
        for _ in range(5):
            qapp.processEvents()

        tbl = rp._table
        for r in (0, 3, 9):
            ch_center = rp._chart.mapTo(rp, QPoint(
                0, int(rp._chart.top_offset) + r * 32 + 16)).y()
            tb_center = tbl.viewport().mapTo(rp, QPoint(
                0, tbl.rowViewportPosition(r) + 16)).y()
            assert abs(ch_center - tb_center) <= 1, (
                f"第 {r} 行左图中心 {ch_center} 与表格中心 {tb_center} 不齐")

        # 表头偏移区点击不触发行命中（防误下钻）
        assert rp._chart._row_index_at_y(2) == -1
        assert rp._chart._row_index_at_y(
            rp._chart.top_offset + 2 * 32 + 5) == 2
        assert rp._table.columnWidth(6) == 112
    finally:
        rp.hide()
        rp.setParent(None)
        rp.deleteLater()


def test_a8_entry_cycle_chip_follows_occurred_date(qapp, monkeypatch):
    monkeypatch.setattr(EntryPage, "_refresh_candidates", lambda self: None)
    monkeypatch.setattr(aftersale_db, "load_entry_draft", lambda: {})
    # 禁写真实配置草稿/发生日期（表单信号会触发 400ms 草稿防抖）
    monkeypatch.setattr(aftersale_db, "save_entry_draft", lambda d: None)
    monkeypatch.setattr(aftersale_db, "clear_entry_draft", lambda: None)
    monkeypatch.setattr(aftersale_db, "save_last_occurred", lambda v: None)
    monkeypatch.setattr(aftersale_db, "current_cycle_start",
                        lambda: "2026/12/22")
    monkeypatch.setattr(
        aftersale_db, "cycle_start_of",
        lambda dt: "2026/11/10" if dt.month == 11 else "2026/12/22")
    monkeypatch.setattr(
        aftersale_db, "cycle_date_range",
        lambda cs: (date(2026, 11, 10), date(2026, 11, 16))
        if cs == "2026/11/10" else (date(2026, 12, 22), date(2026, 12, 28)))

    ep = EntryPage()
    try:
        # 真实路径 1：日历面板确认（qfw 在 _onConfirmed 里 setDate 后发 dateChanged）
        ep.form.occurred_picker.setDate(QDate(2026, 11, 16))
        ep.form.occurred_picker.dateChanged.emit(QDate(2026, 11, 16))
        assert ep._cycle_chip.text() == "归属 11/10 - 11/16"
        assert "非本周" not in ep._cycle_chip.text()
        assert "对应周期" in ep._cycle_chip.toolTip()

        # 真实路径 2：◀ / ▶ 步进按钮（走 _step_occurred 真实实现）
        # 11/16 往前推 -1 到 11/15，仍归属 11/10 - 11/16
        ep.form._step_occurred(-1)
        assert ep.form.occurred_picker.date.toString("yyyy-MM-dd") == "2026-11-15"
        assert ep._cycle_chip.text() == "归属 11/10 - 11/16"

        # 切回本周区间
        ep.form.occurred_picker.setDate(QDate(2026, 12, 24))
        ep.form.occurred_picker.dateChanged.emit(QDate(2026, 12, 24))
        assert ep._cycle_chip.text() == "本周期 12/22 - 12/28"
    finally:
        ep._draft_timer.stop()
        ep.setParent(None)
        ep.deleteLater()


def test_a9_web_link_distinguished_from_source(qapp, monkeypatch):
    page = _make_records_page(monkeypatch)
    try:
        from windows.aftersale.records.page import _web_link_html
        assert "网页" in _web_link_html()
    finally:
        page.setParent(None)
        page.deleteLater()
