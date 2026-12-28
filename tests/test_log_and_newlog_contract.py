# -*- coding: utf-8 -*-
"""日志落地与 NewLog 进度/结果信号契约回归。"""
import logging
import os

import pytest
from PySide6.QtWidgets import QApplication, QWidget

import core.app_paths
import core.app_settings as fas
from core.conn_logger import ConnLogger
from core.log_setup import setup_logging
from workers.newlog_worker import NewLogWorker


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def isolated_logs(monkeypatch, tmp_path):
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setenv(fas.BACKUP_DIR_ENV, str(tmp_path / "_bak"))
    fas.invalidate_cache()
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    yield tmp_path
    for h in list(root.handlers):
        if h not in saved_handlers:
            root.removeHandler(h)
            try:
                h.close()
            except Exception:
                pass
    for h in saved_handlers:
        if h not in root.handlers:
            root.addHandler(h)
    root.setLevel(saved_level)
    fas.invalidate_cache()


def test_conn_logger_lazy_open_and_app_dir_redirect(isolated_logs):
    lg = ConnLogger()
    assert not (isolated_logs / "logs").exists(), "构造期不得建目录或占句柄"
    assert lg._write("INFO", "T1", "第一条") is True
    p1 = isolated_logs / "logs" / "autowork_conn.log"
    assert p1.is_file() and "第一条" in p1.read_text(encoding="utf-8")

    other = isolated_logs / "second_app"
    core.app_paths.get_app_dir = lambda: str(other)
    assert lg._write("INFO", "T2", "第二条") is True
    p2 = other / "logs" / "autowork_conn.log"
    assert "第二条" in p2.read_text(encoding="utf-8")
    assert "第二条" not in p1.read_text(encoding="utf-8")


def test_app_settings_log_writes_via_conn_logger_with_cfg_tag(isolated_logs):
    fas._log("ERROR", "配置写盘失败 domain=paths", error_type="PermissionError",
             detail="C:/tmp/paths.json: denied")
    text = (isolated_logs / "logs" / "autowork_conn.log").read_text(encoding="utf-8")
    assert "[CFG]" in text and "PermissionError" in text and "paths.json" in text


def test_setup_logging_persists_info_and_is_idempotent(isolated_logs):
    path1 = setup_logging()
    path2 = setup_logging()
    assert path1 == path2
    tagged = [h for h in logging.getLogger().handlers if getattr(h, "_autowork_file_handler", False)]
    assert len(tagged) == 1, "重复调用不得重复挂 Handler"
    logging.getLogger("probe.contract").info("info_record_ok")
    logging.getLogger("probe.contract").warning("warn_record_ok")
    for h in tagged:
        h.flush()
    text = open(path1, encoding="utf-8").read()
    assert "info_record_ok" in text and "warn_record_ok" in text


def _build_newlog_fixture(monkeypatch, tmp_path, room_rows):
    import openpyxl
    from datetime import datetime

    excel_dir = tmp_path / "excel"
    vid_root = tmp_path / "videos"
    out_dir = tmp_path / "out"
    for d in (excel_dir, vid_root, out_dir):
        d.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "问题"
    ws.append(["署名", "球房", "视频名"])
    for room, video in room_rows:
        ws.append(["测试员", room, video])
    wb.save(excel_dir / f"{datetime.now().strftime('%Y %m %d')}.xlsx")

    ok_dir = vid_root / "9-8"
    ok_dir.mkdir(parents=True, exist_ok=True)
    (ok_dir / "20261228093000_ok.mp4").write_bytes(b"video")

    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setenv(fas.BACKUP_DIR_ENV, str(tmp_path / "_bak"))
    fas.set("newlog_excel_dir", str(excel_dir))
    fas.set("videos_dir", str(vid_root))
    fas.set("newlog_out_dir", str(out_dir))


def _run_worker_sync(target="测试员"):
    w = NewLogWorker(target)
    events = {"lines": [], "ok": [], "partial": [], "err": []}
    w.line.connect(events["lines"].append)
    w.finished_ok.connect(lambda p: events["ok"].append(p))
    w.finished_partial.connect(lambda p, ok, f: events["partial"].append((p, ok, f)))
    w.error.connect(events["err"].append)
    w.run()
    return events


def test_newlog_worker_streams_lines_and_reports_partial(qapp, monkeypatch, tmp_path):
    _build_newlog_fixture(monkeypatch, tmp_path, [("9-8", "20261228093000_ok"), ("9-9", "20261228093100_missing")])
    ev = _run_worker_sync()
    assert len(ev["lines"]) >= 8
    assert any("处理:" in line for line in ev["lines"]), "print 改为 logger 后 GUI 必须收到进度行"
    assert ev["ok"] == [] and ev["err"] == []
    assert len(ev["partial"]) == 1 and ev["partial"][0][1:] == (1, 1)


def test_newlog_worker_all_fail_and_corrupt_excel_not_misreported(qapp, monkeypatch, tmp_path):
    _build_newlog_fixture(monkeypatch, tmp_path, [("不存在房", "20261228093000_x")])
    ev = _run_worker_sync()
    assert ev["ok"] == [] and ev["partial"] == [] and len(ev["err"]) == 1
    assert "全部处理失败" in ev["err"][0]
    assert any("球桌文件夹不存在" in line for line in ev["lines"]), "失败原因明细必须出现在上方输出"

    excel_dir = tmp_path / "excel"
    from datetime import datetime
    xlsx = excel_dir / f"{datetime.now().strftime('%Y %m %d')}.xlsx"
    xlsx.write_bytes(b"corrupted content")
    ev2 = _run_worker_sync()
    assert ev2["ok"] == [] and len(ev2["err"]) == 1 and "Excel 读取失败" in ev2["err"][0]


def test_newlog_work_partial_state_keeps_buttons_and_warns(qapp):
    from main_window.tool_hub import NewLogWork

    class _Win:
        def __init__(self):
            self.infos = []
            self.logs = []
            self._newlog_worker = None

        def _load_settings(self):
            return {}

        def _show_info_bar(self, msg, kind="info", **kw):
            self.infos.append((msg, kind))

        def _append_log(self, msg):
            self.logs.append(msg)

        def _release_worker_safe(self, w):
            pass

    win = _Win()
    w = NewLogWork(win)
    try:
        w._phase = "organizing"
        w._on_organized_partial("D:/out_demo", 3, 1)
        assert w._phase == "organized"
        assert w._out_path == "D:/out_demo"
        assert w.btn_go.text() == "打包上传"
        assert any(kind == "warning" and "失败 1 条" in msg for msg, kind in win.infos)
        assert not any(kind == "success" for _m, kind in win.infos)
    finally:
        w.close()
        w.deleteLater()
