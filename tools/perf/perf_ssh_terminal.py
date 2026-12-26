"""测量 SSH 终端 VT 解析吞吐与增量块渲染帧耗时，并做增量/全量等价自检（不碰网络）。

背景：验证 windows/remote_session 与 core/vt_screen.py 重构后的终端性能收益，
并保证被测的增量渲染产物与全新全量渲染在文本、块数与文档高度上完全一致。
用法：python tools/perf/perf_ssh_terminal.py
产物：无文件产物（仅标准输出）；退出码 0 = 等价自检通过，非 0 = 等价失败。
"""
import os
import sys
import time

# tools/perf/ → 上溯三层 = 仓库根
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    from PySide6.QtWidgets import QApplication
    from core.vt_screen import VTScreen
    from windows.remote_session.ansi_terminal import ANSITerminalWidget

    app = QApplication.instance() or QApplication(sys.argv[:1])

    # 1) 纯解析层吞吐（GUI 线程耗时即 feed 耗时）
    plain = "2026-12-26 12:00:00 INFO worker[1234]: processing record id=42 status=ok\n" * 1000
    scr = VTScreen(120, 40)
    t0 = time.perf_counter()
    scr.feed(plain)
    t_plain = (time.perf_counter() - t0) * 1000.0

    ansi = ("\x1b[32m[INFO]\x1b[0m worker[1234]: \x1b[1mprocessing\x1b[0m "
            "id=42 status=\x1b[33mok\x1b[0m\r\n") * 600
    scr2 = VTScreen(120, 40)
    t0 = time.perf_counter()
    scr2.feed(ansi)
    t_ansi = (time.perf_counter() - t0) * 1000.0

    burst = "".join(f"line {i:04d} abcdefghijklmnopqrstuvwxyz 0123456789\n"
                    for i in range(3000))
    scr3 = VTScreen(120, 40)
    t0 = time.perf_counter()
    scr3.feed(burst)
    t_burst = (time.perf_counter() - t0) * 1000.0

    # 2) 控件层首帧全量与满回滚滚动增量帧
    def _new_widget():
        w = ANSITerminalWidget()
        w.resize(1000, 700)
        w.show()
        w.set_grid_size(120, 40)
        w.set_input_enabled(True)
        w._render()
        return w

    w = _new_widget()
    t0 = time.perf_counter()
    w.write_output(burst)
    w._render()
    app.processEvents()
    t_first = (time.perf_counter() - t0) * 1000.0

    for _ in range(3):
        w.write_output("warm\r\n")
        w._render()
    frames = []
    for i in range(20):
        w.write_output(f"status update {i}\r\n")
        t0 = time.perf_counter()
        w._render()
        frames.append((time.perf_counter() - t0) * 1000.0)
    avg_frame = sum(frames) / len(frames)
    max_frame = max(frames)

    # 3) 正确性门：再做 10 帧混合更新，与全新全量渲染逐行对照
    ref = _new_widget()
    ok = True
    for i in range(10):
        w.write_output(f"check line {i} 中文混排\r\n\x1b[31mred\x1b[0m\r\n")
        w._render()
        ref.set_grid_size(w._screen.cols, w._screen.rows)
        ref._screen = w._screen
        ref._invalidate_render()
        ref._render()
        ta = [l.rstrip() for l in w.toPlainText().replace("\u00a0", " ").split("\n")]
        tb = [l.rstrip() for l in ref.toPlainText().replace("\u00a0", " ").split("\n")]
        if (ta != tb or w.document().blockCount() != w._screen.total_rows()
                or abs(w.document().size().height() - ref.document().size().height()) > 0.01):
            ok = False
            break

    w.close()
    ref.close()

    mbps = (len(plain.encode('utf-8')) / (1024 * 1024)) / (t_plain / 1000.0) if t_plain else 0.0
    print("== SSH 终端解析与渲染基准（offscreen，零网络） ==")
    print(f"VTScreen.feed 纯文本 {len(plain) / 1024:.1f}KB  : {t_plain:.2f} ms ({mbps:.2f} MB/s)")
    print(f"VTScreen.feed ANSI 文本 {len(ansi) / 1024:.1f}KB : {t_ansi:.2f} ms")
    print(f"VTScreen.feed 3000 行突发       : {t_burst:.2f} ms")
    print(f"满 2000 回滚首帧 _render        : {t_first:.2f} ms")
    print(f"满回滚 20 帧增量 _render        : avg {avg_frame:.2f} ms / max {max_frame:.2f} ms")
    print(f"增量 vs 全量等价自检            : {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
