# -*- coding: utf-8 -*-
"""俄罗斯方块新增页签回归：上游复用矩阵与计分升级规则、碰撞踢墙、锁定缓冲、
Hold 单次限制、消行计分与等级目标，以及 GamePage 第五页签集成与窄宽布局。

moyu_widgets 与 tetris_game 的持久化函数全部替换为共享内存字典，不碰真实 moyu_state.json。
"""
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication

import windows.management.moyu_widgets as mw
import windows.management.tetris_game as tg
from windows.management.tetris_game import TetrisEngine, TetrisWidget
from windows.management.moyu_page import GamePage


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


@pytest.fixture(autouse=True)
def mem_state(monkeypatch):
    store = {}
    for mod in (mw, tg):
        monkeypatch.setattr(mod, "load_moyu_state", lambda: dict(store))
        monkeypatch.setattr(mod, "save_moyu_state", lambda patch: store.update(patch))
    return store


def _key(widget, key, mod=Qt.KeyboardModifier.NoModifier):
    QApplication.sendEvent(widget, QKeyEvent(QEvent.Type.KeyPress, key, mod))


def _fill_except(board, rows, free_cols):
    for r in rows:
        for c in range(board[0].__len__()):
            if c not in free_cols:
                board[r][c] = 1


# ==================== 上游复用数据与纯规则 ====================

def test_mino_map_integrity_and_color_ids():
    assert len(tg._MINO_MAP) == 7
    for kind, states in enumerate(tg._MINO_MAP, 1):
        assert len(states) == 4
        for grid in states:
            assert len(grid) == 4 and all(len(r) == 4 for r in grid)
            cells = [v for row in grid for v in row if v]
            assert len(cells) == 4 and set(cells) == {kind}


def test_seven_bag_randomizer_and_determinism():
    def seq_for(seed):
        e = TetrisEngine(seed=seed)
        return [e.current, e.next_kind] + [e._take_bag() for _ in range(20)]

    assert seq_for(42) == seq_for(42)
    # 从空袋开始连取 7 块应为 1~7 各一次（绕过 __init__ 预取的 current/next 两块）
    import random
    e3 = TetrisEngine.__new__(TetrisEngine)
    e3.bag = []
    e3.rng = random.Random(7)
    bag_out = [e3._take_bag() for _ in range(7)]
    assert sorted(bag_out) == [1, 2, 3, 4, 5, 6, 7]


def test_movement_collision_and_wall_kick():
    e = TetrisEngine(seed=1)
    e.start()
    e.current = 4  # O 块
    e.rot = 0
    e.x = 3
    while e.move_left():
        pass
    assert not e._collides(e.current, e.x, e.y, e.rot)
    left_stop = e.x
    assert e.move_left() is False and e.x == left_stop

    # 把 T 块贴左墙并构造侧面阻挡使原地旋转失败，踢墙后仍落在合法位置
    e.current = 6  # T 块
    e.x = -1
    # 若原地或负坐标可碰撞，rotate 内部要么失败 False，要么返回 True 且结果不碰撞
    ok = e.rotate(1)
    if ok:
        assert not e._collides(e.current, e.x, e.y, e.rot)
    assert e._collides(e.current, e.x, e.y, e.rot) is False


def test_wall_kick_shifts_horizontal_near_wall():
    # 固定构造一块贴左墙 T 竖块：rot 2 或 3 中挑原位置贴墙旋转会出界的场景
    e = TetrisEngine(seed=3)
    e.start()
    e.current = 6
    # 扫描一个左墙 x 使直接旋转 (ox=0) 碰撞而踢墙能成功
    found = False
    for x in (-1, 0, 1):
        for r in (0, 1, 2, 3):
            e.x, e.y, e.rot = x, 8, r
            if e._collides(e.current, e.x, e.y, e.rot):
                continue
            direct_rot = (r + 1) % 4
            direct_hits = e._collides(e.current, e.x, e.y, direct_rot)
            if direct_hits and e.rotate(1):
                assert not e._collides(e.current, e.x, e.y, e.rot)
                found = True
                break
        if found:
            break
    assert found


def test_gravity_lock_delay_and_basic_score():
    e = TetrisEngine(start_level=5)
    e.start()
    assert e.level == 5 and e.goal == 25 and e.interval_ms == 122  # int(300*0.8^4)
    e.current = 4
    e.x, e.y, e.rot = 3, 0, 0
    # 推进一个重力间隔下落一行
    assert e.tick(e.interval_ms) is False and e.y == 1 and e.lock_ms == 0
    # 放到盘底贴地位置：累计贴地时间未满 500ms 不锁，满 500ms 立即锁定
    e.y = e.ghost_y()
    for _ in range(4):
        assert e.tick(120) is False
    assert e.lock_ms == 480 and e.on_ground()
    locked = e.tick(30)
    assert locked is True
    locked_cells = sum(1 for r in range(e.ROWS) for c in range(e.COLS) if e.board[r][c] == 4)
    assert locked_cells == 4
    assert e.score == 10 * e.level  # 未消行只有上游落地基础分 10*level


def test_two_line_clear_and_four_line_tetris_score():
    # 两消：底下两行只留 O 块横向两格 (1,2)，得分 20 + 150 = 170
    e = TetrisEngine(start_level=1)
    e.start()
    _fill_except(e.board, (18, 19), free_cols=(1, 2))
    e.current, e.rot, e.x, e.y = 4, 0, 0, 0
    # 按矩阵实际非零列定位 x 使 O 块落入 1、2 列
    first_row_cols = [c for c, v in enumerate(tg._MINO_MAP[3][0][0]) if v]
    e.x = 1 - first_row_cols[0]
    before_score = e.score
    assert e.hard_drop() is True
    assert e.last_cleared == 2 and e.lines == 2
    assert e.score - before_score == 10 + 150 == 160
    assert e.goal == 5 - 2
    assert sum(v != 0 for row in e.board for v in row) == 0

    # 四消 Tetris：底下四行只留竖直 I 块的列 5，得分 10 + 1000 = 1010 并升级（goal 预设 4）
    e2 = TetrisEngine(start_level=1)
    e2.start()
    _fill_except(e2.board, (16, 17, 18, 19), free_cols=(5,))
    e2.current, e2.rot, e2.x = 1, 1, 5 - 2
    e2.goal = 4
    before2 = e2.score
    e2.hard_drop()
    assert e2.last_cleared == 4 and e2.lines == 4
    assert e2.score - before2 == 10 * 1 + 1000 * 1 == 1010
    assert e2.level == 2 and e2.goal == 10  # 上游 goal < 1 时 level+1 后 goal += level*5
    assert e2.interval_ms == 240
    # 4 消触发预览/控件金框标志由 last_cleared 提供给 UI
    assert e2.last_cleared >= 4


def test_landed_piece_can_still_rotate_and_move_before_lock():
    """用户反馈场景：已落地但未出下一块前，仍可左右移动和切换方向继续微调。"""
    e = TetrisEngine(seed=4)
    e.start()
    e.current = 6  # T 块在平整地面旋转会触发向上踢墙
    e.rot = 0
    e.x, e.y = 4, 0
    e.y = e.ghost_y()
    assert e.on_ground()

    # 贴地已等 300ms，仍未锁定
    assert e.tick(300) is False and e.lock_ms == 300

    # 贴地旋转方向：成功且锁定计时清零
    assert e.rotate(1) is True
    assert e.lock_ms == 0

    # 贴地左右移动：成功且锁定计时清零
    e.tick(200)
    x_before = e.x
    assert e.move_left() is True and e.x == x_before - 1 and e.lock_ms == 0

    # 连续 6 轮在地面左右交替微调，每 300ms 调整一次，累计超 3.6 秒也不落锁、不换下一块
    held_kind = e.current
    for _ in range(6):
        assert e.tick(300) is False
        assert e.move_left() is True and e.lock_ms == 0
        assert e.tick(300) is False
        assert e.move_right() is True and e.lock_ms == 0
    assert e.current == held_kind and e.y < e.ROWS

    # 松手不再微调后，500ms 落地窗口到点才锁定并落下一块
    assert e.tick(e.LOCK_DELAY_MS) is True
    assert e.lock_ms == 0 and e.y == 0


def test_lock_delay_move_resets_are_capped():
    e = TetrisEngine(seed=4)
    e.start()
    e.current = 4  # O 块水平移动必然成功且贴地
    e.rot = 0
    e.y = e.ghost_y()
    direction = -1
    for _ in range(e.MAX_MOVE_RESETS):
        moved = e.move_left() if direction < 0 else e.move_right()
        if not moved:
            direction *= -1
            moved = e.move_left() if direction < 0 else e.move_right()
        assert moved is True
        e.tick(10)
    assert e.move_resets == e.MAX_MOVE_RESETS
    # 重置次数用完后不再无限重置，500ms 后正常落锁
    assert e.tick(e.LOCK_DELAY_MS) is True


def test_board_heartbeat_fixed_and_soft_drop_cleared_on_pause(qapp):
    b = tg.TetrisBoard()
    b.start()
    assert b._timer.isActive() and b._timer.interval() == TetrisEngine.TICK_MS

    # Qt 槽函数里的 Python 异常默认只写 stderr 不会挂 pytest，挂钩 excepthook 强校验真实心跳无异常
    slot_errors = []
    old_hook = sys.excepthook
    sys.excepthook = lambda *args: slot_errors.append(args)
    try:
        x0 = b.engine.x
        _key(b, Qt.Key.Key_Left)
        _key(b, Qt.Key.Key_Right)
        assert b._timer.isActive() and b._timer.interval() == TetrisEngine.TICK_MS

        _key(b, Qt.Key.Key_Down)
        assert b.engine.soft_drop is True
        b.pause()
        assert b.engine.soft_drop is False and b.state() == "paused"
        b.resume()

        # 真实定时器跑在贴地方块上：持续按键微调 1.1 秒不落锁，松手 0.7 秒自然落锁
        eng = b.engine
        eng.current, eng.rot, eng.x = 6, 0, 4
        eng.y = eng.ghost_y()
        import time
        t0 = time.perf_counter()
        keys = (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up)
        k = 0
        while time.perf_counter() - t0 < 1.1:
            qapp.processEvents()
            time.sleep(0.03)
            if (time.perf_counter() - t0) >= k * 0.15:
                _key(b, keys[k % len(keys)])
                k += 1
        assert slot_errors == [], slot_errors
        # 仍在 running 且未因落地等待超时而提前换掉手中这块（持续重置最多 15 次）
        assert b.state() == "running"

        t1 = time.perf_counter()
        while time.perf_counter() - t1 < 0.8:
            qapp.processEvents()
            time.sleep(0.03)
        assert slot_errors == [], slot_errors
        assert eng.score >= 10, "松手 0.8 秒后贴地方块未落锁，真实心跳可能未推进"
    finally:
        sys.excepthook = old_hook
        b.close()
        b.deleteLater()
        qapp.processEvents()


def test_ghost_position_matches_hard_drop():
    e = TetrisEngine(seed=5)
    e.start()
    gy = e.ghost_y()
    grid = tg._MINO_MAP[e.current - 1][e.rot]
    expected = {(e.x + c, gy + r) for r in range(4) for c in range(4) if grid[r][c]}
    e.hard_drop()
    actual = {(c, r) for r in range(e.ROWS) for c in range(e.COLS) if e.board[r][c]}
    assert expected == actual


def test_hold_single_use_and_reset_on_lock():
    e = TetrisEngine(seed=9)
    e.start()
    first = e.current
    second = e.next_kind
    assert e.hold_piece() is True
    assert e.hold_kind == first and e.current == second
    assert e.hold_used is True
    assert e.hold_piece() is False  # 同一块落盘前不能连续暂存

    e.hard_drop()
    assert e.hold_used is False
    cur_before = e.current
    assert e.hold_piece() is True and e.current == first and e.hold_kind == cur_before


def test_game_over_on_spawn_and_restart():
    e = TetrisEngine(seed=2)
    e.start()
    for x in range(2, 8):
        e.board[0][x] = 3
    e.current = 4
    e.hard_drop()
    assert e.state in ("over", "running")
    # 直接把顶行出生区填满再强制出块必触发 over
    for x in range(10):
        e.board[0][x] = 3
        e.board[1][x] = 3
    e.state = "running"
    e._spawn_next()
    assert e.state == "over"
    e.start()  # over 态 start 自动清盘重开
    assert e.state == "running" and all(v == 0 for v in e.board[0])


# ==================== Qt 控件与 GamePage 集成 ====================

def test_tetris_widget_controls_and_persistence(qapp, mem_state):
    w = TetrisWidget()
    b = w._board
    # 运行中被 auto_pause 切走时，auto_resume 自动恢复
    b.start()
    w.auto_pause()
    assert b.state() == "paused" and w._auto_paused is True
    w.auto_resume()
    assert b.state() == "running"

    # 用户按 P 手动暂停时，切页触发的 auto_pause/auto_resume 不应替用户恢复
    _key(b, Qt.Key.Key_P)
    assert b.state() == "paused"
    w.auto_pause()
    assert w._auto_paused is False
    w.auto_resume()
    assert b.state() == "paused"

    # 手动恢复后再硬降得分；若仍处暂停态，上一行硬降被忽略会验证出状态卡死
    _key(b, Qt.Key.Key_P)
    assert b.state() == "running"
    _key(b, Qt.Key.Key_Space)
    assert w._lbl_score.text() != "得分：0"

    w._combo_start.setCurrentIndex(1)  # 5 级起档
    assert b.engine.level == 5 and mem_state.get("tetris_start_level") == 5
    w._restart()
    assert b.state() == "running" and w._lbl_score.text() == "得分：0"
    w.close()
    w.deleteLater()


def test_game_page_five_tabs_tetris_and_narrow_fit(qapp, mem_state):
    w = GamePage()
    w.ensure_built()
    w.resize(640, 540)
    w.show()
    qapp.processEvents()
    try:
        assert w.width() <= 645, f"窄容器被内部标签反向撑宽: {w.width()}"
        assert "tetris" in w._pages and w._pages["tetris"] is w.game_tetris
        assert len(w._pages) == 5
        w.switch_game("tetris")
        qapp.processEvents()
        assert w.stack.currentWidget() is w.game_tetris
        assert "硬降" in w._hint_full

        for attr in ("_btn_toggle", "_btn_restart", "_combo_start"):
            btn = getattr(w.game_tetris, attr)
            pos = btn.mapTo(w, btn.rect().topLeft())
            assert pos.x() >= 0
            assert pos.x() + btn.width() <= w.width(), (attr, pos.x(), btn.width(), w.width())
            assert pos.y() + btn.height() <= w.height()
    finally:
        w.detach_workers()
        w.close()
        w.deleteLater()
        qapp.processEvents()
