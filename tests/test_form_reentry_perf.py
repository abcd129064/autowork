"""离屏验证录入页重入时只刷新发生变化的候选和网格。"""
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication

from core import app_paths, app_settings
from database import aftersale_db, backend, ledger_db, table_db
from windows.aftersale.entry import EntryPage
from windows.run_video import form as video


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    # 不读取本机偏好和数据库，异步查询由测试直接提供候选。
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(backend, "is_mysql_test_mode", lambda: False)
    monkeypatch.setattr(table_db, "DB_PATH", str(tmp_path / "tables.db"))
    monkeypatch.setattr(aftersale_db, "load_last_creator", lambda: "填写人")
    monkeypatch.setattr(aftersale_db, "load_last_resolver", lambda: "")
    monkeypatch.setattr(aftersale_db, "load_last_occurred", lambda: "")
    monkeypatch.setattr(aftersale_db, "load_entry_draft", dict)
    monkeypatch.setattr(EntryPage, "_refresh_cycle_chip", lambda self: None)
    app_settings.invalidate_cache()
    yield app
    app_settings.invalidate_cache()


def test_candidates_preserve_edits_and_only_flush_real_draft(monkeypatch):
    writes, progress = [], []
    monkeypatch.setattr(EntryPage, "_refresh_candidates", lambda self: None)
    monkeypatch.setattr(EntryPage, "_update_required_progress", lambda *args: progress.append(1))
    monkeypatch.setattr(aftersale_db, "save_entry_draft", writes.append)
    monkeypatch.setattr(aftersale_db, "clear_entry_draft", lambda: writes.append(None))
    page = EntryPage()
    try:
        page.show()
        form = page.form
        problem = form.problem_combo
        progress.clear()
        form.load_candidates({"problems": ["问题"], "resolvers": ["甲"]})
        assert problem.text() == "" and problem.currentIndex() == -1
        assert not form.resolver_combo.text()
        assert not progress and not page._draft_timer.isActive()
        page.hide()
        assert not writes

        # 用户的反向选区和已有保存计时器都要留在原处。
        page.show()
        problem.setText("  原文  ")
        problem.setSelection(4, -2)
        form.resolver_combo.setText("甲")
        form.creator_edit.setCursorPosition(1)
        progress.clear()
        timer_id = page._draft_timer.timerId()
        completer = problem.completer()
        model = completer.model()
        data = {"problems": ["其他"], "resolvers": ["乙", "甲"], "creators": ["新"]}
        form.load_candidates(data)
        assert problem.text() == "  原文  " and problem.currentIndex() == -1
        assert problem.selectedText() == "原文" and problem.cursorPosition() == 2
        assert form.resolver_combo.currentIndex() == 1
        assert form.creator_edit.cursorPosition() == 1
        assert problem.completer() is completer and completer.model() is model
        assert model.stringList() == data["problems"]

        # 相同候选不能重置补全模型或重建下拉项。
        item = problem.items[0]
        resets = []
        model.modelReset.connect(lambda: resets.append(1))
        form.load_candidates(data)
        assert not resets and item is problem.items[0]
        assert not progress and page._draft_timer.timerId() == timer_id != -1
        page.hide()
        assert len(writes) == 1 and writes[0]["problem"] == "原文"
    finally:
        page.close()
        page.deleteLater()


def test_initial_required_progress_does_not_depend_on_candidate_signals(monkeypatch):
    monkeypatch.setattr(EntryPage, "_refresh_candidates", lambda self: None)
    page = EntryPage()
    try:
        required = page.form._required_map()
        missing = [name for name, bad, *_ in required if bad]
        assert page._prog.value() == len(required) - len(missing)
        assert all(name in page._prog_text.text() for name in missing)
        assert not page._draft_timer.isActive()
    finally:
        page.deleteLater()


def test_reentry_shares_running_candidate_query():
    worker = SimpleNamespace(isRunning=lambda: True)
    page = SimpleNamespace(_cand_worker=worker)
    EntryPage._refresh_candidates(page)
    assert page._cand_worker is worker


def test_video_reentry_reflows_only_after_breakpoint(monkeypatch):
    monkeypatch.setattr(ledger_db, "load_last_occurred", lambda: "")
    monkeypatch.setattr(video, "_default_creator", lambda: "")
    monkeypatch.setattr(video.LedgerForm, "_load_kind_candidates", lambda *_: None)
    form = video.LedgerForm()
    try:
        form.resize(video._WIDE_3COL_MIN + 100, 900)
        form.show()
        form.hide()
        calls = []
        place = form._place_grid
        monkeypatch.setattr(form, "_place_grid", lambda g, b, c: (calls.append(c), place(g, b, c)))
        form.show()
        assert not calls
        form.hide()
        form.resize(video._WIDE_2COL_MIN + 100, 900)
        form.show()
        assert calls == [2, 2, 2]
    finally:
        form.close()
        form.deleteLater()
