# -*- coding: utf-8 -*-
"""摸鱼中心控件集合：2048 / 贪吃蛇 / 扫雷 / 小说阅读器。"""

import base64
import json
import logging
import os
import random
import re
from collections import deque
from datetime import datetime, timedelta
from html import escape as _html_escape
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlparse

from PySide6.QtCore import QEvent, QPoint, QRectF, QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QFont,
                           QFontMetrics, QIntValidator, QKeySequence,
                           QPainter, QPen, QPolygon, QShortcut)
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout,
                               QListWidget, QListWidgetItem, QSizePolicy,
                               QStackedWidget, QTextBrowser, QVBoxLayout,
                               QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CheckBox, ComboBox,
                            FluentIcon, LineEdit, MessageBoxBase, PlainTextEdit,
                            PushButton, TitleLabel, ToolButton, isDarkTheme, qconfig)

from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC
from core.flow_widgets import make_flow_toolbar
from core.theme_qss import current_accent_hex, set_label_tone
from core.utils import show_info_bar
from windows.hub_widgets import style_preview

logger = logging.getLogger(__name__)


# 摸鱼状态持久化

def _state_path():
    """摸鱼状态文件路径。"""
    return os.path.join(get_app_dir(), "moyu_state.json")


def load_moyu_state() -> dict:
    """读摸鱼状态，文件缺失/损坏返回空字典。这是启动路径的一部分，任何异常都只能降级为「没有数据」，不能让摸鱼功能把主窗口拦在启动阶段。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(_state_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_moyu_state(patch: dict):
    """读-改-写合并落盘，失败静默，摸鱼状态丢失不影响主业务。各玩法只提交自己那几个 key，先读后写才不会把别的玩法进度冲掉。临时文件加 os.replace 是为了原子替换，写到一半断电不会留下残缺 JSON。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    data = load_moyu_state()
    data.update(patch)
    path = _state_path()
    tmp = path + ".tmp"
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        logger.debug("moyu_state.json 保存失败", exc_info=True)


# 分难度成绩

def _level_bests(name: str, legacy_level: str) -> dict:
    """读分难度成绩表；旧版单值 int 视为 legacy_level 的历史纪录。贪吃蛇改版前只有一档速度，best_snake 是裸整数；直接当字典用会 AttributeError，故两种形态在此收敛为 {难度: 成绩}。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    raw = load_moyu_state().get(name)
    table = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                table[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    elif isinstance(raw, (int, float)) and raw > 0:
        # 旧版只有一个速度档，裸整数就是当时默认档的纪录
        table[legacy_level] = int(raw)
    return table


def _submit_level_best(name: str, level: str, value: int, *, minimize: bool,
                       legacy_level: str) -> bool:
    """刷新单难度成绩并落盘，破纪录返回 True。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    table = _level_bests(name, legacy_level)
    old = table.get(level)
    # 用时取小、得分取大；没纪录时 None 也算破纪录，0 秒同样是有效成绩
    if old is None or (value < old if minimize else value > old):
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        table[level] = value
        save_moyu_state({name: table})
        return True
    return False


def _saved_level(key: str, levels: dict, default: str) -> str:
    """读上次选择的难度；值已不在配置表里时回退默认档。难度表可能在版本间增删档位，落盘值先校验再使用，避免 ComboBox 找不到对应索引而抛异常。"""
    saved = str(load_moyu_state().get(key) or "")
    return saved if saved in levels else default


def _load_custom_mines() -> tuple:
    """读上次自定义规格 (列, 行, 雷数)；缺省/损坏回退默认值。"""
    raw = load_moyu_state().get("mines_custom")
    # 旧值可能是任意 JSON 类型，解包失败就按默认规格处理
    try:
        cols, rows, mines = (int(v) for v in raw)
    except (TypeError, ValueError):
        return _MINES_LEVELS["custom"][1:]
    return (cols, rows, mines)


def _vcenter_item(w, row_h=32, parent=None):
    """给 sizeHint 高度写死的控件包一层 32px 透明居中容器，供 FlowLayout 等高排布。"""
    from PySide6.QtWidgets import QWidget
    wrap = QWidget(parent)
    wrap.setFixedHeight(row_h)
    lay = QHBoxLayout(wrap)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(w, 0, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    return wrap


def polish_game_toolbar(scroll, flow, row_h=32):
    """把工具栏内所有子项锁成同一固定高度并让标签垂直居中，消除标签与按钮错位。

    qfw FlowLayout 按 sizeHint 把子项摆在行左上角且不看 item 对齐标志，
    不统一高度时 14px 标签和 32px 按钮中心线会错开。固定高度同样取 32 才符合栅格规范。
    """
    for i in range(flow.count()):
        item = flow.itemAt(i)
        w = item.widget() if item is not None else None
        if w is None:
            continue
        w.setFixedHeight(row_h)
        if isinstance(w, (BodyLabel, CaptionLabel)):
            w.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    flow.invalidate()
    if scroll is not None:
        if scroll.widget() is not None and scroll.widget().layout() is not None:
            scroll.widget().layout().activate()
        scroll.refreshHeight()


def _lock_counter_label_width(lbl, sample_text):
    """给流式工具栏里数值会变长的标签锁固定宽，位数增加时右侧按钮不跟着横移。"""
    fm = lbl.fontMetrics()
    base_w = lbl.sizeHint().width()
    extra = max(0, base_w - fm.horizontalAdvance(lbl.text()))
    lbl.setFixedWidth(max(base_w, fm.horizontalAdvance(sample_text) + extra))


def _grid_geom(avail_w, avail_h, cols, rows, cell_min, cell_max, margin=6):
    """按可用宽高求格子边长与棋盘左上角，返回 (cell, x0, y0, w, h)。"""
    # 先压到 cell_max 再抬到 cell_min：空间不足时宁可让棋盘顶出可用区，也不缩到点不准的尺寸
    cell = min((avail_w - margin * 2) // cols,
               (avail_h - margin * 2) // rows, cell_max)
    cell = max(cell, cell_min)
    w, h = cell * cols, cell * rows
    return (cell, max(0, (avail_w - w) // 2),
            max(0, (avail_h - h) // 2), w, h)


def _draw_overlay(p, x, y, w, h, title, subtitle):
    """棋盘通用遮罩层：半透明黑底 + 居中标题/副标题。字号随盘面高度收放，窗口压矮时不至于把标题顶出遮罩。"""
    # 这组调用配合完成一段连贯处理，结果留给后面接着用
    p.setBrush(QBrush(QColor(0, 0, 0, 150)))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRect(x, y, w + 1, h + 1)
    p.setPen(QPen(QColor("#e5e7eb")))
    f1 = QFont("Segoe UI", 10, QFont.Weight.Bold)
    f1.setPixelSize(max(18, min(28, h // 12)))
    p.setFont(f1)
    p.drawText(x, y + h // 2 - 44, w + 1, 34,
               Qt.AlignmentFlag.AlignCenter, title)
    f2 = QFont("Segoe UI", 10)
    f2.setPixelSize(max(11, min(14, h // 24)))
    p.setFont(f2)
    p.setPen(QPen(QColor("#9ca3af")))
    p.drawText(x, y + h // 2 + 2, w + 1, 22,
               Qt.AlignmentFlag.AlignCenter, subtitle)


# 2048

# 方块数值 → (底色, 字色)。0 不画字，所以字色留空；超过 2048 的方块由绘制处回退到深色底，不必在这里穷举
_TILE_COLORS = {
    0: ("#cdc1b4", None),
    2: ("#eee4da", "#776e65"),
    4: ("#ede0c8", "#776e65"),
    8: ("#f2b179", "#f9f6f2"),
    16: ("#f59563", "#f9f6f2"),
    32: ("#f67c5f", "#f9f6f2"),
    64: ("#f65e3b", "#f9f6f2"),
    128: ("#edcf72", "#f9f6f2"),
    256: ("#edcc61", "#f9f6f2"),
    512: ("#edc850", "#f9f6f2"),
    1024: ("#edc53f", "#f9f6f2"),
    2048: ("#edc22e", "#f9f6f2"),
}


class _Board2048(QWidget):
    """2048 棋盘：QPainter 绘制 + 键盘/滑动操作 + 合并与撤销逻辑。必须拿 StrongFocus，否则方向键会被外层容器当成滚屏操作吃掉。"""

    SIZE = 4
    SIZES = (3, 4, 5)
    UNDO_LIMIT = 50
    score_changed = Signal(int)      # 本次合并新增分数，控件侧累加
    score_restored = Signal(int)     # 撤销回写到指定总分，控件侧直接覆盖
    round_reset = Signal()           # 重开一局
    stats_changed = Signal()         # 步数、最大块或撤销可用态变化

    def __init__(self, parent=None, size=4):
        """初始化空盘：棋盘内容全部交给 reset 生成，避免两处初始化漂移。"""
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._size = size if size in self.SIZES else self.SIZE
        self.setMinimumSize(320, 320)
        self._score = 0
        self._moves = 0
        self._undo_stack = deque(maxlen=self.UNDO_LIMIT)
        self._flash_cells = set()
        self._drag_start = None
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.setInterval(650)
        self._flash_timer.timeout.connect(self._clear_flash)
        self._grid = [[0] * self._size for _ in range(self._size)]
        self._over = False
        self._won = False
        self._won_cont = False
        self.reset()

    # 游戏逻辑

    def size_value(self):
        """当前棋盘边格数。"""
        return self._size

    def moves(self):
        """本局有效移动步数。"""
        return self._moves

    def can_undo(self):
        """撤销栈非空时允许撤销。"""
        return bool(self._undo_stack)

    def max_tile(self):
        """盘面最大方块数值。"""
        return max((v for row in self._grid for v in row), default=0)

    def set_size(self, size):
        """切换棋盘边长并重开一局，旧盘面的撤销栈一并作废。"""
        if size not in self.SIZES or size == self._size:
            return
        self._size = size
        self.reset()

    def _clear_flash(self):
        self._flash_cells.clear()
        self.update()

    def reset(self):
        """重开一局：清盘并预置两个方块，得分归零经 round_reset 通知控件侧，R 键与按钮共用此路径才不会漏清零。"""
        self._flash_timer.stop()
        self._flash_cells.clear()
        self._undo_stack.clear()
        self._score = 0
        self._moves = 0
        self._grid = [[0] * self._size for _ in range(self._size)]
        self._over = False
        self._won = False
        self._won_cont = False
        self._spawn(mark=False)
        self._spawn(mark=False)
        self.round_reset.emit()
        self.stats_changed.emit()
        self.update()

    def _spawn(self, mark=True):
        """随机空格生成新方块，4 占 10% 保持原版节奏；新块记入闪光集合做短暂描边。"""
        empty = [(r, c) for r in range(self._size) for c in range(self._size)
                 if self._grid[r][c] == 0]
        if not empty:
            return
        r, c = random.choice(empty)
        self._grid[r][c] = 4 if random.random() < 0.1 else 2
        if mark:
            self._flash_cells = {(r, c)}
            self._flash_timer.start()

    @staticmethod
    def _merge_line(line, gained_box):
        """向左压缩合并一行，gained_box[0] 累加得分。gained_box 用单元素列表是为了让静态方法能就地回传得分，免得多造一个返回值。每个方块一步内只合并一次，[2,2,2,2] 得到 [4,4] 而非 [8]。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        vals = [v for v in line if v]
        out = []
        i = 0
        while i < len(vals):
            if i + 1 < len(vals) and vals[i] == vals[i + 1]:
                # 把这几项的统计值一起累加起来，后面统一取总数
                out.append(vals[i] * 2)
                gained_box[0] += vals[i] * 2
                i += 2
            else:
                # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
                out.append(vals[i])
                i += 1
        return out + [0] * (len(line) - len(out))

    def _move(self, direction):
        """四方向移动：行/列归一为向左压缩合并，返回是否发生移动。右/下方向先把序列反转，复用同一套向左逻辑，合并优先级才不会反。"""
        g = self._grid
        snapshot = [row[:] for row in g]
        moved = False
        box = [0]
        if direction in ("left", "right"):
            for r in range(self._size):
                line = g[r] if direction == "left" else list(reversed(g[r]))
                new = self._merge_line(line, box)
                if direction == "right":
                    new = list(reversed(new))
                if new != g[r]:
                    moved = True
                g[r] = new
        else:
            for c in range(self._size):
                col = [g[r][c] for r in range(self._size)]
                if direction == "down":
                    col = list(reversed(col))
                new = self._merge_line(col, box)
                if direction == "down":
                    new = list(reversed(new))
                if new != [g[r][c] for r in range(self._size)]:
                    moved = True
                for r in range(self._size):
                    g[r][c] = new[r]
        if moved:
            self._undo_stack.append((snapshot, self._score))
            self._score += box[0]
            self._moves += 1
            if box[0]:
                self.score_changed.emit(box[0])
        return moved

    def undo(self):
        """撤回上一步：恢复盘面与总分并解除失败遮罩。终局后同样允许撤销，避免死局只能重开。"""
        if not self._undo_stack:
            return False
        grid, score = self._undo_stack.pop()
        self._grid = [row[:] for row in grid]
        self._score = score
        self._moves = max(0, self._moves - 1)
        self._over = False
        self._flash_timer.stop()
        self._flash_cells.clear()
        self.score_restored.emit(self._score)
        self.stats_changed.emit()
        self.update()
        return True

    def _apply_move(self, move):
        """执行一次方向移动：成功后落新块并检查胜利与死局，键盘与鼠标滑动共用此入口。"""
        if self._over or (self._won and not self._won_cont):
            return
        if not self._move(move):
            return
        self._spawn()
        if not self._won and self.max_tile() >= 2048:
            self._won = True
        if not self._moves_available():
            self._over = True
        self.stats_changed.emit()
        self.update()

    def _moves_available(self):
        """是否还能移动：有空格或任意相邻同值即未终局。只查右/下两个方向即可覆盖全部四邻：左/上相邻的情况会被对方的右/下检查命中，省掉一半比较。"""
        g = self._grid
        for r in range(self._size):
            for c in range(self._size):
                if g[r][c] == 0:
                    return True
                if c + 1 < self._size and g[r][c] == g[r][c + 1]:
                    return True
                if r + 1 < self._size and g[r][c] == g[r + 1][c]:
                    return True
        return False

    # 事件

    def keyPressEvent(self, e):
        """键盘入口：R 重开优先于一切状态，其次是移动与胜利遮罩确认。判断顺序就是优先级，先处理 over/won 会把 R 键吞掉。"""
        key = e.key()
        if key == Qt.Key.Key_R:
            self.reset()
            return
        # 撤销放在终局判断之前，踩死之后按 Z 也能退回上一步
        if key == Qt.Key.Key_Z:
            self.undo()
            return
        if self._over:
            return
        if self._won and not self._won_cont:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                       Qt.Key.Key_Space):
                self._won_cont = True
                self.update()
            return
        move = {
            Qt.Key.Key_Left: "left", Qt.Key.Key_A: "left",
            Qt.Key.Key_Right: "right", Qt.Key.Key_D: "right",
            Qt.Key.Key_Up: "up", Qt.Key.Key_W: "up",
            Qt.Key.Key_Down: "down", Qt.Key.Key_S: "down",
        }.get(key)
        if not move:
            super().keyPressEvent(e)
            return
        self._apply_move(move)

    def mousePressEvent(self, e):
        self.setFocus()
        self._drag_start = (e.position().x(), e.position().y())
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        start, self._drag_start = self._drag_start, None
        if start is not None and e.button() == Qt.MouseButton.LeftButton:
            dx = e.position().x() - start[0]
            dy = e.position().y() - start[1]
            # 位移阈值挡住误点抖动，主位移轴决定方向
            if max(abs(dx), abs(dy)) >= 32:
                if abs(dx) >= abs(dy):
                    move = "left" if dx < 0 else "right"
                else:
                    move = "up" if dy < 0 else "down"
                self._apply_move(move)
        super().mouseReleaseEvent(e)

    # 绘制

    def paintEvent(self, _e):
        """绘制棋盘、方块、新块高亮描边与结算遮罩。所有坐标由 margin/gap/cell 现算，窗口缩放时格子等比变化；数字字号按位数收放。"""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        margin = 12
        side = min(self.width(), self.height()) - margin * 2
        if side <= 0:
            p.end()
            return
        x0 = (self.width() - side) // 2
        y0 = (self.height() - side) // 2
        gap = 10
        cell = (side - gap * (self._size + 1)) / self._size

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#bbada0")))
        p.drawRoundedRect(x0, y0, side, side, 10, 10)

        for r in range(self._size):
            for c in range(self._size):
                v = self._grid[r][c]
                cx = x0 + gap + c * (cell + gap)
                cy = y0 + gap + r * (cell + gap)
                bg, fg = _TILE_COLORS.get(v, ("#3c3a32", "#f9f6f2"))
                p.setBrush(QBrush(QColor(bg)))
                p.drawRoundedRect(int(cx), int(cy), int(cell), int(cell),
                                  6, 6)
                if v:
                    p.setPen(QPen(QColor(fg)))
                    f = QFont("Segoe UI", 10, QFont.Weight.Bold)
                    digits = len(str(v))
                    f.setPixelSize(int(cell * (0.42 if digits <= 2
                                               else 0.34 if digits == 3
                                               else 0.27)))
                    p.setFont(f)
                    p.drawText(int(cx), int(cy), int(cell), int(cell),
                               Qt.AlignmentFlag.AlignCenter, str(v))

        # 新块外圈主题色描边 650ms 后由单次定时器撤掉，不做常驻循环动画
        if self._flash_cells:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(current_accent_hex()), 3))
            for r, c in self._flash_cells:
                cx = x0 + gap + c * (cell + gap)
                cy = y0 + gap + r * (cell + gap)
                p.drawRoundedRect(int(cx - 2), int(cy - 2),
                                  int(cell + 4), int(cell + 4), 7, 7)

        # 覆盖层：胜利 / 游戏结束
        overlay = None
        if self._won and not self._won_cont:
            # 胜利用金色、结束用白色，两种遮罩一眼可分
            overlay = ("达成 2048！", "回车继续游戏　R 重新开始")
        elif self._over:
            overlay = ("游戏结束", "按 R 重新开始")
        if overlay:
            p.setPen(Qt.PenStyle.NoPen)
            # 结束用半透明白、胜利用金色：浅色盘面上两种遮罩都能看清
            p.setBrush(QBrush(QColor(255, 255, 255, 160)
                              if self._over else QColor(237, 194, 46, 190)))
            p.drawRoundedRect(x0, y0, side, side, 10, 10)
            p.setPen(QPen(QColor("#776e65")))
            f1 = QFont("Segoe UI", 10, QFont.Weight.Bold)
            f1.setPixelSize(int(side * 0.09))
            p.setFont(f1)
            p.drawText(x0, y0 + int(side * 0.30), side, int(side * 0.14),
                       Qt.AlignmentFlag.AlignCenter, overlay[0])
            f2 = QFont("Segoe UI", 10)
            f2.setPixelSize(int(side * 0.045))
            p.setFont(f2)
            p.drawText(x0, y0 + int(side * 0.48), side, int(side * 0.10),
                       Qt.AlignmentFlag.AlignCenter, overlay[1])


class Game2048Widget(QWidget):
    """2048 游戏：流式信息栏 + 棋盘，支持撤销、多尺寸模式与鼠标滑动。焦点落到棋盘后方向键、Z 撤销与 R 重开才收得到。"""

    def __init__(self, parent=None):
        """信息栏在上、棋盘占满剩余高度；最高分与模式从持久化恢复。"""
        super().__init__(parent)
        st = load_moyu_state()
        self._score = 0
        try:
            self._best = int(st.get("best_2048") or 0)
        except (TypeError, ValueError):
            self._best = 0
        size = st.get("board_2048_size") or 4
        self._size = size if size in _Board2048.SIZES else 4

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setSpacing(6)

        # 工具栏走项目统一流式容器，窄窗口自动折行，右侧按钮不会被挤出视口
        bar_scroll, bar_host, bar = make_flow_toolbar(self, max_height=84)
        bar.setHorizontalSpacing(12)
        self._lbl_score = BodyLabel("得分：0", bar_host)
        self._lbl_best = BodyLabel(f"最高分：{self._best}", bar_host)
        self._lbl_moves = CaptionLabel("步数：0", bar_host)
        self._lbl_max = CaptionLabel("最大：0", bar_host)
        for lbl, sample in ((self._lbl_score, "得分：1000000"), (self._lbl_best, "最高分：1000000"),
                            (self._lbl_moves, "步数：1000000"), (self._lbl_max, "最大：65536")):
            _lock_counter_label_width(lbl, sample)
        bar.addWidget(self._lbl_score)
        bar.addWidget(self._lbl_best)
        bar.addWidget(self._lbl_moves)
        bar.addWidget(self._lbl_max)

        self._combo_size = ComboBox(bar_host)
        self._combo_size.setFixedWidth(112)
        for label, val in (("3×3 挑战", 3), ("4×4 经典", 4), ("5×5 休闲", 5)):
            self._combo_size.addItem(label, userData=val)
        self._combo_size.setCurrentIndex(self._size - 3)
        self._combo_size.currentIndexChanged.connect(self._on_size)
        bar.addWidget(CaptionLabel("模式", bar_host))
        bar.addWidget(self._combo_size)

        self._btn_undo = PushButton("撤销", bar_host)
        self._btn_undo.setToolTip("撤回上一步（Z 或 Ctrl+Z）")
        self._btn_undo.clicked.connect(self._undo)
        self._btn_restart = PushButton("重新开始", bar_host)
        self._btn_restart.clicked.connect(self._restart)
        bar.addWidget(self._btn_undo)
        bar.addWidget(self._btn_restart)
        layout.addWidget(bar_scroll, 0)
        polish_game_toolbar(bar_scroll, bar)

        self._board = _Board2048(self, size=self._size)
        self._board.score_changed.connect(self._on_score)
        self._board.score_restored.connect(self._on_score_restored)
        self._board.round_reset.connect(self._on_round_reset)
        self._board.stats_changed.connect(self._refresh_stats)
        layout.addWidget(self._board, 1)
        self._refresh_stats()

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason):
        """页签切入时把焦点转给棋盘。"""
        super().setFocus(reason)
        self._board.setFocus(reason)

    def _on_score(self, gained):
        """累加得分并刷新最高分，仅在破纪录时写盘。"""
        self._score += gained
        self._lbl_score.setText(f"得分：{self._score}")
        if self._score > self._best:
            self._best = self._score
            self._lbl_best.setText(f"最高分：{self._best}")
            save_moyu_state({"best_2048": self._best})

    def _on_score_restored(self, total):
        """撤销回写总分：覆盖当前分数而不走累加，也不会把回退值写成新纪录。"""
        self._score = total
        self._lbl_score.setText(f"得分：{self._score}")

    def _on_round_reset(self):
        """棋盘重开：同步清零本局得分。分数归零只听 round_reset 一个信号。"""
        self._score = 0
        self._lbl_score.setText("得分：0")

    def _refresh_stats(self):
        self._lbl_moves.setText(f"步数：{self._board.moves()}")
        self._lbl_max.setText(f"最大：{self._board.max_tile()}")
        self._btn_undo.setEnabled(self._board.can_undo())

    def _on_size(self, _index):
        """切换 3×3 / 4×4 / 5×5 规格：清盘重开并记住模式选择。"""
        size = self._combo_size.currentData()
        if size not in _Board2048.SIZES:
            return
        self._size = size
        self._board.set_size(size)
        save_moyu_state({"board_2048_size": size})
        self._board.setFocus()

    def _undo(self):
        """撤销按钮与快捷键入口：动作结束后焦点还给棋盘。"""
        self._board.undo()
        self._board.setFocus()

    def _restart(self):
        """重新开始：只清棋盘，得分随 round_reset 信号归零。"""
        self._board.reset()
        self._board.setFocus()


# 贪吃蛇

# 难度 → 走格节奏与计分：step 起步间隔 ms，accel 每吃一个提速 ms，floor 间隔下限，gain 单食得分。accel 为 0 即定速档，简单难度不加速，给手生的人留出反应时间
_SNAKE_LEVELS = {
    "easy": {"label": "简单", "step": 170, "accel": 0, "floor": 170, "gain": 5},
    "normal": {"label": "普通", "step": 120, "accel": 2, "floor": 70, "gain": 10},
    "hard": {"label": "困难", "step": 85, "accel": 2, "floor": 50, "gain": 20},
}
# 旧版只有一个速度档，历史纪录统一归入普通档，迁移时不丢数据
_SNAKE_DEFAULT_LEVEL = "normal"


def _lerp_color(c1: str, c2: str, t: float) -> QColor:
    """两种颜色按 0~1 比例线性插值，用于蛇身从头到尾的颜色过渡。"""
    a, b = QColor(c1), QColor(c2)
    return QColor(int(a.red() + (b.red() - a.red()) * t),
                  int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t))


class _SnakeBoard(QWidget):
    """贪吃蛇棋盘：QTimer 驱动 + QPainter 绘制，难度决定走格节奏；支持穿墙模式与限时奖励金果。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    COLS, ROWS = 24, 17
    CELL_MIN, CELL_MAX = 14, 30   # 边长区间：小面板保得住、大屏不失控
    score_changed = Signal(int)
    state_changed = Signal(str)  # idle / running / paused / over
    round_reset = Signal()       # 换局重置
    stats_changed = Signal()
    BONUS_EVERY = 4
    BONUS_SECONDS = 3.6

    def __init__(self, parent=None, level=_SNAKE_DEFAULT_LEVEL):
        """按难度建盘：格子尺寸交给 _grid_geom，蛇身与食物由 _reset 生成。难度只决定速度与初始长度，不改变盘面尺寸，切档无需重建控件。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 只钉最小占位，多余空间由父布局的 stretch 交给本控件
        self.setMinimumSize(self.COLS * self.CELL_MIN + 2,
                            self.ROWS * self.CELL_MIN + 2)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._level = level if level in _SNAKE_LEVELS else _SNAKE_DEFAULT_LEVEL
        self._timer = QTimer(self)
        self._timer.setInterval(_SNAKE_LEVELS[self._level]["step"])
        self._timer.timeout.connect(self._tick)
        self._queue = deque()          # 待执行转向，最多缓存两拍
        self._resume_on_show = False   # 因切页导致的暂停，切回时恢复
        self._wrap = False
        self._bonus_food = None
        self._bonus_ttl = 0
        self._bonus_total = 0
        self._foods_eaten = 0
        self._reset()

    # 状态机

    def set_wrap(self, on: bool):
        """开关穿墙模式：开启后撞墙从对面穿出，撞自己规则不变。"""
        self._wrap = bool(on)

    def length(self):
        """当前蛇身格数。"""
        return len(self._snake)

    def step_ms(self):
        """当前走格间隔毫秒数。"""
        return self._step

    def _reset(self):
        """重置蛇身/方向/食物与节奏，回到待开始态。蛇身用 deque 且头在左端，走格只需 appendleft/pop，代价恒为 O(1)。"""
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._timer.stop()
        self._step = _SNAKE_LEVELS[self._level]["step"]
        self._timer.setInterval(self._step)
        cy = self.ROWS // 2
        self._snake = deque([(8, cy), (7, cy), (6, cy)])  # 头在前
        self._dir = (1, 0)
        self._queue.clear()
        self._state = "idle"
        self._bonus_food = None
        self._bonus_ttl = 0
        self._bonus_total = 0
        self._foods_eaten = 0
        self._food = self._spawn_food()
        # 得分清零统一听 round_reset，重开、切难度和终局重开三条路不会漏
        self.round_reset.emit()
        self.stats_changed.emit()

    def _spawn_food(self):
        """在非蛇身且非奖励果的格子上放普通食物，避免两种食物叠在同一格。"""
        occupied = set(self._snake)
        if self._bonus_food is not None:
            occupied.add(self._bonus_food)
        free = [(x, y) for x in range(self.COLS) for y in range(self.ROWS)
                if (x, y) not in occupied]
        return random.choice(free) if free else None

    def _spawn_bonus(self):
        """挑一颗限时奖励果的位置，有效期按当前走格间隔折算成拍数。"""
        occupied = set(self._snake)
        if self._food is not None:
            occupied.add(self._food)
        free = [(x, y) for x in range(self.COLS) for y in range(self.ROWS)
                if (x, y) not in occupied]
        if not free:
            return
        self._bonus_food = random.choice(free)
        self._bonus_total = max(15, int(round(self.BONUS_SECONDS * 1000 / self._step)))
        self._bonus_ttl = self._bonus_total

    def state(self):
        """当前状态机状态。"""
        return self._state

    def level(self):
        """当前难度 key。"""
        return self._level

    def set_level(self, level):
        """切难度：换节奏并回到待开始态，避开低难度续刷高难度纪录。直接续玩会把当前长度带进新档，同一局分数在两档之间不可比。"""
        if level not in _SNAKE_LEVELS or level == self._level:
            return
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        self._level = level
        self._reset()
        self.state_changed.emit(self._state)
        self.update()

    def start(self):
        """开始/重开游戏并启动走格定时器。暂停态不走这里，恢复走 resume；这里只处理开局与终局重开。"""
        if self._state in ("idle", "over"):
            self._reset()
        # 把传入的状态标记保存到成员属性里，后续方法不用再问外面要
        self._state = "running"
        self._timer.start()
        self.state_changed.emit(self._state)
        self.update()

    def restart(self):
        """强制重开一局：运行中点「重开」也应清盘。"""
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        self._reset()
        self._state = "running"
        self._timer.start()
        self.state_changed.emit(self._state)
        self.update()

    # 暂停只停表，蛇身与食物原样保留，恢复后沿用原节奏
    def pause(self):
        """运行中暂停。"""
        if self._state == "running":
            # 构造时把状态标记存到 self 上，整个对象生命周期都能用
            self._state = "paused"
            self._timer.stop()
            self.state_changed.emit(self._state)
            self.update()

    def resume(self):
        """从暂停恢复走格。"""
        if self._state == "paused":
            # 把传入的状态标记保存到成员属性里，后续方法不用再问外面要
            self._state = "running"
            self._timer.start()
            self.state_changed.emit(self._state)
            self.update()

    # 游戏逻辑

    def _tick(self):
        """单步走格：方向队列、穿墙回绕、普通与奖励食物判定及金果倒计时。"""
        if self._queue:
            self._dir = self._queue.popleft()
        hx, hy = self._snake[0]
        nx, ny = hx + self._dir[0], hy + self._dir[1]
        if self._wrap:
            nx %= self.COLS
            ny %= self.ROWS
        if not (0 <= nx < self.COLS and 0 <= ny < self.ROWS):
            self._die()
            return

        # 回绕后再判食物与身体，跨边界那一格的行为与非穿墙完全一致
        eat_normal = self._food is not None and (nx, ny) == self._food
        eat_bonus = self._bonus_food is not None and (nx, ny) == self._bonus_food
        eating = eat_normal or eat_bonus
        # 不吃时尾格本拍让出，蛇头允许进入原尾格
        body = set(self._snake) if eating else set(list(self._snake)[:-1])
        if (nx, ny) in body:
            self._die()
            return

        self._snake.appendleft((nx, ny))
        gain = _SNAKE_LEVELS[self._level]["gain"]
        if eat_bonus:
            # 金果给三倍普通食物分，不长普通食物计数也不刷新的普通食物
            self._bonus_food = None
            self._bonus_ttl = 0
            self.score_changed.emit(gain * 3)
            self._speed_up()
        elif eat_normal:
            self._foods_eaten += 1
            self.score_changed.emit(gain)
            self._speed_up()
            self._food = self._spawn_food()
            if self._food is None:
                self._die()
                return
            if self._foods_eaten % self.BONUS_EVERY == 0 and self._bonus_food is None:
                self._spawn_bonus()
        else:
            self._snake.pop()

        # 本拍刚吃掉的金果已清 None；只有未吃到的金果才扣一拍存活时间
        if self._bonus_food is not None:
            self._bonus_ttl -= 1
            if self._bonus_ttl <= 0:
                self._bonus_food = None
                self._bonus_ttl = 0
        self.stats_changed.emit()
        self.update()

    def _speed_up(self):
        """吃食物按难度设定提速。间隔不能无限减小，否则高分局会在几帧内撞墙，玩家来不及反应。"""
        cfg = _SNAKE_LEVELS[self._level]
        if not cfg["accel"] or self._step <= cfg["floor"]:
            return
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._step = max(cfg["floor"], self._step - cfg["accel"])
        self._timer.setInterval(self._step)

    def _die(self):
        """判死：停表并切 over 态。死后必须立刻停表：继续走秒会让结算界面的用时一直增长。"""
        # 构造时把状态标记存到 self 上，整个对象生命周期都能用
        self._state = "over"
        self._timer.stop()
        self.state_changed.emit(self._state)
        self.update()

    def _push_dir(self, d):
        """方向入队：忽略重复与 180° 反向，队列最深 2。反向判断以队尾而不是当前方向为准，否则连按「上左下」仍可能在一拍内掉头撞到自己。"""
        last = self._queue[-1] if self._queue else self._dir
        if d == last:
            return
        if d[0] + last[0] == 0 and d[1] + last[1] == 0:
            return  # 禁止 180° 反向
        if len(self._queue) < 2:
            self._queue.append(d)

    # 事件

    def keyPressEvent(self, e):
        """键盘入口：方向键/WASD 转向，空格控制开局/暂停/继续，R 重开。"""
        key = e.key()
        # 提示里一直写着 R 重开，旧代码漏绑了 R 键，这里补上
        if key == Qt.Key.Key_R:
            self.restart()
            return
        if key == Qt.Key.Key_Space:
            if self._state == "running":
                self.pause()
            elif self._state == "paused":
                self.resume()
            else:
                self.start()
            return
        dirs = {
            Qt.Key.Key_Up: (0, -1), Qt.Key.Key_W: (0, -1),
            Qt.Key.Key_Down: (0, 1), Qt.Key.Key_S: (0, 1),
            Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_A: (-1, 0),
            Qt.Key.Key_Right: (1, 0), Qt.Key.Key_D: (1, 0),
        }
        d = dirs.get(key)
        if d is None:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) \
                    and self._state in ("idle", "over"):
                self.start()
                return
            super().keyPressEvent(e)
            return
        # 方向键兼作开局/恢复：待开始或已结束时直接开新局
        if self._state in ("idle", "over"):
            self.start()
        if self._state == "paused":
            self.resume()
        self._push_dir(d)

    def hideEvent(self, e):
        """页面不可见时停表，避免后台空转。只登记「因隐藏而暂停」，这样手动暂停的局在切回时不会被误恢复。"""
        super().hideEvent(e)
        if self._state == "running":
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._resume_on_show = True
            self.pause()

    def showEvent(self, e):
        super().showEvent(e)
        if self._resume_on_show:
            # 只恢复因隐藏而暂停的局，用户手动暂停的不会被误恢复
            self._resume_on_show = False
            self.resume()

    # 绘制

    def _geom(self):
        """当前尺寸下的 (格边长, 盘左上 x, 盘左上 y, 盘宽, 盘高)。"""
        return _grid_geom(self.width(), self.height(), self.COLS, self.ROWS,
                          self.CELL_MIN, self.CELL_MAX)

    def paintEvent(self, _e):
        """绘制网格、食物、蛇身与状态遮罩。与 _geom 共用坐标换算，窗口缩放后命中测试不会与画面错位；食物与蛇身按格边长等比内缩，大小屏观感一致。"""
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # 与 _geom 共用同一套坐标，鼠标命中测试才不会与画面错位
        cell, x0, y0, w, h = self._geom()
        p.setPen(QPen(QColor("#232a35"), 1))
        p.setBrush(QBrush(QColor("#10141a")))
        p.drawRect(x0, y0, w + 1, h + 1)
        # 淡网格
        p.setPen(QPen(QColor(255, 255, 255, 10), 1))
        for i in range(1, self.COLS):
            # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
            gx = x0 + i * cell
            p.drawLine(gx, y0, gx, y0 + h)
        for i in range(1, self.ROWS):
            # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
            gy = y0 + i * cell
            p.drawLine(x0, gy, x0 + w, gy)
        inset = max(3, cell // 5)
        if self._food:
            fx, fy = self._food
            bx = x0 + fx * cell + inset
            by = y0 + fy * cell + inset
            d = cell - inset * 2
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#ff6b6b")))
            p.drawEllipse(bx, by, d, d)
            # 左上小高光让食物更像果实而不是扁平圆点
            p.setBrush(QBrush(QColor(255, 255, 255, 150)))
            p.drawEllipse(bx + d // 5, by + d // 6, max(2, d // 4), max(2, d // 4))

        # 限时金果：琥珀金菱形配外圈倒计时弧，剩余时间一眼可读
        if self._bonus_food is not None and self._bonus_total:
            fx, fy = self._bonus_food
            cx = x0 + fx * cell + cell / 2
            cy = y0 + fy * cell + cell / 2
            r = max(4, cell // 2 - 3)
            p.setPen(QPen(QColor(SEMANTIC["warning"]), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            span = int(360 * 16 * max(0, self._bonus_ttl) / self._bonus_total)
            p.drawArc(int(cx - r - 2), int(cy - r - 2), int((r + 2) * 2),
                      int((r + 2) * 2), 90 * 16, span)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#f5b942")))
            p.drawPolygon(QPolygon([
                QPoint(int(cx), int(cy - r)),
                QPoint(int(cx + r), int(cy)),
                QPoint(int(cx), int(cy + r)),
                QPoint(int(cx - r), int(cy))]))

        # 相邻节之间先画桥接块消除断缝，再叠圆角节，蛇身是一条连续整体
        snake = list(self._snake)
        pad = max(1, cell // 12)
        radius = max(3, cell // 5)
        seg_colors = [_lerp_color("#4ade80", "#15803d", i / max(1, len(snake) - 1))
                      for i in range(len(snake))]
        if snake:
            seg_colors[0] = QColor("#86efac")
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(len(snake) - 1):
            x1, y1 = snake[i]
            x2, y2 = snake[i + 1]
            # 曼哈顿距离为 1 才是真相邻，穿墙跨边界的头尾不能直接连
            if abs(x1 - x2) + abs(y1 - y2) != 1:
                continue
            p.setBrush(QBrush(seg_colors[i + 1]))
            rx = x0 + min(x1, x2) * cell + pad
            ry = y0 + min(y1, y2) * cell + pad
            if y1 == y2:
                p.drawRect(rx, ry, int(cell), int(cell - pad * 2))
            else:
                p.drawRect(rx, ry, int(cell - pad * 2), int(cell))
        for i, (x, y) in enumerate(snake):
            p.setBrush(QBrush(seg_colors[i]))
            p.drawRoundedRect(x0 + x * cell + pad, y0 + y * cell + pad,
                              cell - pad * 2, cell - pad * 2, radius, radius)

        # 蛇头两只朝前的眼睛：眼睛位置随移动方向偏移，朝向一眼能看出来
        if snake:
            hx, hy = snake[0]
            cx = x0 + hx * cell + cell / 2
            cy = y0 + hy * cell + cell / 2
            dx, dy = self._dir
            fwd = cell * 0.2
            side = cell * 0.2
            er = max(1.6, cell * 0.09)
            p.setBrush(QBrush(QColor("#0f172a")))
            for sx, sy in ((-dy * side, dx * side), (dy * side, -dx * side)):
                ex = cx + dx * fwd + sx
                ey = cy + dy * fwd + sy
                p.drawEllipse(QRectF(ex - er, ey - er, er * 2, er * 2))
        # 覆盖层：idle/paused/over 各一句提示，running 时不挡视野
        overlay = {
            "idle": ("贪吃蛇", "方向键 / WASD 开始并控制方向"),
            "paused": ("已暂停", "点击「继续」或方向键恢复"),
            "over": ("游戏结束", "按「开始」或方向键重新开始"),
        }.get(self._state)
        if overlay:
            _draw_overlay(p, x0, y0, w, h, overlay[0], overlay[1])


class SnakeWidget(QWidget):
    """贪吃蛇：信息栏+ 棋盘。最高分按难度分档记账。控件只负责信息栏与状态联动，走格规则全部在 _SnakeBoard 内。"""

    def __init__(self, parent=None):
        """恢复上次难度与该档最高分，走格规则全部由 _SnakeBoard 负责。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self._level = _saved_level("snake_level", _SNAKE_LEVELS,
                                   _SNAKE_DEFAULT_LEVEL)
        self._score = 0
        self._best = _level_bests("best_snake", _SNAKE_DEFAULT_LEVEL).get(
            self._level, 0)
        self._auto_paused = False
        self._wrap = bool(load_moyu_state().get("snake_wrap"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setSpacing(6)

        bar_scroll, bar_host, bar = make_flow_toolbar(self, max_height=84)
        bar.setHorizontalSpacing(12)
        self._lbl_score = BodyLabel("得分：0", bar_host)
        self._lbl_best = BodyLabel(f"最高分：{self._best}", bar_host)
        self._lbl_len = CaptionLabel("长度：3", bar_host)
        self._lbl_speed = CaptionLabel("速度：120ms", bar_host)
        for lbl, sample in ((self._lbl_score, "得分：1000000"), (self._lbl_best, "最高分：1000000"),
                            (self._lbl_len, "长度：10000"), (self._lbl_speed, "速度：9999ms")):
            _lock_counter_label_width(lbl, sample)
        bar.addWidget(self._lbl_score)
        bar.addWidget(self._lbl_best)
        bar.addWidget(self._lbl_len)
        bar.addWidget(self._lbl_speed)

        self._combo_level = ComboBox(bar_host)
        self._combo_level.setFixedWidth(88)
        for key, cfg in _SNAKE_LEVELS.items():
            self._combo_level.addItem(cfg["label"], userData=key)
        self._combo_level.setCurrentIndex(
            list(_SNAKE_LEVELS).index(self._level))
        self._combo_level.currentIndexChanged.connect(self._on_level)
        bar.addWidget(CaptionLabel("难度", bar_host))
        bar.addWidget(self._combo_level)

        self._chk_wrap = CheckBox("穿墙模式", bar_host)
        self._chk_wrap.setToolTip("撞墙后从另一侧穿出")
        self._chk_wrap.setChecked(self._wrap)
        self._chk_wrap.toggled.connect(self._on_wrap)
        self._btn_toggle = PushButton("开始", bar_host)
        self._btn_toggle.clicked.connect(self._toggle)
        self._btn_restart = PushButton("重开", bar_host)
        self._btn_restart.clicked.connect(self._restart)
        bar.addWidget(_vcenter_item(self._chk_wrap, parent=bar_host))
        bar.addWidget(self._btn_toggle)
        bar.addWidget(self._btn_restart)
        layout.addWidget(bar_scroll, 0)
        polish_game_toolbar(bar_scroll, bar)

        self._board = _SnakeBoard(self, level=self._level)
        self._board.set_wrap(self._wrap)
        self._board.score_changed.connect(self._on_score)
        self._board.state_changed.connect(self._on_state)
        self._board.round_reset.connect(self._on_round_reset)
        self._board.stats_changed.connect(self._on_stats)
        layout.addWidget(self._board, 1)
        self._on_stats()

    def _on_wrap(self, on):
        self._wrap = bool(on)
        self._board.set_wrap(self._wrap)
        save_moyu_state({"snake_wrap": self._wrap})
        self._board.setFocus()

    def _on_stats(self):
        self._lbl_len.setText(f"长度：{self._board.length()}")
        self._lbl_speed.setText(f"速度：{self._board.step_ms()}ms")

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason):
        """页签切入时把焦点转给棋盘，保证方向键立即可用。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        super().setFocus(reason)
        self._board.setFocus(reason)

    def _on_level(self, _index):
        """难度切换：重开棋局、刷新该档最高分并记住选择。切档先清零本局得分，低难度攒的分数才不会带进高难度纪录。"""
        level = self._combo_level.currentData()
        if not level:
            return
        # 先把业务方法调用准备好，再接着处理实例字段赋值，几步连着做完
        self._level = level
        self._board.set_level(level)
        self._best = _level_bests("best_snake",
                                  _SNAKE_DEFAULT_LEVEL).get(level, 0)
        self._lbl_best.setText(f"最高分：{self._best}")
        save_moyu_state({"snake_level": level})
        self._board.setFocus()

    def _toggle(self):
        """开始/暂停/继续三态切换按钮。按钮文案由 state_changed 驱动，这里只管动作，避免两处改文字。"""
        # 按钮文案由 state_changed 驱动，这里不要自己改文字
        s = self._board.state()
        if s == "running":
            self._board.pause()
        elif s == "paused":
            self._board.resume()
        else:
            self._board.start()

    def _on_round_reset(self):
        """新局开始：同步清零本局得分。「开始」在终局后开新局、「重开」按钮、切难度三条路都经棋盘 _reset 发射此信号，得分归零不需要每条调用路径各自记得清。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._score = 0
        self._lbl_score.setText("得分：0")

    def _restart(self):
        """重开：清盘重新开局。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._board.restart()
        self._board.setFocus()

    def _on_score(self, gained):
        """吃食物加分，刷新当前难度最高分并落盘。"""
        # 先把数值累计准备好，再接着处理显示文案，几步连着做完
        self._score += gained
        self._lbl_score.setText(f"得分：{self._score}")
        if _submit_level_best("best_snake", self._level, self._score,
                              minimize=False,
                              legacy_level=_SNAKE_DEFAULT_LEVEL):
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._best = self._score
            self._lbl_best.setText(f"最高分：{self._best}")

    def _on_state(self, state):
        """状态机变化 → 切换按钮文案。"""
        self._btn_toggle.setText(
            {"running": "暂停", "paused": "继续"}.get(state, "开始"))

    # 页签切换联动

    def auto_pause(self):
        """页签切走：运行中则暂停并记录，供切回恢复。棋盘自己也会在 hideEvent 停表；这里多一层是为了区分「自动暂停」与「用户手动暂停」两种来源。"""
        if self._board.state() == "running":
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._auto_paused = True
            self._board.pause()

    def auto_resume(self):
        """页签切回：自动恢复被 auto_pause 暂停的局。"""
        if self._auto_paused:
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._auto_paused = False
            self._board.resume()


# 扫雷

# 难度 → (中文名, 列, 行, 雷数)：终极档 22x16 压到最小格 18px 也只需 396x288，摸鱼面板内放得下；custom 档规格以弹窗输入为准，这里仅是首次默认值
_MINES_LEVELS = {
    "easy": ("初级", 9, 9, 10),
    "normal": ("中级", 12, 12, 26),
    "hard": ("高级", 16, 12, 45),
    "extreme": ("终极", 22, 16, 99),
    "custom": ("自定义", 12, 12, 30),
}
# 自定义棋盘的合法范围。雷数上限要留出至少 10 个安全格，否则首点邻域连同禁区一起被雷占满，开局只能开出一格
_MINES_CUSTOM_BOUNDS = ((5, 40), (5, 30))   # (列数区间, 行数区间)
_MINES_CUSTOM_SAFE = 10
_MINES_DEFAULT_LEVEL = "easy"
# 格子边长区间：小面板压到下限仍可点，大屏放大到上限即止
_MINES_CELL_MIN, _MINES_CELL_MAX = 18, 42

# 单元格状态：FLAG 是用户插旗，QUESTION 是问号存疑标记，都不计入已翻开安全格
_HIDDEN, _OPEN, _FLAG = 0, 1, 2
_QUESTION = 3
# 八邻域偏移
_MINES_ADJ = ((-1, -1), (0, -1), (1, -1), (-1, 0),
              (1, 0), (-1, 1), (0, 1), (1, 1))
# 数字 1-8 配色
_MINES_NUM_COLORS = ("#60a5fa", "#4ade80", "#f87171", "#c084fc",
                     "#fb923c", "#2dd4bf", "#e5e7eb", "#9ca3af")


class _MinesBoard(QWidget):
    """扫雷棋盘：左键翻开、右键插旗、双击数字快速展开。雷在首次翻开时才生成，保证第一下不踩雷且能自动展开一片；计时也从那一刻起跳。格子边长按可用宽高现算，绘制与命中测试共用 _geom 一套坐标，盘面缩放后不会点偏。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    time_changed = Signal(int)    # 已用时秒
    left_changed = Signal(int)    # 剩余雷数
    state_changed = Signal(str)   # idle / running / paused / over / win

    def __init__(self, parent=None, level=_MINES_DEFAULT_LEVEL):
        """按难度建盘：尺寸只钉最小值，多余空间由父布局 stretch 分配。雷在首点后才生成，构造阶段只清空状态，不提前布雷。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._level = level if level in _MINES_LEVELS else _MINES_DEFAULT_LEVEL
        # 元组首项是中文名，棋盘只关心尺寸与雷数
        _, self._cols, self._rows, self._mines = _MINES_LEVELS[self._level]
        # 只钉最小占位，多余空间由父布局的 stretch 交给本控件
        self.setMinimumSize(self._cols * _MINES_CELL_MIN + 2,
                            self._rows * _MINES_CELL_MIN + 2)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Expanding)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)   # 秒表按 1s 走，与界面显示精度一致
        self._timer.timeout.connect(self._on_second)
        self._resume_on_show = False
        self._question_mode = False
        self._reset()

    def set_question_mode(self, on: bool):
        """开关问号标记模式：开启后右键按 隐藏、旗、问号 三态循环。"""
        self._question_mode = bool(on)

    # 状态机

    def _reset(self, keep_layout=False):
        """重开一局：清雷清旗，回到等待首点的态。keep_layout=True 保留已布的雷与提示数，只清翻开/旗标/计时，首点不再重新布雷，雷位与上一局完全一致。"""
        # 把传入的状态标记和运行字段保存到成员属性里，后续方法不用再问外面要
        self._timer.stop()
        self._state = "idle"
        self._seconds = 0
        self._grid = [[_HIDDEN] * self._cols for _ in range(self._rows)]
        if not keep_layout:
            # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
            self._numbers = [[0] * self._cols for _ in range(self._rows)]
            self._mineset = set()
            self._planted = False
        self._flags = 0
        self._opened = 0
        self._boom = None
        # 重开即刷新信息栏，信号兜底比每个调用点各自 setText 可靠
        self.time_changed.emit(0)
        self.left_changed.emit(self._mines)
        self.state_changed.emit(self._state)
        self.update()

    def restart(self):
        """重开：换一份新雷图。"""
        # 不带 keep_layout，_planted 清 False，下一次首点会重新布雷
        self._reset()

    def retry(self):
        """同图重试：仅踩雷后有效，雷位与提示数不变。与 R 重开的区别：R 换新局，T 保留刚才那份雷图再打一遍，适合差一步就通关想验证同一思路的场景。"""
        # 只有踩雷结束才允许同图重试，胜利后没有「同一局」可复用
        if self._state != "over":
            return
        self._reset(keep_layout=True)

    def state(self):
        """当前状态机状态。"""
        return self._state

    def level(self):
        """当前难度 key。"""
        return self._level

    def seconds(self):
        """本局已用秒数。"""
        return self._seconds

    def set_level(self, level):
        """切难度：换棋盘尺寸与雷数并重开。"""
        if level not in _MINES_LEVELS or level == self._level:
            return
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._level = level
        _, self._cols, self._rows, self._mines = _MINES_LEVELS[level]
        self.setMinimumSize(self._cols * _MINES_CELL_MIN + 2,
                            self._rows * _MINES_CELL_MIN + 2)
        self._reset()

    def set_custom(self, cols, rows, mines):
        """自定义规格：夹取合法范围后换盘重开。夹取兜底在棋盘侧做一份，调用侧弹窗校验只拦明显非法输入。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        (c_lo, c_hi), (r_lo, r_hi) = _MINES_CUSTOM_BOUNDS
        cols = min(max(int(cols), c_lo), c_hi)
        rows = min(max(int(rows), r_lo), r_hi)
        # 三重夹取在棋盘侧再做一遍：调用方可能绕过弹窗直接传参
        mines = min(max(int(mines), 1), cols * rows - _MINES_CUSTOM_SAFE)
        self._level = "custom"
        self._cols, self._rows, self._mines = cols, rows, mines
        self.setMinimumSize(self._cols * _MINES_CELL_MIN + 2,
                            self._rows * _MINES_CELL_MIN + 2)
        self._reset()

    def _begin(self):
        """首次操作起表；暂停中被点击则顺带恢复计时。扫雷没有「开始」按钮，任何一次有效操作都是开局信号，这样操作路径只有一条，不必在按钮与棋盘之间同步状态。"""
        if self._state == "idle":
            # 把传入的状态标记保存到成员属性里，后续方法不用再问外面要
            self._state = "running"
            self._timer.start()
            self.state_changed.emit(self._state)
        elif self._state == "paused":
            self.resume()

    def pause(self):
        """运行中暂停。"""
        if self._state == "running":
            # 先把状态标记收进实例字段，后面的方法直接读这些成员
            self._state = "paused"
            self._timer.stop()
            self.state_changed.emit(self._state)
            self.update()

    def resume(self):
        """从暂停恢复计时。"""
        if self._state == "paused":
            # 把传入的状态标记保存到成员属性里，后续方法不用再问外面要
            self._state = "running"
            self._timer.start()
            self.state_changed.emit(self._state)
            self.update()

    def _on_second(self):
        """秒表 tick：只累加并广播，界面文案由外层标签负责。"""
        # 连续完成数值累计以及结果通知，每一步都在为下一句做铺垫
        self._seconds += 1
        self.time_changed.emit(self._seconds)

    # 游戏逻辑

    def _in_board(self, x, y):
        """格坐标是否在盘内；洪水与邻域计算都要先过这一关。"""
        return 0 <= x < self._cols and 0 <= y < self._rows

    def _plant(self, safe):
        """首点后布雷：避开首点及其邻域，保证开局可展开一片。禁区最多 9 格；雷数超过可布格数时退化成只避开首点，否则 random.sample 会直接抛 ValueError。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        banned = {safe}
        banned.update((safe[0] + dx, safe[1] + dy) for dx, dy in _MINES_ADJ)
        cells = [(x, y) for y in range(self._rows) for x in range(self._cols)
                 if (x, y) not in banned]
        if len(cells) < self._mines:  # 雷密到禁区容不下时只避开首点
            cells = [(x, y) for y in range(self._rows) for x in range(self._cols)
                     if (x, y) != safe]
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._mineset = set(random.sample(cells, self._mines))
        self._numbers = [[self._adj_count(x, y) for x in range(self._cols)]
                         for y in range(self._rows)]
        self._planted = True

    def _adj_count(self, x, y):
        """周雷数：扫雷格子的数字提示。"""
        return sum(1 for dx, dy in _MINES_ADJ if (x + dx, y + dy) in self._mineset)

    def _neighbors(self, x, y):
        """八邻域并裁掉盘外坐标；边缘格与角格因此不会越界。"""
        return [(x + dx, y + dy) for dx, dy in _MINES_ADJ
                if self._in_board(x + dx, y + dy)]

    def reveal(self, x, y):
        """左键翻开：首点布雷并起表，踩雷判负，否则洪水展开。"""
        if self._state in ("over", "win") or not self._in_board(x, y):
            return
        if self._grid[y][x] != _HIDDEN:
            return
        self._begin()
        # 先起表再布雷：首点安全区依赖这次点击坐标，计时也从这次点击算
        if not self._planted:
            self._plant((x, y))
        if (x, y) in self._mineset:
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._boom = (x, y)
            self._lose()
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._flood(x, y)
        self._check_win()
        self.update()

    def _flood(self, x, y):
        """从 (x,y) 洪水铺开：数字格止步，0 格继续扩散邻域。用显式栈而不是递归，40x30 的自定义盘递归会顶到 Python 栈上限。"""
        stack = deque([(x, y)])
        while stack:
            cx, cy = stack.popleft()
            if self._grid[cy][cx] != _HIDDEN or (cx, cy) in self._mineset:
                continue
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._grid[cy][cx] = _OPEN
            self._opened += 1
            if self._numbers[cy][cx]:
                continue
            for nx, ny in self._neighbors(cx, cy):
                if self._grid[ny][nx] == _HIDDEN:
                    stack.append((nx, ny))

    def toggle_flag(self, x, y):
        """右键标记：默认两态循环，开启问号模式后按 隐藏、旗、问号 三态循环；问号不计入插旗数。"""
        if self._state in ("over", "win") or not self._in_board(x, y):
            return
        st = self._grid[y][x]
        if st == _OPEN:
            return
        self._begin()
        if st == _HIDDEN:
            nxt = _FLAG
        elif st == _FLAG:
            nxt = _QUESTION if self._question_mode else _HIDDEN
        else:
            nxt = _HIDDEN
        self._grid[y][x] = nxt
        self._flags += (1 if nxt == _FLAG else -1 if st == _FLAG else 0)
        self.left_changed.emit(self._mines - self._flags)
        self.update()

    def chord(self, x, y):
        """双击已翻开的数字：邻旗数吻合时一次展开其余邻格。"""
        if self._state != "running" or not self._in_board(x, y):
            return
        n = self._numbers[y][x]
        # 空白格没有数字可对，先排除，免得 0 == 旗数时误触展开
        if self._grid[y][x] != _OPEN or not n:
            return
        around = self._neighbors(x, y)
        if sum(1 for nx, ny in around
               if self._grid[ny][nx] == _FLAG) != n:
            return
        for nx, ny in around:
            if self._grid[ny][nx] != _HIDDEN:
                continue
            if (nx, ny) in self._mineset:
                # 构造时把运行字段存到 self 上，整个对象生命周期都能用
                self._boom = (nx, ny)
                self._lose()
                return
            self._flood(nx, ny)
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._check_win()
        self.update()

    def _deduce_flags(self):
        """单格标雷推理：数字格剩余雷数恰好等于未开邻格数时全部插旗。批量改完只发一次信号。"""
        added = 0
        for y in range(self._rows):
            for x in range(self._cols):
                if self._grid[y][x] != _OPEN:
                    continue
                n = self._numbers[y][x]
                if not n:
                    continue
                around = self._neighbors(x, y)
                hidden = [(nx, ny) for nx, ny in around
                          if self._grid[ny][nx] == _HIDDEN]
                flags = sum(1 for nx, ny in around
                            if self._grid[ny][nx] == _FLAG)
                if hidden and n - flags == len(hidden):
                    for nx, ny in hidden:
                        self._grid[ny][nx] = _FLAG
                        added += 1
        if added:
            self._flags += added
            self.left_changed.emit(self._mines - self._flags)
        return added

    def auto_flag(self):
        """自动标雷：单格推理标出必然是雷的格子，返回本轮新插旗数。行为与旧版保持一致。"""
        if self._state not in ("running", "paused"):
            return 0
        added = self._deduce_flags()
        if added:
            self._check_win()
            self.update()
        return added

    def smart_step(self):
        """智能一步：先标出必然的雷，再翻开旗数已凑齐的数字格周围安全格。

        返回 (新插旗数, 新翻开格数)；未开局还没布雷时返回 (0, 0)，防止没线索乱猜。
        展开直接复用 reveal 的洪水与判胜逻辑，不另写第二套翻开规则。
        """
        if self._state not in ("running", "paused"):
            return (0, 0)
        added = self._deduce_flags()
        to_open = set()
        for y in range(self._rows):
            for x in range(self._cols):
                if self._grid[y][x] != _OPEN or not self._numbers[y][x]:
                    continue
                around = self._neighbors(x, y)
                flags = sum(1 for nx, ny in around
                            if self._grid[ny][nx] == _FLAG)
                if flags == self._numbers[y][x]:
                    for nx, ny in around:
                        if self._grid[ny][nx] == _HIDDEN:
                            to_open.add((nx, ny))
        before = self._opened
        for nx, ny in sorted(to_open):
            if self._state in ("over", "win"):
                break
            self.reveal(nx, ny)
        self.update()
        return (added, max(0, self._opened - before))

    def _lose(self):
        """踩雷：停表并摊开全盘雷与错旗。"""
        # _boom 记录被踩的那颗，绘制时单独标红；其余雷由绘制层按状态摊开
        self._state = "over"
        self._timer.stop()
        self.state_changed.emit(self._state)
        self.update()

    def _check_win(self):
        """翻开格数达总数-雷数即胜利：剩余雷自动补旗收尾。判胜只看翻开数，不二次校验旗子是否全对；旗只是玩家标记，翻完所有安全格就等价于排完雷。"""
        if self._state in ("over", "win"):
            return
        if self._opened != self._cols * self._rows - self._mines:
            return
        # 构造时把状态标记存到 self 上，整个对象生命周期都能用
        self._state = "win"
        self._timer.stop()
        for y in range(self._rows):
            for x in range(self._cols):
                if self._grid[y][x] == _HIDDEN and (x, y) in self._mineset:
                    self._grid[y][x] = _FLAG
        # 连续把结果通过信号发出去，通知上层刷新界面或接着处理
        self._flags = self._mines
        self.left_changed.emit(0)
        self.state_changed.emit(self._state)

    # 几何与事件

    def _geom(self):
        """当前尺寸下的 (格边长, 盘左上 x, 盘左上 y, 盘宽, 盘高)。"""
        return _grid_geom(self.width(), self.height(), self._cols, self._rows,
                          _MINES_CELL_MIN, _MINES_CELL_MAX)

    def _hit(self, pos):
        """鼠标坐标 → 格子坐标；落在盘外返回 None。"""
        # 先减去棋盘偏移再判边界，点在盘外留白处不能算到边角格
        cell, x0, y0, w, h = self._geom()
        gx, gy = int(pos.x()) - x0, int(pos.y()) - y0
        if not (0 <= gx < w and 0 <= gy < h):
            return None
        return gx // cell, gy // cell

    def keyPressEvent(self, e):
        """快捷键：R 重开、T 同图重试、A 智能一步，其余交回 Qt 默认处理。"""
        if e.key() == Qt.Key.Key_R:
            self._reset()
            return
        if e.key() == Qt.Key.Key_T:
            self.retry()
            return
        if e.key() == Qt.Key.Key_A:
            self.smart_step()
            return
        super().keyPressEvent(e)

    def mousePressEvent(self, e):
        """左键翻开、右键插旗；中键与侧键直接忽略，不能落进插旗分支。"""
        left = e.button() == Qt.MouseButton.LeftButton
        # 中键/侧键直接忽略，不能让「非左键」被当成右键插旗
        if not left and e.button() != Qt.MouseButton.RightButton:
            return
        cell_pos = self._hit(e.position())
        if cell_pos is None:
            return
        if left:
            self.reveal(*cell_pos)
        else:
            self.toggle_flag(*cell_pos)

    def mouseDoubleClickEvent(self, e):
        """双击已开数字快速展开；双击前不会先走一次插旗，故无需防抖。"""
        if e.button() != Qt.MouseButton.LeftButton:
            return
        cell_pos = self._hit(e.position())
        if cell_pos is not None:
            self.chord(*cell_pos)

    def hideEvent(self, e):
        """页面不可见时停表，避免后台空跑计时。"""
        super().hideEvent(e)
        if self._state == "running":
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._resume_on_show = True
            self.pause()

    def showEvent(self, e):
        super().showEvent(e)
        if self._resume_on_show:
            # 与贪吃蛇同一语义：只有因隐藏而暂停的局才自动恢复
            self._resume_on_show = False
            self.resume()

    # 绘制

    def paintEvent(self, _e):
        """绘制全部格子与状态遮罩；终局时摊开所有雷。逐格内容交给 _draw_cell，这里只负责盘底、整盘状态与遮罩，保证绘制路径只有一条。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        cell, x0, y0, w, h = self._geom()
        p.setPen(QPen(QColor("#232a35"), 1))
        p.setBrush(QBrush(QColor("#10141a")))
        p.drawRect(x0, y0, w + 1, h + 1)
        # 失败时把全盘雷摊开，成功时只亮己方旗标
        dead = self._state == "over"
        for y in range(self._rows):
            for x in range(self._cols):
                self._draw_cell(p, x, y, dead, cell, x0, y0)
        overlay = {
            "idle": ("扫雷", "左键翻开、右键插旗、首点必定安全"),
            "paused": ("已暂停", "点击棋盘或「继续」恢复计时"),
            "over": ("踩雷了", "按 R 换新局　按 T 同图重试"),
            "win": ("排雷成功", f"用时 {self._seconds} 秒　按 R 重开"),
        }.get(self._state)
        if overlay:
            _draw_overlay(p, x0, y0, w, h, overlay[0], overlay[1])

    def _draw_cell(self, p, x, y, dead, cell, x0, y0):
        """单格绘制：未开=凸起方块，已开=数字/雷，旗=小旗。尺寸均按 cell 等比，不再假定 26px 格边长。"""
        # 每格外缩 1px 做缝，网格线自然显现，不必逐格描边
        px, py = x0 + x * cell + 1, y0 + y * cell + 1
        size = cell - 2
        st = self._grid[y][x]
        is_mine = (x, y) in self._mineset
        if st == _QUESTION:
            # 问号格画在未开方块底上，终局后保留存疑标记，不混入数字或雷的摊开区
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#3b4553")))
            p.drawRoundedRect(px, py, size, size, 3, 3)
            f = QFont("Segoe UI", 10, QFont.Weight.Bold)
            f.setPixelSize(max(11, cell * 15 // 26))
            p.setFont(f)
            p.setPen(QPen(QColor("#60a5fa")))
            p.drawText(px, py, size, size, Qt.AlignmentFlag.AlignCenter, "?")
            return
        if st == _HIDDEN and not (dead and is_mine):
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#3b4553")))
            p.drawRoundedRect(px, py, size, size, 3, 3)
            return
        # 以下内容一律先铺开格底
        p.setPen(QPen(QColor(255, 255, 255, 14), 1))
        p.setBrush(QBrush(QColor("#7f1d1d") if (x, y) == self._boom
                          else QColor("#151a22")))
        p.drawRect(px, py, size, size)
        if st == _FLAG:
            if dead and not is_mine:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                cut = max(4, cell * 27 // 100)   # 错旗红叉的内缩
                p.setPen(QPen(QColor("#f87171"), 2))
                p.drawLine(px + cut, py + cut, px + size - cut, py + size - cut)
                p.drawLine(px + size - cut, py + cut, px + cut, py + size - cut)
            else:
                self._draw_flag(p, px, py, cell, mine=dead)
            return
        if is_mine:
            self._draw_mine(p, px, py, cell)
            return
        n = self._numbers[y][x]
        if n:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            f = QFont("Segoe UI", 10, QFont.Weight.Bold)
            f.setPixelSize(max(11, cell * 15 // 26))
            p.setFont(f)
            p.setPen(QPen(QColor(_MINES_NUM_COLORS[n - 1])))
            p.drawText(px, py, size, size, Qt.AlignmentFlag.AlignCenter, str(n))

    @staticmethod
    def _draw_flag(p, px, py, cell, mine=False):
        """旗子：橙色三角旗面 + 旗杆；终局已标对的雷改用中性灰。所有尺寸从 cell 推导，格子缩到 18px 时旗面仍能看清。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        cx = px + cell // 2
        p.setPen(QPen(QColor("#cbd5e1"), 2))
        p.drawLine(cx, py + max(4, cell * 6 // 26),
                   cx, py + cell - max(6, cell * 9 // 26))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#9ca3af") if mine else QColor("#f97316")))
        p.drawPolygon(QPolygon([
            QPoint(cx, py + max(3, cell * 4 // 26)),
            QPoint(cx + max(5, cell * 8 // 26), py + max(5, cell * 8 // 26)),
            QPoint(cx, py + max(7, cell * 12 // 26))]))

    @staticmethod
    def _draw_mine(p, px, py, cell):
        """雷：中心圆 + 八向短刺。坐标全部走整数除法，高 DPI 下线条不会因半像素偏移发虚。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        cx, cy = px + cell // 2, py + cell // 2
        spike = max(5, cell * 9 // 26)
        diag = spike * 7 // 9
        p.setPen(QPen(QColor("#cbd5e1"), 2))
        for dx, dy in ((0, -spike), (0, spike), (-spike, 0), (spike, 0),
                       (-diag, -diag), (diag, -diag), (-diag, diag),
                       (diag, diag)):
            p.drawLine(cx + dx * 3 // 5, cy + dy * 3 // 5, cx + dx, cy + dy)
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        ball = max(5, cell * 11 // 26)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor("#cbd5e1")))
        p.drawEllipse(cx - ball // 2, cy - ball // 2, ball, ball)


class _CustomMinesDialog(MessageBoxBase):
    """自定义棋盘规格弹窗：宽/ 高/ 雷数三栏输入。确认时经 validate() 收敛为合法整数三元组存入 self.values，取消或校验不过时保持 None，调用方据此决定应用或回退原难度。"""

    def __init__(self, current, parent=None):
        """按上次规格预填三个输入框；取消时 values 保持 None。"""
        super().__init__(parent)
        # None 表示用户取消或校验未过；三元组才是可用的规格
        self.values = None
        self.widget.setMinimumWidth(380)
        ttl = TitleLabel("自定义棋盘", self)
        self.viewLayout.addWidget(ttl)
        (c_lo, c_hi), (r_lo, r_hi) = _MINES_CUSTOM_BOUNDS
        tip = CaptionLabel(
            f"宽 {c_lo}~{c_hi} 列，高 {r_lo}~{r_hi} 行，"
            f"雷数不超过「列 × 行 - {_MINES_CUSTOM_SAFE}」", self)
        self.viewLayout.addWidget(tip)
        self._edits = []
        for label, val in zip(("宽（列）", "高（行）", "雷数"), current):
            # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
            row = QHBoxLayout()
            cap = CaptionLabel(label, self)
            cap.setFixedWidth(64)
            row.addWidget(cap)
            edit = LineEdit(self)
            edit.setText(str(int(val)))
            # 只挡非数字输入，范围校验留给 validate，便于一次提示全部问题
            edit.setValidator(QIntValidator(0, 9999, edit))
            row.addWidget(edit, 1)
            self.viewLayout.addLayout(row)
            self._edits.append(edit)
        # 连续更新几处标签文字，界面显示跟当前数据保持一致
        self.yesButton.setText("开始")
        self.cancelButton.setText("取消")

    def validate(self) -> bool:
        """范围校验：不过则弹窗保持打开、不丢输入。把校验放在确认回调里而不是输入时逐格拦截，是为了让用户一次看到完整的规格约束，而不是修一格再撞下一个错。"""
        try:
            cols, rows, mines = (int(e.text()) for e in self._edits)
        except ValueError:
            show_info_bar("请把宽、高、雷数都填成整数", "warning",
                          title="自定义棋盘", parent=self, duration=2500)
            return False
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        (c_lo, c_hi), (r_lo, r_hi) = _MINES_CUSTOM_BOUNDS
        max_mines = cols * rows - _MINES_CUSTOM_SAFE
        if not (c_lo <= cols <= c_hi and r_lo <= rows <= r_hi
                and 1 <= mines <= max_mines):
            show_info_bar(
                f"宽需在 {c_lo}~{c_hi}、高需在 {r_lo}~{r_hi}，"
                f"当前规格下雷数需在 1~{max_mines} 之间", "warning",
                title="自定义棋盘", parent=self, duration=3500)
            return False
        self.values = (cols, rows, mines)
        return True


class MinesweeperWidget(QWidget):
    """扫雷：信息栏+ 棋盘。最快用时按难度分档记账。自定义局不参与纪录，因为不同规格的盘面没有可比性。"""

    def __init__(self, parent=None):
        """恢复难度/自定义规格/该档纪录，并把三个信号接到信息栏。"""
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._level = _saved_level("mines_level", _MINES_LEVELS,
                                   _MINES_DEFAULT_LEVEL)
        self._custom = _load_custom_mines()   # 自定义档 (列, 行, 雷数)
        # None 表示该档暂无纪录；0 秒同样是有效成绩，不能用 falsy 判断
        self._best = _level_bests("best_mines", _MINES_DEFAULT_LEVEL).get(
            self._level)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setSpacing(6)
        self._question_mode = bool(load_moyu_state().get("mines_question"))

        # 流式信息栏：窗口窄时自动折行，右侧操作按钮始终可见
        bar_scroll, bar_host, bar = make_flow_toolbar(self, max_height=84)
        bar.setHorizontalSpacing(12)
        self._lbl_left = BodyLabel(f"剩余雷数：{self._mines_of(self._level)}",
                                   bar_host)
        self._lbl_time = BodyLabel("用时：0 秒", bar_host)
        self._lbl_best = BodyLabel(self._best_text(), bar_host)
        for lbl, sample in ((self._lbl_left, "剩余雷数：9999"), (self._lbl_time, "用时：99999 秒"),
                            (self._lbl_best, "最快：自定义不计纪录")):
            _lock_counter_label_width(lbl, sample)
        bar.addWidget(self._lbl_left)
        bar.addWidget(self._lbl_time)
        bar.addWidget(self._lbl_best)

        self._combo_level = ComboBox(bar_host)
        self._combo_level.setFixedWidth(88)
        for key, cfg in _MINES_LEVELS.items():
            self._combo_level.addItem(cfg[0], userData=key)
        self._combo_level.setCurrentIndex(
            list(_MINES_LEVELS).index(self._level))
        self._combo_level.currentIndexChanged.connect(self._on_level)
        bar.addWidget(CaptionLabel("难度", bar_host))
        bar.addWidget(self._combo_level)

        self._chk_question = CheckBox("问号标记", bar_host)
        self._chk_question.setToolTip("开启后右键三态循环")
        self._chk_question.setChecked(self._question_mode)
        self._chk_question.toggled.connect(self._on_question_mode)
        self._btn_toggle = PushButton("暂停", bar_host)
        self._btn_toggle.setEnabled(False)
        self._btn_toggle.clicked.connect(self._toggle)
        self._btn_auto = PushButton("智能一步", bar_host)
        self._btn_auto.setToolTip("标雷并翻开安全格（A）")
        self._btn_auto.clicked.connect(self._smart_step)
        self._btn_restart = PushButton("重开", bar_host)
        self._btn_restart.clicked.connect(self._restart)
        bar.addWidget(_vcenter_item(self._chk_question, parent=bar_host))
        bar.addWidget(self._btn_toggle)
        bar.addWidget(self._btn_auto)
        bar.addWidget(self._btn_restart)
        layout.addWidget(bar_scroll, 0)
        polish_game_toolbar(bar_scroll, bar)

        self._board = _MinesBoard(self, level=self._level)
        self._board.set_question_mode(self._question_mode)
        self._board.time_changed.connect(self._on_time)
        self._board.left_changed.connect(self._on_left)
        self._board.state_changed.connect(self._on_state)
        if self._level == "custom":
            self._board.set_custom(*self._custom)
        layout.addWidget(self._board, 1)

    def _on_question_mode(self, on):
        self._question_mode = bool(on)
        self._board.set_question_mode(self._question_mode)
        save_moyu_state({"mines_question": self._question_mode})
        self._board.setFocus()

    def _smart_step(self):
        """智能一步按钮：推理标雷并展开确定安全的格子。"""
        self._board.smart_step()
        self._board.setFocus()

    def setFocus(self, reason=Qt.FocusReason.OtherFocusReason):
        """页签切入时由 GamePage 调用，把键盘焦点转给棋盘。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().setFocus(reason)
        self._board.setFocus(reason)

    def _mines_of(self, level):
        """档位对应雷数。"""
        # 自定义档在 _MINES_LEVELS 里的雷数只是占位，真实值在 self._custom
        return self._custom[2] if level == "custom" else _MINES_LEVELS[level][3]

    def _best_text(self):
        """纪录文案：自定义局不计、无纪录、有纪录三种形态。"""
        if self._level == "custom":
            return "最快：自定义不计纪录"
        return ("最快：暂无纪录" if self._best is None
                else f"最快：{self._best} 秒")

    def _on_level(self, _index):
        """难度切换：换棋盘重开，刷新该档纪录并记住选择。自定义档先弹规格弹窗，取消则把下拉框拨回原难度；自定义局不参与最快纪录。"""
        level = self._combo_level.currentData()
        if not level:
            return
        if level == "custom":
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            dlg = _CustomMinesDialog(self._custom, self.window())
            dlg.exec()
            if dlg.values is None:
                # 取消时把下拉框拨回原档；必须屏蔽信号，否则又会触发一次切换逻辑并弹出同一个弹窗
                idx = list(_MINES_LEVELS).index(self._level)
                self._combo_level.blockSignals(True)
                self._combo_level.setCurrentIndex(idx)
                self._combo_level.blockSignals(False)
                return
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            self._custom = dlg.values
            self._level = "custom"
            self._board.set_custom(*self._custom)
            save_moyu_state({"mines_level": "custom",
                             "mines_custom": list(self._custom)})
        else:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._level = level
            self._board.set_level(level)
            save_moyu_state({"mines_level": level})
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._best = _level_bests("best_mines",
                                  _MINES_DEFAULT_LEVEL).get(self._level)
        self._lbl_best.setText(self._best_text())
        self._board.setFocus()

    def _toggle(self):
        """暂停/继续：扫雷无“开始”态，首次翻开自动起表。idle/over/win 下按钮本就禁用，这里不做兜底分支。"""
        s = self._board.state()
        if s == "running":
            self._board.pause()
        elif s == "paused":
            self._board.resume()

    def _restart(self):
        """重开：换一份新雷图，随后把焦点还给棋盘。焦点必须还回去，否则 R/T/A 快捷键在点过按钮后失效。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._board.restart()
        self._board.setFocus()

    def _auto_flag(self):
        """自动标雷按钮：推理插旗后焦点还给棋盘。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._board.auto_flag()
        self._board.setFocus()

    def _on_time(self, seconds):
        """计时信号 → 信息栏文本；只做展示，不参与纪录判定。纪录判定直接用棋盘累计的秒数，避免解析界面文本。"""
        self._lbl_time.setText(f"用时：{seconds} 秒")

    def _on_left(self, left):
        """剩余雷数信号 → 信息栏；旗数变化与胜利补旗都会走这里。胜利时统一补旗并把剩余数归零，信息栏因此始终是真实值。"""
        self._lbl_left.setText(f"剩余雷数：{left}")

    def _on_state(self, state):
        """状态机变化：按钮联动 + 胜利时按难度刷新最快纪录。提交的是棋盘计时器累计值，而不是界面文本解析出来的数字。"""
        # 连续完成显示文案以及控件状态，每一步都在为下一句做铺垫
        self._btn_toggle.setText("继续" if state == "paused" else "暂停")
        self._btn_toggle.setEnabled(state in ("running", "paused"))
        if state == "win" and self._level != "custom":
            used = self._board.seconds()
            if _submit_level_best("best_mines", self._level, used,
                                  minimize=True,
                                  legacy_level=_MINES_DEFAULT_LEVEL):
                # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
                self._best = used
                self._lbl_best.setText(self._best_text())

    # 页签切换联动

    def auto_pause(self):
        """页签切走：计时中则暂停并记录，供切回恢复。"""
        # 棋盘 pause 自带「仅 running 时生效」，这里无需再判状态
        self._board.pause()

    def auto_resume(self):
        """页签切回：恢复被 auto_pause 暂停的局。"""
        self._board.resume()


# 小说阅读器

class _TextExtractor(HTMLParser):
    """html.parser 提取纯文本：剔除 script/style，块级标签转换行。仅作为 trafilatura 提取失败/结果过短时的兜底方案。skip_depth 用计数而不是布尔，是因为 script 里还可能嵌套模板标签。"""

    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    _SKIP = {"script", "style", "noscript", "head", "template", "iframe"}
    _BREAK = {"p", "br", "div", "li", "tr", "ul", "ol", "table", "section",
              "article", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}

    def __init__(self):
        # convert_charrefs 把 &nbsp; 等实体自动转成字符，压缩阶段才能统一处理
        super().__init__(convert_charrefs=True)
        self._parts = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        # 块级标签只补换行不补空格，否则段首会多出缩进
        if tag in self._SKIP:
            self._skip_depth += 1
        elif tag in self._BREAK:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        # max(0, ...) 兜住畸形 HTML 里多余的结束标签，计数不能变负
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif tag in self._BREAK:
            self._parts.append("\n")

    def handle_data(self, data):
        # 只丢纯空白片段，正文缩进交给 _compress_lines 统一处理
        if not self._skip_depth and data.strip():
            self._parts.append(data)

    def text(self):
        """提取结果：拼接各片段后压缩空行。"""
        return _compress_lines("".join(self._parts))


def _compress_lines(text: str) -> str:
    """压缩文本：去行首尾空白、合并连续空行为单个空行。网页抓下来的文本普遍带大量 &nbsp; 与换行，不压缩会让阅读区出现成片空白；合并成单个空行既保留分段感又不显得散。"""
    lines = []
    for raw in text.splitlines():
        # split() 不带参数按任意空白切分，顺带吃掉制表符与全角空格
        lines.append(" ".join(raw.split()))
    out, blank = [], False
    for s in lines:
        if s:
            # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
            out.append(s)
            blank = False
        elif not blank:
            # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
            out.append("")
            blank = True
    return "\n".join(out).strip()


def _extract_web_text(html: str) -> str:
    """网页正文提取：优先 trafilatura。失败或结果过短时回退 _TextExtractor，保证旧行为兜底、不引入新风险。trafilatura 在函数内导入：它是可选依赖，缺失时模块本身仍要能加载。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from trafilatura import extract
        text = extract(html, output_format="txt", favor_precision=True,
                       include_links=False, include_images=False,
                       include_tables=False, deduplicate=True)
        # 50 字是「看起来像正文」的下限；更短的结果多半是版权声明或错误页
        if text and len(text) >= 50:
            return text
    except Exception:
        pass
    # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
    parser = _TextExtractor()
    parser.feed(html)
    return parser.text()


# 小说网页解析

# 站点规则：域名关键字 → 正文容器 XPath。命中则优先精准提取；全部未命中回退通用提取链。匹配用子串包含，顺序即优先级：更具体的域名关键字要排在泛化关键字前面
_SITE_RULES = [
    ("biquge", ["//*[@id='content']", "//*[@id='chaptercontent']"]),
    ("xbiquge", ["//*[@id='content']", "//*[@id='chaptercontent']"]),
    ("bqg", ["//*[@id='content']", "//*[contains(@class,'read-content')]"]),
    ("bqxs", ["//*[@id='content']"]),
]

# 通用正文容器 XPath：不依赖站点规则，按序尝试，首个 ≥50 字者采纳。顺序按命中率排，content 类 id 在中文书站里最常见
_GENERIC_CONTENT_XPATHS = [
    "//*[@id='content']",
    "//*[@id='chaptercontent']",
    "//*[@id='booktext']",
    "//*[contains(@class,'read-content')]",
    "//*[contains(@class,'chapter-content')]",
    "//*[contains(@class,'txtnav')]",
]

# 块级标签：节点转段落文本时换行分隔
_BLOCK_TAGS = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4",
               "h5", "h6", "blockquote", "section", "article"}

# 目录容器 XPath：命中容器内的同站链接视为章节列表
_TOC_CONTAINER_XPATHS = [
    "//*[contains(@class,'section-list')]//a[@href]",
    "//*[contains(@class,'chapter-list')]//a[@href]",
    "//*[contains(@class,'listmain')]//a[@href]",
    "//*[@id='list']//a[@href]",
    "//*[@id='listmain']//a[@href]",
    "//dl[@id='list']//a[@href]",
    "//*[contains(@class,'catalog')]//a[@href]",
]

# 章节标题特征：中文数字与阿拉伯数字都要覆盖，数字两侧允许空格
_CHAPTER_RE = re.compile(r"第\s*[0-9零一二三四五六七八九十百千万两]+\s*[章节卷回篇]")
# 翻页链接文本；只认短文本，避免正文里提到「下一页」的普通链接被误判
_NEXT_RE = re.compile(r"下一[章节篇]|下章|下一页|next", re.I)
_PREV_RE = re.compile(r"上一[章节篇]|上章|上一页|prev", re.I)


class _HtmlText:
    """lxml 节点转段落纯文本：剔除 script/style，块级标签换行分隔。与 _TextExtractor 职责相同，但直接走 lxml 已解析的树，省一次 HTML 解析。"""

    _SKIP = {"script", "style", "noscript", "head", "template", "iframe"}

    @staticmethod
    def _walk(el, parts):
        """递归收集文本；注释/PI 节点的 tag 不是字符串，先过滤掉。"""
        tag = el.tag if isinstance(el.tag, str) else None
        if tag in _HtmlText._SKIP:
            # 跳过内部内容，但保留其后置文本
            if el.tail and el.tail.strip():
                parts.append(el.tail)
            return
        if tag in _BLOCK_TAGS:
            # 块级标签前后各补一个换行，段落之间才会断开
            parts.append("\n")
        if el.text and el.text.strip():
            parts.append(el.text)
        for child in el:
            _HtmlText._walk(child, parts)
        if el.tail and el.tail.strip():
            parts.append(el.tail)

    @classmethod
    def extract(cls, node) -> str:
        """lxml 子树 → 压缩后的段落纯文本。"""
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        parts = []
        cls._walk(node, parts)
        return _compress_lines("".join(parts))


def _norm_host(url: str) -> str:
    """归一化域名：去协议/路径/www 前缀，小写。netloc 里可能带端口，这里不剥离；同站判断只在同一站点内比较，端口差异实际不会出现。"""
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _same_site(url_a: str, url_b: str) -> bool:
    """同站点判断。"""
    return _norm_host(url_a) == _norm_host(url_b)


def _extract_by_rules(doc, url: str) -> str:
    """站点规则 + 通用正文容器 XPath 提取；首个 ≥50 字结果即采纳。站点规则排在通用规则之前，命中专属容器时就不再浪费后续 XPath 查询。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    host = _norm_host(url)
    xpaths = []
    for kw, paths in _SITE_RULES:
        if kw in host:
            xpaths.extend(paths)
    xpaths.extend(_GENERIC_CONTENT_XPATHS)
    # 站点规则与通用规则可能重复，去重避免同一个容器解析两遍
    seen = set()
    for xp in xpaths:
        if xp in seen:
            continue
        seen.add(xp)
        try:
            for node in doc.xpath(xp):
                text = _HtmlText.extract(node)
                if len(text) >= 50:
                    return text
        except Exception:
            continue
    return ""


def _extract_title(doc) -> str:
    """章节标题：lastread.set→ h1 → title 逐级降级。lastread.set 是部分书站写给阅读器记进度用的 JS，参数里带干净的书名与章节名，比 title 标签少一堆站点后缀。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    js = "".join(doc.xpath("//script/text()"))
    m = re.search(r"lastread\.set\(([^)]+)\)", js)
    if m:
        args = [a.strip().strip("'\"") for a in m.group(1).split(",")]
        if len(args) >= 4 and args[3]:
            return args[3]  # lastread.set(书 id, 章 id, 书名, 章节名, ...)
    for node in doc.xpath("//h1"):
        t = "".join(node.itertext()).strip()
        if t:
            return t
    for node in doc.xpath("//title"):
        t = "".join(node.itertext()).strip()
        if not t:
            continue
        # 站点习惯把 title 拼成「章节名 _ 书名」，按分隔符取第一段
        return re.split(r"[_\-|]", t)[0].strip()
    return ""


def _decrypt_writeln_text(html: str) -> str:
    """解密 JS 加密正文。此类站点把段落 HTML 经 base64 编码后由 JS 写入页面，Python 侧直接解码还原明文 HTML 再转纯文本。bb() 只是 base64 的马甲，不含真正的加密，所以能直接解。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    parts = []
    pat = re.compile(r"document\.writeln\(\s*[\w.$]+\.bb\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\)")
    for m in pat.finditer(html):
        try:
            parts.append(base64.b64decode(m.group(1))
                         .decode("utf-8", errors="replace"))
        except Exception:
            # 单段解码失败就跳过，其余能解的段落仍然可用
            continue
    if not parts:
        return ""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from lxml import html as _lh
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        doc = _lh.fromstring("<div>" + "".join(parts) + "</div>")
        text = _HtmlText.extract(doc)
    except Exception:
        text = ""
    return text if len(text) >= 50 else ""


def _chapter_key(url: str) -> str:
    """章节 URL 归一化：biquge.mom 取书号+章节号，其余站点取路径末尾数字段，供目录高亮与去重使用。"""
    if _is_mom_url(url):
        nid, cid = _mom_parse_target(url)
        if nid > 0:
            return f"mom:{nid}:{cid}"
    m = re.search(r"/(\d+)(?:_\d+)?\.html?$", url)
    return m.group(1) if m else url


def _same_site_links(nodes, base_url):
    """遍历 a 节点产出同站非空链接 (text, target)，滤掉空 href/文本和站外广告。"""
    for a in nodes:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        href = (a.get("href") or "").strip()
        text = "".join(a.itertext()).strip()
        if not href or not text:
            continue
        target = urljoin(base_url, href)
        if _same_site(base_url, target):
            yield text, target


def _parse_nav(doc, url: str):
    """解析导航：返回 (prev_url, next_url, chapters, toc_url)。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    prev_url = next_url = toc_url = None
    chapters = []
    seen = set()

    # 同一 URL 可能被多个容器重复收录，按目标 URL 去重并保序
    def _add_chapter(text, target):
        """收录一条章节：按目标 URL 去重并保留首次出现的顺序。同一章常同时出现在「最新章节」与「目录」两个容器里，按 URL 去重比按标题可靠——标题里可能夹着分页后缀。"""
        if text and target not in seen:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            seen.add(target)
            chapters.append((text, target))

    for xp in _TOC_CONTAINER_XPATHS:
        try:
            nodes = doc.xpath(xp)
        except Exception:
            continue
        # 站外链接一律丢弃，否则目录里会混进广告与友链
        for text, target in _same_site_links(nodes, url):
            _add_chapter(text, target)

    # 全页兜底：标题含「第 X 章/节/卷」的链接。阈值 10 是经验值：正常目录远多于 10 条，少于 10 条基本可判定容器没命中
    if len(chapters) < 10:
        for text, target in _same_site_links(doc.xpath("//a[@href]"), url):
            if _CHAPTER_RE.search(text) and len(text) <= 40:
                _add_chapter(text, target)

    # 上一章/下一章：文本链接
    for text, target in _same_site_links(doc.xpath("//a[@href]"), url):
        if len(text) <= 16 and _NEXT_RE.search(text):
            next_url = target
        elif len(text) <= 16 and _PREV_RE.search(text):
            prev_url = target

    # 上一章/下一章：pageEvent 键盘事件。这类站点不渲染可见翻页链接，只在 JS 里绑定左右方向键，只能解析脚本
    js = "".join(doc.xpath("//script/text()"))
    m37 = re.search(r"key\s*==\s*37\s*\)\s*(?:window\.)?location\s*=\s*([A-Za-z_]\w*)", js)
    m39 = re.search(r"key\s*==\s*39\s*\)\s*(?:window\.)?location\s*=\s*([A-Za-z_]\w*)", js)
    if m37 and m39:
        vars_map = dict(re.findall(r"var\s+([A-Za-z_]\w*)\s*=\s*'([^']+)'", js))
        for name, val in vars_map.items():
            if not val.endswith(".html"):
                continue
            if name == m37.group(1):
                prev_url = urljoin(url, val)
            elif name == m39.group(1):
                next_url = urljoin(url, val)

    # 章节目录链接。含「目录」字样的链接可能是书详情页或最近更新页，其章节列表不全，需按 URL 层级打分择优
    path = urlparse(url).path
    book_base = urljoin(url, path.rsplit("/", 1)[0] + "/") if "/" in path else ""
    toc_candidates = []
    for a in doc.xpath("//a[@href]"):
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        href = (a.get("href") or "").strip()
        text = "".join(a.itertext()).strip()
        if not href or not text:
            continue
        if "目录" in text or "章节列表" in text:
            toc_candidates.append(urljoin(url, href))
    if toc_candidates:
        def _score(u):
            """给目录候选打分：0=同书目录且非章节页，1=同书，2=无从判断。书详情页往往仍挂在同书路径下，只能靠「是否 .html」再区分；分不出时给 2 分垫底，排序仍稳定。"""
            # 0 分最优先：同书目录下且不是具体章节页；1 分同书；2 分无从判断
            if not book_base:
                return 2
            if u.startswith(book_base) and \
                    not u[len(book_base):].lstrip("/").lower().endswith(".html"):
                return 0
            return 1 if u.startswith(book_base) else 2
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        toc_candidates.sort(key=_score)
        toc_url = toc_candidates[0]
    elif book_base and re.search(r"/\d+/\d+(?:_\d+)?\.html?$", path):
        toc_url = book_base
    return prev_url, next_url, chapters, toc_url


def _parse_toc_page(html: str, url: str):
    """目录页解析：复用 _parse_nav 的容器逻辑，返回章节列表。目录页没有正文，nav 里的上下章结果用不上，只取章节列表。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from lxml import html as _lh
        doc = _lh.fromstring(html)
    except Exception:
        return []
    _prev, _next, chapters, _toc = _parse_nav(doc, url)
    return chapters


def _parse_web_page(html: str, url: str) -> dict:
    """解析小说页面：返回 {url, title, text, prev_url, next_url, chapters, toc_url}。"""
    result = {"url": url, "title": "", "text": "",
              "prev_url": "", "next_url": "", "chapters": [], "toc_url": ""}
    doc = None
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from lxml import html as _lh
        doc = _lh.fromstring(html)
    except Exception:
        doc = None
    if doc is not None:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        result["title"] = _extract_title(doc)
        result["text"] = _extract_by_rules(doc, url)
        prev, nxt, chapters, toc = _parse_nav(doc, url)
        result["prev_url"] = prev or ""
        result["next_url"] = nxt or ""
        result["toc_url"] = toc or ""
        # 去重保序：seen.add 返回 None，条件表达式借它做副作用，一行完成
        seen = set()
        result["chapters"] = [c for c in chapters
                               if not (c[1] in seen or seen.add(c[1]))]
    # 前两级拿不到正文才继续降级，避免对已成功的页面重复解析
    if len(result["text"]) < 50:
        result["text"] = _decrypt_writeln_text(html)
    if len(result["text"]) < 50:
        result["text"] = _extract_web_text(html)
    return result


# biquge.mom 专用通道：阅读页 HTML 只是空壳，正文由浏览器向 apibi.cc 发 AES token 换取明文 JSON

_MOM_SITE = "https://www.biquge.mom"
_MOM_APIBI = "https://apibi.cc"
_MOM_MD5_HEX = "394c2c3202da6270a3dc22cf70418a51"
_MOM_DATA_BASE_FALLBACK = "/d/g20260821"
_MOM_RETIRED_SITE = "41nr"
_MOM_POLLUTED_RE = re.compile(
    r"我今年[0-9０-９]{1,3}岁，是一个大学阿拉伯语专业的学生|"
    r"今年[0-9０-９]{1,3}岁，是一个大学阿拉伯语专业的学生|"
    r"老师的臀部扭动|她说她永远属于[我你他她]|从那次以后，.*老师.*驯服|"
    r"bqgcp|xcshu|bishu8|srsp[.· ]*cc", re.I)


def _is_mom_url(url: str) -> bool:
    """判断 URL 是否属于 biquge.mom 站点。"""
    host = _norm_host(url)
    return host == "biquge.mom" or host.endswith(".biquge.mom")


def _mom_parse_target(text: str) -> tuple:
    """从阅读页/详情页链接或纯书号解析 (novel_id, chapter)；解析不出书号返回 (0, 1)。"""
    s = str(text or "").strip()
    if re.fullmatch(r"\d{1,9}", s):
        return int(s), 1
    candidate = s if "://" in s else "https://" + s
    p = urlparse(candidate)
    if p.scheme not in ("http", "https"):
        return 0, 1
    q = parse_qs(p.query)
    raw_id = ((q.get("novelId") or q.get("id") or [""])[0]).strip()
    raw_ch = (q.get("chapter") or ["1"])[0]
    if not raw_id.isdigit():
        m = re.search(r"/book/(\d+)(?:/|$)", p.path)
        raw_id = m.group(1) if m else ""
    if not raw_id.isdigit():
        return 0, 1
    nid = int(raw_id)
    ch = int(raw_ch) if str(raw_ch).isdigit() else 1
    return (nid, max(1, ch)) if nid > 0 else (0, 1)


def _mom_reader_url(novel_id: int, chapter: int) -> str:
    """拼本站规范化阅读页 URL，章节号恒为正整数。"""
    return f"{_MOM_SITE}/reader?novelId={int(novel_id)}&chapter={max(1, int(chapter))}"


def _mom_token(params: dict) -> str:
    """按官网协议生成 token：md5('book@token.html') 前16位做 IV、后16位做 AES-128-CBC key，输出标准 Base64。

    返回值交给 requests 的 params 参数自动做 URL 编码；Base64 里的 + 若手工拼串不编码会被当成空格导致 403。
    """
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = json.dumps(params, separators=(",", ":")).encode("utf-8")
    padder = padding.PKCS7(128).padder()
    padded = padder.update(raw) + padder.finalize()
    key = _MOM_MD5_HEX[16:32].encode("ascii")
    iv = _MOM_MD5_HEX[:16].encode("ascii")
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ct = enc.update(padded) + enc.finalize()
    return base64.b64encode(ct).decode("ascii")


def _mom_rows(json_data) -> list:
    """兼容分片文件为裸数组或带包装字段的字典。"""
    if isinstance(json_data, list):
        return json_data
    if isinstance(json_data, dict):
        for k in ("items", "docs", "rows", "novels"):
            if isinstance(json_data.get(k), list):
                return json_data[k]
    return []


def _mom_keep(doc) -> bool:
    """过滤已下线书源 41nr。"""
    site = doc.get("source_site") if doc.get("source_site") is not None else doc.get("s")
    return str(site or "").strip().lower() != _MOM_RETIRED_SITE


def _mom_meta_bucket(novel_id: int, meta: dict):
    """按详情元数据求分桶编号；id 超界或不在可用桶列表时返回 None。"""
    if not isinstance(meta, dict):
        return None
    size = int(meta.get("bucketSize") or 0)
    if size <= 0:
        return None
    if meta.get("maxId") and novel_id > int(meta["maxId"]):
        return None
    bucket = (novel_id - 1) // size
    buckets = meta.get("buckets")
    if isinstance(buckets, list) and bucket not in buckets:
        return None
    return bucket


def _mom_find_doc(novel_id: int, bucket_json) -> dict:
    """在详情桶分片里按本站书号找书籍原始记录，找不到返回空字典。"""
    for d in _mom_rows(bucket_json):
        if isinstance(d, dict) and int(d.get("id") or 0) == novel_id and _mom_keep(d):
            return d
    return {}


def _mom_apibi_book_id(novel_id: int, doc: dict) -> int:
    """上游书号优先取 source_book_id，缺失时退回本站 novelId。"""
    src = str((doc or {}).get("source_book_id") or "").strip()
    return int(src) if src.isdigit() and int(src) > 0 else int(novel_id)


def _mom_parse_chapter(data: dict, chapter_num: int) -> dict:
    """校验并清洗章节接口返回；正文过短或命中投毒特征时返回 None，绝不返回界面壳文字。"""
    if not isinstance(data, dict):
        return None
    txt = data.get("txt")
    if not isinstance(txt, str) or len(txt) < 50 or _MOM_POLLUTED_RE.search(txt):
        return None
    text = _compress_lines(txt)
    if len(text) < 50:
        return None
    try:
        total = int(data.get("cs") or 0)
    except (TypeError, ValueError):
        total = 0
    return {
        "title": str(data.get("chaptername") or f"第{chapter_num}章"),
        "text": text,
        "total": max(0, total),
        "book_title": str(data.get("title") or "").strip(),
        "author": str(data.get("author") or "").strip(),
    }


def _mom_chapter_entries(novel_id: int, names: list, total: int, current: int) -> list:
    """生成 (章节标题, 规范化阅读页 URL) 列表，缺章节名时用「第N章」补齐当前章及以内。"""
    span = max(int(total or 0), len(names or []), int(current or 1))
    span = min(span, 100000)
    out = []
    for i in range(1, span + 1):
        name = str(names[i - 1]).strip() if i <= len(names or []) else ""
        out.append((name or f"第{i}章", _mom_reader_url(novel_id, i)))
    return out


def _mom_titles_from_booklist(data) -> list:
    """提取 booklist 接口的章节名列表。"""
    if isinstance(data, dict) and isinstance(data.get("list"), list):
        return [str(s or "").strip() for s in data["list"]]
    return []


def _mom_data_base(fetch_text) -> str:
    """读取站点 DATA_BASE 前缀，失败回退当前线上值。"""
    try:
        text, _ = fetch_text(_MOM_SITE + "/assets/site.js")
        m = re.search(r'"DATA_BASE"\s*:\s*"([^"]+)"', text or "")
        if m:
            return m.group(1)
    except Exception:
        pass
    return _MOM_DATA_BASE_FALLBACK


_LIVE_SEARCH_WORKERS = set()


class _MomSearchWorker(QThread):
    """书名/作者渐进搜索 worker：每批 4 个 search-docs 分片并发拉取，命中结果分批回传，最多保留 60 本。"""

    batch = Signal(list, int, int, bool)
    failed = Signal(str)

    def __init__(self, query, get_text=None, limit=60, parent=None):
        super().__init__(parent)
        self._query = str(query or "").strip().lower()
        self._get_text = get_text
        self._limit = max(1, min(int(limit), 300))

    def _http_get_text(self, url):
        import requests
        resp = requests.get(url, headers={"User-Agent": _FetchWorker._UA},
                            timeout=10)
        resp.raise_for_status()
        return resp.content.decode("utf-8", errors="replace")

    def run(self):
        """扫描 search-docs 分片；查询为空或被请求中断时直接退出，不抛异常到线程外。"""
        if not self._query:
            return
        try:
            from concurrent.futures import ThreadPoolExecutor

            get_text = self._get_text or self._http_get_text
            data_base = _mom_data_base(lambda u: (get_text(u), u))
            meta = json.loads(get_text(f"{_MOM_SITE}{data_base}/search-meta.json"))
            chunks = int(meta.get("chunks") or 39)
            q = self._query
            items, seen = [], set()

            with ThreadPoolExecutor(max_workers=4) as pool:
                for start in range(0, chunks, 4):
                    if self.isInterruptionRequested() or len(items) >= self._limit:
                        break
                    urls = [f"{_MOM_SITE}{data_base}/search-docs-{i}.json"
                            for i in range(start, min(chunks, start + 4))]
                    texts = list(pool.map(lambda u: _safe_text(get_text, u), urls))
                    for raw in texts:
                        if not raw:
                            continue
                        for d in _mom_rows(json.loads(raw)):
                            if not isinstance(d, dict) or not _mom_keep(d):
                                continue
                            did = int(d.get("id") or 0)
                            if did <= 0 or did in seen:
                                continue
                            title = str(d.get("t") or "").strip()
                            author = str(d.get("a") or "").strip()
                            if q not in title.lower() and q not in author.lower():
                                continue
                            seen.add(did)
                            items.append({"id": did, "title": title or f"书 {did}",
                                          "author": author,
                                          "chapters": int(d.get("ch") or 0)})
                            if len(items) >= self._limit:
                                break
                        if len(items) >= self._limit:
                            break
                    scanned = min(chunks, start + 4)
                    if self.isInterruptionRequested():
                        return
                    done = scanned >= chunks or len(items) >= self._limit
                    self.batch.emit(items[:self._limit], scanned, chunks, done)
                    if done:
                        return
        except Exception as e:
            if not self.isInterruptionRequested():
                self.failed.emit(str(e) or e.__class__.__name__)


def _safe_text(get_text, url) -> str:
    """单分片拉取失败返回空串，跳过该片即可。"""
    try:
        return get_text(url) or ""
    except Exception:
        return ""


class _MomSearchDialog(QDialog):
    """搜书弹窗：边搜边刷新列表，双击或点「打开」从第 1 章开始读选中书籍。"""

    picked = Signal(int, str)

    def __init__(self, query="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("搜索书籍（biquge.mom）")
        self.resize(640, 520)
        self._worker = None

        v = QVBoxLayout(self)
        row = QHBoxLayout()
        self._edit = LineEdit(self)
        self._edit.setFixedHeight(32)
        self._edit.setPlaceholderText("输入书名或作者关键词，如：我的女友是丧尸")
        self._edit.setText(str(query or ""))
        self._btn = PushButton("搜索", self)
        self._btn.setFixedHeight(32)
        self._btn_close = PushButton("关闭", self)
        self._btn_close.setFixedHeight(32)
        row.addWidget(self._edit, 1)
        row.addWidget(self._btn)
        row.addWidget(self._btn_close)
        self._status = CaptionLabel("支持按书名或作者关键词搜索，结果边搜边出", self)
        self._lst = QListWidget(self)
        self._btn_open = PushButton("打开选中书籍", self)
        v.addLayout(row)
        v.addWidget(self._status)
        v.addWidget(self._lst, 1)
        v.addWidget(self._btn_open, 0, Qt.AlignmentFlag.AlignRight)

        self._edit.returnPressed.connect(self._start_from_input)
        self._btn.clicked.connect(self._start_from_input)
        self._btn_close.clicked.connect(self.reject)
        self._btn_open.clicked.connect(self._pick_current)
        self._lst.itemDoubleClicked.connect(lambda _it: self._pick_current())

        if self._edit.text().strip():
            self.start_search(self._edit.text().strip())

    def _start_from_input(self):
        q = self._edit.text().strip()
        if q:
            self.start_search(q)

    def start_search(self, query):
        """启动新搜索；旧 worker 请求中断后放入活跃集合兜底，线程结束自动回收，弹窗先关也不会崩。"""
        self.stop_worker(wait=False)
        self._lst.clear()
        self._status.setText(f"正在搜索「{query}」…")
        w = _MomSearchWorker(query)
        _LIVE_SEARCH_WORKERS.add(w)
        w.finished.connect(lambda w=w: (_LIVE_SEARCH_WORKERS.discard(w), w.deleteLater()))
        self._worker = w
        w.batch.connect(lambda items, scanned, total_n, done, w=w:
                        self._on_batch(w, items, scanned, total_n, done))
        w.failed.connect(lambda msg, w=w: self._on_failed(w, msg))
        w.finished.connect(lambda w=w: self._on_thread_finished(w))
        w.start()

    def _on_batch(self, w, items, scanned, total_n, done):
        if w is not self._worker:
            return
        self._lst.clear()
        for it in items:
            text = f"{it['title']}　—　{it['author'] or '佚名'} · {it['chapters']} 章 · 编号 {it['id']}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, int(it["id"]))
            self._lst.addItem(item)
        if self._lst.count() and self._lst.currentRow() < 0:
            self._lst.setCurrentRow(0)
        state = f"搜索完成，共找到 {len(items)} 本" if done else f"搜索中（已扫 {scanned}/{total_n} 分片），已找到 {len(items)} 本"
        if len(items) and not done and len(items) >= 60:
            state += "（仅显示前 60 本）"
        self._status.setText(state + ("，双击或点「打开」开始阅读" if items else ""))

    def _on_failed(self, w, msg):
        if w is self._worker:
            self._status.setText(f"搜索失败：{str(msg).splitlines()[0][:100]}（也可直接输入书号打开）")

    def _on_thread_finished(self, w):
        if w is self._worker:
            self._worker = None

    def _pick_current(self):
        item = self._lst.currentItem()
        if item is None:
            return
        nid = int(item.data(Qt.ItemDataRole.UserRole) or 0)
        if nid > 0:
            self.accept()
            self.picked.emit(nid, item.text())

    def stop_worker(self, wait=True):
        """关闭弹窗前停掉后台搜索线程，避免线程回调落到已销毁的列表控件上。"""
        w, self._worker = self._worker, None
        if w is not None and w.isRunning():
            w.requestInterruption()
            if wait:
                w.wait(3000)

    def done(self, result):
        self.stop_worker(wait=False)
        super().done(result)


class _FetchWorker(QThread):
    """一次性网页抓取 worker：requests 拉取 + 正文/章节导航解析，完成即退。"""

    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    ok = Signal(dict)  # _parse_web_page 结果：正文/标题/上下章/章节列表
    failed = Signal(str)

    # 伪装桌面 Chrome：默认的 python-requests UA 在书站几乎必被 403
    _UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

    def __init__(self, url, parent=None):
        """记录目标 URL；worker 一次性使用，重定向后的地址在 run 内解析。worker 不持有界面引用，正文与导航全靠信号回传。"""
        # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
        super().__init__(parent)
        self._url = url

    def _headers(self):
        """反爬请求头：UA + 同源 Referer + 中文语言偏好。部分站点校验 Referer 是否同源，缺了会直接返回 403；语言偏好则影响站点返回简体还是繁体版本。"""
        p = urlparse(self._url)
        return {
            "User-Agent": self._UA,
            "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                       "image/avif,image/webp,*/*;q=0.8"),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": f"{p.scheme}://{p.netloc}/",
        }

    def _fetch_text(self, url, params=None):
        """requests 拉取页面并规范编码，返回 (text, final_url)；params 交由 requests 做 query 编码。"""
        import requests
        resp = requests.get(url, params=params, headers=self._headers(),
                            timeout=10, allow_redirects=True)
        resp.raise_for_status()
        if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
            try:
                resp.encoding = resp.apparent_encoding or "utf-8"
            except Exception:
                resp.encoding = "utf-8"
        return resp.text, resp.url or url

    def _mom_get_json(self, url, params=None):
        text, _ = self._fetch_text(url, params=params)
        return json.loads(text)

    def _mom_fetch_chapter(self, bid, chapter_num):
        """带退避重试拉取一章正文，3 次失败返回 None。"""
        url = _MOM_APIBI + "/api/chapter"
        for attempt in range(1, 4):
            if self.isInterruptionRequested():
                return None
            try:
                data = self._mom_get_json(
                    url, params={"token": _mom_token({"id": bid, "chapterid": chapter_num})})
                ch = _mom_parse_chapter(data, chapter_num)
                if ch is not None:
                    return ch
            except Exception:
                pass
            if attempt < 3 and not self.isInterruptionRequested():
                self.msleep(400 * attempt)
        return None

    def _run_mom(self, novel_id, chapter):
        """biquge.mom 专用抓取：apibi 拿正文与目录，静态详情桶拿书名与 source_book_id 映射。"""
        try:
            bid = novel_id
            meta_total = 0
            try:
                data_base = _mom_data_base(self._fetch_text)
                meta = self._mom_get_json(f"{_MOM_SITE}{data_base}/novel-detail-meta.json")
                bucket = _mom_meta_bucket(novel_id, meta)
                if bucket is not None:
                    bucket_json = self._mom_get_json(
                        f"{_MOM_SITE}{data_base}/novel-details-{bucket}.json")
                    doc = _mom_find_doc(novel_id, bucket_json)
                    bid = _mom_apibi_book_id(novel_id, doc)
                    meta_total = int(doc.get("chapter_count") or 0)
            except Exception:
                pass

            ch = self._mom_fetch_chapter(bid, chapter)
            if ch is None and bid != novel_id and not self.isInterruptionRequested():
                bid = novel_id
                ch = self._mom_fetch_chapter(bid, chapter)
            if self.isInterruptionRequested():
                return
            if ch is None:
                self.failed.emit("这一章暂时读不到：章节源波动或已到最后一章，可稍后重试")
                return

            names = []
            try:
                bl = self._mom_get_json(
                    _MOM_APIBI + "/api/booklist", params={"token": _mom_token({"id": bid})})
                names = _mom_titles_from_booklist(bl)
            except Exception:
                pass

            total = max(ch["total"], meta_total, len(names))
            chapters = _mom_chapter_entries(novel_id, names, total, chapter)
            result = {
                "url": _mom_reader_url(novel_id, chapter),
                "title": ch["title"],
                "book_title": ch["book_title"],
                "author": ch["author"],
                "chapter_num": chapter,
                "total": total,
                "text": ch["text"],
                "prev_url": _mom_reader_url(novel_id, chapter - 1) if chapter > 1 else "",
                "next_url": (_mom_reader_url(novel_id, chapter + 1)
                             if (not total or chapter < total) else ""),
                "chapters": chapters,
                "toc_url": "",
            }
            self.ok.emit(result)
        except Exception as e:
            self.failed.emit(str(e) or e.__class__.__name__)

    def run(self):
        """拉取正文与导航；biquge.mom 走接口专用通道，其余站点走 HTML 规则解析与目录页补齐。"""
        if _is_mom_url(self._url):
            novel_id, chapter = _mom_parse_target(self._url)
            if novel_id <= 0:
                self.failed.emit("biquge.mom 链接里没有书号 novelId，请粘贴阅读页链接或直接输入书号")
                return
            self._run_mom(novel_id, chapter)
            return
        try:
            # 把数据库读写和中间变量计算放在一起做，处理完的结果直接给后面用
            html, final_url = self._fetch_text(self._url)
            result = _parse_web_page(html, final_url)
            # 章节列表不足 10 条时自动抓目录页补齐
            if len(result["chapters"]) < 10 and result["toc_url"]:
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    # 连续完成数据库读写以及中间变量计算，每一步都在为下一句做铺垫
                    toc_html, toc_url = self._fetch_text(result["toc_url"])
                    toc_chapters = _parse_toc_page(toc_html, toc_url)
                    # 目录页可能在重定向后换了域名，按书号去重而不是整串 URL
                    merged = list(result["chapters"])
                    seen = {_chapter_key(u) for _t, u in merged}
                    for t, u in toc_chapters:
                        k = _chapter_key(u)
                        if k not in seen:
                            # 这组调用配合完成一段连贯处理，结果留给后面接着用
                            seen.add(k)
                            merged.append((t, u))
                    result["chapters"] = merged
                except Exception:
                    pass
            # 上下章推导：在章节列表定位当前章节，缺失的按序补齐。当前章可能不在列表里，此时保持页面自带的上下章不动
            key = _chapter_key(final_url)
            idx = next((i for i, (_t, u) in enumerate(result["chapters"])
                        if _chapter_key(u) == key), -1)
            if idx >= 0:
                if not result["prev_url"] and idx > 0:
                    result["prev_url"] = result["chapters"][idx - 1][1]
                if not result["next_url"] and idx + 1 < len(result["chapters"]):
                    result["next_url"] = result["chapters"][idx + 1][1]
            # 关窗或切走已请求中断时不再向界面投递结果
            if self.isInterruptionRequested():
                return
            # 正文过短基本等于被反爬拦了，明确提示而不是给用户一篇空白
            if len(result["text"]) < 50:
                self.failed.emit("未能提取到有效正文（可能触发站点反爬）")
            else:
                self.ok.emit(result)
        except Exception as e:
            self.failed.emit(str(e) or e.__class__.__name__)


def _fake_log_text() -> str:
    """生成静态假日志文本，供老板键伪装的「系统日志」视图使用。固定种子让每次打开都是同一份日志，时间戳又随当前时刻滚动，比完全随机更经得起同事多看一眼。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    rnd = random.Random(20260808)
    hosts = ("collector-01", "collector-02", "edge-gw", "api-node")
    tpls = (
        ("INFO", "heartbeat check ok latency={a}ms"),
        ("INFO", "task sync finished items={b}"),
        ("DEBUG", "cache hit ratio={c}%"),
        ("INFO", "device poll ok online={d}/40"),
        ("WARN", "retry upload chunk seq={b} reason=timeout"),
        ("INFO", "log rotate ok size={e}MB"),
    )
    # 起始时间设在 26 分钟前：滚动到底部时最新几条正好贴近当前时刻
    t = datetime.now().replace(second=0, microsecond=0) - timedelta(minutes=26)
    lines = []
    # 96 行足够撑满一屏并留出滚动余量，再多没有视觉收益
    for _ in range(96):
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        lvl, tpl = rnd.choice(tpls)
        msg = tpl.format(a=rnd.randint(3, 45), b=rnd.randint(10, 500),
                         c=rnd.randint(60, 99), d=rnd.randint(30, 40),
                         e=rnd.randint(1, 90))
        lines.append(f"[{t:%Y-%m-%d %H:%M:%S}] [{lvl}] "
                     f"{rnd.choice(hosts)}: {msg}")
        t += timedelta(seconds=rnd.randint(4, 18))
    return "\n".join(lines)


def _reader_palette(paper: bool, dark: bool) -> dict:
    """阅读配色：纸色沿用米黄纸色，深色对齐 biquge.mom 网页暖黑底，默认用浅米白底。"""
    if paper:
        return {"bg": "#f7f1e3", "text": "#3b332b", "title": "#2b241e",
                "sub": "#8a7d6b", "border": "#e2d8c5"}
    if dark:
        return {"bg": "#15120c", "text": "#d8d2c8", "title": "#f2ede4",
                "sub": "#8e887d", "border": "none"}
    return {"bg": "#f7f5f0", "text": "#2b2823", "title": "#1f1b16",
            "sub": "#8a8378", "border": "#e6e1d6"}


def _reader_subtitle(book_title: str, ch_num: int, ch_total: int) -> str:
    """拼网页同款副标题，如「我的女友是丧尸 · 第 1 / 1,395 章」。"""
    b = str(book_title or "").strip()
    parts = [b] if b else []
    if ch_num and int(ch_num) > 0:
        if ch_total and int(ch_total) > 0:
            parts.append(f"第 {int(ch_num):,} / {int(ch_total):,} 章")
        else:
            parts.append(f"第 {int(ch_num):,} 章")
    return " · ".join(parts)


def _reader_html(text: str, *, ch_title="", book_title="", ch_num=0, ch_total=0,
                 font_size=16, paper=False, dark=False) -> tuple:
    """生成网页风阅读 HTML 与样式，返回 (html, default_css, widget_qss)。

    Qt 富文本实测：font-size 支持 pt，margin 与 text-indent 仅支持 px（em/pt 会解析成 0），line-height 用无单位倍数。
    每段内联 font-size 并按 2 字宽换算 text-indent，不依赖 document.defaultStyleSheet，字号缩放时缩进同步变。
    """
    pal = _reader_palette(paper, dark)
    fs = max(10, int(font_size))
    lh = 1.9
    indent_px = int(round(fs * 8 / 3))
    sub = _reader_subtitle(book_title, ch_num, ch_total)
    parts = []
    if ch_title:
        title_pt = fs + 6
        h1_gap = 10 if sub else 28
        parts.append(
            f'<h1 align="center" style="font-size:{title_pt}pt; font-weight:bold; '
            f'color:{pal["title"]}; margin-top:0px; margin-bottom:{h1_gap}px; line-height:1.35;">'
            f'{_html_escape(ch_title)}</h1>')
        if sub:
            sub_pt = max(10, fs - 5)
            parts.append(
                f'<div align="center" style="font-size:{sub_pt}pt; color:{pal["sub"]}; '
                f'margin-top:0px; margin-bottom:30px;">{_html_escape(sub)}</div>')
    para_gap = int(round(fs * 1.35))
    for line in str(text or "").splitlines():
        s = line.strip()
        if s:
            parts.append(
                f'<p style="font-size:{fs}pt; line-height:{lh}; color:{pal["text"]}; '
                f'text-indent:{indent_px}px; margin-top:0px; margin-bottom:{para_gap}px;">'
                f'{_html_escape(s)}</p>')
    html_text = "".join(parts) if parts else "<p>&nbsp;</p>"
    default_css = (f"body {{ background-color: {pal['bg']}; color: {pal['text']}; "
                   f"font-size: {fs}pt; line-height: {lh}; }}")
    border = "none" if pal["border"] == "none" else f"1px solid {pal['border']}"
    widget_qss = (f"QTextBrowser {{ background: {pal['bg']}; color: {pal['text']}; "
                  f"border: {border}; border-radius: 6px; }}")
    return html_text, default_css, widget_qss


class MoyuReaderWidget(QWidget):
    """小说阅读器：txt / 粘贴 / 网页抓取 + 字号调节 + 老板键伪装。正文按网页风居中标题、副标题与分段渲染；阅读进度与字号写进 moyu_state.json。"""

    _FONT_MIN, _FONT_MAX = 12, 32

    def __init__(self, parent=None):
        """恢复字号/上次来源/滚动比例，再搭工具栏与正文/伪装双视图。"""
        # 把传入的尺寸间距和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        st = load_moyu_state()
        self._font_size = min(max(int(st.get("reader_font_size") or 16),
                                  self._FONT_MIN), self._FONT_MAX)
        self._last_txt = str(st.get("reader_last_txt") or "")
        self._last_url = str(st.get("reader_last_url") or "")
        self._fetch_worker = None
        self._save_pending = False
        self._current_ratio = float(st.get("reader_scroll_ratio") or 0)
        self._prev_url = ""
        self._next_url = ""
        self._chapters = []
        self._raw_text = ""
        self._ch_title = ""
        self._book_title = ""
        self._ch_num = 0
        self._ch_total = 0
        self._paper_mode = bool(st.get("reader_paper"))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 10)
        layout.setSpacing(6)

        # 流式工具栏保证「老板键」和字号按钮在窄窗口下不被挤走，必要时自动折行
        bar_scroll, bar_host, bar = make_flow_toolbar(self, max_height=84)
        bar.setHorizontalSpacing(8)
        self._btn_open = PushButton("打开 TXT", bar_host)
        self._btn_open.clicked.connect(self._open_txt)
        self._btn_paste = PushButton("粘贴阅读", bar_host)
        self._btn_paste.clicked.connect(self._paste_read)
        self._btn_prev = PushButton(FluentIcon.UP, "上一章", bar_host)
        self._btn_prev.setEnabled(False)
        self._btn_prev.setToolTip("跳转到上一章（自动解析）")
        self._btn_prev.clicked.connect(self._go_prev)
        self._btn_next = PushButton(FluentIcon.DOWN, "下一章", bar_host)
        self._btn_next.setEnabled(False)
        self._btn_next.setToolTip("跳转到下一章（自动解析）")
        self._btn_next.clicked.connect(self._go_next)
        self._btn_toc = PushButton(FluentIcon.LIBRARY, "目录", bar_host)
        self._btn_toc.setEnabled(False)
        self._btn_toc.setToolTip("当前页解析到的章节列表")
        self._btn_toc.clicked.connect(self._show_toc)
        self._btn_font_minus = ToolButton(FluentIcon.REMOVE, bar_host)
        self._btn_font_minus.setToolTip("缩小字号")
        self._btn_font_minus.clicked.connect(lambda: self._adjust_font(-1))
        self._btn_font_plus = ToolButton(FluentIcon.ADD, bar_host)
        self._btn_font_plus.setToolTip("放大字号")
        self._btn_font_plus.clicked.connect(lambda: self._adjust_font(1))
        self._lbl_font = BodyLabel(f"{self._font_size}pt", bar_host)
        self._lbl_font.setFixedWidth(40)
        self._lbl_source = CaptionLabel("", bar_host)
        self._lbl_source.setMaximumWidth(200)
        self._lbl_progress = CaptionLabel("0%", bar_host)
        self._chk_paper = CheckBox("纸色模式", bar_host)
        self._chk_paper.setToolTip("切换护眼纸张底色")
        self._chk_paper.setChecked(self._paper_mode)
        self._chk_paper.toggled.connect(self._on_paper)
        self._btn_boss = PushButton(FluentIcon.HIDE, "老板键", bar_host)
        self._btn_boss.setToolTip("切换伪装视图（Ctrl+`）")
        self._btn_boss.clicked.connect(self.toggle_boss)
        for w in (self._btn_open, self._btn_paste, self._btn_prev, self._btn_next,
                  self._btn_toc, self._btn_font_minus, self._lbl_font,
                  self._btn_font_plus, self._lbl_source, self._lbl_progress):
            bar.addWidget(w)
        bar.addWidget(_vcenter_item(self._chk_paper, parent=bar_host))
        bar.addWidget(self._btn_boss)
        layout.addWidget(bar_scroll, 0)
        polish_game_toolbar(bar_scroll, bar)
        self._lbl_font.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter)

        url_row = QHBoxLayout()
        self._url_edit = LineEdit(self)
        self._url_edit.setFixedHeight(32)
        self._url_edit.setPlaceholderText(
            "URL")
        self._url_edit.returnPressed.connect(self._fetch_web)
        self._btn_search = PushButton("搜书", self)
        self._btn_search.setFixedHeight(32)
        self._btn_search.setToolTip("按书名或作者搜索 biquge.mom 书库")
        self._btn_search.clicked.connect(lambda: self._search_books())
        self._btn_fetch = PushButton("抓取", self)
        self._btn_fetch.setFixedHeight(32)
        self._btn_fetch.clicked.connect(self._fetch_web)
        url_row.addWidget(self._url_edit, 1)
        url_row.addWidget(self._btn_search)
        url_row.addWidget(self._btn_fetch)
        layout.addLayout(url_row)

        # 正文 / 伪装视图
        self._stack = QStackedWidget(self)

        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._browser = QTextBrowser(self._stack)
        self._browser.setReadOnly(True)
        # 链接交给我们自己的跳转逻辑，QTextBrowser 自行导航会把当前正文冲掉
        self._browser.setOpenLinks(False)
        # 空面板给操作提示：否则空白视图分不清是没加载还是控件坏了
        self._browser.setPlaceholderText(
            "打开 TXT / 粘贴文本 / 抓取网页开始阅读")
        self._browser.verticalScrollBar().valueChanged.connect(
            self._schedule_save)
        self._browser.document().setDocumentMargin(28)
        self._browser.installEventFilter(self)
        self._browser.viewport().installEventFilter(self)
        self._stack.addWidget(self._browser)

        # 连续完成界面控件以及布局和间距，每一步都在为下一句做铺垫
        boss_view = QWidget(self._stack)
        bv = QVBoxLayout(boss_view)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(4)
        bv_title = BodyLabel("系统日志（实时）", boss_view)
        bv_cap = CaptionLabel("自动采集　滚动刷新", boss_view)
        set_label_tone(bv_cap, "secondary")
        self._boss_log = QTextBrowser(boss_view)
        self._boss_log.setReadOnly(True)
        self._boss_log.setFont(QFont("Consolas", 10))
        style_preview(self._boss_log)
        # 打开即滚到底部，视觉上与正在实时刷新的日志流一致
        self._boss_log.setPlainText(_fake_log_text())
        self._boss_log.verticalScrollBar().setValue(
            self._boss_log.verticalScrollBar().maximum())
        bv.addWidget(bv_title)
        bv.addWidget(bv_cap)
        bv.addWidget(self._boss_log, 1)
        self._stack.addWidget(boss_view)

        layout.addWidget(self._stack, 1)

        # 老板键快捷键
        self._boss_sc = QShortcut(QKeySequence("Ctrl+`"), self)
        # WidgetWithChildrenShortcut：焦点落在正文或按钮里也能触发，又不会像全局快捷键那样抢别的窗口
        self._boss_sc.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._boss_sc.activated.connect(self.toggle_boss)

        # 正文的 HTML 也保存了字色，切换主题时需要一起更新。
        qconfig.themeChanged.connect(self._refresh_reading_theme)
        self._apply_font()
        # 上次是 txt 就直接同步载入；上次是网页则延迟发请求，避免启动瞬间界面被网络阻塞
        if self._last_txt and os.path.isfile(self._last_txt):
            self._load_txt(self._last_txt, restore_scroll=True)
        elif self._last_url:
            # 延迟到窗口显示后再自动续读，避免启动即发网络请求阻塞界面
            QTimer.singleShot(300, self._restore_last_url)

    # 字号

    def _refresh_reading_theme(self):
        if self._paper_mode:
            return
        # 只换字色时保留原选区和滚动条位置，重排中途不保存临时进度。
        bar = self._browser.verticalScrollBar()
        value = bar.value()
        cursor = self._browser.textCursor()
        anchor, pos = cursor.anchor(), cursor.position()
        with QSignalBlocker(bar):
            self._apply_font(keep_scroll=False)
            cursor.setPosition(anchor)
            cursor.setPosition(pos, cursor.MoveMode.KeepAnchor)
            self._browser.setTextCursor(cursor)
            bar.setValue(value)

    def _apply_font(self, keep_scroll=True):
        """按当前字号与配色重排 HTML 正文并同步按钮态；keep_scroll=True 时缩放字号保持当前阅读位置。"""
        old_ratio = self._scroll_ratio() if keep_scroll and self._raw_text else None
        f = QFont(self._browser.font())
        f.setPointSize(self._font_size)
        self._browser.setFont(f)
        if self._raw_text:
            html_text, body_css, qss = _reader_html(
                self._raw_text, ch_title=self._ch_title, book_title=self._book_title,
                ch_num=self._ch_num, ch_total=self._ch_total,
                font_size=self._font_size, paper=self._paper_mode, dark=isDarkTheme())
            self._browser.setHtml(html_text)
        else:
            _html_text, body_css, qss = _reader_html(
                "", font_size=self._font_size, paper=self._paper_mode, dark=isDarkTheme())
            self._browser.document().clear()
        self._browser.setStyleSheet(qss)
        self._browser.document().setDefaultStyleSheet(body_css)
        self._browser.document().setDocumentMargin(28)
        if old_ratio is not None and old_ratio > 0:
            self._restore_scroll(old_ratio)
        elif self._raw_text:
            self._browser.verticalScrollBar().setValue(
                self._browser.verticalScrollBar().minimum())
        self._lbl_font.setText(f"{self._font_size}pt")
        self._btn_font_minus.setEnabled(self._font_size > self._FONT_MIN)
        self._btn_font_plus.setEnabled(self._font_size < self._FONT_MAX)

    def eventFilter(self, watched, event):
        """正文聚焦时支持键盘左右方向键翻章；抓取线程运行期间吞掉重复方向键请求，不弹一堆提示条。"""
        if event.type() == QEvent.Type.KeyPress and self._stack.currentIndex() == 0:
            busy = self._fetch_worker is not None and self._fetch_worker.isRunning()
            if busy and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                return True
            if event.key() == Qt.Key.Key_Left and self._prev_url:
                self._go_prev()
                return True
            if event.key() == Qt.Key.Key_Right and self._next_url:
                self._go_next()
                return True
        return super().eventFilter(watched, event)

    def _on_paper(self, on):
        self._paper_mode = bool(on)
        save_moyu_state({"reader_paper": self._paper_mode})
        self._apply_font()

    def _adjust_font(self, delta):
        """字号增减，变更后落盘。到达边界时直接返回，避免每次点击都写一遍状态文件。"""
        new = min(max(self._font_size + delta, self._FONT_MIN),
                  self._FONT_MAX)
        if new == self._font_size:
            return
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._font_size = new
        self._apply_font()
        save_moyu_state({"reader_font_size": self._font_size})

    # 正文载入

    def _set_text(self, text, source):
        """正文载入浏览器并更新来源标签：存原文后走 HTML 排版重套字号样式。"""
        self._raw_text = str(text or "")
        self._apply_font(keep_scroll=False)
        self._lbl_source.setToolTip(source)
        self._lbl_source.setText(QFontMetrics(self._lbl_source.font()).elidedText(
            source, Qt.TextElideMode.ElideMiddle, 200))
        QTimer.singleShot(0, self._update_progress_label)

    @staticmethod
    def _read_text_file(path):
        """UTF-8 / GBK 自动探测读取。中文 txt 两种编码都很常见，逐个试解码比猜编码可靠；全部失败时用 replace 兜底，宁可个别乱码也不要让阅读面板崩掉。"""
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, "rb") as f:
            data = f.read()
        # UTF-8 优先；GB18030 是 GBK 的超集，放最后兜底
        for enc in ("utf-8", "gbk", "gb18030"):
            try:
                return data.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return data.decode("utf-8", errors="replace")

    def _load_txt(self, path, restore_scroll=False):
        """载入 txt：成功后记为最近文件，恢复场景按进度比例回滚。读取失败只弹提示不抛出：阅读器是娱乐功能，不该因为一个坏文件打断整个主流程。"""
        try:
            text = self._read_text_file(path)
        except OSError as e:
            show_info_bar(f"{os.path.basename(path)}: {e.strerror or e}", "error",
                          title="打开失败", parent=self, duration=4000)
            return
        self._ch_title = self._book_title = ""
        self._ch_num = self._ch_total = 0
        self._last_txt = path
        self._set_text(text, f"正在阅读：{os.path.basename(path)}")
        # 只记路径不记内容：txt 原文留在磁盘原位置，状态文件保持轻量
        save_moyu_state({"reader_last_txt": path})
        if restore_scroll:
            self._restore_scroll(self._current_ratio)

    def _open_txt(self):
        """文件对话框选 txt。"""
        # 上次文件所在目录优先，没有可用记录才回落到应用目录
        start = self._last_txt if os.path.isfile(self._last_txt) \
            else get_app_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, "打开文本", start, "文本文件 (*.txt);;所有文件 (*)")
        if path:
            # 换文件必须归零进度，否则新文件会套用上一本的滚动比例
            self._current_ratio = 0.0
            self._load_txt(path)

    def _paste_read(self):
        """粘贴阅读：弹窗贴文本后直接载入。粘贴内容只存在内存里，关掉面板即丢失，避免往磁盘写来历不明的文本。"""
        # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
        dlg = QDialog(self)
        dlg.setWindowTitle("粘贴阅读")
        dlg.resize(560, 420)
        v = QVBoxLayout(dlg)
        edit = PlainTextEdit(dlg)
        edit.setPlaceholderText("粘贴小说文本后点击「开始阅读」")
        v.addWidget(edit)
        h = QHBoxLayout()
        h.addStretch(1)
        btn_ok = PushButton("开始阅读", dlg)
        btn_cancel = PushButton("取消", dlg)
        h.addWidget(btn_ok)
        h.addWidget(btn_cancel)
        v.addLayout(h)
        btn_ok.clicked.connect(dlg.accept)
        btn_cancel.clicked.connect(dlg.reject)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        text = edit.toPlainText().strip()
        if not text:
            return
        self._current_ratio = 0.0
        self._ch_title = self._book_title = ""
        self._ch_num = self._ch_total = 0
        self._set_text(text, "正在阅读：粘贴内容")

    # 网页抓取

    def _fetch_web(self):
        """抓取/回车入口：链接与书号直接读，普通书名关键词直接打开搜书弹窗。"""
        raw = self._url_edit.text().strip()
        if raw and not raw.startswith(("http://", "https://")):
            if _mom_parse_target(raw)[0] <= 0 and not raw.lower().startswith("biquge.mom"):
                self._search_books(raw)
                return
        self._load_url(raw)

    def _load_url(self, url, quiet=False):
        """统一加载入口：校验 + 防重复 + 启动 worker。quiet 供启动自动续读使用：失败不弹提示，不打断用户进入页面。"""
        if self._fetch_worker is not None and self._fetch_worker.isRunning():
            if not quiet:
                show_info_bar("正在抓取中，请稍候", "warning",
                              title="提示", parent=self, duration=2000)
            return
        url = (url or "").strip()
        if not url:
            if not quiet:
                show_info_bar("请先输入网页 URL", "warning",
                              title="提示", parent=self, duration=2000)
            return
        if re.fullmatch(r"\d{1,9}", url):
            url = _mom_reader_url(int(url), 1)
        elif not url.startswith(("http://", "https://")):
            url = "https://" + url
        # 抓取期间锁住输入与按钮，防并发 worker；结束后由 _finish_fetch 恢复
        self._url_edit.setText(url)
        self._url_edit.setEnabled(False)
        self._btn_fetch.setEnabled(False)
        self._btn_fetch.setText("抓取中…")
        w = _FetchWorker(url, self)
        self._fetch_worker = w
        # lambda 只做签名适配：信号带 dict，槽只收 data，直连会类型不匹配
        w.ok.connect(lambda data: self._on_fetch_ok(data))
        w.failed.connect(lambda msg, u=url: self._on_fetch_failed(u, msg))
        # lambda 持有 w 引用，防止运行中被 GC 销毁触发 QThread qFatal
        w.finished.connect(lambda w=w: self._finish_fetch(w))
        w.start()

    def _restore_last_url(self):
        """启动自动续读上次章节。quiet=True 时失败不弹提示条，避免每次启动都被网络问题打扰。"""
        self._load_url(self._last_url, quiet=True)

    def _finish_fetch(self, w):
        """抓取线程结束：恢复输入框/按钮并销毁 worker。无论成功失败都要走到这里，否则输入框会一直禁用。"""
        # 这一段连着处理控件状态和实例字段赋值，前后顺序接起来看更清楚
        self._fetch_worker = None
        self._url_edit.setEnabled(True)
        self._btn_fetch.setEnabled(True)
        self._btn_fetch.setText("抓取")
        # deleteLater 交给事件循环回收；在 finished 槽里直接 delete 会崩
        w.deleteLater()

    def _on_fetch_ok(self, data):
        """抓取成功：回填真实章节 URL、载入正文、更新导航按钮并记录最近阅读位置。"""
        url = data.get("url") or ""
        text = data.get("text") or ""
        self._current_ratio = 0.0
        if url:
            self._url_edit.setText(url)
        title = (data.get("title") or "").strip()
        book_title = (data.get("book_title") or "").strip()
        chapters = data.get("chapters") or []
        ch_num = int(data.get("chapter_num") or 0)
        ch_total = int(data.get("total") or 0) or len(chapters)
        if not ch_num and url and chapters:
            cur_key = _chapter_key(url)
            idx = next((i for i, (_t, u) in enumerate(chapters)
                        if _chapter_key(u) == cur_key), -1)
            if idx >= 0:
                ch_num = idx + 1
        self._ch_title = title if (ch_num or book_title) else ""
        self._book_title = book_title
        self._ch_num = ch_num
        self._ch_total = ch_total if ch_num else 0
        label_title = f"{title} · {book_title}" if book_title and title else title
        source = f"{label_title}　{_norm_host(url)}" if label_title else f"正在阅读：{url}"
        self._set_text(text, source)
        self._update_nav(data)
        save_moyu_state({"reader_last_url": url})
        show_info_bar(f"已提取 {len(text)} 字正文", "success",
                      title="抓取成功", parent=self, duration=2500)

    def _update_nav(self, data):
        """根据解析结果更新上一章/下一章/目录按钮状态。解析不到就禁用按钮而不是隐藏：按钮位置固定，频繁显隐会跳。"""
        # 解析结果可能是 None，统一收敛成空串，后续 bool() 判断才可靠
        self._prev_url = data.get("prev_url") or ""
        self._next_url = data.get("next_url") or ""
        self._chapters = data.get("chapters") or []
        self._btn_prev.setEnabled(bool(self._prev_url))
        self._btn_next.setEnabled(bool(self._next_url))
        self._btn_toc.setEnabled(bool(self._chapters))

    def _go_prev(self):
        """跳转上一章。没有解析出链接时按钮本就是禁用的，这里不再重复判断状态。"""
        if self._prev_url:
            self._load_url(self._prev_url)

    def _go_next(self):
        """跳转下一章。与上一章共用 _load_url，翻页时的防重复与状态锁一并生效。"""
        if self._next_url:
            self._load_url(self._next_url)

    def _show_toc(self):
        """章节目录弹窗：支持关键词筛选、当前章高亮滚动到可见处，双击或点「打开」跳转。"""
        if not self._chapters:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("章节目录")
        dlg.resize(480, 600)
        v = QVBoxLayout(dlg)
        filt = LineEdit(dlg)
        filt.setFixedHeight(32)
        filt.setPlaceholderText("输入章节号或章节名关键词筛选目录")
        v.addWidget(filt)
        lst = QListWidget(dlg)
        current = self._url_edit.text().strip()
        cur_key = _chapter_key(current)
        for idx, (title, url) in enumerate(self._chapters):
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, url)
            lst.addItem(item)
            if cur_key and _chapter_key(url) == cur_key:
                lst.setCurrentRow(idx)
        cur_item = lst.currentItem()
        if cur_item is not None:
            lst.scrollToItem(cur_item)

        def _filter(kw):
            kw = kw.strip().lower()
            for i in range(lst.count()):
                it = lst.item(i)
                it.setHidden(bool(kw) and kw not in it.text().lower())

        filt.textChanged.connect(_filter)
        v.addWidget(lst, 1)
        h = QHBoxLayout()
        h.addStretch(1)
        btn_open = PushButton("打开选中", dlg)
        btn_close = PushButton("关闭", dlg)
        h.addWidget(btn_open)
        h.addWidget(btn_close)
        v.addLayout(h)
        btn_close.clicked.connect(dlg.reject)
        btn_open.clicked.connect(lambda: self._jump_from_toc(lst.currentItem(), dlg))
        lst.itemDoubleClicked.connect(lambda it: self._jump_from_toc(it, dlg))
        dlg.exec()

    def _search_books(self, initial_query=""):
        """打开搜书弹窗；未显式传关键词时，输入框里的非 URL 文本作为初始搜索词。"""
        q = initial_query.strip() if initial_query else ""
        if not q:
            cur = self._url_edit.text().strip()
            if cur and not cur.startswith(("http://", "https://")) and _mom_parse_target(cur)[0] <= 0:
                q = cur
        dlg = _MomSearchDialog(q, self)
        dlg.picked.connect(lambda nid, _t: self._load_url(_mom_reader_url(nid, 1)))
        try:
            dlg.exec()
        finally:
            dlg.stop_worker(wait=True)

    def _jump_from_toc(self, item, dlg):
        """目录跳转：先关弹窗再加载，空选中项直接忽略。"""
        if item is None:
            return
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        url = item.data(Qt.ItemDataRole.UserRole) or ""
        dlg.accept()
        if url:
            self._load_url(url)

    def _on_fetch_failed(self, url, msg):
        """抓取失败：错误首行提示 + 「浏览器打开」动作兜底。"""
        # duration=0 让提示条常驻，用户点「浏览器打开」或手动关闭后才消失
        first = str(msg).splitlines()[0][:120] if msg else "未知错误"
        bar = show_info_bar(first, "error", title="抓取失败", parent=self, duration=0)
        btn = PushButton("浏览器打开", bar)
        btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
        bar.addWidget(btn)
        bar.show()

    # 老板键

    def toggle_boss(self):
        """老板键：正文 ⇄ 假日志伪装视图切换。伪装视图不参与滚动记忆，切回来时按切换前记下的比例恢复。"""
        if self._stack.currentIndex() == 0:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._flush_save()  # 切走前保存阅读进度
            self._stack.setCurrentIndex(1)
            self._boss_log.setFocus()
        else:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._stack.setCurrentIndex(0)
            self._restore_scroll(self._current_ratio)
            self._browser.setFocus()

    # 滚动进度

    def _scroll_ratio(self):
        """当前滚动位置比例。"""
        # span 为 0 表示内容不足一屏，此时按 0 处理，避免除零
        bar = self._browser.verticalScrollBar()
        span = bar.maximum() - bar.minimum()
        return (bar.value() - bar.minimum()) / span if span > 0 else 0.0

    def _restore_scroll(self, ratio):
        """延迟到布局完成后按比例恢复滚动位置。singleShot(0) 把恢复推迟到本轮事件循环之后，这时布局已完成、滚动条 maximum 才是最终值，否则会滚到错误位置。"""
        # 闭包捕获 ratio：singleShot 只接受无参可调用对象
        def _do():
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            bar = self._browser.verticalScrollBar()
            span = bar.maximum() - bar.minimum()
            if span > 0:
                bar.setValue(bar.minimum() + int(ratio * span))
        QTimer.singleShot(0, _do)

    def _update_progress_label(self):
        """按滚动比例刷新右上角百分比，纯内存显示不写盘。"""
        if hasattr(self, "_lbl_progress"):
            pct = int(round(self._scroll_ratio() * 100))
            self._lbl_progress.setText(f"{pct}%")

    def _schedule_save(self, *_):
        """滚动时即时刷新百分比，停止滚动 1.2s 后再防抖落盘进度。"""
        self._update_progress_label()
        if self._save_pending:
            return
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._save_pending = True
        QTimer.singleShot(1200, self._flush_save)

    def _flush_save(self):
        """落盘阅读进度。字号一起写是因为这个入口同时承担「切走前保存」，分成两次写只会多一次磁盘 IO。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._save_pending = False
        self._current_ratio = round(self._scroll_ratio(), 4)
        self._update_progress_label()
        save_moyu_state({
            "reader_scroll_ratio": self._current_ratio,
            "reader_font_size": self._font_size,
        })

    def hideEvent(self, e):
        """页签切走 / 面板关闭前保存阅读进度。停在伪装视图时不保存，避免把假日志的滚动位置写进阅读进度。"""
        if self._stack.currentIndex() == 0:
            self._flush_save()
        super().hideEvent(e)
