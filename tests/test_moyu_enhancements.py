# -*- coding: utf-8 -*-
"""摸鱼中心细节增强回归：2048 撤销/多尺寸/滑动、贪吃蛇穿墙/金果/快捷键、
扫雷问号标记与智能一步、阅读器纸色模式与进度百分比，以及 GamePage 容器与窄宽不裁切。

所有 moyu_state 读写替换为内存字典，不读写真实 moyu_state.json，也不发起网络请求。
"""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication, QScrollArea

import windows.management.moyu_widgets as mw
from windows.management.moyu_page import GamePage
from windows.management.moyu_widgets import (Game2048Widget, SnakeWidget,
                                             MinesweeperWidget)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def mem_state(monkeypatch):
    """内存态持久化替身：patch 合并进 dict，测试可检查落盘内容而不碰磁盘。"""
    store = {}
    monkeypatch.setattr(mw, "load_moyu_state", lambda: dict(store))

    def _save(patch):
        store.update(patch)

    monkeypatch.setattr(mw, "save_moyu_state", _save)
    return store


def _key(widget, key, mod=Qt.KeyboardModifier.NoModifier):
    ev = QKeyEvent(QEvent.Type.KeyPress, key, mod)
    QApplication.sendEvent(widget, ev)


def _click_pair(widget, p1, p2):
    press = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(*p1), QPointF(*p1),
                        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
                        Qt.KeyboardModifier.NoModifier)
    release = QMouseEvent(QEvent.Type.MouseButtonRelease, QPointF(*p2), QPointF(*p2),
                          Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier)
    widget.mousePressEvent(press)
    widget.mouseReleaseEvent(release)


# ==================== 2048 ====================

def test_2048_undo_restores_grid_and_score(qapp, mem_state):
    w = Game2048Widget()
    b = w._board
    b._grid = [[2, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
    before = [r[:] for r in b._grid]
    b._apply_move("left")
    assert b._grid[0][0] == 4  # 左侧 2+2 合并成 4，新块随机落在任意空格
    assert w._score == 4
    assert w._lbl_score.text() == "得分：4"
    assert b.can_undo() and w._btn_undo.isEnabled()

    assert b.undo() is True
    assert b._grid == before
    assert w._score == 0 and w._lbl_score.text() == "得分：0"
    assert w._lbl_moves.text() == "步数：0"
    assert b.can_undo() is False and w._btn_undo.isEnabled() is False
    w.close()
    w.deleteLater()


def test_2048_undo_works_after_over_and_z_key(qapp):
    w = Game2048Widget()
    b = w._board
    b._grid = [[2, 2, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
    before = [r[:] for r in b._grid]
    b._apply_move("left")
    b._over = True
    _key(b, Qt.Key.Key_Z)
    assert b._over is False and b._grid == before
    assert b.undo() is False  # 栈已空幂等返回 False
    w.close()
    w.deleteLater()


def test_2048_multi_size_and_merge_length(qapp, mem_state):
    w = Game2048Widget()
    w._combo_size.setCurrentIndex(0)  # 3×3 挑战
    b = w._board
    assert b.size_value() == 3
    assert len(b._grid) == 3 and all(len(r) == 3 for r in b._grid)
    assert mem_state.get("board_2048_size") == 3
    assert w._score == 0 and w._lbl_score.text() == "得分：0"

    w._combo_size.setCurrentIndex(2)  # 5×5 休闲
    assert b.size_value() == 5
    assert len(b._grid) == 5 and all(len(r) == 5 for r in b._grid)
    assert b._merge_line([2, 2, 2], [0]) == [4, 2, 0]
    assert len(b._merge_line([2, 2, 2, 2, 4], [0])) == 5
    w.close()
    w.deleteLater()


def test_2048_mouse_swipe_moves_board(qapp):
    w = Game2048Widget()
    b = w._board
    b._grid = [[0, 0, 2, 2], [0, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]
    _click_pair(b, (260, 120), (80, 120))  # 向左滑超过阈值
    assert b._grid[0][0] == 4  # 左侧合并出 4
    assert b._moves == 1
    # 小幅抖动不触发移动
    _click_pair(b, (100, 100), (110, 104))
    assert b._moves == 1
    w.close()
    w.deleteLater()


# ==================== 贪吃蛇 ====================

def test_snake_wrap_mode_and_wall_death(qapp, mem_state):
    w = SnakeWidget()
    b = w._board
    w._chk_wrap.setChecked(True)
    assert b._wrap is True and mem_state.get("snake_wrap") is True

    cy = b.ROWS // 2
    b.start()
    b._timer.stop()
    b._snake.clear()
    b._snake.extend([(b.COLS - 1, cy), (b.COLS - 2, cy), (b.COLS - 3, cy)])
    b._dir = (1, 0)
    b._food = (0, cy)  # 回绕出口正好放一颗食物，吃后长度变 4
    b._tick()
    assert b.state() == "running"
    assert b._snake[0] == (0, cy) and b.length() == 4

    w._chk_wrap.setChecked(False)
    b._snake.clear()
    b._snake.extend([(b.COLS - 1, cy), (b.COLS - 2, cy), (b.COLS - 3, cy)])
    b._dir = (1, 0)
    b._tick()
    assert b.state() == "over"
    w.close()
    w.deleteLater()


def test_snake_bonus_food_spawn_eat_and_expire(qapp):
    w = SnakeWidget()
    b = w._board
    gain = mw._SNAKE_LEVELS[b.level()]["gain"]
    b.start()
    b._timer.stop()

    # 第 4 个普通食物触发金果刷新
    b._foods_eaten = 3
    hx, hy = b._snake[0]
    b._food = (hx + 1, hy)
    b._tick()
    assert b._foods_eaten == 4
    assert b._bonus_food is not None and b._bonus_ttl > 0
    assert b._bonus_food != b._food

    # 直接吃掉金果：三倍得分且金果消失
    hx, hy = b._snake[0]
    b._bonus_food = (hx + 1, hy)
    b._food = (2, 2) if (2, 2) != (hx + 1, hy) else (3, 3)
    before_score = w._score
    b._tick()
    assert w._score == before_score + gain * 3
    assert b._bonus_food is None

    # 放置不吃，倒计时耗尽自动消失
    hx, hy = b._snake[0]
    b._bonus_food = (min(hx + 5, b.COLS - 1), (hy + 3) % b.ROWS)
    if b._bonus_food in b._snake:
        b._bonus_food = (0, 0)
    b._bonus_ttl = 1
    b._bonus_total = 30
    b._tick()
    assert b._bonus_food is None
    w.close()
    w.deleteLater()


def test_snake_r_key_and_space_pause(qapp):
    w = SnakeWidget()
    b = w._board
    w._score = 50
    _key(b, Qt.Key.Key_R)
    assert b.state() == "running" and w._score == 0
    assert w._lbl_score.text() == "得分：0"

    _key(b, Qt.Key.Key_Space)
    assert b.state() == "paused"
    _key(b, Qt.Key.Key_Space)
    assert b.state() == "running"
    w.close()
    w.deleteLater()


# ==================== 扫雷 ====================

def test_mines_question_cycle_and_counts(qapp, mem_state):
    w = MinesweeperWidget()
    b = w._board
    # 默认关闭：保持原有两态行为
    b.toggle_flag(0, 0)
    assert b._grid[0][0] == mw._FLAG
    b.toggle_flag(0, 0)
    assert b._grid[0][0] == mw._HIDDEN

    w._chk_question.setChecked(True)
    assert mem_state.get("mines_question") is True
    b.toggle_flag(0, 0)
    assert b._grid[0][0] == mw._FLAG and b._flags == 1
    b.toggle_flag(0, 0)
    assert b._grid[0][0] == mw._QUESTION and b._flags == 0
    b.toggle_flag(0, 0)
    assert b._grid[0][0] == mw._HIDDEN
    w.close()
    w.deleteLater()


def test_mines_smart_step_flags_and_opens_safe(qapp):
    w = MinesweeperWidget()
    b = w._board
    b._planted = True
    b._state = "running"
    b._timer.stop()
    b._mineset = {(0, 0), (4, 4)}
    b._numbers = [[b._adj_count(x, y) for x in range(b._cols)]
                  for y in range(b._rows)]
    b._grid = [[mw._HIDDEN] * b._cols for _ in range(b._rows)]

    # 打开 (0,1)（数字 1），先插旗 (0,0)：智能一步应翻开它周围所有安全隐藏格
    b.reveal(0, 1)
    b.toggle_flag(0, 0)
    flags_added, opened = b.smart_step()
    assert b._grid[0][0] == mw._FLAG
    assert opened > 0
    assert b._grid[1][1] == mw._OPEN  # (1,1) 在 (0,1) 邻域内且非雷，被展开

    # 另起一格不插旗测标雷推理：把数字格周围非雷邻格全部预开，只留雷格隐藏
    w2 = MinesweeperWidget()
    b2 = w2._board
    b2._planted = True
    b2._state = "running"
    b2._timer.stop()
    b2._mineset = {(2, 2)}
    b2._numbers = [[b2._adj_count(x, y) for x in range(b2._cols)]
                   for y in range(b2._rows)]
    b2._grid = [[mw._HIDDEN] * b2._cols for _ in range(b2._rows)]
    for nx, ny in b2._neighbors(2, 3):
        if (nx, ny) != (2, 2):
            b2._grid[ny][nx] = mw._OPEN
    b2._grid[3][2] = mw._OPEN  # (2,3) 本身是数字格
    b2._opened = sum(row.count(mw._OPEN) for row in b2._grid)
    added, _opened2 = b2.smart_step()
    assert added >= 1 and b2._grid[2][2] == mw._FLAG
    w.close()
    w.deleteLater()
    w2.close()
    w2.deleteLater()
    qapp.processEvents()


# ==================== GamePage 容器与窄宽布局契约 ====================

def test_game_page_no_outer_scrollarea_and_buttons_visible_at_narrow(qapp):
    w = GamePage()
    w.ensure_built()
    w.resize(640, 540)
    w.show()
    qapp.processEvents()
    try:
        assert not isinstance(w.stack.parentWidget(), QScrollArea)
        assert not any(isinstance(c, QScrollArea) for c in w.children())

        checks = (
            ("2048", w.game_2048, ("_btn_undo", "_btn_restart", "_combo_size"), "Z 撤销"),
            ("snake", w.game_snake, ("_btn_toggle", "_btn_restart", "_chk_wrap"), "空格"),
            ("mines", w.game_mines, ("_btn_toggle", "_btn_auto", "_btn_restart"), "双击"),
            ("reader", w.reader, ("_btn_boss", "_btn_open", "_url_edit"), "老板键"),
        )
        for key, page, attrs, hint_part in checks:
            w.switch_game(key)
            qapp.processEvents()
            assert hint_part in w._lbl_hint.text() or hint_part in w._hint_full
            for attr in attrs:
                btn = getattr(page, attr)
                pos = btn.mapTo(w, btn.rect().topLeft())
                assert pos.x() >= 0, (key, attr, pos.x())
                assert pos.x() + btn.width() <= w.width(), (
                    key, attr, pos.x(), btn.width(), w.width())
                assert pos.y() + btn.height() <= w.height(), (
                    key, attr, pos.y(), btn.height(), w.height())
        w.detach_workers()
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


# ==================== 工具栏垂直居中对齐 ====================

def test_toolbar_rows_share_uniform_height_and_centerline(qapp, mem_state):
    from core.flow_widgets import FlowToolbarScrollArea

    w = GamePage()
    w.ensure_built()
    w.resize(1180, 620)
    w.show()
    qapp.processEvents()
    games = (
        ("reader", w.reader),
        ("2048", w.game_2048),
        ("snake", w.game_snake),
        ("mines", w.game_mines),
        ("tetris", w.game_tetris),
    )
    try:
        for key, game in games:
            w.switch_game(key)
            qapp.processEvents()
            sa = game.findChildren(FlowToolbarScrollArea)[0]
            lay = sa.widget().layout()
            rows = {}
            for i in range(lay.count()):
                wd = lay.itemAt(i).widget()
                if wd is not None and wd.isVisible():
                    g = wd.geometry()
                    rows.setdefault(g.y(), set()).add(g.height())
                    if isinstance(wd, (mw.BodyLabel, mw.CaptionLabel)):
                        assert wd.alignment() & Qt.AlignmentFlag.AlignVCenter
            assert rows and all(hs == {32} for hs in rows.values()), (key, rows)

        # 窄宽折行时阅读器工具栏变高，URL 行必须排在工具栏底部之下不重叠
        w.switch_game("reader")
        w.reader._lbl_source.setText("第1章 末世前一天 ... biquge.mom")
        w.resize(860, 600)
        qapp.processEvents()
        sa = w.reader.findChildren(FlowToolbarScrollArea)[0]
        lay = sa.widget().layout()
        ys = sorted({lay.itemAt(i).widget().y() for i in range(lay.count())
                     if lay.itemAt(i).widget() is not None and lay.itemAt(i).widget().isVisible()})
        assert len(ys) >= 2, f"860px 下阅读器工具栏应折成两行: {ys}"
        for y in ys:
            hs = {lay.itemAt(i).widget().height() for i in range(lay.count())
                  if lay.itemAt(i).widget() is not None
                  and lay.itemAt(i).widget().isVisible()
                  and lay.itemAt(i).widget().y() == y}
            assert hs == {32}, (y, hs)
        url_top = w.reader._url_edit.y()
        assert url_top >= sa.geometry().bottom() + 1, (
            "URL 行与工具栏重叠", url_top, sa.geometry())
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


# ==================== 阅读器纸色与百分比 ====================

def test_reader_paper_mode_and_progress_label(qapp, mem_state):
    w = GamePage()
    w.ensure_built()
    w.resize(860, 580)
    w.show()
    r = w.reader
    r._set_text("\n\n".join(f"第 {i} 段测试文本内容，用于撑出足够滚动高度。" for i in range(80)),
                "正在阅读：测试")
    r._chk_paper.setChecked(True)
    assert r._paper_mode is True and mem_state.get("reader_paper") is True
    assert "#f7f1e3" in r._browser.document().defaultStyleSheet()

    sb = r._browser.verticalScrollBar()
    if sb.maximum() > 0:
        sb.setValue(sb.maximum() // 2)
        qapp.processEvents()
        r._update_progress_label()
        pct = int(r._lbl_progress.text().rstrip("%"))
        assert 20 <= pct <= 80

    r._chk_paper.setChecked(False)
    assert "#f7f1e3" not in r._browser.document().defaultStyleSheet()
    w.close()
    w.deleteLater()
    qapp.processEvents()


def test_game_toolbar_counter_labels_fixed_width(qapp, mem_state, monkeypatch):
    """计分/步数/用时标签位数增长时自身宽度恒定，同一流式工具栏后续按钮不横移。"""
    from windows.management.tetris_game import TetrisWidget
    monkeypatch.setattr("windows.management.tetris_game.load_moyu_state", lambda: {})
    monkeypatch.setattr("windows.management.tetris_game.save_moyu_state", lambda _p: None)

    cases = [
        (Game2048Widget(), "_lbl_moves", "步数：123456", ["_btn_undo"]),
        (SnakeWidget(), "_lbl_score", "得分：123456", ["_btn_toggle"]),
        (MinesweeperWidget(), "_lbl_time", "用时：12345 秒", ["_btn_toggle"]),
        (TetrisWidget(), "_lbl_score", "得分：1234567", ["_btn_toggle"]),
    ]
    try:
        for w, lbl_attr, big_text, btn_attrs in cases:
            w.resize(1200, 500)
            w.show()
            qapp.processEvents()
            lbl = getattr(w, lbl_attr)
            fixed_w = lbl.width()
            btn0 = [(getattr(w, b).x(), getattr(w, b).y(), getattr(w, b).width()) for b in btn_attrs]
            lbl.setText(big_text)
            for n in (100, 1000, 999999):
                w._lbl_best.setText(f"最高分：{n}")
            qapp.processEvents()
            assert lbl.width() == fixed_w, f"{type(w).__name__} 计数标签宽度未锁定"
            btn1 = [(getattr(w, b).x(), getattr(w, b).y(), getattr(w, b).width()) for b in btn_attrs]
            assert btn1 == btn0, f"{type(w).__name__} 计数变化推挤工具栏按钮: {btn0} -> {btn1}"
    finally:
        for w, *_ in cases:
            w.close()
            w.deleteLater()
        qapp.processEvents()
