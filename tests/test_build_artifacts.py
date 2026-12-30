"""离线检查种子库、构建产物和统计页资源。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

import pytest

import build_exe


def test_seed_reads_wal_and_limits_data(tmp_path, monkeypatch):
    monkeypatch.setattr(build_exe, "ROOT", tmp_path)
    db = tmp_path / "database" / "tables.db"
    db.parent.mkdir()
    with closing(sqlite3.connect(db)) as source:
        source.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE billiard_tables(id, name, roomName, snk_code, city, tableType,
                                         cameraPassExt, remark);
            INSERT INTO billiard_tables VALUES (1, 'A', 'room', 'snk', 'city', '1', 'secret', 'private');
            CREATE TABLE ledger_records(note);
            INSERT INTO ledger_records VALUES ('private');
        """)
        before = db.read_bytes()
        path, subdir = build_exe.table_seed(tmp_path)
        assert db.read_bytes() == before
        assert subdir == "database"

    with closing(sqlite3.connect(path)) as seed:
        assert seed.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [
            ("billiard_tables",)]
        row = seed.execute("SELECT name, roomName, city, snk_code, tableType, cameraPassExt, remark "
                           "FROM billiard_tables").fetchone()
        assert row == ("A", "room", "city", "snk", "1", "", "")


def test_build_keeps_sdk_and_omits_local_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(build_exe, "ROOT", tmp_path)
    monkeypatch.setattr(build_exe, "check_environment", lambda: None)
    monkeypatch.setattr(sys, "argv", ["build_exe.py", "--version", "3.14.510"])
    monkeypatch.setattr("core.version.get_branch_name", lambda: "test")
    dist = tmp_path / "dist"
    app = dist / "AutoWork"
    sdk = app / "_internal" / "dahua" / "NetSDK"
    dlls = sdk / "Libs" / "win64"

    # 用空壳文件代替 PyInstaller 输出，后处理仍走正式逻辑。
    def write(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"test")

    def build(cmd, **kwargs):
        if cmd[-1] == "AfterSale.spec":
            write(dist / "aftersale.exe")
            return
        write(app / "autowork.exe")
        write(app / "_internal/python313.dll")
        write(app / "_internal/PySide6/plugins/platforms/qwindows.dll")
        for name in build_exe.DAHUA_PY:
            write(sdk / name)
        for name in build_exe.DAHUA_DLL:
            write(dlls / name)

    monkeypatch.setattr(build_exe.subprocess, "run", build)
    for name in ("config/local.json", "settings.json", "frpc.exe", "LICENSE", "NOTICE", "licenses/lib"):
        write(tmp_path / name)
    build_exe.main()
    for dest in (app, dist):
        assert not (dest / "config").exists()
        assert not (dest / "settings.json").exists()
        assert json.loads((dest / "version.json").read_text("utf-8"))["version"] == "3.14.510"
    (app / "_internal/python313.dll").write_bytes(b"")
    with pytest.raises(SystemExit, match="Python DLL"):
        build_exe.validate_autowork(app)
    write(app / "_internal/python313.dll")
    (dlls / "dhnetsdk.dll").write_bytes(b"")
    with pytest.raises(SystemExit, match="dhnetsdk.dll"):
        build_exe.validate_autowork(app)


def test_keep_html_and_camera_files():
    assert build_exe.keep_data("pygwalker/templates/dist/pygwalker-app.iife.js")
    assert not build_exe.keep_data(r"pygwalker\templates\dist\pygwalker-app.es.js")
    assert not build_exe.keep_data("jedi/third_party/typeshed/stdlib/os.pyi")
    sdk = Path(build_exe.ROOT) / "vendor/dahua/NetSDK"
    assert {p.name for p in sdk.glob("*.py")} == set(build_exe.DAHUA_PY)
    assert {p.name for p in (sdk / "Libs/win64").glob("*.dll")} == set(build_exe.DAHUA_DLL)
