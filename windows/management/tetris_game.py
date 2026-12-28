# -*- coding: utf-8 -*-
"""俄罗斯方块：规则核心复用自开源项目 PYTRIS，界面与渲染为项目自研 QPainter 实现。

复用来源：injekim/PYTRIS（MIT License）
上游仓库：https://github.com/injekim/PYTRIS
固定提交：6563f14abafc92ec5dbc4ee5c53375aae478fcb5（2017-08-12）
版权与许可：MIT License, Copyright (c) 2017 INJE ™；上游 pytris.py 首行另标注
           PYTRIS™ Copyright (c) 2017 Jason Kim。
许可证原文：licenses/pytris/pytris.LICENSE（登记于 licenses/INDEX.md §三之二）

复用范围（仅纯规则，剥离 pygame、音效与 leaderboard.txt 文件读写）：
1. tetrimino.mino_map：7 种方块的 4 个旋转态 4×4 矩阵，数值 1~7 同时代表色索引。
2. 碰撞判定：is_bottom / is_leftedge / is_rightedge / is_turnable_r / is_turnable_l
   合并为统一的 _collides，棋盘由上游 matrix[x][y] 改为行优先 board[y][x]。
3. 旋转踢墙偏移顺序：(0,0), (0,-1), (1,0), (-1,0), (0,-2), (2,0), (-2,0)。
   上游左旋有两处分支把旋转符号误写成 +1，这里统一按 direction 一次修正索引。
4. 计分与升级：落地基础分 10×level、消行 50/150/350/1000×level、每级目标 level×5 行、
   15 级上限、300ms 起步与每级乘 0.8 的提速比例。
5. Hold 暂存交换与 Next 预览机制、七种方块配色。

项目自研部分：QPainter 棋盘与圆角高光方块、Ghost 落点投影、四消金色描边提示、
7-bag 洗牌随机袋（替代上游纯 randint，减少长期不出某块的情况）、侧栏 Next/Hold 预览、
500ms 落地锁定窗口与贴地移动旋转重置（上限 15 次）及固定 20ms 心跳调度、
Fluent 流式工具栏、moyu_state.json 最高分与起档持久化。
"""

import random
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from qfluentwidgets import BodyLabel, CaptionLabel, ComboBox, PushButton

from core.design_tokens import SEMANTIC
from core.flow_widgets import make_flow_toolbar
from windows.management.moyu_widgets import (_lock_counter_label_width,
                                             load_moyu_state, polish_game_toolbar,
                                             save_moyu_state)

# 逐字取自上游 mino.py 的 tetrimino.mino_map，MIT License Copyright (c) 2017 INJE
_MINO_MAP = [   [   [   [0, 0, 0, 0],
            [1, 1, 1, 1],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 1, 0],
            [0, 0, 1, 0],
            [0, 0, 1, 0],
            [0, 0, 1, 0]],
        [   [0, 0, 0, 0],
            [0, 0, 0, 0],
            [1, 1, 1, 1],
            [0, 0, 0, 0]],
        [   [0, 1, 0, 0],
            [0, 1, 0, 0],
            [0, 1, 0, 0],
            [0, 1, 0, 0]]],
    [   [   [2, 0, 0, 0],
            [2, 2, 2, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 2, 2, 0],
            [0, 2, 0, 0],
            [0, 2, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 0, 0],
            [2, 2, 2, 0],
            [0, 0, 2, 0],
            [0, 0, 0, 0]],
        [   [0, 2, 0, 0],
            [0, 2, 0, 0],
            [2, 2, 0, 0],
            [0, 0, 0, 0]]],
    [   [   [0, 0, 3, 0],
            [3, 3, 3, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 3, 0, 0],
            [0, 3, 0, 0],
            [0, 3, 3, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 0, 0],
            [3, 3, 3, 0],
            [3, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [3, 3, 0, 0],
            [0, 3, 0, 0],
            [0, 3, 0, 0],
            [0, 0, 0, 0]]],
    [   [   [0, 4, 4, 0],
            [0, 4, 4, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 4, 4, 0],
            [0, 4, 4, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 4, 4, 0],
            [0, 4, 4, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 4, 4, 0],
            [0, 4, 4, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]]],
    [   [   [0, 5, 5, 0],
            [5, 5, 0, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 5, 0, 0],
            [0, 5, 5, 0],
            [0, 0, 5, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 0, 0],
            [0, 5, 5, 0],
            [5, 5, 0, 0],
            [0, 0, 0, 0]],
        [   [5, 0, 0, 0],
            [5, 5, 0, 0],
            [0, 5, 0, 0],
            [0, 0, 0, 0]]],
    [   [   [0, 6, 0, 0],
            [6, 6, 6, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 6, 0, 0],
            [0, 6, 6, 0],
            [0, 6, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 0, 0],
            [6, 6, 6, 0],
            [0, 6, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 6, 0, 0],
            [6, 6, 0, 0],
            [0, 6, 0, 0],
            [0, 0, 0, 0]]],
    [   [   [7, 7, 0, 0],
            [0, 7, 7, 0],
            [0, 0, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 7, 0],
            [0, 7, 7, 0],
            [0, 7, 0, 0],
            [0, 0, 0, 0]],
        [   [0, 0, 0, 0],
            [7, 7, 0, 0],
            [0, 7, 7, 0],
            [0, 0, 0, 0]],
        [   [0, 7, 0, 0],
            [7, 7, 0, 0],
            [7, 0, 0, 0],
            [0, 0, 0, 0]]]]

# 取自上游 ui_variables 七种颜色，顺序对应方块编号 1~7
_PIECE_COLORS = {
    1: "#45cecc",
    2: "#406ff9",
    3: "#fdbd35",
    4: "#f6e35a",
    5: "#62be44",
    6: "#f240eb",
    7: "#e10d1b",
}

# 取自上游旋转处 Kick 分支的尝试顺序：原地、上提 1 格、右移 1、左移 1、上提 2、右移 2、左移 2
_KICK_OFFSETS = ((0, 0), (0, -1), (1, 0), (-1, 0), (0, -2), (2, 0), (-2, 0))

_LINE_SCORE = {1: 50, 2: 150, 3: 350, 4: 1000}


class TetrisEngine:
    """俄罗斯方块纯逻辑引擎：不依赖 Qt，便于单测与无界面复用。"""

    COLS = 10
    ROWS = 20
    TICK_MS = 20
    LOCK_DELAY_MS = 500
    MAX_MOVE_RESETS = 15
    SOFT_DROP_MS = 30
    MAX_LEVEL = 15
    SPEED_BASE_MS = 300
    SPEED_FACTOR = 0.8
    SPEED_MIN_MS = 45
    START_LEVELS = (1, 5, 10)

    def __init__(self, start_level=1, seed=None):
        self.rng = random.Random(seed)
        self.start_level = start_level if start_level in self.START_LEVELS else 1
        self.bag = []
        self.reset()

    @classmethod
    def _interval_for_level(cls, level):
        raw = int(cls.SPEED_BASE_MS * (cls.SPEED_FACTOR ** (level - 1)))
        # 15 级按纯比例只有约 13ms 人眼跟不上，保留下限避免难度失控
        return max(cls.SPEED_MIN_MS, raw)

    def reset(self):
        self.board = [[0] * self.COLS for _ in range(self.ROWS)]
        self.bag.clear()
        self.score = 0
        self.lines = 0
        self.last_cleared = 0
        self.level = self.start_level
        self.goal = self.level * 5
        self.interval_ms = self._interval_for_level(self.level)
        self.hold_kind = 0
        self.hold_used = False
        self.gravity_ms = 0
        self.lock_ms = 0
        self.move_resets = 0
        self.soft_drop = False
        self.state = "idle"
        self.next_kind = self._take_bag()
        self.current = 0
        self.x, self.y, self.rot = 3, 0, 0
        self._spawn_next()

    def set_start_level(self, level):
        if level not in self.START_LEVELS:
            return
        self.start_level = level
        self.reset()

    def state_name(self):
        return self.state

    def start(self):
        if self.state == "over":
            self.reset()
        elif self.state == "paused":
            self.resume()
            return
        self.state = "running"

    def restart(self):
        self.reset()
        self.state = "running"

    def pause(self):
        if self.state == "running":
            self.soft_drop = False
            self.state = "paused"

    def resume(self):
        if self.state == "paused":
            self.state = "running"

    def _take_bag(self):
        if not self.bag:
            self.bag = [1, 2, 3, 4, 5, 6, 7]
            self.rng.shuffle(self.bag)
        return self.bag.pop()

    def _spawn_next(self):
        self.current = self.next_kind
        self.next_kind = self._take_bag()
        self.x, self.y, self.rot = 3, 0, 0
        self.gravity_ms = 0
        self.lock_ms = 0
        self.move_resets = 0
        self.hold_used = False
        if self._collides(self.current, self.x, self.y, self.rot):
            self.state = "over"

    def _collides(self, kind, x, y, rot):
        grid = _MINO_MAP[kind - 1][rot % 4]
        for r in range(4):
            for c in range(4):
                if not grid[r][c]:
                    continue
                cx, cy = x + c, y + r
                if cx < 0 or cx >= self.COLS or cy >= self.ROWS or cy < 0:
                    return True
                if self.board[cy][cx]:
                    return True
        return False

    def move_left(self):
        return self._shift(-1)

    def move_right(self):
        return self._shift(1)

    def set_soft_drop(self, on: bool):
        """开关软降：按住方向键下时把重力间隔临时压到 SOFT_DROP_MS。"""
        self.soft_drop = bool(on)

    def on_ground(self):
        """当前块下方紧贴障碍或盘底即视为已落地。"""
        return self._collides(self.current, self.x, self.y + 1, self.rot)

    def _reward_adjustment(self):
        """落地后的横移或旋转重置锁定延迟，次数上限防止无限拖延锁死不落。"""
        if not self.on_ground():
            self.lock_ms = 0
            return
        if self.move_resets < self.MAX_MOVE_RESETS:
            self.lock_ms = 0
            self.move_resets += 1

    def _shift(self, dx):
        if self.state != "running":
            return False
        if self._collides(self.current, self.x + dx, self.y, self.rot):
            return False
        self.x += dx
        self._reward_adjustment()
        return True

    def rotate(self, direction=1):
        """顺/逆时针旋转并尝试上游踢墙偏移序列，落地后成功旋转同样重置锁定延迟。"""
        if self.state != "running":
            return False
        new_rot = (self.rot + (1 if direction >= 0 else -1)) % 4
        for ox, oy in _KICK_OFFSETS:
            if not self._collides(self.current, self.x + ox, self.y + oy, new_rot):
                self.x += ox
                self.y += oy
                self.rot = new_rot
                self._reward_adjustment()
                return True
        return False

    def tick(self, dt_ms=None):
        """按毫秒推进重力与锁定计时：落地后有 500ms 可操作窗口，移动或旋转会重置它。

        dt_ms 不传时默认推进一个重力间隔，方便纯逻辑单测按行推进。
        """
        self.last_cleared = 0
        if self.state != "running":
            return False
        dt = self.interval_ms if dt_ms is None else max(0, int(dt_ms))
        step_ms = self.SOFT_DROP_MS if self.soft_drop else self.interval_ms
        self.gravity_ms += dt
        while self.gravity_ms >= step_ms:
            self.gravity_ms -= step_ms
            if self.on_ground():
                self.gravity_ms = 0
                break
            self.y += 1

        if not self.on_ground():
            self.lock_ms = 0
            return False
        self.lock_ms += dt
        if self.lock_ms >= self.LOCK_DELAY_MS:
            self._lock_current()
            return True
        return False

    def ghost_y(self):
        """当前块的影子落点行坐标，只算位置不改状态。"""
        gy = self.y
        while not self._collides(self.current, self.x, gy + 1, self.rot):
            gy += 1
        return gy

    def hard_drop(self):
        """直接落到影子位置并立即锁定，返回是否执行成功。"""
        if self.state != "running":
            return False
        self.y = self.ghost_y()
        self._lock_current()
        return True

    def hold_piece(self):
        """暂存当前块并与暂存位交换，每次落块前只允许交换一次。"""
        if self.state != "running" or self.hold_used:
            return False
        if self.hold_kind == 0:
            self.hold_kind = self.current
            self.current = self.next_kind
            self.next_kind = self._take_bag()
        else:
            self.hold_kind, self.current = self.current, self.hold_kind
        self.x, self.y, self.rot = 3, 0, 0
        self.gravity_ms = 0
        self.lock_ms = 0
        self.move_resets = 0
        self.hold_used = True
        if self._collides(self.current, self.x, self.y, self.rot):
            self.state = "over"
        return True

    def _lock_current(self):
        grid = _MINO_MAP[self.current - 1][self.rot]
        for r in range(4):
            for c in range(4):
                if grid[r][c]:
                    cy, cx = self.y + r, self.x + c
                    if 0 <= cy < self.ROWS and 0 <= cx < self.COLS:
                        self.board[cy][cx] = self.current
        self.score += 10 * self.level

        full = {r for r in range(self.ROWS) if all(self.board[r])}
        n = len(full)
        if n:
            rest = [row for r, row in enumerate(self.board) if r not in full]
            self.board = [[0] * self.COLS for _ in range(n)] + rest
        self.last_cleared = n
        if n:
            self.score += _LINE_SCORE.get(n, 0) * self.level
            self.lines += n
            self.goal -= n
            while self.goal < 1 and self.level < self.MAX_LEVEL:
                self.level += 1
                self.goal += self.level * 5
            if self.goal < 1:
                self.goal = self.level * 5
            self.interval_ms = self._interval_for_level(self.level)
        self._spawn_next()


class _PiecePreview(QWidget):
    """侧栏小块预览框：画 Next 或 Hold 的初始形状，空位时画占位虚线框。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._kind = 0
        self.setFixedSize(96, 72)

    def set_kind(self, kind):
        if kind != self._kind:
            self._kind = kind
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QBrush(QColor("#151a22")))
        p.setPen(QPen(QColor(255, 255, 255, 22), 1))
        p.drawRoundedRect(1, 1, self.width() - 2, self.height() - 2, 6, 6)
        if self._kind:
            grid = _MINO_MAP[self._kind - 1][0]
            cell = 14
            bw = cell * 4
            bx = (self.width() - bw) // 2
            by = (self.height() - bw) // 2
            _draw_block_cells(p, grid, self._kind, bx, by, cell)
        p.end()


def _draw_block_cells(p, grid, kind, x0, y0, cell):
    """在给定左上角按格子边长画一组 4×4 方块矩阵，供主棋盘与预览框共用。"""
    color = QColor(_PIECE_COLORS.get(kind, "#8a94a6"))
    lighter = color.lighter(118)
    darker = color.darker(118)
    inset = 1
    size = cell - inset * 2
    radius = max(2, cell // 6)
    for r in range(4):
        for c in range(4):
            if not grid[r][c]:
                continue
            x = x0 + c * cell + inset
            y = y0 + r * cell + inset
            p.setPen(QPen(darker, 1))
            p.setBrush(QBrush(color))
            p.drawRoundedRect(int(x), int(y), int(size), int(size), radius, radius)
            # 顶部细高光条提升立体感，颜色由块色提亮得到
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(lighter))
            p.drawRoundedRect(int(x + 3), int(y + 2), int(max(2, size - 6)), 2, 1, 1)


class TetrisBoard(QWidget):
    """俄罗斯方块画布：持有纯逻辑引擎、走块定时器与键盘事件，QPainter 负责绘制。"""

    COLS = TetrisEngine.COLS
    ROWS = TetrisEngine.ROWS
    CELL_MIN, CELL_MAX = 18, 30
    state_changed = Signal(str)
    stats_changed = Signal()

    def __init__(self, parent=None, start_level=1):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(self.COLS * self.CELL_MIN + 16,
                            self.ROWS * self.CELL_MIN + 16)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._engine = TetrisEngine(start_level=start_level)
        self._timer = QTimer(self)
        self._timer.setInterval(TetrisEngine.TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._resume_on_show = False
        self._emitted_state = self._engine.state
        self._tetris_flash = False
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(500)
        self._flash_timer.timeout.connect(self._clear_tetris_flash)

    @property
    def engine(self):
        """只读引擎引用，供信息栏与测试读取状态。"""
        return self._engine

    def state(self):
        return self._engine.state

    def start(self):
        self._engine.set_soft_drop(False)
        self._engine.start()
        self._sync()

    def restart(self):
        self._engine.set_soft_drop(False)
        self._engine.restart()
        self._sync()

    def pause(self):
        self._engine.pause()
        self._sync()

    def resume(self):
        self._engine.resume()
        self._sync()

    def set_start_level(self, level):
        self._engine.set_soft_drop(False)
        self._engine.set_start_level(level)
        self._sync()

    def _sync(self):
        if self._engine.state != self._emitted_state:
            self._emitted_state = self._engine.state
            self.state_changed.emit(self._emitted_state)
        self.stats_changed.emit()
        # 定时器固定 20ms 心跳且运行中不重复 start，避免连按方向键把重力计时不断推迟
        if self._engine.state == "running":
            if not self._timer.isActive():
                self._timer.start(TetrisEngine.TICK_MS)
        else:
            self._timer.stop()
        self.update()

    def _tick(self):
        eng = self._engine
        old_pos = (eng.y, eng.score, eng.lines, eng.level, eng.state)
        locked = eng.tick(TetrisEngine.TICK_MS)
        if eng.last_cleared >= 4:
            self._tetris_flash = True
            self._flash_timer.start()
        # 空闲帧不重绘也不发信号，只有位置或统计变化才更新界面
        if locked or (eng.y, eng.score, eng.lines, eng.level, eng.state) != old_pos:
            self._sync()

    def _clear_tetris_flash(self):
        self._tetris_flash = False
        self.update()

    def _toggle_pause(self):
        s = self._engine.state
        if s == "running":
            self.pause()
        elif s == "paused":
            self.resume()

    def keyPressEvent(self, e):
        key = e.key()
        if e.isAutoRepeat() and key not in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                                            Qt.Key.Key_A, Qt.Key.Key_D,
                                            Qt.Key.Key_Down, Qt.Key.Key_S):
            return
        eng = self._engine
        if key == Qt.Key.Key_R:
            self.restart()
            return
        if key in (Qt.Key.Key_P, Qt.Key.Key_Escape):
            self._toggle_pause()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and eng.state in ("idle", "over"):
            self.start()
            return
        if eng.state == "idle":
            eng.start()
        if key in (Qt.Key.Key_Left, Qt.Key.Key_A):
            eng.move_left()
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_D):
            eng.move_right()
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_S):
            eng.set_soft_drop(True)
            if not e.isAutoRepeat():
                eng.tick(TetrisEngine.SOFT_DROP_MS)
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_W, Qt.Key.Key_X):
            eng.rotate(1)
        elif key == Qt.Key.Key_Z:
            eng.rotate(-1)
        elif key == Qt.Key.Key_Space:
            if eng.hard_drop():
                self._after_hard_drop()
        elif key in (Qt.Key.Key_C, Qt.Key.Key_Shift):
            eng.hold_piece()
        else:
            super().keyPressEvent(e)
            return
        self._sync()

    def _after_hard_drop(self):
        if self._engine.last_cleared >= 4:
            self._tetris_flash = True
            self._flash_timer.start()

    def keyReleaseEvent(self, e):
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_S) and not e.isAutoRepeat():
            self._engine.set_soft_drop(False)
            return
        super().keyReleaseEvent(e)

    def hideEvent(self, e):
        super().hideEvent(e)
        if self._engine.state == "running":
            self._resume_on_show = True
            self.pause()

    def showEvent(self, e):
        super().showEvent(e)
        if self._resume_on_show:
            self._resume_on_show = False
            self.resume()

    def _geom(self):
        avail_w = self.width() - 16
        avail_h = self.height() - 16
        cell = min(avail_w // self._engine.COLS, avail_h // self._engine.ROWS, self.CELL_MAX)
        cell = max(cell, self.CELL_MIN)
        w, h = cell * self._engine.COLS, cell * self._engine.ROWS
        return cell, max(8, (self.width() - w) // 2), max(8, (self.height() - h) // 2), w, h

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        eng = self._engine
        cell, x0, y0, w, h = self._geom()
        p.setBrush(QBrush(QColor("#10141a")))
        p.setPen(QPen(QColor("#232a35"), 1))
        p.drawRoundedRect(x0, y0, w, h, 6, 6)

        p.setPen(QPen(QColor(255, 255, 255, 12), 1))
        for c in range(1, eng.COLS):
            gx = x0 + c * cell
            p.drawLine(gx, y0, gx, y0 + h)
        for r in range(1, eng.ROWS):
            gy = y0 + r * cell
            p.drawLine(x0, gy, x0 + w, gy)

        # 已落定方块：颜色值就是矩阵里的编号
        for r in range(eng.ROWS):
            for c in range(eng.COLS):
                v = eng.board[r][c]
                if v:
                    _draw_block_cells(p, ((0, 0, 0, 0), (0, v, 0, 0),
                                          (0, 0, 0, 0), (0, 0, 0, 0)), v,
                                      x0 + (c - 1) * cell, y0 + (r - 1) * cell, cell)

        # 影子与当前活动块只在运行或暂停态画出，终局保留结算画面
        if eng.state in ("running", "paused") and eng.current:
            grid = _MINO_MAP[eng.current - 1][eng.rot]
            gy = eng.ghost_y()
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 90), 1, Qt.PenStyle.DashLine))
            for r in range(4):
                for c in range(4):
                    if grid[r][c]:
                        p.drawRect(x0 + (eng.x + c) * cell + 2,
                                   y0 + (gy + r) * cell + 2, cell - 4, cell - 4)
            _draw_block_cells(p, grid, eng.current, x0 + eng.x * cell,
                              y0 + eng.y * cell, cell)

        if self._tetris_flash:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(SEMANTIC["warning"]), 4))
            p.drawRoundedRect(x0 + 2, y0 + 2, w - 4, h - 4, 6, 6)

        overlay = {
            "idle": ("俄罗斯方块", "方向键移动  Space 硬降  C 暂存"),
            "paused": ("已暂停", "按 P 或「继续」恢复"),
            "over": ("游戏结束", "按 Enter 或 R 重新开始"),
        }.get(eng.state)
        if overlay:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor(0, 0, 0, 155)))
            p.drawRect(x0, y0, w, h)
            f1 = QFont()
            f1.setPixelSize(max(16, min(24, h // 14)))
            p.setFont(f1)
            p.setPen(QPen(QColor("#f3f4f6")))
            p.drawText(QRectF(x0, y0 + h / 2 - 38, w, 34),
                       Qt.AlignmentFlag.AlignCenter, overlay[0])
            f2 = QFont()
            f2.setPixelSize(max(11, min(13, h // 28)))
            p.setFont(f2)
            p.setPen(QPen(QColor("#cbd5e1")))
            p.drawText(QRectF(x0, y0 + h / 2 + 2, w, 22),
                       Qt.AlignmentFlag.AlignCenter, overlay[1])
        p.end()


class TetrisWidget(QWidget):
    """俄罗斯方块页签：流式工具栏 + 棋盘 + 右侧 Next/Hold 预览与升级目标。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        st = load_moyu_state()
        try:
            self._best = int(st.get("best_tetris") or 0)
        except (TypeError, ValueError):
            self._best = 0
        start_level = st.get("tetris_start_level") or 1
        self._start_level = start_level if start_level in TetrisEngine.START_LEVELS else 1
        self._auto_paused = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setSpacing(6)

        bar_scroll, bar_host, bar = make_flow_toolbar(self, max_height=84)
        bar.setHorizontalSpacing(12)
        self._lbl_score = BodyLabel("得分：0", bar_host)
        self._lbl_best = BodyLabel(f"最高分：{self._best}", bar_host)
        self._lbl_level = CaptionLabel("等级：1", bar_host)
        self._lbl_lines = CaptionLabel("消行：0", bar_host)
        for lbl, sample in ((self._lbl_score, "得分：1000000"), (self._lbl_best, "最高分：1000000"),
                            (self._lbl_level, "等级：100"), (self._lbl_lines, "消行：100000")):
            _lock_counter_label_width(lbl, sample)
        for w in (self._lbl_score, self._lbl_best, self._lbl_level, self._lbl_lines):
            bar.addWidget(w)

        self._combo_start = ComboBox(bar_host)
        self._combo_start.setFixedWidth(82)
        for lv in TetrisEngine.START_LEVELS:
            self._combo_start.addItem(f"{lv} 级", userData=lv)
        self._combo_start.setCurrentIndex(TetrisEngine.START_LEVELS.index(self._start_level))
        self._combo_start.currentIndexChanged.connect(self._on_start_level)
        bar.addWidget(CaptionLabel("起档", bar_host))
        bar.addWidget(self._combo_start)

        self._btn_toggle = PushButton("开始", bar_host)
        self._btn_toggle.clicked.connect(self._toggle)
        self._btn_restart = PushButton("重开", bar_host)
        self._btn_restart.clicked.connect(self._restart)
        bar.addWidget(self._btn_toggle)
        bar.addWidget(self._btn_restart)
        layout.addWidget(bar_scroll, 0)
        polish_game_toolbar(bar_scroll, bar)

        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(14)
        self._board = TetrisBoard(self, start_level=self._start_level)
        self._board.state_changed.connect(self._on_state)
        self._board.stats_changed.connect(self._on_stats)
        body_row.addWidget(self._board, 1)

        side = QVBoxLayout()
        side.setSpacing(6)
        side.setContentsMargins(0, 4, 4, 0)
        side.addWidget(CaptionLabel("下一个", self))
        self._preview_next = _PiecePreview(self)
        side.addWidget(self._preview_next)
        side.addSpacing(6)
        side.addWidget(CaptionLabel("暂存（C）", self))
        self._preview_hold = _PiecePreview(self)
        side.addWidget(self._preview_hold)
        side.addSpacing(8)
        self._lbl_goal = CaptionLabel("升级还差 5 行", self)
        self._lbl_goal.setWordWrap(True)
        self._lbl_goal.setFixedWidth(108)
        side.addWidget(self._lbl_goal)
        side.addStretch(1)
        body_row.addLayout(side)
        layout.addLayout(body_row, 1)
        self._on_stats()

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason):
        super().setFocus(reason)
        self._board.setFocus(reason)

    def auto_pause(self):
        if self._board.state() == "running":
            self._auto_paused = True
            self._board.pause()

    def auto_resume(self):
        if self._auto_paused:
            self._auto_paused = False
            self._board.resume()

    def _toggle(self):
        s = self._board.state()
        if s == "running":
            self._board.pause()
        elif s == "paused":
            self._board.resume()
        else:
            self._board.start()
        self._board.setFocus()

    def _restart(self):
        self._board.restart()
        self._board.setFocus()

    def _on_start_level(self, _index):
        lv = self._combo_start.currentData()
        if lv not in TetrisEngine.START_LEVELS:
            return
        self._start_level = lv
        self._board.set_start_level(lv)
        save_moyu_state({"tetris_start_level": lv})
        self._board.setFocus()

    def _on_state(self, state):
        self._btn_toggle.setText({"running": "暂停", "paused": "继续"}.get(state, "开始"))

    def _on_stats(self):
        eng = self._board.engine
        self._lbl_score.setText(f"得分：{eng.score}")
        self._lbl_level.setText(f"等级：{eng.level}")
        self._lbl_lines.setText(f"消行：{eng.lines}")
        self._lbl_goal.setText(f"升级还差 {max(0, eng.goal)} 行" if eng.level < eng.MAX_LEVEL
                               else "已达最高等级")
        self._preview_next.set_kind(eng.next_kind)
        self._preview_hold.set_kind(eng.hold_kind)
        if eng.score > self._best:
            self._best = eng.score
            self._lbl_best.setText(f"最高分：{self._best}")
            save_moyu_state({"best_tetris": self._best})
