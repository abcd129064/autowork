# -*- coding: utf-8 -*-
"""跑视频重构第②/③步测试：四态 UI、列显隐菜单、单查防抖、窄屏与零位移、动效守卫。"""
import gc
import os
import shutil
import sqlite3
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication
from qfluentwidgets import MenuAnimationType, RoundMenu

import core.app_paths
import core.app_settings as app_settings
import database.backend as backend
import database.ledger_db as ledger_db
import database.table_db as table_db
from database import schema
from windows.run_video.common import TABLE_COLUMNS, _COL_OPS
from windows.run_video.records import RecordsPage
from windows.run_video.records.column_visibility import ColumnVisibilityMixin
from windows.run_video.records import filter_bar as filter_bar_mod


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture
def db_env(monkeypatch):
    d = os.path.join(tempfile.gettempdir(), "rv_s2_%s" % uuid.uuid4().hex[:8])
    os.makedirs(d)
    monkeypatch.setattr(table_db, "DB_PATH", os.path.join(d, "t.db"))
    monkeypatch.setattr(table_db, "_conn", None)
    monkeypatch.setattr(table_db, "_ensure_initialized", lambda c: None)
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: d)
    app_settings.invalidate_cache()
    conn = sqlite3.connect(table_db.DB_PATH)
    conn.executescript(schema.to_sqlite_ddl("ledger_records"))
    conn.commit()
    conn.close()
    try:
        yield d
    finally:
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _spin(20)
        app_settings.invalidate_cache()
        table_db.close()
        gc.collect()
        shutil.rmtree(d, ignore_errors=True)


def _spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _close_page(page):
    page.detach_workers()
    page.hide()
    page.deleteLater()


# ---------- 四态 UI ----------

def test_four_states_and_actions(qapp, db_env, monkeypatch):
    page = RecordsPage()
    loads = []
    monkeypatch.setattr(page, "_load", lambda: loads.append(1))
    try:
        page._loaded_once_done = True
        # 1. 加载中：无行时留在表格态等骨架屏
        page._rows, page._total, page._load_error = [], 0, ""
        page._load_in_flight = True
        page._sync_view_state()
        assert page._table_stack.currentWidget() is page._table

        # 2. 筛选无匹配空态 + 一键查看全部记录按钮触发单次查询
        page._load_in_flight = False
        page._cat_combo.setCurrentIndex(1)  # 问题
        page._sync_view_state()
        assert page._table_stack.currentWidget() is page._state_panel
        assert page._state_panel.title.text() == "未找到匹配记录"
        assert page._state_panel.desc.isHidden()
        assert page._state_panel.btn_secondary.isVisible() is False or page.isVisible() is False
        loads.clear()
        page._state_panel._on_secondary()  # 「查看全部记录」回调
        assert page._date_mode_combo.currentText() == "全部"
        assert page._cat_combo.currentText() == "全部分类"
        assert len(loads) == 1

        # 3. 库内全空态（无筛选且日期为全部时 _has_non_default_filter 为 True，因为「今天」默认不同；构造真正空默认口径）
        page._cat_combo.setCurrentIndex(0)
        page._date_mode_combo.setCurrentIndex(1)  # 今天
        page._kind_combo.setCurrentIndex(0)
        page._repro_seg.setValue("")
        page._load_error = ""
        page._sync_view_state()
        assert page._state_panel.title.text() in ("暂无跑视频记录", "未找到匹配记录")

        # 4. 错误态：标题与重试回调恢复加载
        page._load_error = "OperationalError: database is locked"
        page._sync_view_state()
        assert page._state_panel.title.text() == "记录加载失败"
        assert page._state_panel.btn_primary.text() == "重试"

        # 5. 有旧数据时失败或刷新绝不藏表
        page._rows = [{"id": 1, "kind": "k"}]
        page._sync_view_state()
        assert page._table_stack.currentWidget() is page._table
    finally:
        _close_page(page)


# ---------- 列显隐菜单（售后同款行为） ----------

def test_column_visibility_menu_full_behavior(qapp, db_env):
    page = RecordsPage()
    try:
        t = page._table
        idx_map = page._column_index_map()
        assert len(idx_map) == len(TABLE_COLUMNS) == 13
        assert page._hidden_column_count() == 0, "默认 13 列全显（含日期与备注）"
        assert "当前全部显示" in page._btn_columns.toolTip()
        assert not t.isColumnHidden(idx_map["occurred_at"]) and not t.isColumnHidden(idx_map["remark"])

        # 连续勾选两列不关菜单，实时持久化到独立键
        menu1 = page._build_column_menu()
        menu1.show()
        for k in ("remark", "video_name"):
            act = menu1._key_actions[k]
            menu1._onItemClicked(menu1.item_for_action(act))
        assert menu1.isVisible() is True, "连续勾选列时菜单不得关闭"
        assert t.isColumnHidden(idx_map["remark"]) and t.isColumnHidden(idx_map["video_name"])
        assert page._hidden_column_count() == 2
        assert "当前隐藏 2 列" in page._btn_columns.toolTip()
        assert menu1._act_all.isEnabled() and menu1._act_default.isEnabled()
        assert sorted(ledger_db.load_hidden_table_columns()) == ["remark", "video_name"]

        # 点「显示全部列」命令：执行后关闭菜单
        for i in range(menu1.view.count()):
            it = menu1.view.item(i)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) is menu1._act_all:
                menu1._onItemClicked(it)
                break
        assert menu1.isVisible() is False
        assert page._hidden_column_count() == 0
        assert ledger_db.load_hidden_table_columns() == []

        # 新开页面重读持久化配置：先藏备注再建第二页验证回显
        page._on_column_action("remark", False)
        p2 = RecordsPage()
        try:
            assert p2._table.isColumnHidden(p2._column_index_map()["remark"])
            assert "当前隐藏 1 列" in p2._btn_columns.toolTip()
        finally:
            _close_page(p2)

        # 最后 1 列防呆：隐藏到只剩第 1 列，最后一列禁止再取消
        survivor = TABLE_COLUMNS[0][0]
        menu2 = page._build_column_menu()
        for key, act in list(menu2._key_actions.items()):
            if key != survivor and not t.isColumnHidden(idx_map[key]):
                menu2._onItemClicked(menu2.item_for_action(act))
        surv_act = menu2._key_actions[survivor]
        assert surv_act.isChecked() and not surv_act.isEnabled()
        before_hidden = page._hidden_column_count()
        menu2._onItemClicked(menu2.item_for_action(surv_act))
        assert page._hidden_column_count() == before_hidden, "最后 1 列不能被隐藏"
        menu2.close()
        menu2.deleteLater()
        page._show_all_columns()
    finally:
        _close_page(page)


def test_column_menu_persistence_does_not_touch_aftersale_key(qapp, db_env):
    page = RecordsPage()
    try:
        page._on_column_action("remark", False)
        misc = app_settings.get_domain("misc")
        assert misc.get("ledger_hidden_table_columns") == ["remark"]
        assert "aftersale_hidden_columns" not in misc
    finally:
        _close_page(page)


def test_header_and_row_context_menu_wired(qapp, db_env, monkeypatch):
    page = RecordsPage()
    try:
        assert page._table.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        assert page._table.horizontalHeader().contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        called = []
        monkeypatch.setattr(ColumnVisibilityMixin, "_popup_column_menu",
                            lambda self, gp, from_button=False: called.append(("col", from_button)))
        page._open_column_menu(QPoint(5, 5))
        assert called == [("col", False)]
    finally:
        _close_page(page)


# ---------- 筛选防抖与单查 ----------

def test_kind_filter_single_load_and_preset_single_load(qapp, db_env, monkeypatch):
    page = RecordsPage()
    loads = []
    monkeypatch.setattr(page, "_load", lambda: loads.append(1))
    try:
        # 手输防抖：输入字符只启动 timer，不立即查；300ms 后查一次
        page._kind_combo.textEdited.emit("颜")
        assert page._search_timer.isActive()
        assert loads == []
        _spin(380)
        assert len(loads) == 1

        # 下拉选择：currentIndexChanged 立即查一次，之后不再补第二查
        page._kind_combo.blockSignals(False)
        page._kind_combo.addItem("颜色识别")
        loads.clear()
        page._kind_combo.setCurrentIndex(page._kind_combo.count() - 1)
        assert len(loads) == 1
        _spin(360)
        assert len(loads) == 1, f"下拉选中不得二次触发查询: {loads}"

        # 总记录卡清全部：只触发一次查询
        loads.clear()
        page._on_total_card_clicked()
        assert len(loads) == 1
        assert page._date_mode_combo.currentText() == "全部"
    finally:
        _close_page(page)


# ---------- 录入页窄屏与错误零位移 ----------

def test_entry_narrow_no_clip_and_error_zero_shift(qapp, db_env):
    from windows.run_video.entry import EntryPage
    ep = EntryPage()
    try:
        ep.resize(820, 640)
        ep.show()
        qapp.processEvents()
        # 操作条必须在 ScrollArea 外部
        p = ep._btn_submit.parentWidget()
        inside_scroll = False
        while p is not None:
            if p is ep._scroll.widget():
                inside_scroll = True
                break
            p = p.parentWidget()
        assert not inside_scroll, "提交按钮必须固定在滚动区外"

        # 820 宽触发 2 列自适应，无横向溢出，日期后一天按钮完整可见不裁切
        ep.form._grid_cols = 0
        ep.form._reflow_fields()
        qapp.processEvents()
        assert ep._scroll.horizontalScrollBar().maximum() == 0, "窄屏自适应重排后不应产生横向溢出"
        vp_w = ep._scroll.viewport().width()
        right_x = ep.form._btn_date_next.mapTo(ep._scroll.viewport(), ep.form._btn_date_next.rect().topRight()).x()
        assert 0 <= right_x <= vp_w, f"日期步进按钮右缘 {right_x} 超出视口 {vp_w}"

        # 错误显隐 0 位移：显示必填错误前后后续字段坐标不变
        ep.form.room_edit.clear()
        y_before = ep.form.video_edit.mapToGlobal(QPoint(0, 0)).y()
        miss = ep.form.validate(show_errors=True)
        qapp.processEvents()
        y_after = ep.form.video_edit.mapToGlobal(QPoint(0, 0)).y()
        assert "球房" in miss and ep.form._err_room.isVisible()
        assert y_before == y_after, f"行内错误显示导致布局位移: {y_before} -> {y_after}"
    finally:
        ep.detach_workers()
        ep.close()
        ep.deleteLater()


def test_entry_fields_fixed_width_left_packed_on_wide(qapp, db_env):
    """录入页与售后一致：单行控件锁 token 固定宽靠左排，拉宽窗口不拉伸、左缘对齐。"""
    from core.design_tokens import UI_V2
    from windows.run_video.entry import EntryPage
    sz = UI_V2["size"]
    ep = EntryPage()
    try:
        ep.resize(1680, 900)
        ep.show()
        ep.form._grid_cols = 0
        ep.form._reflow_fields()
        qapp.processEvents()
        assert ep.form._grid_cols == 3

        expected = {
            "category_combo": sz["field_wide"], "kind_combo": sz["field_wide"],
            "room_edit": sz["field_wide"], "video_edit": sz["field_wide"],
            "frame_edit": sz["field_narrow"], "date_edit": sz["date"],
            "desc_edit": sz["field_wide"], "remark_edit": sz["field_wide"],
            "signer_edit": sz["field_mid"],
        }
        names = list(expected) + ["repro_seg", "new_program_seg"]

        def snapshot():
            qapp.processEvents()
            return {name: (getattr(ep.form, name).width(),
                           getattr(ep.form, name).mapTo(ep.form, QPoint(0, 0)).x())
                    for name in names}

        wide = snapshot()
        for name, w in expected.items():
            assert wide[name][0] == w, f"{name} 宽度 {wide[name][0]} != 固定宽 {w}"
        for seg in ("repro_seg", "new_program_seg"):
            assert 0 < wide[seg][0] <= sz["field_narrow"], "分段开关应保持紧凑定宽"
        assert wide["category_combo"][1] == wide["video_edit"][1]
        assert wide["kind_combo"][1] == wide["frame_edit"][1]
        assert ep.form.desc_edit.height() == sz["textarea"]

        ep.resize(2400, 900)
        qapp.processEvents()
        assert snapshot() == wide, "拉宽到 2400 后定宽控件不应继续变宽或移位"
        assert ep._scroll.horizontalScrollBar().maximum() == 0
    finally:
        ep.detach_workers()
        ep.close()
        ep.deleteLater()


# ---------- 动效与导出按钮恢复 ----------

def test_stats_menu_exec_respects_motion_guard(qapp, db_env, monkeypatch):
    page = RecordsPage()
    got = {}
    monkeypatch.setattr(filter_bar_mod, "menu_ani_type", lambda panel="video": MenuAnimationType.NONE)
    monkeypatch.setattr(RoundMenu, "exec", lambda self, pos, ani=True, aniType=None: got.update(aniType=aniType))
    try:
        page._stats_menu.exec(QPoint(10, 10), aniType=MenuAnimationType.DROP_DOWN)
        assert got["aniType"] == MenuAnimationType.NONE
    finally:
        _close_page(page)


def test_export_and_stats_buttons_restore_on_failure(qapp, db_env, monkeypatch):
    page = RecordsPage()
    try:
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(page._controller, "export_xlsx", lambda path: True)
        monkeypatch.setattr(page._controller, "signer_stats", lambda: True)
        # 拦截文件对话框返回临时路径
        import windows.run_video.records.page as pmod
        monkeypatch.setattr(pmod.QFileDialog, "getSaveFileName", lambda *a, **k: (os.path.join(db_env, "out.xlsx"), ""))
        page._on_export()
        assert page._btn_export.isEnabled() is False and page._btn_export.text() == "导出"
        page._on_export_failed("文件被占用")
        assert page._btn_export.isEnabled() is True and page._btn_export.text() == "导出"

        page._on_show_stats()
        assert page._btn_stats.isEnabled() is False
        page._on_signer_stats_failed("查询超时")
        assert page._btn_stats.isEnabled() is True and page._lbl_task.isVisible() is False
        monkeypatch.undo()
    finally:
        _close_page(page)


def test_toolbar_action_buttons_zero_shift_on_load_and_export(qapp, db_env, monkeypatch):
    """刷新/点卡片触发加载及导出时，动作组按钮文案与几何坐标恒定，不挤推相邻按钮。"""
    import windows.run_video.records.page as pmod
    page = RecordsPage()
    try:
        page.resize(1360, 800)
        page.show()
        qapp.processEvents()
        parent = page._btn_refresh.parentWidget()
        siblings = [page._btn_add, page._stats_menu_btn, page._btn_export, page._btn_refresh]
        for w in siblings:
            assert w.parentWidget() is parent

        def snap():
            qapp.processEvents()
            return [(w.x(), w.y(), w.width(), w.text()) for w in siblings]

        before = snap()
        page._load_in_flight = False
        page._on_refresh()
        assert page._btn_refresh.text() == "刷新"
        page._load_in_flight = True
        page._btn_refresh.setEnabled(False)
        assert snap() == before, "加载期间动作按钮位置/宽度发生变化"
        page._finish_load_buttons()
        assert snap() == before

        monkeypatch.setattr(page._controller, "export_xlsx", lambda path: True)
        monkeypatch.setattr(pmod.QFileDialog, "getSaveFileName", lambda *a, **k: (os.path.join(db_env, "o.xlsx"), ""))
        page._on_export()
        assert snap() == before, "导出期间动作按钮位置/宽度发生变化"
        page._finish_export_ui()
        assert snap() == before
    finally:
        _close_page(page)


# ---------- 第③步：右键菜单与动效守卫收口 ----------

def test_row_context_menu_and_motion_reduce_pref(qapp, db_env, monkeypatch):
    import core.perf as perf
    from windows.run_video import motion
    from windows.run_video.common import _popup_ani_type

    # 模拟应用内动画开但系统「减少动态效果」关：必须返回 NONE 跳过动画管线
    monkeypatch.setattr(perf, "get_animation", lambda panel=None: True)
    monkeypatch.setattr(perf, "is_bigscreen_mode", lambda: False)
    monkeypatch.setattr(motion, "is_system_animation_enabled", lambda: False)
    assert _popup_ani_type() == MenuAnimationType.NONE

    monkeypatch.setattr(motion, "is_system_animation_enabled", lambda: True)
    assert _popup_ani_type() == MenuAnimationType.DROP_DOWN

    # 行右键 _show_context_menu 调用 menu.exec_ 时 aniType 确实走 _popup_ani_type
    monkeypatch.setattr(motion, "is_system_animation_enabled", lambda: False)
    page = RecordsPage()
    got = {}
    try:
        page._rows = [{"id": 1, "category": "问题", "kind": "遮挡问题", "room_name": "甲"}]
        page._populate()
        idx = page._table.model().index(0, 0)
        monkeypatch.setattr(page._table, "indexAt", lambda pos: idx)
        monkeypatch.setattr(RoundMenu, "exec_", lambda self, pos, ani=True, aniType=None: got.update(t=aniType))
        page._show_context_menu(QPoint(20, 10))
        assert got.get("t") == MenuAnimationType.NONE, "右键菜单未按减少动态效果禁用动画"
    finally:
        _close_page(page)


def test_entry_submit_fixed_width_keeps_clear_stationary(qapp, db_env):
    from windows.run_video.entry import EntryPage
    ep = EntryPage()
    try:
        ep.resize(1100, 700)
        ep.show()
        qapp.processEvents()
        w0 = ep._btn_submit.width()
        x_clear0 = ep._btn_clear.x()
        ep._btn_submit.setText("提交中…")
        qapp.processEvents()
        assert ep._btn_submit.width() == w0 and ep._btn_clear.x() == x_clear0
    finally:
        ep.detach_workers()
        ep.close()
        ep.deleteLater()
