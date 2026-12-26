# -*- coding: utf-8 -*-
"""轻量级 ANSI 虚拟终端控件（支持键盘直接输入）

屏幕语义（光标定位、滚动区域、擦除、插入/删除行列、备用屏幕、SGR 颜色、
``\\E(0``/``\\E(B`` 线框字符集、自动换行）全部由 ``core.vt_screen.VTScreen``
实现——那一层零 Qt 依赖、可离线单测；本文件只做四件事：

1. 键盘输入 → ``key_input`` 信号（复制/粘贴、IME、功能键映射）；
2. 把屏幕网格渲染成 QTextEdit 的 HTML（增量行缓存 + 16ms 合并，~60fps）；
3. 按控件实际尺寸算出 cols/rows，``grid_resized`` 通知上层同步远端 PTY；
4. 终端观感：固定深色底、等宽字体、光标方块。

历史教训（2026-10-04，用户截图）：旧实现把解析和渲染揉在一起，只认
``H``/``A``-``D``/``G``/``J``/``K`` 等少数序列，漏掉 ncurses 最常用的
``\\E[<n>d``（VPA）等行定位序列，nano 首屏 30 行正文塌成 1 行；``sgr0`` 里的
``\\E(B`` 还漏成字面 ``B``；光标方块渲染成字面 ``&nbsp;``。参见
docs/终端全屏应用渲染修复.md。
"""

from PySide6.QtWidgets import QTextEdit, QApplication, QMenu
from PySide6.QtGui import (QFont, QFontMetricsF, QKeyEvent, QAction,
                           QTextCursor, QTextDocument, QTextCharFormat,
                           QTextBlockFormat, QColor)
from PySide6.QtCore import Qt, Signal, QTimer

from core.vt_screen import (DEFAULT_ATTRS, DEFAULT_BG, DEFAULT_FG, VTScreen,
                            WIDE_SENTINEL)

# 终端底色：深浅主题都不跟随（终端观感是功能需求，非主题样式，勿删）
_BG = "#1e1e1e"
# 默认前景（VTScreen 里 "default" 是哨兵值，这里换回真实颜色）
_FG = "#e5e5e5"
# 光标用反色块画成方块：QTextEdit 自带光标会随系统闪烁，且无法固定成终端样式
_CURSOR_BG = "#00ff00"
_CURSOR_STYLE = f"background-color:{_CURSOR_BG};color:{_BG};"
# run 列表里表示光标方块的特殊键（普通 run 的键是 VTScreen 的 attrs 元组）
_CURSOR_KEY = object()
# 终端字体选新宋体：它的 ASCII 恰为 CJK 半宽（精确 2:1），宽字符占两格正好画满。
# Consolas 的 CJK 回退字形宽≈1.82×ASCII，两格画不满 → 光标压字、删字看似错位。
# setFont 与 _PRE_STYLE 共用 _FONT_FAMILIES，避免两处字体漂移导致实测行高失真。
_FONT_FAMILIES = ["NSimSun", "SimSun", "Courier New", "monospace"]
_FONT_PT = 10
# CSS 里多词族名要加引号，通用族 monospace 不加
_FONT_CSS = ",".join(f"'{f}'" if " " in f else f for f in _FONT_FAMILIES)
_PRE_STYLE = (f"margin:0; font-family:{_FONT_CSS}; "
              f"font-size:{_FONT_PT}pt; line-height:1.3;")
# 必须与 _PRE_STYLE 里的 line-height 一致；只改一处会让网格行数与显示行数错位
_LINE_HEIGHT = 1.3
# 默认 120x40 只是首帧兜底；控件显示后会立即按真实尺寸重算
_DEFAULT_COLS = 120
_DEFAULT_ROWS = 40
# 下限防止窗口被拖到极小时算出 0 列/0 行，把屏幕模型除零
_MIN_COLS, _MIN_ROWS = 20, 4


def _escape(text: str) -> str:
    """HTML 转义 + 空格转 &nbsp;（先转义再换空格，避免把 &nbsp; 二次转义）。

    <pre> 会折叠连续空格，而终端恰恰靠空格对齐；不转 &nbsp; 时表格线
    与缩进会整体塌掉，nano/vim 的界面直接看不出结构。
    """
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace(" ", "&nbsp;")


def _wrap_span(text: str, attrs) -> str:
    """把已转义文本包进带样式的 span（attrs 为 VTScreen 的不可变元组）。

    默认色不直接写 "default"：VTScreen 用哨兵表示"用终端默认"，渲染层
    必须换成真实色值，否则浏览器/Qt 会把 default 当非法颜色忽略。
    """
    if attrs is None or attrs == DEFAULT_ATTRS:
        return f'<span style="color:{_FG}">{text}</span>'
    fg, bg, bold, underline, reverse = attrs
    fg = _FG if fg == DEFAULT_FG else fg
    bg = _BG if bg == DEFAULT_BG else bg
    if reverse:  # 反显：前后景互换（nano 标题栏/快捷键栏靠它区分）
        fg, bg = bg, fg
    styles = [f'color:{fg}']
    if bg != _BG:
        styles.append(f'background-color:{bg}')
    if bold:
        styles.append('font-weight:bold')
    if underline:
        styles.append('text-decoration:underline')
    return f'<span style="{";".join(styles)}">{text}</span>'


class ANSITerminalWidget(QTextEdit):
    """支持 ANSI 序列解析 + 键盘直接输入的终端控件。

    用户按键 → key_input 信号发射对应字节 → 远端 shell 回显 → write_output 渲染。
    控件本身不持有连接：所有上行字节都走信号，便于同一控件接本地/远端两种壳。
    """

    # 用户键盘输入通过此信号发射（str 为要发送给 shell 的原始字节）
    key_input = Signal(str)
    # 网格尺寸变化 → 上层应同步远端 PTY（paramiko channel.resize_pty）
    grid_resized = Signal(int, int)
    # 远端工作目录变化（shell 上报 OSC 7）→ 状态条显示 / "在 SFTP 中打开此目录"
    cwd_changed = Signal(str)

    def __init__(self, parent=None):
        """构造屏幕模型、渲染定时器与增量缓存；此阶段不连接任何远端。"""
        super().__init__(parent)
        # 只读是相对 QTextEdit 的编辑能力而言：键盘输入由 keyPressEvent 接管后发往远端
        self.setReadOnly(True)
        font = QFont(_FONT_FAMILIES[0], _FONT_PT)
        font.setFamilies(_FONT_FAMILIES)
        self.setFont(font)
        self.setStyleSheet(
            f"QTextEdit {{ background-color: {_BG}; border: none; }}"
        )
        self.setLineWrapMode(QTextEdit.NoWrap)
        # 网格列数按控件宽度算出，理论上永不横向溢出；关掉横向滚动条更省心
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 允许键盘焦点
        self.setFocusPolicy(Qt.StrongFocus)
        # 终端内容不需要 Qt 撤销栈：增量块编辑若开启撤销会把每帧文本副本无限攒进内存
        self.document().setUndoRedoEnabled(False)
        # 屏幕模型（纯逻辑）
        self._screen = VTScreen(cols=_DEFAULT_COLS, rows=_DEFAULT_ROWS)
        # 输入使能（连接成功前禁止键盘输入）
        self._input_enabled = False
        # 是否已经真正显示过（未显示时视口尺寸不可信，网格保持默认值）
        self._ever_shown = False
        # 真实行高与字宽缓存（见 _measure_line_height：Qt 富文本 line-height 语义必须实测）
        self._line_px = None
        self._char_w_px = None
        self._line_sig = None
        # 鼠标移动事件（终端上报拖动/悬停时需要）
        self.setMouseTracking(True)
        # 渲染合并定时器：将高频 write_output 合并为一次 _render（~60fps）。
        self._render_timer = QTimer(self)
        self._render_timer.setInterval(16)  # 16ms ≈ 60fps
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render)
        # 增量渲染状态：结构版本号管全量重建，普通帧只改脏行所在的 QTextBlock
        self._rendered_revision = -1
        self._rendered_structure = -1
        self._rendered_cursor_row = None
        self._cursor_dirty = False
        self._cached_html = ""
        # 字符属性 -> QTextCharFormat 缓存（避免每次 insertText 都新建 QColor/format）
        self._fmt_cache = {}
        # 上一次上报的远端工作目录（OSC 7）——变化时发 cwd_changed
        self._last_cwd = ""
        # 首帧按当前控件尺寸对齐网格
        self._sync_grid()

    # ─── 公开接口 ─────────────────────────────────────────────────────────

    @property
    def cwd(self):
        """远端 shell 最近上报的工作目录（OSC 7）；未上报过为空串。

        只消费不注入：远端不发 OSC 7 时这里始终是空串。
        """
        return self._screen.cwd

    def set_input_enabled(self, enabled: bool):
        """设置是否允许键盘输入（连接成功后启用）。

        切换时只标脏光标并重排一次渲染帧，光标方块在 16ms 内出现或消失，
        不必等下一次远端输出，也不用为此整表重建上千行文档。
        """
        if self._input_enabled != enabled:
            self._input_enabled = enabled
            self._cursor_dirty = True
            self._schedule_render()

    def write_output(self, data: str):
        """写入终端数据（解析 ANSI 序列，延迟合并渲染）。

        解析是同步的，渲染才合并：PTY 一次 read 可能带回几十条序列，
        每条都 setHtml 会把 UI 拖死，因此只在定时器空闲时启动一次 16ms 合并。
        """
        if not data:
            return
        self._screen.feed(data)
        self._schedule_render()

    def clear_terminal(self):
        """清屏并清空回滚；清完立即重绘，避免残留上一屏的 HTML 缓存。"""
        self._screen.clear()
        self._invalidate_render()
        self._render()

    def grid_size(self):
        """当前网格 (cols, rows)——上层用它设置远端 PTY 尺寸。

        必须返回屏幕模型的实际值而不是按控件现算：PTY 与显示要一致。
        """
        return self._screen.cols, self._screen.rows

    def set_grid_size(self, cols: int, rows: int):
        """显式设置网格尺寸（面板/冒烟脚本可用；尺寸变化会发 grid_resized）。

        尺寸相同直接返回，避免每个 resize 事件都触发一次远端 PTY 调整；
        下限在这里再夹一次，防止调用方传入非法值。
        """
        cols = max(_MIN_COLS, int(cols))
        rows = max(_MIN_ROWS, int(rows))
        if (cols, rows) == (self._screen.cols, self._screen.rows):
            return
        self._screen.resize(cols, rows)
        self._invalidate_render()
        self.grid_resized.emit(cols, rows)
        self._schedule_render()

    def screen_text(self, strip: bool = True):
        """把当前屏幕（含回滚）导出为纯文本，调试/冒烟断言用。

        strip=True 去掉行尾填充空格，断言时不必关心 cols 宽度；
        需要逐格比对（如宽字符占位）时传 False。
        """
        return [self._screen.row_text(i, strip) for i in range(self._screen.total_rows())]

    @property
    def alt_screen(self):
        """是否处于备用屏幕（远端全屏应用正在画屏）"""
        return self._screen.alt_screen

    def sync_grid(self, force: bool = False):
        """按当前控件尺寸对齐网格（invoke_shell 前用 force=True 显式对齐）。

        set_grid_size 内部已对「尺寸未变」去重，所以这里不需要再按 force/ever_shown
        分两条完全相同的分支；force 参数保留仅为兼容既有调用签名。
        """
        del force
        self.set_grid_size(*self._grid_for_size())

    # ─── 网格同步 ─────────────────────────────────────────────────────────

    def _metrics(self):
        """(字符宽, 行高)，单位与控件逻辑像素一致（随 _line_height 的字体签名缓存）。"""
        self._line_height()
        fm = QFontMetricsF(self.font())
        return self._char_w_px, max(1.0, fm.lineSpacing() * _LINE_HEIGHT)

    def _measure_line_height(self) -> float:
        """用真实 QTextDocument 量 <pre> 的一行像素高。

        Qt 富文本里无单位 ``line-height:1.3`` 是按 font-size 的倍数解释的，
        与 ``QFontMetricsF.lineSpacing()*1.3`` 相差约 5%——按后者算行数会多出
        一行，视口正好放不下，全屏应用的最后一行（nano 的第二行快捷键）被裁掉，
        而备用屏幕又关掉了滚动条，用户滚动也看不到。以实测高度为准。
        """
        doc = QTextDocument()
        doc.setDocumentMargin(self.document().documentMargin())
        doc.setDefaultFont(self.font())
        doc.setHtml('<pre style="%s">%s</pre>' % (_PRE_STYLE, "<br>".join(["M"] * 4)))
        margin = self.document().documentMargin() * 2
        return max(1.0, (doc.size().height() - margin) / 4.0)

    def _line_height(self) -> float:
        """返回实测行高，并按字体/缩放签名缓存，避免每次绘制都建文档测量。

        签名里带 devicePixelRatio：同名字体在 125%/150% 缩放下像素高不同，
        只比 family 会拿到过期的缓存值。
        """
        fm = QFontMetricsF(self.font())
        sig = (self.font().family(), round(fm.height(), 2), round(self.devicePixelRatioF(), 3))
        if self._line_px is None or self._line_sig != sig:
            self._line_px = self._measure_line_height()
            self._char_w_px = max(1.0, fm.horizontalAdvance("M"))
            self._line_sig = sig
        return self._line_px

    def _grid_for_size(self):
        """按控件尺寸换算网格：列数按字宽、行数按实测行高（宁可少一行也不裁行）

        用控件自身尺寸而不是 ``viewport()``：没显示过的控件（隐藏页签/恢复会话）
        viewport 还没被布局过，会一直停在 Qt 默认的 640x480，于是 ``invoke_shell``
        会以错误尺寸开 PTY——内容按旧尺寸画、控件按新尺寸显示，正是"错位"的来源。
        """
        char_w, _ = self._metrics()
        line_h = self._line_height()
        width = self.size().width()
        height = self.size().height()
        scrollbar = self.verticalScrollBar()
        if scrollbar.isVisible():
            width -= scrollbar.sizeHint().width()
        margin = self.document().documentMargin() * 2 + 4
        cols = max(_MIN_COLS, int((width - margin) / char_w))
        rows = max(_MIN_ROWS, int((height - margin) / line_h))
        return cols, rows

    def _sync_grid(self):
        """内部入口：按当前尺寸对齐网格（不强制，未显示时走宽松分支）。"""
        self.sync_grid(force=False)

    def resizeEvent(self, event):
        """窗口尺寸变化就重算网格，让远端 PTY 与可见区域保持同步。"""
        super().resizeEvent(event)
        self._sync_grid()

    def showEvent(self, event):
        """首次显示后视口尺寸才可信；置 _ever_shown 并强制对齐一次网格。"""
        super().showEvent(event)
        self._ever_shown = True
        self._sync_grid()

    # ─── 键盘输入处理 ─────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent):
        """捕获所有按键，转换为终端字节序列发射到远端 shell"""
        if not self._input_enabled:
            super().keyPressEvent(event)
            return

        key = event.key()
        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.ControlModifier)
        alt = bool(modifiers & Qt.AltModifier)
        shift = bool(modifiers & Qt.ShiftModifier)

        # ── 复制/粘贴快捷键（Windows Terminal 惯例） ──
        if ctrl and key == Qt.Key_C:
            # 有选中文本 → 复制；无选中 → 发送 Ctrl+C 中断
            if self.textCursor().hasSelection():
                self.copy()
            else:
                self.key_input.emit('\x03')
            return
        if ctrl and key == Qt.Key_V:
            self._paste_from_clipboard()
            return
        if ctrl and key == Qt.Key_Insert:
            self.copy()
            return
        if shift and key == Qt.Key_Insert:
            self._paste_from_clipboard()
            return

        # ── Ctrl + 字母 → 控制字符 ──
        if ctrl and Qt.Key_A <= key <= Qt.Key_Z:
            ch = chr(key - Qt.Key_A + 1)  # Ctrl+A=\x01 ... Ctrl+Z=\x1a
            self.key_input.emit(ch)
            return

        # ── 功能键 / 方向键（含 Ctrl/Alt/Shift 组合）→ 转义序列 ──
        # 必须排在下面 Ctrl 兜底之前：否则 Ctrl+方向键会被 super() 静默吞掉
        seq = self._special_key_seq(key, modifiers)
        if seq:
            self.key_input.emit(seq)
            return

        # ── Ctrl + 特殊键 ──
        if ctrl:
            if key == Qt.Key_BracketLeft:  # Ctrl+[ = ESC
                self.key_input.emit('\x1b')
                return
            if key == Qt.Key_BracketRight:  # Ctrl+]
                self.key_input.emit('\x1d')
                return
            super().keyPressEvent(event)
            return

        # ── 普通可打印字符 ──
        # Alt+字符 前置 ESC 是 readline 的 meta 约定（Alt+B 退词等依赖它）
        text = event.text()
        if text:
            if alt:
                text = '\x1b' + text
            self.key_input.emit(text)
            return

        # 其余忽略
        super().keyPressEvent(event)

    # xterm 修饰键编码：mod = 1 + Shift(1) + Alt(2) + Ctrl(4)
    _CURSOR_FINAL = {
        Qt.Key_Up: 'A', Qt.Key_Down: 'B', Qt.Key_Right: 'C', Qt.Key_Left: 'D',
        Qt.Key_Home: 'H', Qt.Key_End: 'F',
    }
    _TILDE_KEYS = {
        Qt.Key_Insert: 2, Qt.Key_Delete: 3, Qt.Key_PageUp: 5, Qt.Key_PageDown: 6,
        Qt.Key_F5: 15, Qt.Key_F6: 17, Qt.Key_F7: 18, Qt.Key_F8: 19,
        Qt.Key_F9: 20, Qt.Key_F10: 21, Qt.Key_F11: 23, Qt.Key_F12: 24,
    }
    _SS3_KEYS = {Qt.Key_F1: 'P', Qt.Key_F2: 'Q', Qt.Key_F3: 'R', Qt.Key_F4: 'S'}

    @staticmethod
    def _mod_code(modifiers) -> int:
        """xterm 修饰键编码：1 + Shift(1) + Alt(2) + Ctrl(4)，无修饰为 1。"""
        code = 1
        if modifiers & Qt.ShiftModifier:
            code += 1
        if modifiers & Qt.AltModifier:
            code += 2
        if modifiers & Qt.ControlModifier:
            code += 4
        return code

    def _special_key_seq(self, key: int, modifiers) -> str | None:
        """把特殊键映射为终端转义序列（含 DECCKM 应用模式与修饰键组合）。

        方向键/Home/End 在应用模式下走 SS3（ESC O x），普通模式走 CSI；
        这个分支由 smkx/rmkx 控制，ncurses 全靠它决定能否收到方向键。
        带修饰键时统一用 CSI 1;mod 形式，不再受 DECCKM 影响。
        """
        mod = self._mod_code(modifiers)
        plain = (mod == 1)
        if key in self._CURSOR_FINAL:
            final = self._CURSOR_FINAL[key]
            if not plain:
                return f'\x1b[1;{mod}{final}'
            # DECCKM(?1h)：应用模式下方向键/Home/End 走 SS3（ncurses 的 smkx 会开）
            return ('\x1bO' if self._screen.app_cursor_keys else '\x1b[') + final
        if key in self._TILDE_KEYS:
            return (f'\x1b[{self._TILDE_KEYS[key]}~' if plain
                    else f'\x1b[{self._TILDE_KEYS[key]};{mod}~')
        if key in self._SS3_KEYS:
            return (f'\x1bO{self._SS3_KEYS[key]}' if plain
                    else f'\x1b[1;{mod}{self._SS3_KEYS[key]}')
        # Enter / Return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            return '\r'
        # Backspace → DEL (0x7f)，与 xterm 行为一致；Ctrl+Backspace 按 readline 惯例
        if key == Qt.Key_Backspace:
            return '\x17' if (modifiers & Qt.ControlModifier) else '\x7f'
        # Tab
        if key == Qt.Key_Tab:
            return '\t'
        # Shift+Tab (反向 Tab)
        if key == Qt.Key_Backtab:
            return '\x1b[Z'
        # Escape
        if key == Qt.Key_Escape:
            return '\x1b'
        return None

    def inputMethodEvent(self, event):
        """处理 IME 输入法（中文等）：只发 commitString，忽略预编辑串。

        预编辑串是输入法候选阶段的临时文本，发给远端会出现"拼音上屏"；
        accept() 阻止基类再把同一段文本插进只读文档。
        """
        if self._input_enabled:
            commit = event.commitString()
            if commit:
                self.key_input.emit(commit)
            event.accept()
        else:
            super().inputMethodEvent(event)

    def mousePressEvent(self, event):
        """点击终端区域时立即获取键盘焦点；远端开了鼠标上报则把事件发过去。

        先 setFocus 是有意的：鼠标上报会 return，若焦点没拿到，用户接着
        敲键盘就没有任何反应，看起来像终端卡死。
        """
        self.setFocus()
        if self._reporting_mouse(event.modifiers()):
            button = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                event.button(), 0)
            self._send_mouse('M', button, event.position())
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        """松开按键也上报（kind='m'），否则远端拖选/绘图会一直停在按下状态。"""
        if self._reporting_mouse(event.modifiers()):
            button = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                event.button(), 0)
            self._send_mouse('m', button, event.position())
            return
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        """拖动/悬停上报：?1002 只在按住时上报，?1003 连悬停也上报"""
        mode = self._screen.mouse_mode
        if self._input_enabled and self._screen.mouse_mode and not (
                event.modifiers() & Qt.ShiftModifier):
            pressed = event.buttons()
            if mode == 1003 or pressed:
                button = 35 if not pressed else 32 + {
                    Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                        pressed & (Qt.LeftButton | Qt.MiddleButton | Qt.RightButton), 0)
                self._send_mouse('M', button, event.position())
                return
        super().mouseMoveEvent(event)

    def wheelEvent(self, event):
        """滚轮上报：上滚按钮码 64、下滚 65；未上报时交回基类做本地滚动。"""
        if self._reporting_mouse(event.modifiers()):
            code = 64 if event.angleDelta().y() > 0 else 65
            self._send_mouse('M', code, event.position())
            return
        super().wheelEvent(event)

    def focusInEvent(self, event):
        """焦点进入时按 ?1004 上报 CSI I，供 vim 等判断窗口切换。"""
        if self._input_enabled and self._screen.focus_events:
            self.key_input.emit('\x1b[I')
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        """焦点离开时上报 CSI O；与 focusIn 成对，缺一个会让应用状态错乱。"""
        if self._input_enabled and self._screen.focus_events:
            self.key_input.emit('\x1b[O')
        super().focusOutEvent(event)

    def _reporting_mouse(self, modifiers) -> bool:
        """是否把鼠标事件发给远端（按住 Shift 时留给本地选择/右键菜单）"""
        return bool(self._input_enabled and self._screen.mouse_mode
                    and not (modifiers & Qt.ShiftModifier))

    def _mouse_cell(self, pos):
        """控件坐标 → 终端 (列, 行)，1 基（SGR 鼠标协议要求）。

        结果夹到屏幕范围内：点在滚动条/边距上会算出越界行列，
        不夹会让远端收到非法坐标（部分 shell 会直接断开）。
        """
        char_w, _ = self._metrics()
        line_h = self._line_height()
        margin = self.document().documentMargin()
        col = int(max(0.0, pos.x() - margin) / char_w) + 1
        row = int(max(0.0, pos.y() - margin) / line_h) + 1
        return min(col, self._screen.cols), min(row, self._screen.rows)

    def _send_mouse(self, kind: str, button: int, pos):
        """按 ?1006(SGR) 或传统 X10 编码上报一次鼠标事件。

        X10 只支持 223 列/行且用单字节 +32 编码，超出必须夹住，
        否则 chr() 会产出非 ASCII 字符把转义序列冲坏。
        """
        col, row = self._mouse_cell(pos)
        if self._screen.mouse_sgr:
            self.key_input.emit(f'\x1b[<{button};{col};{row}{kind}')
        else:
            self.key_input.emit('\x1b[M' + chr(32 + button) +
                                chr(32 + min(col, 223)) + chr(32 + min(row, 223)))

    def contextMenuEvent(self, event):
        """右键菜单：复制 / 粘贴（预构建缓存，避免每次右键重建）"""
        if self._reporting_mouse(event.modifiers()):
            return  # 远端应用在用鼠标（vim 等），右键留给远端；本地菜单用 Shift+右键
        if not hasattr(self, '_ctx_menu'):
            self._ctx_menu = QMenu(self)
            self._act_copy = QAction("复制", self._ctx_menu)
            self._act_copy.triggered.connect(self.copy)
            self._ctx_menu.addAction(self._act_copy)
            self._act_paste = QAction("粘贴", self._ctx_menu)
            self._act_paste.triggered.connect(self._paste_from_clipboard)
            self._ctx_menu.addAction(self._act_paste)
        self._act_copy.setEnabled(self.textCursor().hasSelection())
        self._act_paste.setEnabled(bool(QApplication.clipboard().text()))
        self._ctx_menu.exec(event.globalPos())

    def _paste_from_clipboard(self):
        """将剪贴板文本粘贴（发送）到远端 shell。

        换行统一成 \\r：终端里 Enter 就是 CR，发 \\n 时 bash 只当普通字符。
        """
        text = QApplication.clipboard().text()
        if not text:
            return
        # 将换行符统一为 \r（终端粘贴惯例）
        text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r')
        if self._screen.bracketed_paste:
            # ?2004h：vim 等靠它区分"粘贴"与"手打"，否则多行粘贴会逐行自动缩进
            text = '\x1b[200~' + text + '\x1b[201~'
        self.key_input.emit(text)

    # ─── 拖放（P1-5：拖本地文件进终端 = 以括号粘贴规则发送路径） ────────────

    def dragEnterEvent(self, event):
        """拖入本地文件：接受并提示可放置（只拦 urls，纯文本拖放留给基类）"""
        if self._input_enabled and event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        """放置本地文件：路径作为参数发送到远端 shell（不自动回车，用户可见回显后自行执行）"""
        if self._input_enabled and event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls()]
            paths = [p for p in paths if p]
            if paths:
                self._send_paths_to_remote(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _send_paths_to_remote(self, paths):
        """本地路径拼接为命令参数发送（含空白/引号的路径加单引号，bash 语义）

        与 _paste_from_clipboard 相同的括号粘贴规则（?2004h 时包 200~/201~），
        只复用不重写；不追加回车——误拖不会执行任何命令。
        """
        parts = []
        for p in paths:
            if any(c in p for c in " \t'\""):
                p = "'" + p.replace("'", "'\\''") + "'"
            parts.append(p)
        text = ' '.join(parts)
        if self._screen.bracketed_paste:
            text = '\x1b[200~' + text + '\x1b[201~'
        self.key_input.emit(text)

    def focusNextPrevChild(self, next_: bool) -> bool:
        """禁止 Tab/Shift+Tab 触发焦点导航，确保 Tab 作为普通按键处理"""
        return False

    # ─── 渲染 ─────────────────────────────────────────────────────────────

    def _schedule_render(self):
        """调度渲染：16ms 内的多次 write_output 合并为一帧。

        定时器已在跑就不再重启：重启会让持续输出永远顺延、迟迟不画。
        """
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _invalidate_render(self):
        """硬失效（清屏/改网格尺寸）：下一帧按整表全量重建。"""
        self._rendered_revision = -1
        self._rendered_structure = -1
        self._rendered_cursor_row = None
        self._cursor_dirty = True

    def _render(self):
        """把屏幕模型同步到 QTextDocument：硬结构变则全量 setHtml，否则只改脏块。

        每个终端行对应一个独立 QTextBlock（<pre> 内用 \\n 分隔而不是 <br>）：
        既让 Qt 能按块缓存文本排版，也让增量帧只 insertText 改动行，不必每帧解析
        几万字的 HTML。选区由本函数按顶部删除字符数显式平移恢复（重写行内 Qt 会折叠
        旧选区，必须显式恢复），且恢复选区放在恢复滚动位置之前，避免抢滚动位置。
        备用屏幕固定滚动条策略防全屏应用漂移。
        """
        screen = self._screen
        # OSC 7 只影响状态条不影响网格，放最前确保不被缓存比较短路
        if screen.cwd != self._last_cwd:
            self._last_cwd = screen.cwd
            self.cwd_changed.emit(screen.cwd)

        if (screen.revision == self._rendered_revision
                and screen.structure_revision == self._rendered_structure
                and not self._cursor_dirty):
            return

        alt = screen.alt_screen
        want_policy = Qt.ScrollBarAlwaysOff if alt else Qt.ScrollBarAsNeeded
        if self.verticalScrollBarPolicy() != want_policy:
            self.setVerticalScrollBarPolicy(want_policy)

        scrollbar = self.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 10
        scroll_value = scrollbar.value()
        cursor_row = screen.cursor_display_row()
        total = screen.total_rows()
        doc = self.document()

        trimmed = screen.sb_trimmed
        appended = screen.sb_appended
        doc_blocks = doc.blockCount()
        structure_changed = (screen.structure_revision != self._rendered_structure
                             or doc_blocks == 0)
        if not structure_changed:
            # 校验「旧文档块数 − 顶部淘汰 + 底部追加 == 目标总行数」；对不上说明外部
            # 直接改过文档，放弃增量自愈为全量，保证任何情况下块数与行号不错位
            expected = max(0, doc_blocks - min(trimmed, doc_blocks)) + appended
            if expected != total:
                structure_changed = True
                trimmed = appended = 0

        if structure_changed:
            rows_html = [self._row_html_for(i, i == cursor_row) for i in range(total)]
            html = '<pre style="%s">%s</pre>' % (
                _PRE_STYLE, "\n".join(h or '&nbsp;' for h in rows_html))
            text_cursor = self.textCursor()
            selection = ((text_cursor.selectionStart(), text_cursor.selectionEnd())
                         if text_cursor.hasSelection() else None)
            if html != self._cached_html or doc.blockCount() != total:
                self.setHtml(html)
                self.document().setUndoRedoEnabled(False)
            self._cached_html = html
            if selection is not None:
                limit = max(1, self.document().characterCount() - 1)
                start, end = min(selection[0], limit), min(selection[1], limit)
                if end > start:
                    cursor = self.textCursor()
                    cursor.setPosition(start)
                    cursor.setPosition(end, QTextCursor.KeepAnchor)
                    self.setTextCursor(cursor)
            if alt or at_bottom:
                scrollbar.setValue(scrollbar.maximum())
            else:
                scrollbar.setValue(min(scroll_value, scrollbar.maximum()))
        else:
            removed_chars = self._trim_end_position(doc, trimmed)
            text_cursor = self.textCursor()
            selection = ((text_cursor.selectionStart(), text_cursor.selectionEnd())
                         if text_cursor.hasSelection() else None)
            self._apply_incremental(doc, trimmed, appended, total, cursor_row)
            if selection is not None:
                limit = max(1, doc.characterCount() - 1)
                start = min(max(0, selection[0] - removed_chars), limit)
                end = min(max(0, selection[1] - removed_chars), limit)
                if end > start:
                    cur = self.textCursor()
                    cur.setPosition(start)
                    cur.setPosition(end, QTextCursor.KeepAnchor)
                    self.setTextCursor(cur)
            if alt or at_bottom:
                scrollbar.setValue(scrollbar.maximum())
            elif trimmed:
                # 从文档顶部删掉旧回滚块会把视野往上顶；减去被删行高，让用户读到的行不动
                drop_px = int(round(trimmed * self._line_height()))
                scrollbar.setValue(max(0, min(scrollbar.maximum(), scroll_value - drop_px)))
            else:
                scrollbar.setValue(min(scroll_value, scrollbar.maximum()))

        screen.clear_dirty_rows()
        self._rendered_revision = screen.revision
        self._rendered_structure = screen.structure_revision
        self._rendered_cursor_row = cursor_row
        self._cursor_dirty = False

    @staticmethod
    def _trim_end_position(doc, trimmed: int) -> int:
        """删除文档前 trimmed 个块时对应的字符结束位置（与删块选区右端严格一致）。"""
        if trimmed <= 0 or doc.blockCount() == 0:
            return 0
        cut = min(trimmed, doc.blockCount())
        if cut >= doc.blockCount():
            return max(0, doc.characterCount() - 1)
        return doc.findBlockByNumber(cut).position()

    def _apply_incremental(self, doc, trimmed: int, appended: int,
                           total: int, cursor_row: int) -> None:
        """在单个 editBlock 事务里完成回滚块增删与脏行重写（一次排版、撤销已关）。

        在「回滚段 + 屏幕段」的坐标系里，一行从屏幕滚入回滚时其渲染行号不变：
        只有顶部被淘汰的旧回滚块要删（trimmed 块）、末尾新空屏行要补（appended 块），
        其余未变块内容天然就在正确位置，所以只需重写屏幕段与光标相关块即可。
        """
        screen = self._screen
        sb = screen.scrollback_rows
        block_fmt = QTextBlockFormat(doc.lastBlock().blockFormat()) if doc.blockCount() else None

        outer = QTextCursor(doc)
        outer.beginEditBlock()
        try:
            if trimmed > 0 and doc.blockCount() > 0:
                end_pos = self._trim_end_position(doc, trimmed)
                c = QTextCursor(doc)
                c.setPosition(0)
                c.setPosition(end_pos, QTextCursor.KeepAnchor)
                c.removeSelectedText()
            if appended > 0:
                c = QTextCursor(doc)
                c.movePosition(QTextCursor.End)
                for _ in range(appended):
                    c.insertBlock()
                    if block_fmt is not None:
                        c.setBlockFormat(block_fmt)

            if trimmed or appended:
                dirty = set(range(sb, total))
            else:
                dirty = {sb + r for r in screen.dirty_rows()}
            dirty.add(cursor_row)
            if self._rendered_cursor_row is not None:
                old_cursor = self._rendered_cursor_row - trimmed
                if 0 <= old_cursor < total:
                    dirty.add(old_cursor)

            nblocks = doc.blockCount()
            for idx in sorted(dirty):
                if 0 <= idx < nblocks:
                    self._write_row_block(doc.findBlockByNumber(idx), idx, cursor_row)
        finally:
            outer.endEditBlock()

    def _row_html_for(self, index: int, is_cursor_row: bool) -> str:
        """渲染指定行；只有光标所在行才把 cursor_col 传给 _row_html。"""
        cells = self._screen.row_cells(index)
        show_cursor = (is_cursor_row and self._input_enabled
                       and self._screen.cursor_visible)
        return self._row_html(cells, self._screen.cursor_col if show_cursor else -1)

    def _char_format(self, key):
        """把 run 属性键转换为 QTextCharFormat（带缓存，256 色/真彩频繁切换也不反复建）。"""
        fmt = self._fmt_cache.get(key)
        if fmt is not None:
            return fmt
        fmt = QTextCharFormat()
        if key is _CURSOR_KEY:
            fmt.setBackground(QColor(_CURSOR_BG))
            fmt.setForeground(QColor(_BG))
        else:
            fg, bg, bold, underline, reverse = key
            fg = _FG if fg == DEFAULT_FG else fg
            bg = _BG if bg == DEFAULT_BG else bg
            if reverse:
                fg, bg = bg, fg
            fmt.setForeground(QColor(fg))
            if bg != _BG:
                fmt.setBackground(QColor(bg))
            if bold:
                fmt.setFontWeight(QFont.Weight.Bold)
            if underline:
                fmt.setFontUnderline(True)
        if len(self._fmt_cache) >= 1024:
            self._fmt_cache.clear()
        self._fmt_cache[key] = fmt
        return fmt

    def _write_row_block(self, block, index: int, cursor_row: int) -> None:
        """用 QTextCursor.insertText 替换指定块的文本与字符格式（保留块格式/行高）。

        纯 insertText 不经过 HTML/CSS 解析器，也不产生 &nbsp; 转义，三个块的更新
        实测在亚毫秒级；空行补一个默认空格以撑满行高，不影响对齐。
        """
        cells = self._screen.row_cells(index)
        show_cursor = (index == cursor_row and self._input_enabled
                       and self._screen.cursor_visible)
        runs = self._row_runs(cells, self._screen.cursor_col if show_cursor else -1)

        cur = QTextCursor(block)
        start = block.position()
        cur.setPosition(start)
        cur.setPosition(start + block.length() - 1, QTextCursor.KeepAnchor)
        cur.removeSelectedText()
        if not runs:
            cur.insertText(' ', self._char_format(DEFAULT_ATTRS))
            return
        for text, key in runs:
            if text:
                cur.insertText(text, self._char_format(key))

    @staticmethod
    def _row_runs(cells, cursor_col: int = -1) -> list:
        """把一行单元格整理成 [(文本, key), ...]：HTML 与 QTextCursor 两条路径共用此单源。

        key 为 VTScreen 的 attrs 元组或 _CURSOR_KEY。宽字符的续格哨兵不产出字符，
        光标方块只包一次字形（宽字符本身两格宽，不再多补空格压到后一个字上）。
        """
        if not cells:
            return []
        end = len(cells)
        while end > 0 and cells[end - 1] == (' ', DEFAULT_ATTRS):
            end -= 1
        total = end

        runs: list = []
        buf: list = []
        run_attrs = DEFAULT_ATTRS

        def flush():
            if buf:
                runs.append((''.join(buf), run_attrs))
                buf.clear()

        i = 0
        while i < total:
            ch, attrs = cells[i]
            wide = (ch not in (' ', WIDE_SENTINEL) and i + 1 < total
                    and cells[i + 1][0] == WIDE_SENTINEL)
            if i == cursor_col:
                flush()
                runs.append((' ' if ch in (' ', WIDE_SENTINEL) else ch, _CURSOR_KEY))
                run_attrs = None      # 光标后的文本强制另起 run
                i += 2 if wide else 1
                continue
            if ch == WIDE_SENTINEL:
                i += 1
                continue
            if attrs != run_attrs:
                flush()
                run_attrs = attrs
            buf.append(ch)
            i += 2 if wide else 1
        flush()

        if cursor_col >= 0 and cursor_col >= total:
            pad = cursor_col - total
            if pad > 0:
                runs.append((' ' * pad, DEFAULT_ATTRS))
            runs.append((' ', _CURSOR_KEY))
        return runs

    @staticmethod
    def _row_html(cells, cursor_col: int = -1) -> str:
        """渲染一行 HTML（全量重建用）；内容切分与增量块渲染共用 _row_runs。"""
        runs = ANSITerminalWidget._row_runs(cells, cursor_col)
        parts = []
        for text, key in runs:
            escaped = _escape(text)
            if key is _CURSOR_KEY:
                parts.append(f'<span style="{_CURSOR_STYLE}">{escaped}</span>')
            else:
                parts.append(_wrap_span(escaped, key))
        return ''.join(parts) if parts else '&nbsp;'
