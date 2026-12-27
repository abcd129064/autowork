# -*- coding: utf-8 -*-
"""轻量级 ANSI 虚拟终端控件：终端交互手感：快捷键独占、Ctrl+F 回滚搜索、Ctrl+点击 URL、双击选词/三击选行、选中即复制/右键粘贴、字体缩放与配色切换、全屏模式。"""

import re
import time

from PySide6.QtWidgets import (QTextEdit, QApplication, QMenu, QFrame,
                               QHBoxLayout, QLineEdit, QLabel, QToolButton)
from PySide6.QtGui import (QFont, QFontMetricsF, QKeyEvent, QAction, QActionGroup,
                           QTextCursor, QTextDocument, QTextCharFormat,
                           QTextBlockFormat, QColor, QPainter, QPen,
                           QDesktopServices)
from PySide6.QtCore import Qt, Signal, QTimer, QEvent, QPoint, QRectF, QUrl

from core.vt_screen import (COLORS, DEFAULT_ATTRS, DEFAULT_BG, DEFAULT_FG,
                            VTScreen, WIDE_SENTINEL)

# 默认深色配色：深浅主题都不跟随
_BG = "#1e1e1e"
_FG = "#e5e5e5"
_CURSOR_BG = "#00ff00"
DEFAULT_PALETTE_NAME = "深色经典"

# 终端配色方案：第一套必须与原历史默认值完全一致，保证老用户升级后外观零变化。亮色经典的 16 色取自 Conduit 的 LIGHT_PALETTE
TERMINAL_PALETTES = {
    DEFAULT_PALETTE_NAME: {
        "bg": _BG, "fg": _FG, "cursor": _CURSOR_BG, "colors": list(COLORS),
    },
    "亮色经典": {
        "bg": "#fbfbfd", "fg": "#2b3240", "cursor": "#2f6feb",
        "colors": [
            "#2b3240", "#d7263d", "#2e8b57", "#b7791f",
            "#2f6feb", "#8a4fff", "#0e8c9c", "#8a93a6",
            "#5c6578", "#ff5470", "#3fae6e", "#d4941b",
            "#4f8bff", "#a47cff", "#17a9bd", "#2b3240",
        ],
    },
    "Solarized Dark": {
        "bg": "#002b36", "fg": "#839496", "cursor": "#93a1a1",
        "colors": [
            "#002b36", "#dc322f", "#859900", "#b58900",
            "#268bd2", "#d33682", "#2aa198", "#eee8d5",
            "#073642", "#cb4b16", "#586e75", "#657b83",
            "#839496", "#6c71c4", "#93a1a1", "#fdf6e3",
        ],
    },
    "Solarized Light": {
        "bg": "#fdf6e3", "fg": "#657b83", "cursor": "#586e75",
        "colors": [
            "#eee8d5", "#dc322f", "#859900", "#b58900",
            "#268bd2", "#d33682", "#2aa198", "#073642",
            "#fdf6e3", "#cb4b16", "#93a1a1", "#839496",
            "#657b83", "#6c71c4", "#586e75", "#002b36",
        ],
    },
}

# 终端字体默认新宋体：ASCII 恰为 CJK 半宽，宽字符占两格正好画满
# Consolas 的 CJK 回退字形宽≈1.82×ASCII，两格画不满；因此可选 Consolas 作备选，默认仍是新宋体，保证 vim/htop 边框对齐不漂移
_FONT_FAMILIES = ["NSimSun", "SimSun", "Courier New", "monospace"]
OPTIONAL_FONT_FAMILIES = ["NSimSun", "Consolas", "Cascadia Mono", "Courier New"]
_FONT_PT = 10
MIN_FONT_PT = 6
MAX_FONT_PT = 32
_FONT_CSS = ",".join(f"'{f}'" if " " in f else f for f in _FONT_FAMILIES)
_PRE_STYLE = (f"margin:0; font-family:{_FONT_CSS}; "
              f"font-size:{_FONT_PT}pt; line-height:1.3;")
# 必须与 _pre_style() 里的 line-height 一致；只改一处会让网格行数与显示行数错位
_LINE_HEIGHT = 1.3
_DEFAULT_COLS = 120
_DEFAULT_ROWS = 40
_MIN_COLS, _MIN_ROWS = 20, 4

# 光标闪烁半周期：对齐 Conduit / xterm 常用的 530ms
_BLINK_MS = 530
# 双击选词额外视为词内字符：IP:端口、路径、user@host、~/.bashrc 都能一次选中
_WORD_EXTRA = "_-./~:@"
# Ctrl+F 搜索命中配色
_SEARCH_CUR_BG = "#f7d700"
_SEARCH_CUR_FG = "#000000"
_SEARCH_OTHER_BG = "#6b5b00"
_SEARCH_OTHER_FG = "#ffe98a"
# ExtraSelection 只铺视口附近的命中：即使搜 "a" 命中上万次也不会拖慢 Qt 排版
_SEARCH_MAX_HIGHLIGHTS = 200
# URL 匹配排除空白/引号/尖括号，尾部标点单独剔除
_URL_RE = re.compile(r"https?://[^\s'\"<>]+")
_URL_TRAIL = ".,;:!?。，；：！？"
# 搜索节流间隔
_SEARCH_THROTTLE_MS = 180


def _utf16_len(text: str) -> int:
    """Python 字符串在 QTextCursor 坐标系里占的长度。"""
    return len(text.encode("utf-16-le")) // 2


def _escape(text: str) -> str:
    """HTML 转义 + 空格转 &nbsp;。<pre> 会折叠连续空格，而终端恰恰靠空格对齐；不转 &nbsp; 时表格线与缩进会整体塌掉，nano/vim 的界面直接看不出结构。复制时由 copy() 还原。"""
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace(" ", "&nbsp;")


class ANSITerminalWidget(QTextEdit):
    """支持 ANSI 序列解析 + 键盘直接输入 + Xshell 式交互手感的终端控件。"""

    # 用户键盘输入通过此信号发射
    key_input = Signal(str)
    # 网格尺寸变化 → 上层应同步远端 PTY
    grid_resized = Signal(int, int)
    # 远端工作目录变化→ 状态条显示 / "在 SFTP 中打开此目录"
    cwd_changed = Signal(str)
    # F11、全屏态 Esc 或右键「全屏显示」触发 → 由外层决定窗口/面板沉浸方式
    fullscreen_requested = Signal()
    # 用户通过缩放快捷键或右键菜单修改字体后发出供面板持久化
    font_prefs_changed = Signal(str, int)
    # 用户通过右键菜单切换配色后发出
    palette_changed = Signal(str)
    # 选中即复制 / 右键粘贴 / 光标闪烁开关变化 → dict 供面板持久化
    term_prefs_changed = Signal(dict)
    # 右键菜单即将弹出前发出，供外层面板追加会话级动作
    context_menu_populate = Signal(object)

    def __init__(self, parent=None):
        """构造屏幕模型、渲染定时器、Overlay 光标与搜索条；此阶段不连接远端。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().__init__(parent)
        self.setReadOnly(True)
        # 原生 caret 宽度设为 0：光标完全由我们的 Overlay 绘制，避免双光标同框
        self.setCursorWidth(0)

        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        self._font_families = list(_FONT_FAMILIES)
        self._font_family_custom = ""
        self._font_pt = _FONT_PT
        self.setFont(self._build_font())

        # 先把账号凭据和运行字段收进实例字段，后面的方法直接读这些成员
        self._palette_name = DEFAULT_PALETTE_NAME
        self._bg = TERMINAL_PALETTES[DEFAULT_PALETTE_NAME]["bg"]
        self._fg = TERMINAL_PALETTES[DEFAULT_PALETTE_NAME]["fg"]
        self._cursor_color = TERMINAL_PALETTES[DEFAULT_PALETTE_NAME]["cursor"]
        self.setStyleSheet(
            f"QTextEdit {{ background-color: {self._bg}; border: none; }}"
        )
        self.setLineWrapMode(QTextEdit.NoWrap)
        # 网格列数按控件宽度算出，理论上永不横向溢出；关掉横向滚动条更省心
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.StrongFocus)
        # 终端内容不需要 Qt 撤销栈：增量块编辑若开启撤销会把每帧文本副本无限攒进内存
        self.document().setUndoRedoEnabled(False)
        self._apply_selection_style()

        # 屏幕模型
        self._screen = VTScreen(cols=_DEFAULT_COLS, rows=_DEFAULT_ROWS)
        self._input_enabled = False
        # 是否已经真正显示过
        self._ever_shown = False
        # 实测行高与字宽缓存
        self._line_px = None
        self._char_w_px = None
        self._line_sig = None
        self.setMouseTracking(True)

        self._in_render = False
        self._grid_sync_pending = False
        # 渲染合并定时器：8ms 兼顾敲键回显跟手与高频输出合并；固定 16ms 会让单次敲键回显平均多等约 8ms
        self._render_timer = QTimer(self)
        self._render_timer.setInterval(8)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render)

        # 增量渲染状态：结构版本号管全量重建，普通帧只改脏行所在的 QTextBlock
        self._rendered_revision = -1
        self._rendered_structure = -1
        self._rendered_cursor_row = None
        self._cursor_dirty = False
        self._cached_html = ""
        self._fmt_cache = {}
        self._last_cwd = ""

        # Overlay 光标状态
        self._blink_enabled = True
        self._cursor_phase = True
        self._last_cursor_rect = None
        self._blink_timer = QTimer(self)
        self._blink_timer.setInterval(_BLINK_MS)
        self._blink_timer.timeout.connect(self._on_blink_tick)

        # 选中即复制 / 右键粘贴默认关闭
        self.copy_on_select = False
        self.right_click_paste = False
        self._fullscreen_active = False
        self._last_dbl_mono = 0.0
        self._last_dbl_pos = None
        self._triple_active = False

        # Ctrl+F 终端内搜索
        self._search_text = ""
        self._search_case = False
        self._search_matches = []      # [(block_number, start_u16, end_u16), ...]
        self._search_index = -1
        self._search_re = None
        self._search_bar = None
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(_SEARCH_THROTTLE_MS)
        self._search_timer.timeout.connect(self._on_search_tick)
        self._build_search_bar()
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_for_overlay)

        # 首帧按当前控件尺寸对齐网格
        self._sync_grid()

    # 字体 / 配色 / 缩放

    def _build_font(self) -> QFont:
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        font = QFont(self._font_families[0], self._font_pt)
        font.setFamilies(self._font_families)
        font.setPointSize(self._font_pt)
        # 固定间距并关字距调整：终端严格按格定位，kerning 会让字符累积偏移
        font.setFixedPitch(True)
        font.setKerning(False)
        font.setStyleHint(QFont.StyleHint.Monospace)
        return font

    def _font_css(self) -> str:
        return ",".join(f"'{f}'" if " " in f else f for f in self._font_families)

    def _pre_style(self) -> str:
        """当前字号/字体对应的 <pre> 内联样式。"""
        return (f"margin:0; font-family:{self._font_css()}; "
                f"font-size:{self._font_pt}pt; line-height:{_LINE_HEIGHT};")

    def _apply_selection_style(self):
        """深色配色用蓝灰选区，浅色配色用淡蓝选区，保证选中文字可读。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        light_bg = QColor(self._bg).lightness() >= 128
        bg = "#cfe0ff" if light_bg else "#3b4a6b"
        fg = "#1f2533" if light_bg else "#ffffff"
        self.setStyleSheet(
            f"QTextEdit {{ background-color: {self._bg}; color: {self._fg};"
            f" border: none; selection-background-color: {bg};"
            f" selection-color: {fg}; }}"
        )

    def set_font_config(self, family: str = "", pt=None, *, emit: bool = False):
        """设置字体族与字号。"""
        # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
        pt_val = self._font_pt if pt is None else max(
            MIN_FONT_PT, min(MAX_FONT_PT, int(pt)))
        family = str(family or "").strip()
        families = ([family] + [f for f in _FONT_FAMILIES if f != family]
                    if family else list(_FONT_FAMILIES))
        changed = (pt_val != self._font_pt
                   or tuple(families) != tuple(self._font_families))
        self._font_family_custom = family
        self._font_pt = pt_val
        self._font_families = families
        if changed:
            # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
            self.setFont(self._build_font())
            self._line_px = None
            self._line_sig = None
            self._fmt_cache.clear()
            # 全量按新 _pre_style() 重建：旧块里 HTML 写入的 font-size 不会自动随缩放改变
            self._invalidate_render()
            self.sync_grid(force=True)
            self._render()
        if emit:
            self.font_prefs_changed.emit(self._font_family_custom, self._font_pt)

    def font_config(self):
        """返回 (family 或空串表示默认, point_size)。"""
        return self._font_family_custom, self._font_pt

    def zoom_in(self):
        """放大一档字体，返回是否真的改变。"""
        if self._font_pt >= MAX_FONT_PT:
            return False
        self.set_font_config(self._font_family_custom, self._font_pt + 1, emit=True)
        return True

    def zoom_out(self):
        """缩小一档字体，返回是否真的改变。"""
        if self._font_pt <= MIN_FONT_PT:
            return False
        self.set_font_config(self._font_family_custom, self._font_pt - 1, emit=True)
        return True

    def zoom_reset(self):
        """恢复默认字号 10pt。"""
        if self._font_pt == _FONT_PT:
            return False
        self.set_font_config(self._font_family_custom, _FONT_PT, emit=True)
        return True

    def set_blink_enabled(self, enabled: bool):
        """开关光标闪烁。"""
        # 先把运行字段和状态标记收进实例字段，后面的方法直接读这些成员
        self._blink_enabled = bool(enabled)
        self._cursor_phase = True
        self._update_blink_timer()
        self._update_cursor_overlay()

    def set_fullscreen_state(self, active: bool):
        """同步外层全屏状态：全屏态下按 Esc 触发 fullscreen_requested 退出。"""
        self._fullscreen_active = bool(active)

    @property
    def palette_name(self) -> str:
        return self._palette_name

    def set_palette(self, name: str, *, emit: bool = False):
        """切换终端配色方案，立即重绘当前屏与回滚。"""
        spec = TERMINAL_PALETTES.get(name)
        if spec is None:
            return
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        self._palette_name = name
        self._bg = spec["bg"]
        self._fg = spec["fg"]
        self._cursor_color = spec["cursor"]
        self._apply_selection_style()
        self._screen.set_palette(spec["colors"])
        self._fmt_cache.clear()
        self._style_search_bar()
        self._invalidate_render()
        self._render()
        if emit:
            self.palette_changed.emit(name)

    # 公开接口

    @property
    def cwd(self):
        """远端 shell 最近上报的工作目录；未上报过为空串。"""
        return self._screen.cwd

    def set_input_enabled(self, enabled: bool):
        """设置是否允许键盘输入；光标显示随之即时刷新。"""
        enabled = bool(enabled)
        if self._input_enabled != enabled:
            # 先把运行字段和状态标记收进实例字段，后面的方法直接读这些成员
            self._input_enabled = enabled
            self._cursor_phase = True
            self._cursor_dirty = True
            self._update_blink_timer()
            self._update_cursor_overlay()
            self._schedule_render()

    def write_output(self, data: str):
        """写入终端数据。解析是同步的，渲染才合并：PTY 一次 read 可能带回几十条序列，每条都 setHtml 会把 UI 拖死，因此只在定时器空闲时启动一次短窗口合并。"""
        if not data:
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._screen.feed(data)
        self._schedule_render()
        if self._search_bar is not None and self._search_bar.isVisible() and self._search_text:
            self._kick_search_timer()

    def clear_terminal(self):
        """清屏并清空回滚；清完立即重绘，避免残留上一屏缓存与旧搜索高亮。"""
        # 先把业务方法调用准备好，再接着处理实例字段赋值，几步连着做完
        self._screen.clear()
        self._search_matches = []
        self._search_index = -1
        self._update_search_count_label()
        self.setExtraSelections([])
        self._invalidate_render()
        self._render()

    def grid_size(self):
        """当前网格 (cols, rows)——上层用它设置远端 PTY 尺寸。"""
        return self._screen.cols, self._screen.rows

    def set_grid_size(self, cols: int, rows: int):
        """显式设置网格尺寸。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        cols = max(_MIN_COLS, int(cols))
        rows = max(_MIN_ROWS, int(rows))
        if (cols, rows) == (self._screen.cols, self._screen.rows):
            return
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._screen.resize(cols, rows)
        self._invalidate_render()
        self.grid_resized.emit(cols, rows)
        self._schedule_render()

    def screen_text(self, strip: bool = True):
        """把当前屏幕导出为纯文本，调试/冒烟断言用。"""
        return [self._screen.row_text(i, strip) for i in range(self._screen.total_rows())]

    @property
    def alt_screen(self):
        """是否处于备用屏幕。"""
        return self._screen.alt_screen

    def sync_grid(self, force: bool = False):
        """按当前控件尺寸对齐网格。"""
        del force
        self.set_grid_size(*self._grid_for_size())

    # 网格同步

    def _metrics(self):
        """(字符宽, 行高)，单位与控件逻辑像素一致。"""
        # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
        self._line_height()
        fm = QFontMetricsF(self.font())
        return self._char_w_px, max(1.0, fm.lineSpacing() * _LINE_HEIGHT)

    def _measure_line_height(self) -> float:
        """用真实 QTextDocument 量 <pre> 的一行像素高。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        doc = QTextDocument()
        doc.setDocumentMargin(self.document().documentMargin())
        doc.setDefaultFont(self.font())
        doc.setHtml('<pre style="%s">%s</pre>' % (self._pre_style(), "<br>".join(["M"] * 4)))
        margin = self.document().documentMargin() * 2
        return max(1.0, (doc.size().height() - margin) / 4.0)

    def _line_height(self) -> float:
        """返回实测行高，并按字体/字号/缩放签名缓存。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        fm = QFontMetricsF(self.font())
        sig = (tuple(self.font().families()), self._font_pt,
               round(fm.height(), 2), round(self.devicePixelRatioF(), 3))
        if self._line_px is None or self._line_sig != sig:
            # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
            self._line_px = self._measure_line_height()
            self._char_w_px = max(1.0, fm.horizontalAdvance("M"))
            self._line_sig = sig
        return self._line_px

    def _grid_for_size(self):
        """按控件尺寸换算网格：列数按字宽、行数按实测行高。用控件自身尺寸而不是 ``viewport()``：没显示过的控件 viewport 还没被布局过，会一直停在 Qt 默认的 640x480，导致开 PTY 尺寸错误。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        char_w, _ = self._metrics()
        line_h = self._line_height()
        width = self.size().width()
        height = self.size().height()
        # 切全屏/分栏折叠等过渡帧会给出几十像素的瞬态尺寸：若按它收窄到 _MIN_COLS，远端全屏程序与 bash 提示符会被迫按 20 列重排且恢复宽度后无法回流
        if width < 120 or height < 80:
            return self._screen.cols, self._screen.rows
        scrollbar = self.verticalScrollBar()
        if scrollbar.isVisible():
            width -= scrollbar.sizeHint().width()
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        margin = self.document().documentMargin() * 2 + 4
        cols = max(_MIN_COLS, int((width - margin) / char_w))
        rows = max(_MIN_ROWS, int((height - margin) / line_h))
        return cols, rows

    def _sync_grid(self):
        self.sync_grid(force=False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # endEditBlock 同步结算布局时也会触发 resizeEvent：渲染事务进行中不能改模型尺寸，否则会改掉本帧正在写的行号并污染 structure_revision，记下来渲染完再对齐
        if self._in_render:
            self._grid_sync_pending = True
        else:
            self._sync_grid()
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._place_search_bar()
        self._update_cursor_overlay()

    def showEvent(self, event):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().showEvent(event)
        self._ever_shown = True
        self._sync_grid()
        self._update_blink_timer()
        self._update_cursor_overlay()

    def hideEvent(self, event):
        # 先把生命周期状态准备好，再接着处理业务方法调用，几步连着做完
        self._blink_timer.stop()
        super().hideEvent(event)

    # 快捷键独占

    def event(self, event):
        """在 Qt 快捷键匹配前拦截终端按键：原理：Qt 分发按键前会先给焦点控件发 ShortcutOverride，若控件 accept，QShortcutMap 便不再匹配全局/窗口快捷键，按键直达 keyPressEvent。"""
        etype = event.type()
        if etype == QEvent.Type.ShortcutOverride:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            key = event.key()
            mods = event.modifiers()
            if mods & Qt.ControlModifier and key in (Qt.Key_Tab, Qt.Key_Backtab):
                return super().event(event)
            if mods & Qt.AltModifier and key == Qt.Key_F4:
                return super().event(event)
            # 纯 Alt+无文本组合留给窗口菜单
            if (mods & Qt.AltModifier and not (mods & Qt.ControlModifier)
                    and not event.text()
                    and key not in self._CURSOR_FINAL and key not in self._TILDE_KEYS
                    and key not in (Qt.Key_Backspace, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)):
                return super().event(event)
            event.accept()
            return True
        if etype == QEvent.Type.Wheel and (event.modifiers() & Qt.ControlModifier):
            if event.angleDelta().y() > 0:
                self.zoom_in()
            elif event.angleDelta().y() < 0:
                self.zoom_out()
            event.accept()
            return True
        return super().event(event)

    # 键盘输入处理

    def _scroll_local_pages(self, direction: int):
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        sb = self.verticalScrollBar()
        page = max(1, self.viewport().height() - int(self._line_height()))
        sb.setValue(sb.value() + direction * page)

    def scroll_to_bottom(self):
        # 连续完成中间变量计算以及控件状态，每一步都在为下一句做铺垫
        sb = self.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _send_input(self, data: str):
        """统一上行出口：发信号 + 回到底部 + 光标立即亮起并重置闪烁相位。"""
        # 把业务方法调用和结果通知放在一起做，处理完的结果直接给后面用
        self.key_input.emit(data)
        self.scroll_to_bottom()
        self._cursor_phase = True
        self._update_cursor_overlay()

    def keyPressEvent(self, event: QKeyEvent):
        """捕获所有按键，转换为终端字节序列发射到远端 shell。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        key = event.key()
        modifiers = event.modifiers()
        ctrl = bool(modifiers & Qt.ControlModifier)
        alt = bool(modifiers & Qt.AltModifier)
        shift = bool(modifiers & Qt.ShiftModifier)

        # 本地功能快捷键
        if key == Qt.Key_F11 and not (ctrl or alt or shift):
            # 这一段连着处理结果通知和业务方法调用，前后顺序接起来看更清楚
            self.fullscreen_requested.emit()
            event.accept()
            return
        if key == Qt.Key_Escape and not (ctrl or alt or shift):
            if self._fullscreen_active:
                # 把结果通知和业务方法调用放在一起做，处理完的结果直接给后面用
                self.fullscreen_requested.emit()
                event.accept()
                return
            if self._search_bar is not None and self._search_bar.isVisible():
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                self.close_search()
                event.accept()
                return
        if ctrl and not alt and key == Qt.Key_F:
            if shift:
                # Ctrl+Shift+F 也打开搜索
                self.open_search()
                event.accept()
                return
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self.open_search()
            event.accept()
            return
        if ctrl and not alt and key in (Qt.Key_Equal, Qt.Key_Plus):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self.zoom_in()
            event.accept()
            return
        if ctrl and not alt and key == Qt.Key_Minus:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self.zoom_out()
            event.accept()
            return
        if ctrl and not alt and not shift and key == Qt.Key_0:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self.zoom_reset()
            event.accept()
            return
        if (ctrl and shift and key == Qt.Key_C) or (ctrl and not alt and key == Qt.Key_Insert):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self.copy()
            event.accept()
            return
        if ctrl and shift and key == Qt.Key_V:
            if self._input_enabled:
                self._paste_from_clipboard()
            event.accept()
            return
        if ctrl and shift and key == Qt.Key_A:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self.select_all_text()
            event.accept()
            return
        if shift and not (ctrl or alt) and key in (Qt.Key_PageUp, Qt.Key_PageDown):
            if self.verticalScrollBar().maximum() > 0:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                self._scroll_local_pages(-1 if key == Qt.Key_PageUp else 1)
                event.accept()
                return

        if not self._input_enabled:
            # 未连接时不把 Ctrl+C 当复制拦截以外，其余不往远端发
            if ctrl and not shift and not alt and key == Qt.Key_C and self.textCursor().hasSelection():
                # 下面几步连续调用方法把这段流程走完，顺序有先后
                self.copy()
                event.accept()
            else:
                super().keyPressEvent(event)
            return

        # Ctrl+Tab / Ctrl+Shift+Tab 不发给远端
        if ctrl and key in (Qt.Key_Tab, Qt.Key_Backtab):
            event.ignore()
            return

        # 剪贴板快捷键
        if ctrl and not shift and not alt and key == Qt.Key_C:
            # 有选中 → 复制并清除选区；无选中 → SIGINT
            if self.textCursor().hasSelection():
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                self.copy()
                self._clear_selection_only()
            else:
                self._send_input('\x03')
            event.accept()
            return
        if ctrl and not alt and key == Qt.Key_V:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._paste_from_clipboard()
            event.accept()
            return
        if shift and key == Qt.Key_Insert:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._paste_from_clipboard()
            event.accept()
            return

        # Ctrl + Space → NUL
        if ctrl and key == Qt.Key_Space:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._send_input('\x00')
            event.accept()
            return

        # Ctrl + 字母 → 控制字符
        if ctrl and not shift and Qt.Key_A <= key <= Qt.Key_Z:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            ch = chr(key - Qt.Key_A + 1)
            self._send_input(('\x1b' + ch) if alt else ch)
            event.accept()
            return

        # 功能键 / 方向键→ 转义序列
        seq = self._special_key_seq(key, modifiers)
        if seq is not None:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self._send_input(seq)
            event.accept()
            return

        # Ctrl + 标点特殊键
        if ctrl:
            mapped = self._CTRL_PUNCT.get(key)
            if mapped is not None:
                # 这组调用配合完成一段连贯处理，结果留给后面接着用
                self._send_input(('\x1b' + mapped) if alt else mapped)
                event.accept()
                return
            # 未映射的 Ctrl 组合不要回落到 super() 把字符插进文档
            event.ignore()
            return

        # 普通可打印字符
        text = event.text()
        if text:
            if alt:
                text = '\x1b' + text
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._send_input(text)
            event.accept()
            return

        event.ignore()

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
    _CTRL_PUNCT = {
        Qt.Key_BracketLeft: '\x1b',
        Qt.Key_Backslash: '\x1c',
        Qt.Key_BracketRight: '\x1d',
        Qt.Key_AsciiCircum: '\x1e',
        Qt.Key_Underscore: '\x1f',
    }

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
        """把特殊键映射为终端转义序列。Ctrl+Tab 返回 None；Alt+Backspace 发 ``\\x1b\\x7f``；Ctrl+Backspace 保持 ``\\x17``。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        mod = self._mod_code(modifiers)
        plain = (mod == 1)
        if key in self._CURSOR_FINAL:
            final = self._CURSOR_FINAL[key]
            if not plain:
                return f'\x1b[1;{mod}{final}'
            return ('\x1bO' if self._screen.app_cursor_keys else '\x1b[') + final
        if key in self._TILDE_KEYS:
            if key == Qt.Key_F11 and plain:
                # 裸 F11 已在 keyPressEvent 顶部拦截为全屏；带修饰的 F11 才发转义序列
                return '\x1b[23~'
            return (f'\x1b[{self._TILDE_KEYS[key]}~' if plain
                    else f'\x1b[{self._TILDE_KEYS[key]};{mod}~')
        if key in self._SS3_KEYS:
            return (f'\x1bO{self._SS3_KEYS[key]}' if plain
                    else f'\x1b[1;{mod}{self._SS3_KEYS[key]}')
        if key in (Qt.Key_Return, Qt.Key_Enter):
            return '\x1b\r' if (modifiers & Qt.AltModifier) else '\r'
        if key == Qt.Key_Backspace:
            if modifiers & Qt.ControlModifier:
                return '\x17'
            if modifiers & Qt.AltModifier:
                return '\x1b\x7f'
            return '\x7f'
        if key == Qt.Key_Tab:
            if modifiers & Qt.ControlModifier:
                return None
            return '\t'
        if key == Qt.Key_Backtab:
            return '\t' if not (modifiers & Qt.ShiftModifier) else '\x1b[Z'
        if key == Qt.Key_Escape:
            return '\x1b'
        return None

    def inputMethodEvent(self, event):
        """处理 IME 输入法：只发 commitString，忽略预编辑串。"""
        if self._input_enabled:
            commit = event.commitString()
            if commit:
                self._send_input(commit)
            event.accept()
        else:
            super().inputMethodEvent(event)

    # 鼠标交互

    def mousePressEvent(self, event):
        """点击终端区域时立即获取键盘焦点；远端开了鼠标上报则把事件发过去。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self.setFocus()
        self._cursor_phase = True
        self._update_cursor_overlay()
        if self._reporting_mouse(event.modifiers()):
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            button = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                event.button(), 0)
            self._send_mouse('M', button, event.position())
            event.accept()
            return

        button = event.button()
        if button == Qt.LeftButton:
            if event.modifiers() & Qt.ControlModifier:
                url = self._url_at_pos(event.position())
                if url:
                    # 这一段按顺序调用相关方法，把数据一步步处理到位
                    self._open_url(url)
                    event.accept()
                    return
            # 三击检测：Qt 双击后紧接着的下一次 press 即第三次点击
            pos = event.position().toPoint()
            now = time.monotonic()
            if (self._last_dbl_pos is not None and now - self._last_dbl_mono < 0.45
                    and (pos - self._last_dbl_pos).manhattanLength() < 10):
                # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
                self._select_line_at(event.position())
                self._triple_active = True
                self._last_dbl_mono = 0.0
                event.accept()
                return
        elif button == Qt.MiddleButton:
            # Xshell / Conduit 中键粘贴惯例
            if self._input_enabled:
                self._paste_from_clipboard()
            event.accept()
            return
        elif button == Qt.RightButton and self.right_click_paste:
            if not (event.modifiers() & Qt.ShiftModifier):
                if self.textCursor().hasSelection():
                    # 下面几步连续调用方法把这段流程走完，顺序有先后
                    self.copy()
                    self._clear_selection_only()
                elif self._input_enabled:
                    self._paste_from_clipboard()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        """松开按键也上报；本地左键松开时按需执行「选中即复制」。"""
        if self._reporting_mouse(event.modifiers()):
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            button = {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                event.button(), 0)
            self._send_mouse('m', button, event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if event.button() == Qt.LeftButton:
            self._triple_active = False
            if self.copy_on_select and self.textCursor().hasSelection():
                self._copy_to_clipboard(self.textCursor().selectedText())

    def mouseDoubleClickEvent(self, event):
        """双击按终端词边界选中。"""
        if self._reporting_mouse(event.modifiers()):
            super().mouseDoubleClickEvent(event)
            return
        if event.button() == Qt.LeftButton:
            # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
            self._select_word_at(event.position())
            self._last_dbl_mono = time.monotonic()
            self._last_dbl_pos = event.position().toPoint()
            if self.copy_on_select and self.textCursor().hasSelection():
                self._copy_to_clipboard(self.textCursor().selectedText())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        """拖动/悬停上报；本地 Ctrl 悬停 URL 时切换手型光标提示可点击。"""
        mode = self._screen.mouse_mode
        if self._input_enabled and mode and not (event.modifiers() & Qt.ShiftModifier):
            pressed = event.buttons()
            if mode == 1003 or pressed:
                # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
                button = 35 if not pressed else 32 + {
                    Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(
                        pressed & (Qt.LeftButton | Qt.MiddleButton | Qt.RightButton), 0)
                self._send_mouse('M', button, event.position())
                return
        if not (event.buttons() & Qt.LeftButton):
            want = Qt.PointingHandCursor if (
                event.modifiers() & Qt.ControlModifier
                and self._url_at_pos(event.position())) else Qt.IBeamCursor
            if self.viewport().cursor().shape() != want:
                self.viewport().setCursor(want)
        super().mouseMoveEvent(event)

    def wheelEvent(self, event):
        """滚轮：Ctrl 缩放字体；鼠标上报转发远端；备用屏转方向键；主屏本地回滚。"""
        if event.modifiers() & Qt.ControlModifier:
            if event.angleDelta().y() > 0:
                self.zoom_in()
            elif event.angleDelta().y() < 0:
                self.zoom_out()
            event.accept()
            return
        if self._reporting_mouse(event.modifiers()):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            code = 64 if event.angleDelta().y() > 0 else 65
            self._send_mouse('M', code, event.position())
            event.accept()
            return
        # 借鉴 Conduit：less/man/vim/htop 未开鼠标上报时，滚轮转 3 次方向键
        delta = event.angleDelta().y()
        if delta and self._screen.alt_screen and self._input_enabled:
            # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
            seq = '\x1b[A' if delta > 0 else '\x1b[B'
            times = min(9, max(1, abs(int(delta)) // 120 * 3))
            self._send_input(seq * times)
            event.accept()
            return
        super().wheelEvent(event)

    def focusInEvent(self, event):
        """焦点进入时按 ?1004 上报 CSI I，并启动光标闪烁。"""
        self._cursor_phase = True
        if self._input_enabled and self._screen.focus_events:
            self.key_input.emit('\x1b[I')
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().focusInEvent(event)
        self._update_blink_timer()
        self._update_cursor_overlay()

    def focusOutEvent(self, event):
        """焦点离开时上报 CSI O；光标停止闪烁并切换为空心框。"""
        self._blink_timer.stop()
        if self._input_enabled and self._screen.focus_events:
            self.key_input.emit('\x1b[O')
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().focusOutEvent(event)
        self._update_cursor_overlay()

    def _reporting_mouse(self, modifiers) -> bool:
        """是否把鼠标事件发给远端。"""
        return bool(self._input_enabled and self._screen.mouse_mode
                    and not (modifiers & Qt.ShiftModifier))

    def _mouse_cell(self, pos):
        """控件坐标 → 终端 (列, 行)，1 基。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        char_w, _ = self._metrics()
        line_h = self._line_height()
        margin = self.document().documentMargin()
        col = int(max(0.0, pos.x() - margin) / char_w) + 1
        row = int(max(0.0, pos.y() - margin) / line_h) + 1
        return min(col, self._screen.cols), min(row, self._screen.rows)

    def _send_mouse(self, kind: str, button: int, pos):
        """按 ?1006(SGR) 或传统 X10 编码上报一次鼠标事件。"""
        col, row = self._mouse_cell(pos)
        if self._screen.mouse_sgr:
            self.key_input.emit(f'\x1b[<{button};{col};{row}{kind}')
        else:
            self.key_input.emit('\x1b[M' + chr(32 + button) +
                                chr(32 + min(col, 223)) + chr(32 + min(row, 223)))

    # 词 / 行选择、URL 定位、剪贴板

    def _block_and_index_at(self, pos):
        """位置；无效返回 (None,-1,0)。右键 QContextMenuEvent.pos() 给的是 QPoint，鼠标事件 position() 给的是 QPointF——两种都必须兼容，否则右键菜单直接抛异常。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        pt = pos if isinstance(pos, QPoint) else pos.toPoint()
        tc = self.cursorForPosition(pt)
        if tc is None:
            return None, -1, 0
        b = tc.block()
        if not b.isValid():
            return None, -1, 0
        off = max(0, min(max(0, b.length() - 1), tc.position() - b.position()))
        return b, b.blockNumber(), off

    @staticmethod
    def _u16_offsets(s: str) -> list:
        """生成 Python 字符下标 i → UTF-16 偏移的映射表。"""
        out = [0]
        total = 0
        for ch in s:
            # 先把数值累计准备好，再接着处理业务方法调用，几步连着做完
            total += _utf16_len(ch)
            out.append(total)
        return out

    @staticmethod
    def _py_index_from_u16(u16_offsets: list, off: int) -> int:
        lo, hi = 0, len(u16_offsets) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if u16_offsets[mid] <= off:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def _set_doc_selection(self, start: int, end: int):
        if end <= start:
            return
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        cur = self.textCursor()
        cur.setPosition(max(0, start))
        cur.setPosition(max(0, end), QTextCursor.KeepAnchor)
        self.setTextCursor(cur)

    def _select_word_at(self, pos):
        b, row_idx, u16_off = self._block_and_index_at(pos)
        if b is None or row_idx < 0:
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        s = b.text()
        u16 = self._u16_offsets(s)
        i = min(len(s), self._py_index_from_u16(u16, u16_off))

        def is_word(ch: str) -> bool:
            return bool(ch) and (ch.isalnum() or ch in _WORD_EXTRA)

        # 点在词边界右侧空白上时尝试向左落在词尾
        if (i >= len(s) or not is_word(s[i])) and i > 0 and is_word(s[i - 1]):
            i -= 1
        if i >= len(s) or not is_word(s[i]):
            return
        start = i
        while start > 0 and is_word(s[start - 1]):
            start -= 1
        end = i
        while end < len(s) and is_word(s[end]):
            end += 1
        self._set_doc_selection(b.position() + u16[start], b.position() + u16[end])

    def _select_line_at(self, pos):
        b, row_idx, _ = self._block_and_index_at(pos)
        if b is None or row_idx < 0:
            return
        start = b.position()
        # 三击选中整行
        end = b.position() + _utf16_len(b.text())
        self._set_doc_selection(start, end)

    @staticmethod
    def _row_text_only(cells) -> str:
        """行内非哨兵字符组成的文本。"""
        return ''.join(ch for ch, _ in cells if ch != WIDE_SENTINEL)

    def _urls_on_row(self, row_index: int) -> list:
        """返回 [(url, start_u16, end_u16), ...]start/end 为文档绝对 UTF-16 位置。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        cells = self._screen.row_cells(row_index)
        s = self._row_text_only(cells)
        if not s or 'http' not in s:
            return []
        b = self.document().findBlockByNumber(row_index)
        if not b.isValid():
            return []
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        base = b.position()
        u16 = self._u16_offsets(s)
        out = []
        for m in _URL_RE.finditer(s):
            url = m.group(0).rstrip(_URL_TRAIL)
            if not url:
                continue
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            i0 = m.start()
            i1 = i0 + len(url)
            out.append((url, base + u16[i0], base + u16[i1]))
        return out

    def _url_at_pos(self, pos) -> str | None:
        _, row_idx, u16_off = self._block_and_index_at(pos)
        if row_idx < 0:
            return None
        # 把块内偏移加上块起点才是文档绝对偏移
        b = self.document().findBlockByNumber(row_idx)
        abs_off = b.position() + u16_off if b.isValid() else -1
        for url, s0, s1 in self._urls_on_row(row_idx):
            if s0 <= abs_off <= s1:
                return url
        return None

    @staticmethod
    def _open_url(url: str):
        try:
            QDesktopServices.openUrl(QUrl(url))
        except Exception:
            pass

    def copy(self):
        """复制选中内容：还原段落分隔符为 \\n、&nbsp;为普通空格。"""
        tc = self.textCursor()
        if tc.hasSelection():
            self._copy_to_clipboard(tc.selectedText())

    def _copy_to_clipboard(self, text: str) -> bool:
        if not text:
            return False
        # 借鉴 xshell-like：Qt 选区里的 \\u2029 是块分隔符，\\xa0 来自 &nbsp;
        text = text.replace('\u2029', '\n').replace('\xa0', ' ')
        QApplication.clipboard().setText(text)
        return True

    def select_all_text(self):
        self.selectAll()

    def _clear_selection_only(self):
        """清除选区但保持当前滚动位置不动。"""
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        pos = self.textCursor().position()
        cur = QTextCursor(self.document())
        cur.setPosition(max(0, min(pos, self.document().characterCount() - 1)))
        self.setTextCursor(cur)

    def contextMenuEvent(self, event):
        """Xshell 风格右键菜单。"""
        if self._reporting_mouse(event.modifiers()):
            return
        if self.right_click_paste and not (event.modifiers() & Qt.ShiftModifier):
            return

        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        menu = QMenu(self)
        pos = event.pos()
        url = self._url_at_pos(pos)
        if url:
            # 把中间变量计算和信号回调放在一起做，处理完的结果直接给后面用
            act_open_url = menu.addAction("打开链接")
            act_open_url.triggered.connect(lambda checked=False, u=url: self._open_url(u))
            menu.addSeparator()

        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        has_sel = self.textCursor().hasSelection()
        act_copy = menu.addAction("复制")
        act_copy.setShortcut("Ctrl+Shift+C")
        act_copy.setEnabled(has_sel)
        act_copy.triggered.connect(self.copy)

        # 把中间变量计算和控件状态放在一起做，处理完的结果直接给后面用
        clip_has = bool(QApplication.clipboard().text())
        act_paste = menu.addAction("粘贴")
        act_paste.setEnabled(clip_has and self._input_enabled)
        act_paste.triggered.connect(self._paste_from_clipboard)

        # 连续完成中间变量计算以及信号回调，每一步都在为下一句做铺垫
        act_all = menu.addAction("全选")
        act_all.triggered.connect(self.select_all_text)

        # 先把中间变量计算准备好，再接着处理信号回调，几步连着做完
        act_clear = menu.addAction("清屏")
        act_clear.triggered.connect(self.clear_terminal)
        menu.addSeparator()

        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        act_find = menu.addAction("查找")
        act_find.setShortcut("Ctrl+F")
        act_find.triggered.connect(self.open_search)
        menu.addSeparator()

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        pal_menu = menu.addMenu("配色方案")
        pal_group = QActionGroup(pal_menu)
        pal_group.setExclusive(True)
        for pname in TERMINAL_PALETTES:
            # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
            pa = QAction(pname, pal_menu)
            pa.setCheckable(True)
            pa.setChecked(pname == self._palette_name)
            pa.triggered.connect(lambda checked=False, n=pname: self.set_palette(n, emit=True))
            pal_group.addAction(pa)
            pal_menu.addAction(pa)

        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        font_menu = menu.addMenu("字体")
        fam_group = QActionGroup(font_menu)
        fam_group.setExclusive(True)
        cur_fam = self._font_family_custom
        for label, fam in [("默认等宽", "")] + [(f, f) for f in OPTIONAL_FONT_FAMILIES]:
            # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
            fa = QAction(label, font_menu)
            fa.setCheckable(True)
            fa.setChecked(cur_fam.lower() == fam.lower())
            fa.triggered.connect(
                lambda checked=False, f=fam: self.set_font_config(f, emit=True))
            fam_group.addAction(fa)
            font_menu.addAction(fa)
        # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
        font_menu.addSeparator()
        act_zin = font_menu.addAction("放大")
        act_zin.setShortcut("Ctrl++")
        act_zin.triggered.connect(self.zoom_in)
        act_zout = font_menu.addAction("缩小")
        act_zout.setShortcut("Ctrl+-")
        act_zout.triggered.connect(self.zoom_out)
        act_zreset = font_menu.addAction("重置缩放")
        act_zreset.setShortcut("Ctrl+0")
        act_zreset.triggered.connect(self.zoom_reset)
        menu.addSeparator()

        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        act_copysel = menu.addAction("选中即复制")
        act_copysel.setCheckable(True)
        act_copysel.setChecked(self.copy_on_select)
        act_copysel.toggled.connect(
            lambda on: self._on_local_toggle('copy_on_select', bool(on)))

        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        act_rcpaste = menu.addAction("右键粘贴")
        act_rcpaste.setCheckable(True)
        act_rcpaste.setChecked(self.right_click_paste)
        act_rcpaste.toggled.connect(
            lambda on: self._on_local_toggle('right_click_paste', bool(on)))

        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        act_blink = menu.addAction("光标闪烁")
        act_blink.setCheckable(True)
        act_blink.setChecked(self._blink_enabled)
        act_blink.toggled.connect(
            lambda on: self._on_local_toggle('cursor_blink', bool(on)))

        # 外层会话面板扩展入口
        self.context_menu_populate.emit(menu)

        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        menu.addSeparator()
        act_full = menu.addAction("全屏显示")
        act_full.setCheckable(True)
        act_full.setChecked(self._fullscreen_active)
        act_full.triggered.connect(lambda checked=False: self.fullscreen_requested.emit())

        menu.exec(event.globalPos())

    def _on_local_toggle(self, key: str, value: bool):
        if key == 'copy_on_select':
            self.copy_on_select = value
        elif key == 'right_click_paste':
            self.right_click_paste = value
        elif key == 'cursor_blink':
            # 把传入的运行字段和状态标记保存到成员属性里，后续方法不用再问外面要
            self._blink_enabled = value
            self._cursor_phase = True
            self._update_blink_timer()
            self._update_cursor_overlay()
        self.term_prefs_changed.emit({
            'copy_on_select': self.copy_on_select,
            'right_click_paste': self.right_click_paste,
            'cursor_blink': self._blink_enabled,
        })

    def _paste_from_clipboard(self):
        """将剪贴板文本粘贴到远端 shell。"""
        if not self._input_enabled:
            return
        self.paste_text(QApplication.clipboard().text())

    def paste_text(self, text: str):
        """按终端换行与括号粘贴规则发送一段文本。"""
        if not text or not self._input_enabled:
            return
        # 换行统一成 \r：终端里 Enter 就是 CR，发 \n 时 bash 只当普通字符
        text = text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '\r')
        if self._screen.bracketed_paste:
            # ?2004h：vim 等靠它区分"粘贴"与"手打"，否则多行粘贴会逐行自动缩进
            text = '\x1b[200~' + text + '\x1b[201~'
        self._send_input(text)

    # Ctrl+F 终端内搜索

    def _build_search_bar(self):
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        bar = QFrame(self)
        bar.setObjectName("termSearchBar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(4)

        # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
        self._search_edit = QLineEdit(bar)
        self._search_edit.setPlaceholderText("查找内容")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.installEventFilter(self)
        self._search_edit.textChanged.connect(self._on_search_text_edited)
        lay.addWidget(self._search_edit, 1)

        # 把显示文案和布局和间距放在一起做，处理完的结果直接给后面用
        self._search_case_btn = QToolButton(bar)
        self._search_case_btn.setText("Aa")
        self._search_case_btn.setCheckable(True)
        self._search_case_btn.setToolTip("区分大小写")
        self._search_case_btn.setFixedWidth(30)
        self._search_case_btn.toggled.connect(self._on_search_case_toggled)
        lay.addWidget(self._search_case_btn)

        # 先把布局和间距准备好，再接着处理界面控件，几步连着做完
        self._search_count = QLabel("0/0", bar)
        self._search_count.setMinimumWidth(42)
        self._search_count.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._search_count)

        # 把显示文案和布局和间距放在一起做，处理完的结果直接给后面用
        prev_btn = QToolButton(bar)
        prev_btn.setText("↑")
        prev_btn.setToolTip("上一个 (Shift+Enter)")
        prev_btn.setFixedWidth(26)
        prev_btn.clicked.connect(self.prev_match)
        lay.addWidget(prev_btn)

        # 这一段连着处理显示文案和布局和间距，前后顺序接起来看更清楚
        next_btn = QToolButton(bar)
        next_btn.setText("↓")
        next_btn.setToolTip("下一个 (Enter)")
        next_btn.setFixedWidth(26)
        next_btn.clicked.connect(self.next_match)
        lay.addWidget(next_btn)

        # 先把显示文案准备好，再接着处理布局和间距，几步连着做完
        close_btn = QToolButton(bar)
        close_btn.setText("×")
        close_btn.setToolTip("关闭 (Esc)")
        close_btn.setFixedWidth(26)
        close_btn.clicked.connect(self.close_search)
        lay.addWidget(close_btn)

        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._search_bar = bar
        self._style_search_bar()
        bar.hide()

    def _style_search_bar(self):
        if self._search_bar is None:
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        light = QColor(self._bg).lightness() >= 128
        bg = "#f3f4f8" if light else "#2b2f3a"
        border = "#cfd4e0" if light else "#454b59"
        fg = "#1f2533" if light else "#e5e5e5"
        self._search_bar.setStyleSheet(
            f"QFrame#termSearchBar {{ background: {bg}; border: 1px solid {border};"
            f" border-radius: 4px; }}"
            f"QFrame#termSearchBar QLineEdit {{ background: {self._bg}; color: {fg};"
            f" border: 1px solid {border}; border-radius: 3px; padding: 2px 6px; }}"
            f"QFrame#termSearchBar QToolButton {{ background: transparent; color: {fg};"
            f" border: none; border-radius: 3px; padding: 2px 4px; }}"
            f"QFrame#termSearchBar QToolButton:checked {{ background: {border}; }}"
            f"QFrame#termSearchBar QToolButton:hover {{ background: {border}; }}"
            f"QFrame#termSearchBar QLabel {{ color: {fg}; }}"
        )

    def _place_search_bar(self):
        if self._search_bar is None:
            return
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        w = min(400, max(230, self.width() - 20))
        h = self._search_bar.sizeHint().height()
        self._search_bar.setGeometry(max(4, self.width() - w - 12), 8, w, h)
        self._search_bar.raise_()

    def eventFilter(self, obj, event):
        # __init__ 早期 setFont/setStyleSheet 就会触发 Qt 内部过滤回调，此时搜索框尚未创建
        se = getattr(self, "_search_edit", None)
        if se is not None and obj is se and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key_Escape:
                self.close_search()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter):
                if event.modifiers() & Qt.ShiftModifier:
                    self.prev_match()
                else:
                    self.next_match()
                return True
        return super().eventFilter(obj, event)

    def open_search(self):
        """弹出搜索条。"""
        if self._search_bar is None:
            return
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        sel = self.textCursor().selectedText().replace('\u2029', '').strip()
        self._search_bar.show()
        self._place_search_bar()
        self._search_bar.raise_()
        if sel and len(sel) <= 120 and '\n' not in sel:
            self._search_edit.setText(sel)
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._search_edit.setFocus()
        self._search_edit.selectAll()
        if self._search_text and self._search_bar.isVisible():
            self._apply_search_highlights()

    def close_search(self):
        """关闭搜索条、清空高亮并把焦点还给终端。"""
        if self._search_bar is not None:
            self._search_bar.hide()
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._search_text = ""
        self._search_matches = []
        self._search_index = -1
        self._search_re = None
        self.setExtraSelections([])
        self._update_search_count_label()
        self.setFocus()

    @property
    def search_bar_visible(self) -> bool:
        return bool(self._search_bar is not None and self._search_bar.isVisible())

    def _on_search_text_edited(self, text: str):
        self.search(text, reset_index=True)

    def _on_search_case_toggled(self, on: bool):
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        self._search_case = bool(on)
        self._search_re = None  # 清掉旧 flags 编译缓存，否则仅切大小写不会重建正则
        self._recompute_search(reset_index=True)

    def search(self, text: str, *, reset_index: bool = True) -> int:
        """搜索包含回滚在内的全部终端文本，返回命中总数并跳到首个命中。"""
        # 这一段连着处理中间变量计算和实例字段赋值，前后顺序接起来看更清楚
        text = str(text or "")
        self._search_text = text
        if self._search_edit.text() != text:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._search_edit.blockSignals(True)
            self._search_edit.setText(text)
            self._search_edit.blockSignals(False)
        self._recompute_search(reset_index=reset_index)
        return len(self._search_matches)

    def search_count(self) -> int:
        return len(self._search_matches)

    def search_index(self) -> int:
        return self._search_index

    def next_match(self):
        self._goto_match(1)

    def prev_match(self):
        self._goto_match(-1)

    def _goto_match(self, delta: int):
        """按 ``% n`` 循环回绕跳转，跳到末尾再按下一个回到开头。"""
        n = len(self._search_matches)
        if not n:
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._search_index = -1
            self._update_search_count_label()
            return
        if self._search_index < 0:
            self._search_index = 0 if delta > 0 else n - 1
        else:
            self._search_index = (self._search_index + delta) % n
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._scroll_to_match(self._search_index)
        self._update_search_count_label()
        self._apply_search_highlights()

    def _kick_search_timer(self):
        """节流刷新：已在等待就不重启，保证持续输出时搜索也会定期跟上。"""
        if not self._search_timer.isActive():
            self._search_timer.start()

    def _on_search_tick(self):
        if self._search_text and self._search_bar.isVisible():
            # 保留当前命中序号，只刷新命中列表与高亮，不打断浏览
            self._recompute_search(reset_index=False)
        elif self._search_matches:
            # 搜索条已隐藏但有残留时同步刷新
            self._recompute_search(reset_index=False)

    def _recompute_search(self, *, reset_index: bool):
        needle = self._search_text
        if not needle:
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            self._search_matches = []
            self._search_index = -1
            self._search_re = None
            self._update_search_count_label()
            self._apply_search_highlights()
            return
        if self._search_re is None or self._search_re.pattern != re.escape(needle):
            # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
            flags = 0 if self._search_case else re.IGNORECASE
            self._search_re = re.compile(re.escape(needle), flags)

        # 搜索命中位置是 QTextDocument 的 UTF-16 坐标：若合并渲染帧还没落盘，文档块数与位置仍是旧的，必须先同步渲染一次保证行号与偏移一致
        if (self._screen.revision != self._rendered_revision
                or self._screen.structure_revision != self._rendered_structure
                or self.document().blockCount() != self._screen.total_rows()):
            self._render()

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        doc = self.document()
        matches = []
        total = self._screen.total_rows()
        cap = 50000  # 硬上限防止畸形超大回滚撑爆内存
        for row in range(total):
            s = self._row_text_only(self._screen.row_cells(row))
            if not s:
                continue
            b = doc.findBlockByNumber(row)
            if not b.isValid():
                continue
            base = b.position()
            for m in self._search_re.finditer(s):
                matches.append((row, base + _utf16_len(s[:m.start()]),
                                base + _utf16_len(s[:m.end()])))
                if len(matches) >= cap:
                    break
            if len(matches) >= cap:
                break
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._search_matches = matches
        n = len(matches)
        if not n:
            self._search_index = -1
        elif reset_index or self._search_index < 0 or self._search_index >= n:
            # 从当前视口顶部附近往后找第一条命中；找不到则回绕到第 0 条
            top_block = self.cursorForPosition(self.rect().topLeft()).block().blockNumber()
            idx = 0
            for i, (r, _, _) in enumerate(matches):
                if r >= top_block:
                    idx = i
                    break
            self._search_index = idx
        self._update_search_count_label()
        if self._search_index >= 0 and (reset_index or self._search_index == 0):
            self._scroll_to_match(self._search_index)
        self._apply_search_highlights()

    def _update_search_count_label(self):
        if self._search_count is None:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        total = len(self._search_matches)
        cur = self._search_index + 1 if self._search_index >= 0 else 0
        self._search_count.setText(f"{cur}/{total}")

    def _scroll_to_match(self, match_idx: int):
        if not (0 <= match_idx < len(self._search_matches)):
            return
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        row, _, _ = self._search_matches[match_idx]
        sb = self.verticalScrollBar()
        if sb.maximum() <= 0:
            return
        line_h = self._line_height()
        # 将命中行放到视口中部
        target = int(round(row * line_h - self.viewport().height() / 2 + line_h / 2))
        sb.setValue(max(0, min(sb.maximum(), target)))

    def _apply_search_highlights(self):
        if not self._search_matches or not self._search_text:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self.setExtraSelections([])
            self.viewport().update()
            return
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        doc = self.document()
        sb = self.verticalScrollBar()
        line_h = max(1.0, self._line_height())
        # 视口可见块号范围
        first_vis = max(0, int(sb.value() / line_h) - 5)
        vis_rows = int(self.viewport().height() / line_h) + 12
        last_vis = first_vis + vis_rows

        picks = []  # (match_idx, start, end)
        # 当前命中始终优先加入
        if 0 <= self._search_index < len(self._search_matches):
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            _, s0, s1 = self._search_matches[self._search_index]
            picks.append((self._search_index, s0, s1))
        for idx, (r, s0, s1) in enumerate(self._search_matches):
            if first_vis <= r <= last_vis:
                picks.append((idx, s0, s1))
                if len(picks) >= _SEARCH_MAX_HIGHLIGHTS:
                    break
            elif r > last_vis and len(picks) > 1:
                break

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        fmt_cur = QTextCharFormat()
        fmt_cur.setBackground(QColor(_SEARCH_CUR_BG))
        fmt_cur.setForeground(QColor(_SEARCH_CUR_FG))
        fmt_other = QTextCharFormat()
        fmt_other.setBackground(QColor(_SEARCH_OTHER_BG))
        fmt_other.setForeground(QColor(_SEARCH_OTHER_FG))

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        selections = []
        seen = set()
        limit_pos = max(1, doc.characterCount() - 1)
        for idx, s0, s1 in picks:
            if s0 in seen:
                continue
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            seen.add(s0)
            s0c = min(s0, limit_pos)
            s1c = min(max(s0c, s1), limit_pos)
            cur = QTextCursor(doc)
            cur.setPosition(s0c)
            cur.setPosition(s1c, QTextCursor.KeepAnchor)
            es = QTextEdit.ExtraSelection()
            es.cursor = cur
            es.format = fmt_cur if idx == self._search_index else fmt_other
            selections.append(es)
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.setExtraSelections(selections)
        self.viewport().update()

    # 拖放拖本地文件进终端 = 以括号粘贴规则发送路径

    def dragEnterEvent(self, event):
        if self._input_enabled and event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        if self._input_enabled and event.mimeData().hasUrls():
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            paths = [u.toLocalFile() for u in event.mimeData().urls()]
            paths = [p for p in paths if p]
            if paths:
                self._send_paths_to_remote(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _send_paths_to_remote(self, paths):
        """本地路径拼接为命令参数发送。"""
        parts = []
        for p in paths:
            if any(c in p for c in " \t'\""):
                p = "'" + p.replace("'", "'\\''") + "'"
            parts.append(p)
        text = ' '.join(parts)
        if self._screen.bracketed_paste:
            text = '\x1b[200~' + text + '\x1b[201~'
        self._send_input(text)

    def focusNextPrevChild(self, next_: bool) -> bool:
        """禁止 Tab/Shift+Tab 触发焦点导航，确保 Tab 作为普通按键处理。"""
        return False

    # Overlay 光标绘制与闪烁

    def _update_blink_timer(self):
        want = (self._blink_enabled and self._input_enabled
                and self._screen.cursor_visible and self.hasFocus() and self.isVisible())
        if want and not self._blink_timer.isActive():
            self._blink_timer.start()
        elif not want and self._blink_timer.isActive():
            self._blink_timer.stop()

    def _on_blink_tick(self):
        # 构造时把状态标记存到 self 上，整个对象生命周期都能用
        self._cursor_phase = not self._cursor_phase
        self._update_cursor_overlay()

    def _on_scroll_for_overlay(self, _value: int):
        self._update_cursor_overlay()
        if self._search_text and self._search_matches:
            self._apply_search_highlights()

    def paintEvent(self, event):
        """先画 QTextDocument，再在 viewport 上叠加光标方块。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().paintEvent(event)
        self._draw_cursor_overlay()

    def _cursor_char_and_attrs(self):
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        row_disp = self._screen.cursor_display_row()
        cells = self._screen.row_cells(row_disp)
        col = max(0, min(self._screen.cols - 1, self._screen.cursor_col))
        if 0 <= col < len(cells):
            ch, attrs = cells[col]
            if ch == WIDE_SENTINEL:
                ch = ' '
            return ch, attrs, cells, col
        return ' ', DEFAULT_ATTRS, cells, col

    def _cursor_overlay_rect(self):
        """计算光标方块的 viewport 像素矩形；不该显示时返回 None。"""
        if not (self._input_enabled and self._screen.cursor_visible):
            return None
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        row_disp = self._screen.cursor_display_row()
        doc = self.document()
        b = doc.findBlockByNumber(row_disp)
        if not b.isValid():
            return None
        ch, _, cells, col = self._cursor_char_and_attrs()

        # 文档块里只写非哨兵字符，光标列对应字符数 = 光标前列内非哨兵数
        end = len(cells)
        while end > 0 and cells[end - 1] == (' ', DEFAULT_ATTRS):
            end -= 1
        char_off = 0
        for i in range(min(col, end)):
            if cells[i][0] != WIDE_SENTINEL:
                char_off += 1
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        n_chars = max(0, b.length() - 1)
        char_w = self._metrics()[0]
        line_h = self._line_height()

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        tc = QTextCursor(b)
        tc.setPosition(b.position() + min(char_off, n_chars))
        r = self.cursorRect(tc)
        # cursorRect 是 caret 矩形，Qt 的 QRect.isValid() 对宽 0 返回 False，不能用它判有效性
        if r.height() <= 0:
            return None
        x = r.left()
        # 超出非空文本末尾的光标列：按列宽外推
        if col > end:
            x += (col - end) * char_w

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        wide = (col + 1 < len(cells) and cells[col + 1][0] == WIDE_SENTINEL)
        n_cols_cell = 2 if wide else 1
        width = char_w * n_cols_cell
        # 光标落在已排版的字符上时，用下一字符位置差实测真实字形宽
        if col < end and col + 1 < len(cells) and cells[col + 1][0] != WIDE_SENTINEL:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            tc2 = QTextCursor(b)
            tc2.setPosition(b.position() + min(char_off + 1, n_chars))
            r2 = self.cursorRect(tc2)
            if r2.left() > r.left():
                width = r2.left() - r.left()

        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        height = max(1, int(round(line_h)))
        rect_x = int(round(x))
        rect_y = int(round(r.top()))
        vp_h = self.viewport().height()
        # 光标滚出视口或回看历史时不画假光标
        if rect_y + height < 0 or rect_y > vp_h:
            return None
        return QRectF(rect_x, rect_y, max(1, int(round(width))), height).toRect()

    def _draw_cursor_overlay(self):
        # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
        rect = self._cursor_overlay_rect()
        self._last_cursor_rect = rect
        if rect is None:
            return
        p = QPainter(self.viewport())
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            cc = QColor(self._cursor_color)
            if self.hasFocus() and self._blink_enabled and not self._cursor_phase:
                # 闪烁暗相位画空心框，保持位置可辨
                p.setPen(QPen(cc, 1))
                p.drawRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5))
                return
            if self.hasFocus():
                # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
                p.fillRect(rect, cc)
                ch, attrs, _, _ = self._cursor_char_and_attrs()
                if ch and ch != ' ':
                    f = QFont(self.font())
                    if attrs[2]:
                        f.setBold(True)
                    # 这一段按顺序调用相关方法，把数据一步步处理到位
                    p.setFont(f)
                    p.setPen(QColor(self._bg))
                    p.drawText(QRectF(rect), Qt.AlignCenter, ch)
            else:
                # 失焦空心光标：用户切走窗口也能一眼看到光标停在哪
                p.setPen(QPen(cc, 1))
                p.drawRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5))
        finally:
            p.end()

    def _update_cursor_overlay(self):
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        old = self._last_cursor_rect
        new = self._cursor_overlay_rect()
        self._last_cursor_rect = new
        vp = self.viewport()
        if old is not None:
            vp.update(old.adjusted(-2, -2, 2, 2))
        if new is not None:
            vp.update(new.adjusted(-2, -2, 2, 2))

    # 渲染

    def _schedule_render(self):
        """调度渲染：8ms 合并窗口内的多次 write_output 合并为一帧。"""
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _invalidate_render(self):
        """硬失效：下一帧按整表全量重建。"""
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._rendered_revision = -1
        self._rendered_structure = -1
        self._rendered_cursor_row = None
        self._cursor_dirty = True

    def _render(self):
        """把屏幕模型同步到 QTextDocument：硬结构变则全量 setHtml，否则只改脏块。"""
        screen = self._screen
        if screen.cwd != self._last_cwd:
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._last_cwd = screen.cwd
            self.cwd_changed.emit(screen.cwd)

        self._update_blink_timer()

        if (screen.revision == self._rendered_revision
                and screen.structure_revision == self._rendered_structure
                and not self._cursor_dirty):
            return

        # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
        struct_rev_at_start = screen.structure_revision
        self._in_render = True
        try:
            self._render_body(screen, struct_rev_at_start)
        finally:
            self._in_render = False
            if self._grid_sync_pending:
                # 构造时把运行字段存到 self 上，整个对象生命周期都能用
                self._grid_sync_pending = False
                self._sync_grid()

    def _render_body(self, screen, struct_rev_at_start: int):
        """_render 的实际执行体。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        alt = screen.alt_screen
        want_policy = Qt.ScrollBarAlwaysOff if alt else Qt.ScrollBarAsNeeded
        if self.verticalScrollBarPolicy() != want_policy:
            self.setVerticalScrollBarPolicy(want_policy)

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        scrollbar = self.verticalScrollBar()
        at_bottom = scrollbar.value() >= scrollbar.maximum() - 10
        scroll_value = scrollbar.value()
        cursor_row = screen.cursor_display_row()
        total = screen.total_rows()
        doc = self.document()

        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        trimmed = screen.sb_trimmed
        appended = screen.sb_appended
        doc_blocks = doc.blockCount()
        structure_changed = (screen.structure_revision != self._rendered_structure
                             or doc_blocks == 0)
        if not structure_changed:
            expected = max(0, doc_blocks - min(trimmed, doc_blocks)) + appended
            if expected != total:
                structure_changed = True
                trimmed = appended = 0

        if structure_changed:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            rows_html = [self._row_html_for(i, False) for i in range(total)]
            html = '<pre style="%s">%s</pre>' % (
                self._pre_style(), "\n".join(h or '&nbsp;' for h in rows_html))
            text_cursor = self.textCursor()
            selection = ((text_cursor.selectionStart(), text_cursor.selectionEnd())
                         if text_cursor.hasSelection() else None)
            # 全量分支必须无条件 setHtml：增量帧只改 QTextDocument 不会同步 _cached_html，若拿旧 _cached_html 比对跳过 setHtml，会把增量留下的旧字符残留在文档里
            # 硬结构变化本身就罕见，全量重建该花则花
            self.setHtml(html)
            self.document().setUndoRedoEnabled(False)
            self.setCursorWidth(0)
            self._cached_html = html
            if selection is not None:
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                limit = max(1, self.document().characterCount() - 1)
                start, end = min(selection[0], limit), min(selection[1], limit)
                if end > start:
                    # 这组调用配合完成一段连贯处理，结果留给后面接着用
                    cursor = self.textCursor()
                    cursor.setPosition(start)
                    cursor.setPosition(end, QTextCursor.KeepAnchor)
                    self.setTextCursor(cursor)
            if alt or at_bottom:
                scrollbar.setValue(scrollbar.maximum())
            else:
                scrollbar.setValue(min(scroll_value, scrollbar.maximum()))
        else:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            removed_chars = self._trim_end_position(doc, trimmed)
            text_cursor = self.textCursor()
            selection = ((text_cursor.selectionStart(), text_cursor.selectionEnd())
                         if text_cursor.hasSelection() else None)
            self._apply_incremental(doc, trimmed, appended, total, cursor_row)
            if selection is not None:
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                limit = max(1, doc.characterCount() - 1)
                start = min(max(0, selection[0] - removed_chars), limit)
                end = min(max(0, selection[1] - removed_chars), limit)
                if end > start:
                    # 下面几步连续调用方法把这段流程走完，顺序有先后
                    cur = self.textCursor()
                    cur.setPosition(start)
                    cur.setPosition(end, QTextCursor.KeepAnchor)
                    self.setTextCursor(cur)
            if alt or at_bottom:
                scrollbar.setValue(scrollbar.maximum())
            elif trimmed:
                # 先把中间变量计算准备好，再接着处理控件状态，几步连着做完
                drop_px = int(round(trimmed * self._line_height()))
                scrollbar.setValue(max(0, min(scrollbar.maximum(), scroll_value - drop_px)))
            else:
                scrollbar.setValue(min(scroll_value, scrollbar.maximum()))

        if screen.structure_revision == struct_rev_at_start:
            # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
            screen.clear_dirty_rows()
            self._rendered_revision = screen.revision
            self._rendered_structure = screen.structure_revision
        else:
            # 渲染期间有外部显式 resize：下帧强制全量对齐
            self._rendered_revision = -1
            self._rendered_structure = -1
            self._cursor_dirty = True
        # 构造时把运行字段和文件路径存到 self 上，整个对象生命周期都能用
        self._rendered_cursor_row = cursor_row
        self._cursor_dirty = False
        self._update_cursor_overlay()
        if self._search_matches and self._search_text:
            self._apply_search_highlights()

    @staticmethod
    def _trim_end_position(doc, trimmed: int) -> int:
        """删除文档前 trimmed 个块时对应的字符结束位置。"""
        if trimmed <= 0 or doc.blockCount() == 0:
            return 0
        cut = min(trimmed, doc.blockCount())
        if cut >= doc.blockCount():
            return max(0, doc.characterCount() - 1)
        return doc.findBlockByNumber(cut).position()

    def _apply_incremental(self, doc, trimmed: int, appended: int,
                           total: int, cursor_row: int) -> None:
        """在单个 editBlock 事务里完成回滚块增删与脏行重写。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        screen = self._screen
        sb = screen.scrollback_rows
        block_fmt = QTextBlockFormat(doc.lastBlock().blockFormat()) if doc.blockCount() else None

        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        outer = QTextCursor(doc)
        outer.beginEditBlock()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if trimmed > 0 and doc.blockCount() > 0:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                end_pos = self._trim_end_position(doc, trimmed)
                c = QTextCursor(doc)
                c.setPosition(0)
                c.setPosition(end_pos, QTextCursor.KeepAnchor)
                c.removeSelectedText()
            if appended > 0:
                # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
                c = QTextCursor(doc)
                c.movePosition(QTextCursor.End)
                for _ in range(appended):
                    c.insertBlock()
                    if block_fmt is not None:
                        c.setBlockFormat(block_fmt)

            if trimmed or appended:
                # 删顶部 trimmed 块并在末尾补 appended 空块后，文档前段 [0, sb-appended)恰好仍是旧回滚保留段 SB_old[T:]；[sb-appended, total) 则混有旧屏幕行、新滚入回滚行与补位空块，必须全部重写
                dirty = set(range(max(0, sb - appended), total))
            else:
                dirty = {sb + r for r in screen.dirty_rows()}
            # 纯光标移动只更新 Overlay，不必重写光标行文本；行本身脏时 dirty_rows 已包含它
            nblocks = doc.blockCount()
            for idx in sorted(dirty):
                if 0 <= idx < nblocks:
                    self._write_row_block(doc.findBlockByNumber(idx), idx, cursor_row)
        finally:
            outer.endEditBlock()

    def _row_html_for(self, index: int, is_cursor_row: bool = False) -> str:
        """渲染指定行 HTML。"""
        del is_cursor_row
        cells = self._screen.row_cells(index)
        return self._row_html(cells, -1)

    def _char_format(self, key):
        """把 run 属性键转换为 QTextCharFormat。"""
        fmt = self._fmt_cache.get(key)
        if fmt is not None:
            return fmt
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        fmt = QTextCharFormat()
        fmt.setFontPointSize(float(self._font_pt))
        fg, bg, bold, underline, reverse = key
        fg = self._fg if fg == DEFAULT_FG else fg
        bg = self._bg if bg == DEFAULT_BG else bg
        if reverse:
            fg, bg = bg, fg
        fmt.setForeground(QColor(fg))
        if bg != self._bg:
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
        """用 QTextCursor.insertText 替换指定块的文本与字符格式。"""
        del cursor_row
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        cells = self._screen.row_cells(index)
        runs = self._row_runs(cells)

        # 这组调用配合完成一段连贯处理，结果留给后面接着用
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
        """把一行单元格整理成 [(文本, attrs), ...]：HTML 与 QTextCursor 共用单源。"""
        del cursor_col
        if not cells:
            return []
        end = len(cells)
        while end > 0 and cells[end - 1] == (' ', DEFAULT_ATTRS):
            end -= 1

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        runs: list = []
        buf: list = []
        run_attrs = DEFAULT_ATTRS

        def flush():
            if buf:
                # 这一段连着处理业务方法调用和控件状态，前后顺序接起来看更清楚
                runs.append((''.join(buf), run_attrs))
                buf.clear()

        i = 0
        while i < end:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            ch, attrs = cells[i]
            wide = (ch not in (' ', WIDE_SENTINEL) and i + 1 < end
                    and cells[i + 1][0] == WIDE_SENTINEL)
            if ch == WIDE_SENTINEL:
                i += 1
                continue
            if attrs != run_attrs:
                # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
                flush()
                run_attrs = attrs
            # 这一段连着处理业务方法调用和数值累计，前后顺序接起来看更清楚
            buf.append(ch)
            i += 2 if wide else 1
        flush()
        return runs

    def _wrap_span(self, text: str, attrs) -> str:
        """把已转义文本包进带样式的 span。"""
        if attrs is None or attrs == DEFAULT_ATTRS:
            return f'<span style="color:{self._fg}">{text}</span>'
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        fg, bg, bold, underline, reverse = attrs
        fg = self._fg if fg == DEFAULT_FG else fg
        bg = self._bg if bg == DEFAULT_BG else bg
        if reverse:
            fg, bg = bg, fg
        styles = [f'color:{fg}']
        if bg != self._bg:
            styles.append(f'background-color:{bg}')
        if bold:
            styles.append('font-weight:bold')
        if underline:
            styles.append('text-decoration:underline')
        return f'<span style="{";".join(styles)}">{text}</span>'

    def _row_html(self, cells, cursor_col: int = -1) -> str:
        """渲染一行 HTML；内容切分与增量块渲染共用 _row_runs。"""
        del cursor_col
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        runs = self._row_runs(cells)
        parts = [self._wrap_span(_escape(text), key) for text, key in runs if text]
        return ''.join(parts) if parts else '&nbsp;'
