"""用临时产物验证发布包、增量清单和本地基线。"""
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from core import updater
from tools.deploy import publish_update as pub


@pytest.fixture
def source(tmp_path):
    """模拟含相机 SDK 的最小安装目录。"""
    root = tmp_path / "source"
    sdk = root / "_internal" / "dahua" / "NetSDK"
    sdk.mkdir(parents=True)
    (sdk / "NetSDK.py").write_bytes(b"sdk")
    (root / "autowork.exe").write_bytes(b"v1")
    return root


def test_user_data_excluded_case_insensitively(source):
    # 已运行过的安装目录可能含有配置备份和远程会话文件。
    for name in ("Config/paths.json", "LoGs/debug.log", "_internal/Database/tables.db",
                 "SETTINGS.JSON", "Settings.json.bak", "FRPC_XTCP_PANEL.toml",
                 "frpc_xtcp_meta.JSON", "Moyu_State.json", ".UPDATE-PENDING"):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"private")
    assert pub.walk_files(source) == ["_internal/dahua/NetSDK/NetSDK.py", "autowork.exe"]


def test_incremental_retains_full_zip_and_local_baseline(source, tmp_path):
    out = tmp_path / "artifacts"
    first = pub.prepare_package(source, out, "autowork", "1.0.1", "full")
    pub.save_baseline(first)
    (source / "autowork.exe").write_bytes(b"v2")
    second = pub.prepare_package(source, out, "autowork", "1.0.2", "incremental",
                                 first["manifest_path"])
    pub.save_baseline(second)

    # 跨版本客户端从同一条目取完整包，按基线升级的客户端只取变化文件。
    entry = pub.make_entry(second, "1.0.2", "incremental", "")
    assert entry["min_version"] == "1.0.1"
    assert updater.resolve_mode(entry, "1.0.0") == "full"
    assert updater.resolve_mode(entry, "1.0.1") == "incremental"
    assert [item["path"] for item in entry["files"]] == ["autowork.exe"]
    assert list(second["files_local"]) == [entry["files"][0]["url"]]
    with ZipFile(second["pkg_local"]) as archive:
        assert sorted(archive.namelist()) == pub.walk_files(source)
        assert archive.read("autowork.exe") == b"v2"
    saved = json.loads(Path(second["manifest_path"]).read_text(encoding="utf-8"))
    assert saved == pub.build_manifest(source)


def test_same_version_and_empty_increment_leave_baseline_intact(source, tmp_path):
    out = tmp_path / "artifacts"
    first = pub.prepare_package(source, out, "autowork", "1.0.1", "full")
    pub.save_baseline(first)
    baseline = Path(first["manifest_path"])
    original = baseline.read_bytes()

    with pytest.raises(ValueError, match="无文件变更"):
        pub.prepare_package(source, out, "autowork", "1.0.2", "incremental", baseline)
    (source / "autowork.exe").write_bytes(b"v2")
    with pytest.raises(ValueError, match="同号基线"):
        pub.prepare_package(source, out, "autowork", "1.0.1", "incremental", baseline)
    assert baseline.read_bytes() == original
    assert not (out / "update_manifest_1.0.2.json").exists()


def test_preview_isolation_and_same_version_republish(source, tmp_path):
    out = pub.output_dir(tmp_path, "", preview=False)
    preview = pub.output_dir(tmp_path, "", preview=True)
    assert Path(out) == tmp_path / "out"
    assert Path(preview) == tmp_path / "out" / "preview"
    assert pub.output_dir(tmp_path, out, preview=True) == out

    # 同号重发时内容变了，旧客户端手里的下载地址仍须指向原来的包。
    first = pub.prepare_package(source, out, "autowork", "1.0.1", "full")
    (source / "autowork.exe").write_bytes(b"replacement")
    second = pub.prepare_package(source, preview, "autowork", "1.0.1", "full")
    assert first["pkg_remote"] != second["pkg_remote"]
    assert first["manifest_path"] != second["manifest_path"]


def test_removed_binary_requires_full_release(source, tmp_path):
    # 如果旧目录保留外部 ICU 副本，Qt 仍然可能加载失败。
    base = tmp_path / "update_manifest_1.0.1.json"
    base.write_text(json.dumps([{"path": "_internal/icuuc.dll"}]), encoding="utf-8")
    with pytest.raises(ValueError, match="全量发布"):
        pub.prepare_package(source, tmp_path, "autowork", "1.0.2", "incremental", base)
