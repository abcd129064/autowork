# -*- coding: utf-8 -*-
"""SSH 面板对标 Xshell 手感增强与开源借鉴特性的离线单测。

全部离线：不访问网络、不写真实 config/ 与 database/，面板与日志目录经
monkeypatch 隔离到 tmp_path，设置读写走内存字典。

覆盖：
1. ShortcutOverride 快捷键独占（真实 QShortcut 抢键对照实验，防主窗口 Space/P/Ctrl+L 误触发）；
2. Overlay 光标（聚焦/失焦/隐藏/宽字符宽度、不污染文档文本与选区）；
3. 剪贴板与选择（NBSP/段落分隔还原、Ctrl+C 有选中复制无选中 SIGINT、双击词/三击行）；
4. Ctrl+F 搜索（回滚+屏幕、循环回绕、大小写开关、宽字符精确 UTF-16 定位、不改网格）；
5. URL 标点剔除与 Ctrl+点击、滚轮在备用屏转方向键、Ctrl+滚轮缩放字体；
6. 配色切换（默认外观不变、16 色即时重映射）与 SSHShellSession GBK 增量解码/编码；
7. 面板快捷命令（回车不双发、Shift+Enter、历史、广播隔离、关闭后不广播）；
8. 面板编码下拉/持久化/开 PTY 生效、自动重连退避/上限/关闭幂等、全屏切换与右键扩展。

注意：所有 monkeypatch 只作用于**类**或模块函数，绝不对 QObject 实例 setattr，
否则 monkeypatch 还原时 delattr 损坏 shiboken 实例字典，GC 时触发 0xc0000374。
"""
import os
import socket
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QCoreApplication
from PySide6.QtGui import QKeyEvent, QKeySequence, QMouseEvent, QShortcut, QTextCursor, QWheelEvent
from PySide6.QtWidgets import QApplication, QMenu, QVBoxLayout, QWidget

from core import app_settings
from core.ssh_session import SSHShellSession
from windows.remote_session.ansi_terminal import (
    ANSITerminalWidget, MAX_FONT_PT, MIN_FONT_PT, TERMINAL_PALETTES,
)
from windows.remote_session import ssh_terminal as st


_qapp = None


@pytest.fixture(scope="module")
def qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(["test_ssh_xshell"])
    return _qapp


def _pump(qapp, ms=30):
    end = time.monotonic() + ms / 1000.0
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.002)


def _make_shown_term(qapp, cols=80, rows=24, size=(1000, 700)):
    holder = QWidget()
    holder.resize(*size)
    lay = QVBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    w = ANSITerminalWidget()
    lay.addWidget(w)
    holder.show()
    qapp.processEvents()
    w.set_grid_size(cols, rows)
    w.set_input_enabled(True)
    w._render()
    qapp.processEvents()
    return holder, w


def _key(widget, key, mods=Qt.NoModifier, text=""):
    widget.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, mods, text))
    qapp = QApplication.instance()
    qapp.processEvents()


def _iter_blocks(doc):
    b = doc.firstBlock()
    while b.isValid():
        yield b
        b = b.next()


# ═══════════════════════════ 1. 快捷键独占 ════════════════════════════════


class TestShortcutOverride:
    def test_real_qshortcut_does_not_hijack_terminal_keys(self, qapp):
        """主窗口真实 QShortcut（Space / P / Ctrl+L / F5）在终端聚焦时不得触发，按键直达终端。

        走 QWindow 层入口（sendEvent 到 windowHandle）触发 Qt6 真实的 QWidgetWindow
        快捷键分发链路（ShortcutOverride → QShortcutMap）。对照组为普通 QWidget：
        同样 4 个按键全部触发 QShortcut；切到终端后一个都不能触发且按键进终端。
        """
        win = QWidget()
        win.resize(1000, 700)
        lay = QVBoxLayout(win)
        ctrl_w = QWidget()
        ctrl_w.setFocusPolicy(Qt.StrongFocus)
        term = ANSITerminalWidget()
        lay.addWidget(ctrl_w)
        lay.addWidget(term)
        hits = []
        scs = []
        for name, seq in (('space', 'Space'), ('p', 'P'), ('ctrl_l', 'Ctrl+L'), ('f5', 'F5')):
            sc = QShortcut(QKeySequence(seq), win)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda n=name: hits.append(n))
            scs.append(sc)

        emitted = []
        term.key_input.connect(emitted.append)
        wh = win.windowHandle
        cases = [
            (Qt.Key_Space, Qt.NoModifier, ' '),
            (Qt.Key_P, Qt.NoModifier, 'p'),
            (Qt.Key_L, Qt.ControlModifier, '\x0c'),
            (Qt.Key_F5, Qt.NoModifier, ''),
        ]
        try:
            win.show()
            qapp.processEvents()
            term.set_grid_size(80, 24)
            term.set_input_enabled(True)
            wh = win.windowHandle()
            assert wh is not None

            # 对照组：普通 QWidget 聚焦时 4 个键全部触发窗口快捷键（证明链路有效）
            ctrl_w.setFocus()
            qapp.processEvents()
            for key, mod, txt in cases:
                QCoreApplication.sendEvent(wh, QKeyEvent(QEvent.KeyPress, key, mod, txt))
            qapp.processEvents()
            assert sorted(hits) == sorted(['space', 'p', 'ctrl_l', 'f5']), \
                f"对照组未触发全部 QShortcut，测试环境快捷键链路未生效: {hits}"
            hits.clear()

            # 终端聚焦：4 个键一个也不触发窗口快捷键，全部转成终端字节
            term.setFocus()
            qapp.processEvents()
            for key, mod, txt in cases:
                QCoreApplication.sendEvent(wh, QKeyEvent(QEvent.KeyPress, key, mod, txt))
            qapp.processEvents()
            assert hits == [], f"窗口快捷键抢走了终端按键: {hits}"
            assert emitted == [' ', 'p', '\x0c', '\x1b[15~'], f"终端收到的按键不符: {emitted}"

            # Ctrl+Tab 由应用处理（不向远端发 Tab），普通 Tab 由终端独占
            emitted.clear()
            _key(term, Qt.Key_Tab, Qt.ControlModifier)
            assert emitted == [], "Ctrl+Tab 不应发给远端 shell"
            ev_tab = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_Tab, Qt.NoModifier, '\t')
            assert term.event(ev_tab) is True
        finally:
            for sc in scs:
                sc.setEnabled(False)
                sc.deleteLater()
            win.close()
            win.deleteLater()
            qapp.processEvents()

    def test_local_keys_work_even_before_connect(self, qapp):
        """未连接（输入未使能）时 Ctrl+F / 缩放 / 全屏等本地键仍可用且不往远端发。"""
        holder, w = _make_shown_term(qapp)
        w.set_input_enabled(False)
        emitted = []
        fs = []
        w.key_input.connect(emitted.append)
        w.fullscreen_requested.connect(lambda: fs.append(1))
        try:
            _key(w, Qt.Key_F, Qt.ControlModifier)
            assert w.search_bar_visible
            _key(w, Qt.Key_Escape)
            assert not w.search_bar_visible

            pt0 = w.font_config()[1]
            _key(w, Qt.Key_Equal, Qt.ControlModifier)
            assert w.font_config()[1] == pt0 + 1
            assert emitted == []

            _key(w, Qt.Key_F11)
            assert fs == [1]
            w.set_fullscreen_state(True)
            _key(w, Qt.Key_Escape)
            assert len(fs) == 2, "全屏态 Esc 应请求退出全屏而不是发给远端"
            assert emitted == []
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()


# ═══════════════════════════ 2. Overlay 光标 ═══════════════════════════════


class TestOverlayCursor:
    def test_cursor_not_in_document_and_hides_on_esc25_or_disconnect(self, qapp):
        holder, w = _make_shown_term(qapp)
        try:
            w.write_output("prompt$ ")
            w._render()
            before = w.toPlainText()
            r = w._cursor_overlay_rect()
            assert r is not None and r.width() > 2
            assert 'background-color:#00ff00' not in w.toHtml()
            # 触发实际绘制（含聚焦/失焦两个分支）不改变文档文本
            w.hasFocus() or True
            pix = w.grab()
            assert not pix.isNull()
            assert w.toPlainText() == before

            # DECTCEM 隐藏光标
            w.write_output("\x1b[?25l")
            w._render()
            assert w._cursor_overlay_rect() is None
            w.write_output("\x1b[?25h")
            w._render()
            assert w._cursor_overlay_rect() is not None

            w.set_input_enabled(False)
            assert w._cursor_overlay_rect() is None
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_cursor_rect_past_line_end_uses_column_width(self, qapp):
        """光标移到最后非空字符之后多个空格列时，矩形 X 按格宽外推且宽度为一格。"""
        holder, w = _make_shown_term(qapp)
        try:
            w.write_output("abc\x1b[10G")  # 1-based 10 → 0-based col 9
            w._render()
            r = w._cursor_overlay_rect()
            assert r is not None
            cw = w._metrics()[0]
            assert abs(r.width() - cw) <= 2
            assert r.left() > cw * 5, f"光标在第 9 列，X 不应贴在行首: {r}"
            assert "abc" in w.toPlainText()
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()


# ═══════════════════════ 3. 剪贴板、词/行选择、编码键 ═════════════════════


class TestClipboardAndSelection:
    def test_copy_normalizes_nbsp_and_newline_and_ctrl_c_semantics(self, qapp):
        holder, w = _make_shown_term(qapp)
        try:
            w.write_output("col1  col2\r\nrow2  val\r\n")
            w._render()
            cur = w.textCursor()
            cur.setPosition(0)
            cur.setPosition(len("col1  col2\r\nrow2"), QTextCursor.KeepAnchor)
            # QTextDocument 行分隔是 \n（U+000A）或段落分隔，直接按选中字符串测试 copy 规范化
            w.setTextCursor(cur)
            QApplication.clipboard().setText("seed")
            w.copy()
            clip = QApplication.clipboard().text()
            assert "\xa0" not in clip and "\u2029" not in clip, f"复制文本未还原空白/换行: {clip!r}"

            # Ctrl+C 有选中 → 复制并清除选区，不发 SIGINT；下一次 Ctrl+C → 发 SIGINT
            emitted = []
            w.key_input.connect(emitted.append)
            cur2 = w.textCursor()
            cur2.setPosition(0)
            cur2.setPosition(4, QTextCursor.KeepAnchor)
            w.setTextCursor(cur2)
            _key(w, Qt.Key_C, Qt.ControlModifier)
            assert emitted == [], f"有选中按 Ctrl+C 不应发 SIGINT: {emitted}"
            assert QApplication.clipboard().text() == "col1"
            assert not w.textCursor().hasSelection(), "复制后选区应清除以便下次发 SIGINT"
            _key(w, Qt.Key_C, Qt.ControlModifier)
            assert emitted == ['\x03']

            # Ctrl+Shift+C 无选中也不发 SIGINT
            emitted.clear()
            _key(w, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
            assert emitted == []
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_double_click_word_and_triple_click_line(self, qapp):
        holder, w = _make_shown_term(qapp)
        try:
            line = "from 192.168.1.10:22 fetch /usr/local/bin/agent.sh ok"
            w.write_output(line + "\r\n")
            w._render()
            b = w.document().findBlockByNumber(0)

            def pos_of(token, inner=2):
                idx = b.text().index(token) + inner
                tc = QTextCursor(b)
                tc.setPosition(b.position() + idx)
                r = w.cursorRect(tc)
                return QPointF(r.left() + 1, r.center().y())

            last_p = None
            for token in ("192.168.1.10:22", "/usr/local/bin/agent.sh"):
                p = pos_of(token)
                last_p = p
                ev = QMouseEvent(QEvent.MouseButtonDblClick, p, p, Qt.LeftButton,
                                 Qt.NoButton, Qt.NoModifier)
                w.mouseDoubleClickEvent(ev)
                assert w.textCursor().selectedText() == token, \
                    f"双击选词不符: {w.textCursor().selectedText()!r} != {token!r}"

            # 真实三击鼠标位置不动：双击后的下一次 press 落在原位置 → 选中整行
            press = QMouseEvent(QEvent.MouseButtonPress, last_p, last_p, Qt.LeftButton,
                                Qt.LeftButton, Qt.NoModifier)
            w.mousePressEvent(press)
            got_line = w.textCursor().selectedText().replace('\xa0', ' ')
            assert got_line == line, f"三击应选中整行纯文本: {got_line!r}"
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_xshell_special_key_encodings_and_alt_keys(self, qapp):
        holder, w = _make_shown_term(qapp)
        emitted = []
        w.key_input.connect(emitted.append)
        try:
            _key(w, Qt.Key_Space, Qt.ControlModifier)
            _key(w, Qt.Key_Backspace, Qt.AltModifier)
            _key(w, Qt.Key_Backslash, Qt.ControlModifier)
            _key(w, Qt.Key_Return, Qt.AltModifier)
            _key(w, Qt.Key_B, Qt.AltModifier, 'b')
            assert emitted == ['\x00', '\x1b\x7f', '\x1c', '\x1b\r', '\x1bb'], emitted

            # Ctrl+Tab 留给应用切标签，绝不发给远端 shell
            emitted.clear()
            _key(w, Qt.Key_Tab, Qt.ControlModifier)
            assert emitted == []
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()


# ═══════════════════════════ 4. Ctrl+F 搜索 ════════════════════════════════


class TestSearch:
    def test_search_scrollback_wrap_case_and_wide_char_offsets(self, qapp):
        holder, w = _make_shown_term(qapp, cols=80, rows=8)
        try:
            # 制造 30 行输出，让前 22 行滚进回滚缓冲（cols=80 不超宽，回滚行完整）
            for i in range(30):
                w.write_output(f"line{i:02d} Error msg 中文前后 abc\r\n")
            # 未清屏时回滚 + 屏幕合计恰好 30 条（证明搜索范围包含回滚行）
            w.open_search()
            n_all = w.search("Error")
            assert n_all == 30, f"应跨回滚与屏幕搜到 30 条: {n_all}"

            # 清屏（2J 不推入回滚）后屏内 Error 消失，回滚中的 Error 依然能搜到
            w.write_output("\x1b[2J\x1b[Hscreen only\r\nerror lower\r\nerror lower2\r\n")
            w._render()
            before_grid = w.grid_size()
            n = w.search("error")
            expected_ci = sum(1 for r in w.screen_text() if 'error' in r.lower())
            assert w.search_bar_visible and w.grid_size() == before_grid, "打开搜索条不应改变 PTY 网格"
            assert n == expected_ci and 20 <= n < 30, f"清屏后应只剩回滚行命中: {n} vs {expected_ci}"

            # UTF-16 偏移映射精确性：每个命中区间在 QTextDocument 里截出的文本都恰是关键词
            doc = w.document()
            for row, s0, s1 in w._search_matches[:5]:
                c = QTextCursor(doc)
                c.setPosition(s0)
                c.setPosition(s1, QTextCursor.KeepAnchor)
                assert c.selectedText() == "Error"

            # 循环回绕：最后一条按 next 回到 0，第一条按 prev 回到最后一条
            w._search_index = 0
            w.prev_match()
            assert w.search_index() == n - 1, "从 0 向前应回绕到最后一条"
            w.next_match()
            assert w.search_index() == 0, "从最后一条向后应回绕到 0"

            # 大小写敏感切换：只命中屏幕底部那两行小写 error（全大写 Error 不再命中）
            w._on_search_case_toggled(True)
            expected_cs = sum(1 for r in w.screen_text() if 'error' in r)
            assert expected_cs == 2 and w.search_count() == expected_cs, \
                f"区分大小写只应命中 2 行小写 error: {w.search_count()}"
            w._on_search_case_toggled(False)
            assert w.search_count() == n

            # 宽字符/emoji（UTF-16 代理对）前缀下的偏移精确性
            w.write_output("\r\n前缀😀中 abc后\r\n")
            w._render()
            w.search("abc")
            row, s0, s1 = w._search_matches[-1]
            c = QTextCursor(doc)
            c.setPosition(s0)
            c.setPosition(s1, QTextCursor.KeepAnchor)
            assert c.selectedText() == "abc", "含 emoji 代理对时 UTF-16 偏移计算错误"

            w.close_search()
            assert not w.search_bar_visible and w.search_count() == 0
            assert w.extraSelections() == []
        finally:
            w.close_search()
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_burst_multiscreen_incremental_blocks_match_full_rebuild(self, qapp):
        """一帧滚过多屏（8 行屏一次写 80 行）后，每个 QTextBlock 与全新全量渲染逐块一致。

        防止增量追加回滚块只重写屏幕段导致回滚前段残留旧空块的回归。
        """
        holder, w = _make_shown_term(qapp)
        holder.resize(1000, 300)
        qapp.processEvents()
        ref = ANSITerminalWidget()
        ref.resize(1000, 300)
        try:
            from core.vt_screen import VTScreen
            # 先灌出滚动条让物理网格（扣除滚动条宽度）稳定下来，之后不再硬改网格
            warm = ''.join(f"warm {k:03d}\r\n" for k in range(80))
            w.write_output(warm)
            w._render()
            qapp.processEvents()
            w._render()

            cols, rows = w.grid_size()
            w._screen._max_scrollback = rows * 4  # 压低回滚上限同时触发顶部淘汰
            w.clear_terminal()
            ref_screen = VTScreen(cols=cols, rows=rows, max_scrollback=rows * 4)
            per_burst = rows * 3 + 1              # 每帧滚过约 3 个屏幕高度
            all_stream = ''
            for frame in range(6):
                burst = ''.join(f"f{frame} line{k:03d} text\r\n" for k in range(per_burst))
                all_stream += burst
                w.write_output(burst)
                w._render()

                # 参照端：独立新模型重放同一字节流 + 全量 HTML 重建（与增量端零共享）
                ref_screen = VTScreen(cols=cols, rows=rows, max_scrollback=rows * 4)
                ref_screen.feed(all_stream)
                ref._screen = ref_screen
                ref._invalidate_render()
                ref._render()

                w_lines = [b.text().replace('\xa0', ' ').rstrip() for b in
                           _iter_blocks(w.document())]
                r_lines = [b.text().replace('\xa0', ' ').rstrip() for b in
                           _iter_blocks(ref.document())]
                assert w.grid_size() == (cols, rows), f"网格不应意外漂移: {w.grid_size()}"
                assert w.document().blockCount() == w._screen.total_rows()
                assert w_lines == r_lines, f"第 {frame} 帧块文本与全量不一致"
        finally:
            ref.close()
            ref.deleteLater()
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_search_many_matches_keeps_extra_selections_bounded(self, qapp):
        holder, w = _make_shown_term(qapp, cols=80, rows=30)
        try:
            for i in range(200):
                w.write_output(f"{'x' * 10} a {i}\r\n")
            w._render()
            total = w.search("a")
            assert total == 200
            assert len(w.extraSelections()) <= 200, "高亮 ExtraSelection 数量必须封顶保护排版性能"
        finally:
            w.close_search()
            holder.close()
            holder.deleteLater()
            qapp.processEvents()


# ═════════════════════ 5. URL / 滚轮 / 缩放 / 配色 ══════════════════════════


class TestUrlWheelFontPalette:
    def test_url_trailing_punctuation_stripped_and_ctrl_click_opens(self, qapp, monkeypatch):
        holder, w = _make_shown_term(qapp)
        opened = []
        monkeypatch.setattr(ANSITerminalWidget, '_open_url',
                            staticmethod(lambda u: opened.append(u)))
        try:
            w.write_output("doc: https://example.com/a?x=1, end https://foo.bar/z。\r\n")
            w._render()
            urls = w._urls_on_row(0)
            found = [u[0] for u in urls]
            assert found == ["https://example.com/a?x=1", "https://foo.bar/z"], found

            # 找到第一个 URL 中段对应的像素坐标发 Ctrl+点击
            b = w.document().findBlockByNumber(0)
            s = b.text()
            idx = s.index("example.com") + 2
            tc = QTextCursor(b)
            tc.setPosition(b.position() + idx)
            r = w.cursorRect(tc)
            p = QPointF(r.left() + 1, r.center().y())
            ev = QMouseEvent(QEvent.MouseButtonPress, p, p, Qt.LeftButton,
                             Qt.LeftButton, Qt.ControlModifier)
            w.mousePressEvent(ev)
            assert opened == ["https://example.com/a?x=1"], opened
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_alt_screen_wheel_sends_arrows_and_ctrl_wheel_zooms(self, qapp):
        holder, w = _make_shown_term(qapp)
        emitted = []
        w.key_input.connect(emitted.append)
        try:
            w.write_output("\x1b[?1049h")  # 进入备用屏幕
            ev_up = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(0, 0),
                                QPoint(0, 120), Qt.NoButton, Qt.NoModifier,
                                Qt.ScrollUpdate, False)
            w.wheelEvent(ev_up)
            assert ''.join(emitted) == '\x1b[A' * 3, f"备用屏上滚应转 3 次上方向键: {emitted}"
            emitted.clear()

            # Ctrl+滚轮缩放：字体 pt 加 1，不触发 Qt 内置 fontZoom
            before = w.font_config()[1]
            ev_zoom = QWheelEvent(QPointF(20, 20), QPointF(20, 20), QPoint(0, 0),
                                  QPoint(0, 120), Qt.NoButton, Qt.ControlModifier,
                                  Qt.ScrollUpdate, False)
            w.wheelEvent(ev_zoom)
            assert w.font_config()[1] == before + 1
            assert emitted == [], "Ctrl+滚轮缩放不应向远端发方向键"
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_zoom_clamps_and_reflow_grid_and_pre_style(self, qapp):
        holder, w = _make_shown_term(qapp)
        prefs = []
        w.font_prefs_changed.connect(lambda f, p: prefs.append((f, p)))
        try:
            w.set_font_config("", 24, emit=False)
            cols24, rows24 = w.grid_size()
            w.zoom_in()
            assert w.font_config()[1] == 25
            assert "25pt" in w._pre_style()
            w.set_font_config("", MAX_FONT_PT, emit=False)
            assert not w.zoom_in(), "到上限后再放大应返回 False"
            w.set_font_config("", MIN_FONT_PT, emit=False)
            assert not w.zoom_out(), "到下限后再缩小应返回 False"
            w.set_font_config("", 14, emit=False)
            cols14, _ = w.grid_size()
            assert cols24 < cols14, "字体放大后每行容纳列数应减少"

            assert w.zoom_reset()
            assert w.font_config()[1] == 10
            assert prefs and prefs[-1][1] == 10
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()

    def test_palette_default_unchanged_and_sgr_remap(self, qapp):
        holder, w = _make_shown_term(qapp)
        names = []
        w.palette_changed.connect(names.append)
        try:
            assert w.palette_name == "深色经典"
            assert w._bg == "#1e1e1e" and w._fg == "#e5e5e5"
            w.write_output("\x1b[31mred-text\x1b[0m plain")
            w._render()
            old_fg = w._screen.row_cells(0)[0][1][0]
            assert old_fg == TERMINAL_PALETTES["深色经典"]["colors"][1]

            w.set_palette("亮色经典", emit=True)
            spec = TERMINAL_PALETTES["亮色经典"]
            assert w._bg == spec["bg"] and w._fg == spec["fg"]
            assert w._screen.row_cells(0)[0][1][0] == spec["colors"][1], \
                "切配色后已有 SGR 颜色文本应立即重映射到新色板"
            assert names == ["亮色经典"]
            # 回滚行与纯文本未被破坏
            assert "red-text plain" in "".join(w.screen_text())

            w.set_palette("不存在配色")
            assert w.palette_name == "亮色经典", "未知配色名应安全忽略"
        finally:
            holder.close()
            holder.deleteLater()
            qapp.processEvents()


# ═════════════════════ 6. SSHShellSession 编码切换 ═════════════════════════


class _MemChannel:
    """最小线程安全内存 channel：满足 SSHShellSession 非阻塞收发接口。"""

    def __init__(self):
        self._cv = threading.Condition()
        self._rx = []
        self.sent = bytearray()
        self.closed = False
        self.eof_received = False

    def feed(self, b: bytes):
        with self._cv:
            self._rx.append(b)
            self._cv.notify_all()

    def recv_ready(self):
        with self._cv:
            return bool(self._rx)

    def send_ready(self):
        return not self.closed

    def recv(self, n):
        with self._cv:
            if not self._rx:
                raise socket.timeout()
            b = self._rx.pop(0)
            return b[:n]

    def send(self, b):
        if self.closed:
            raise OSError("closed")
        self.sent.extend(b)
        return len(b)

    def settimeout(self, t):
        pass

    def resize_pty(self, width, height):
        pass

    def close(self):
        self.closed = True


class TestSessionEncoding:
    def test_gbk_split_multibyte_decode_and_upstream_encode(self):
        ch = _MemChannel()
        ready = []
        s = SSHShellSession(ch, on_ready=lambda: ready.append(1), encoding='gbk')
        assert s.encoding == 'gbk'
        s.start()
        try:
            # 用真实 GBK 字节切分多字节汉字跨包投递，增量解码器必须等凑齐再吐字
            raw = '中文'.encode('gbk')
            ch.feed(raw[:1])
            time.sleep(0.05)
            ch.feed(raw[1:])
            deadline = time.monotonic() + 2.0
            got = ''
            while time.monotonic() < deadline:
                got += s.take_output()
                if got == '中文':
                    break
                time.sleep(0.01)
            assert got == '中文', f"GBK 跨包汉字解码错误: {got!r}"

            s.send('中文A')
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and bytes(ch.sent) != '中文A'.encode('gbk'):
                time.sleep(0.01)
            assert bytes(ch.sent) == '中文A'.encode('gbk'), "切 GBK 后上行中文也应按 GBK 编码"

            # 切回 UTF-8 并确认 codec 规范化
            assert s.set_encoding('UTF-8') == 'utf-8'
            assert s.encoding == 'utf-8'
            assert s.set_encoding('not-a-real-codec') == 'utf-8', "未知编码应回退 utf-8"
        finally:
            s.stop(join_timeout=1.0)


# ═════════════════════ 7. 面板级快捷命令 / 广播 / 编码 / 重连 / 全屏 ════════


class _FakeShellSession:
    """替代真实 SSHShellSession（不起线程、不碰网络），接口与真实类一致。"""

    def __init__(self):
        self.sent = []
        self.encodings = []
        self.resizes = []
        self.stopped = 0

    def send(self, data):
        self.sent.append(data)

    def set_encoding(self, enc):
        self.encodings.append(enc)
        return enc

    def resize(self, c, r):
        self.resizes.append((c, r))

    def take_output(self):
        return ''

    def stop(self, join_timeout=0.0):
        self.stopped += 1


@pytest.fixture
def isolated_panels(qapp, tmp_path, monkeypatch):
    """隔离面板：配置读写走内存字典、日志目录落 tmp_path、绝不自动发起网络连接。"""
    store = {}
    monkeypatch.setattr(app_settings, 'get_merged', lambda: dict(store))
    monkeypatch.setattr(app_settings, 'get', lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(app_settings, 'set', lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(st, 'get_app_dir', lambda: str(tmp_path))
    monkeypatch.setattr(st.SSHTerminalPanel, '_connect_ssh', lambda self: None)

    made = []

    def _make(**kw):
        p = st.SSHTerminalPanel("203.0.113.77", 22, 'root', 'pw',
                                server_name=kw.get('server_name', 'node'),
                                log_callback=kw.get('log'))
        made.append(p)
        # 挂假会话并视为已连通（走真实 _on_key_input 分支）
        fake = _FakeShellSession()
        p._shell_session = fake
        p._disconnected = False
        p._client = SimpleNamespace()
        p._channel = SimpleNamespace(closed=False)
        return p

    yield _make, store
    for p in made:
        try:
            p.shutdown()
            p.close()
            p.deleteLater()
        except Exception:
            pass
    _pump(qapp, 50)


class TestQuickCommandAndBroadcast:
    def test_enter_sends_once_shift_enter_no_cr_and_history(self, qapp, isolated_panels):
        make, store = isolated_panels
        p = make()
        edit = p._quick_cmd_edit
        fake = p._shell_session

        def send_key(key, mods=Qt.NoModifier, txt=''):
            QCoreApplication.sendEvent(edit, QKeyEvent(QEvent.KeyPress, key, mods, txt))
            qapp.processEvents()

        edit.setText('ls -la')
        # 经 QCoreApplication.sendEvent 走完整事件过滤链：若同时接了 returnPressed 会双发
        send_key(Qt.Key_Return, Qt.NoModifier, '\r')
        assert fake.sent == ['ls -la\r'], f"回车应恰好发送一次: {fake.sent}"
        assert edit.text() == '', "执行后输入框应清空"
        assert store.get('ssh_quick_cmd_history') == ['ls -la']

        edit.setText('top -o')
        send_key(Qt.Key_Return, Qt.ShiftModifier, '\r')
        assert fake.sent == ['ls -la\r', 'top -o'], f"Shift+Enter 不应附带回车: {fake.sent}"

        # ↑ 键翻回历史，↓ 向回退直到空白
        send_key(Qt.Key_Up)
        assert edit.text() == 'top -o'
        send_key(Qt.Key_Up)
        assert edit.text() == 'ls -la'
        send_key(Qt.Key_Down)
        assert edit.text() == 'top -o'
        send_key(Qt.Key_Down)
        assert edit.text() == ''

        # 断开时不发远端，只在本地终端提示
        fake.sent.clear()
        p._disconnected = True
        assert not p._send_quick_command('reboot')
        assert fake.sent == []
        assert any('未连接' in r for r in p._terminal.screen_text())

    def test_broadcast_targets_live_peers_and_stops_after_shutdown(self, qapp, isolated_panels):
        make, _ = isolated_panels
        p1 = make(server_name='n1')
        p2 = make(server_name='n2')
        p3 = make(server_name='n3')

        p1._broadcast_check.setChecked(True)
        assert p1._send_quick_command('uptime', execute=True)
        assert p1._shell_session.sent == ['uptime\r']
        assert p2._shell_session.sent == ['uptime\r'], "开启广播后其它在线会话应同步收到命令"
        assert p3._shell_session.sent == ['uptime\r']

        # 对端关闭 shutdown 后不再接收广播（shutdown 会置空 _shell_session，提前保存引用）
        fake2 = p2._shell_session
        fake3 = p3._shell_session
        p2.shutdown()
        assert p2 not in st._LIVE_SSH_PANELS
        p3._broadcast_check.setChecked(False)
        p1._send_quick_command('whoami')
        assert p1._shell_session.sent[-1] == 'whoami\r'
        assert fake2.sent == ['uptime\r']
        assert fake3.sent[-1] == 'whoami\r'

    def test_quick_bar_toggle_and_context_menu_items(self, qapp, isolated_panels):
        make, store = isolated_panels
        p = make()
        assert p._quick_cmd_bar.isHidden() is False
        menu = QMenu()
        try:
            p._extend_terminal_menu(menu)
            texts = [a.text() for a in menu.actions()]
            for expected in ('SFTP 打开目录', '断线自动重连', '快捷命令栏'):
                assert expected in texts, f"右键扩展缺少菜单项 {expected}: {texts}"
            for a in menu.actions():
                if a.text() == '快捷命令栏':
                    a.setChecked(False)
                    break
            assert p._quick_bar_visible is False
            assert p._quick_cmd_bar.isHidden() is True
            assert store['ssh_quick_bar_visible'] is False
        finally:
            menu.deleteLater()


class TestPanelEncoding:
    def test_combo_switch_updates_session_and_persists(self, qapp, isolated_panels):
        make, store = isolated_panels
        p = make()
        idx_gbk = next(i for i, (lab, _) in enumerate(st._ENCODING_OPTIONS) if lab == 'GBK')
        p._encoding_combo.setCurrentIndex(idx_gbk)
        qapp.processEvents()
        assert p._shell_session.encodings == ['gbk']
        assert store['ssh_terminal_encoding'] == 'gbk'
        assert 'GBK' in ''.join(p._terminal.screen_text())  # 本地提示已显示

        # 重连新开 PTY 后新建的 SSHShellSession 用新编码
        ch = _MemChannel()
        p._client = SimpleNamespace()
        p._shell_session.stop(join_timeout=0.05)
        p._shell_session = None
        p._on_shell_opened(ch)
        try:
            assert p._shell_session.encoding == 'gbk'
            assert p._auto_reconnect_attempts == 0
        finally:
            p.shutdown()

    def test_initial_encoding_restored_without_duplicate_write(self, qapp, isolated_panels):
        make, store = isolated_panels
        store['ssh_terminal_encoding'] = 'big5'
        p = make()
        assert p._encoding_codec == 'big5'
        assert p._encoding_combo.currentText() == 'Big5'


class TestAutoReconnectAndFullscreen:
    def test_auto_reconnect_off_by_default_and_backoff_cancelled_on_close(self, qapp, isolated_panels, monkeypatch):
        make, _ = isolated_panels
        p = make()
        assert p._auto_reconnect is False
        assert not p._auto_reconnect_timer.isActive()

        # 默认关闭时断线不会启动自动重连定时器
        p._on_link_lost()
        assert not p._auto_reconnect_timer.isActive()

        # 手动开启后重新断线才调度
        p._disconnected = False
        p._on_auto_reconnect_toggled(True)
        assert not p._auto_reconnect_timer.isActive(), "在线时勾选自动重连不应立即起定时器"
        p._on_link_lost()
        assert p._auto_reconnect_timer.isActive()
        assert p._auto_reconnect_attempts == 1
        assert '自动重连' in p._reconnect_label.text()

        # 退避递增：第二次断线延迟更大
        at1 = p._auto_reconnect_at - time.monotonic()
        p._auto_reconnect_timer.stop()
        p._auto_reconnect_at = 0.0
        p._schedule_auto_reconnect()
        at2 = p._auto_reconnect_at - time.monotonic()
        assert at2 > at1, f"第二次退避应比第一次更长: {at2} vs {at1}"

        # 到期触发重连（类级 spy 记录，绝不真发网络）
        fired = []

        def _spy_connect(self_):
            if self_ is p:
                fired.append(1)
        monkeypatch.setattr(st.SSHTerminalPanel, '_connect_ssh', _spy_connect)
        p._auto_reconnect_at = time.monotonic() - 1
        p._auto_reconnect_tick()
        assert fired == [1]
        assert p._reconnecting is True

        # 手动关闭开关会停止后续自动重连
        p._reconnecting = False
        p._disconnected = True
        p._schedule_auto_reconnect()
        p._on_auto_reconnect_toggled(False)
        assert not p._auto_reconnect_timer.isActive()
        p._auto_reconnect_fire()
        assert fired == [1]

        # 达到最大次数上限后转人工提示
        p._on_auto_reconnect_toggled(True)
        p._auto_reconnect_attempts = len(st._AUTO_RECONNECT_DELAYS)
        p._schedule_auto_reconnect()
        assert not p._auto_reconnect_timer.isActive()
        assert '手动重连' in p._reconnect_label.text()

        # shutdown 后所有自动重连入口都是安全空操作
        p.shutdown()
        p._auto_reconnect = True
        p._disconnected = True
        p._auto_reconnect_fire()
        p._schedule_auto_reconnect()
        assert not p._auto_reconnect_timer.isActive()
        assert fired == [1]

    def test_fullscreen_hides_bottom_bars_and_esc_exits(self, qapp, isolated_panels):
        make, _ = isolated_panels
        p = make()
        p.resize(1000, 700)
        p.show()
        qapp.processEvents()
        try:
            assert not p._bottom_bar_widget.isHidden()
            p._toggle_fullscreen()
            assert p._fullscreen_active is True
            assert p._bottom_bar_widget.isHidden() is True
            assert p._quick_cmd_bar.isHidden() is True
            assert p._terminal._fullscreen_active is True

            # 全屏态按 Esc → 走 fullscreen_requested → 退出全屏，不发 ESC 给 shell
            p._shell_session.sent.clear()
            _key(p._terminal, Qt.Key_Escape)
            assert p._fullscreen_active is False
            assert not p._bottom_bar_widget.isHidden()
            assert p._shell_session.sent == [], "全屏退出 Esc 不应发给远端 shell"
        finally:
            p.shutdown()
