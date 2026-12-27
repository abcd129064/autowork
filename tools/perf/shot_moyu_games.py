"""摸鱼中心 GamePage 四页签离屏截图（亮/暗主题、窄宽折行与新玩法状态）。

用法：python tools/perf/shot_moyu_games.py [--suffix after] [--narrow] [--dark]
产物：tools/_scratch/shots/moyu_<suffix>_*.png（已 gitignore）
状态文件重定向到临时目录，不读写真实 moyu_state.json；深色时显式给原生控件调色板
和页面底色，绕开 offscreen 平台 styleHints 不改 QPalette 导致的底色不一致。
"""
import argparse
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import importlib.util  # noqa: E402

_spec = importlib.util.find_spec("PySide6")
_locs = list(getattr(_spec, "submodule_search_locations", None) or [])
_handles = []
if _locs:
    _pkg = _locs[0]
    for _d in (_pkg, os.path.dirname(_pkg),
               os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")):
        if os.path.isdir(_d):
            try:
                _handles.append(os.add_dll_directory(_d))
            except OSError:
                pass
    os.environ["QT_PLUGIN_PATH"] = os.path.join(_pkg, "plugins")
    os.environ.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH",
                          os.path.join(_pkg, "plugins", "platforms"))

from PySide6.QtCore import QEvent, QEventLoop, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QKeyEvent,  # noqa: E402
                          QPalette, QPixmap, QRegion)
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402
from qfluentwidgets import (Theme, isDarkTheme, setTheme, setThemeColor,  # noqa: E402
                            setFontFamilies)

from core.design_tokens import ui_color

OUT_DIR = os.path.join(ROOT, "tools", "_scratch", "shots")


def _pump(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    QApplication.processEvents()


def _key(widget, qt_key):
    QApplication.sendEvent(widget, QKeyEvent(
        QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier))


def _grab(widget, path):
    """子控件不自带不透明宿主底色，先铺 ui_color('page') 再只渲染子控件内容。"""
    pm = QPixmap(widget.size())
    pm.fill(QColor(ui_color("page", isDarkTheme())))
    widget.render(pm, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    pm.save(path)


def _apply_palette(app, dark):
    pal = app.palette()
    if dark:
        pal.setColor(QPalette.ColorRole.Window, QColor("#202020"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#2b2b2b"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#2b2b2b"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#f0f0f0"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#f0f0f0"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#2d2d2d"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#f0f0f0"))
    else:
        pal = app.style().standardPalette()
    app.setPalette(pal)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suffix", default="after")
    ap.add_argument("--narrow", action="store_true")
    ap.add_argument("--dark", action="store_true")
    args = ap.parse_args()

    import windows.management.moyu_widgets as mw
    # moyu_widgets 顶部按值绑定 get_app_dir，只 patch app_paths 拦不住它的读写；
    # 直接替换 load/save 为内存字典，彻底隔离真实 moyu_state.json 与状态恢复
    state_store = {}
    mw.load_moyu_state = lambda: dict(state_store)
    mw.save_moyu_state = lambda patch: state_store.update(patch)

    app = QApplication(sys.argv[:1])
    font_path = os.path.join(ROOT, "resource", "SourceHanSansCN-Regular.ttf")
    fid = QFontDatabase.addApplicationFont(font_path)
    fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
    if fams:
        setFontFamilies([fams[0]], save=False)
        app.setFont(QFont(fams[0]))

    setTheme(Theme.DARK if args.dark else Theme.LIGHT, save=False, lazy=False)
    setThemeColor("#00BCD4", save=False, lazy=False)
    _apply_palette(app, args.dark)
    from core.switch_cn_patch import patch_switch_cn_text
    patch_switch_cn_text()

    from windows.management.moyu_page import GamePage

    os.makedirs(OUT_DIR, exist_ok=True)
    suffix = args.suffix + ("_dark" if args.dark else "") + ("_narrow" if args.narrow else "")
    w = GamePage()
    w.resize(640 if args.narrow else 980, 600 if args.narrow else 600)
    w.show()
    w.ensure_built()
    _pump(400)

    def save(name):
        path = os.path.join(OUT_DIR, f"moyu_{suffix}_{name}.png")
        _grab(w, path)
        print("OK", path, flush=True)

    reader = w.reader
    reader._set_text(
        "第一章 深夜的运维中心\n\n" +
        "\n\n".join(f"屏幕上的告警灯又闪了一下，第 {i} 行日志显示隧道重连成功。" for i in range(1, 30)),
        "正在阅读：示例文本")
    w.switch_game("reader")
    _pump(300)
    if not args.narrow and not args.dark:
        reader._chk_paper.setChecked(True)
        reader._browser.verticalScrollBar().setValue(40)
        _pump(250)
    save("reader")

    w.switch_game("2048")
    b24 = w.game_2048._board
    for qt_k in (Qt.Key.Key_Left, Qt.Key.Key_Down, Qt.Key.Key_Right,
                 Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Down):
        _key(b24, qt_k)
    _pump(150)
    save("2048")

    w.switch_game("snake")
    sb = w.game_snake._board
    sb.start()
    sb._timer.stop()
    sb._bonus_food = (sb._snake[0][0] + 4, sb._snake[0][1])
    sb._bonus_total = 30
    sb._bonus_ttl = 21
    sb.update()
    _pump(200)
    save("snake_bonus")

    w.switch_game("tetris")
    tw = w.game_tetris
    eng = tw._board.engine
    eng.start()
    tw._board._timer.stop()
    # 预置几行有规律的彩色堆叠，演示棋盘立体方块、Ghost 投影与侧栏预览
    for r in range(13, eng.ROWS):
        for c in range(eng.COLS):
            if (r + c * 2) % 7 != 0:
                eng.board[r][c] = ((r + c) % 7) + 1
    eng.current, eng.rot, eng.x, eng.y = 6, 0, 4, 5
    eng.hold_kind = 1
    eng.next_kind = 4
    tw._on_stats()
    tw._board.update()
    _pump(200)
    save("tetris")

    w.switch_game("mines")
    w.game_mines._chk_question.setChecked(True)
    mb = w.game_mines._board
    mb.reveal(mb._cols // 2, mb._rows // 2)
    for y in range(mb._rows):
        for x in range(mb._cols):
            if mb._grid[y][x] == 1 and mb._numbers[y][x] > 0:
                around = mb._neighbors(x, y)
                hidden = [(nx, ny) for nx, ny in around if mb._grid[ny][nx] == 0]
                if hidden and mb._numbers[y][x] == len(hidden):
                    mb.toggle_flag(*hidden[0])
                    break
        else:
            continue
        break
    for y in range(mb._rows):
        for x in range(mb._cols):
            if mb._grid[y][x] == 0 and (x, y) not in mb._mineset:
                mb.toggle_flag(x, y)
                mb.toggle_flag(x, y)
                break
        else:
            continue
        break
    _pump(200)
    save("mines")

    w.close()
    w.deleteLater()
    app.processEvents()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
