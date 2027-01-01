# -*- coding: utf-8 -*-
"""小游戏重开后得分归零回归：2048 与贪吃蛇。

历史 bug：2048 按 R 键重开、贪吃蛇终局后按方向键/「开始」开新局，都只清
棋盘不清控件侧分数，新局得分从上一局继续累加，还会把累计分误提交为最高分。
修复后棋盘在 reset/_reset 时发射 round_reset，控件监听后统一归零。
"""

import sys

import pytest

from PySide6.QtWidgets import QApplication

import windows.management.moyu_widgets as moyu_widgets
from windows.management.moyu_widgets import Game2048Widget, SnakeWidget


@pytest.fixture(scope="module")
def qapp():
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    yield _qapp


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch):
    """摸鱼状态读写全部隔离：不读真实纪录，也不写真实 moyu_state.json"""
    monkeypatch.setattr(moyu_widgets, "load_moyu_state", lambda: {})
    monkeypatch.setattr(moyu_widgets, "save_moyu_state", lambda patch: None)


def test_2048_reset_paths_clear_score(qapp):
    """2048：R 键（board.reset）与「重新开始」按钮两条路径都必须把本局得分清零"""
    for initial, trigger in ((100, lambda w: w._board.reset()),
                             (88, lambda w: w._restart())):
        w = Game2048Widget()
        w._board.score_changed.emit(initial)
        assert w._score == initial
        assert str(initial) in w._lbl_score.text()
        trigger(w)
        assert w._score == 0
        assert w._lbl_score.text() == "得分：0"


def test_snake_new_round_and_restart_clear_score(qapp):
    """贪吃蛇：终局后开新局（方向键/开始）与「重开」按钮两条路径都要清零"""
    # 终局后 start() 开新局（= 方向键/开始按钮的真实路径）
    w = SnakeWidget()
    w._board.score_changed.emit(10)
    w._board.score_changed.emit(20)
    assert w._score == 30
    w._board._state = "over"
    w._board.start()
    assert w._score == 0
    assert w._lbl_score.text() == "得分：0"

    # 「重开」按钮路径
    w = SnakeWidget()
    w._board.score_changed.emit(10)
    assert w._score == 10
    w._restart()
    assert w._score == 0
    assert w._lbl_score.text() == "得分：0"
