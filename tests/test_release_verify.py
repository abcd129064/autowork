# -*- coding: utf-8 -*-
"""release.py 步骤 5 线上验证的离线回归（无网络、无 Qt、无真机）

核心场景：--force 同号重发时线上版本不前进，is_newer 必然为 False。
此时不能把它判成发布失败并提示回滚，但也不能把「版本前进」校验一并放宽，
否则线上没切换成功这类真故障会被静默放过。
"""
import sys

import pytest

import release


class _HeadResp:
    """最小可用的 HEAD 响应桩"""

    def __init__(self, size=123, ctype="application/zip", status=200):
        self.status_code = status
        self.headers = {"Content-Length": str(size), "Content-Type": ctype}


@pytest.fixture
def release_mod():
    return release


def _entry(version="3.14.409", mode="full", size=123):
    return {
        "version": version,
        "package": {"mode": mode, "url": "packages/a.zip",
                    "sha256": "x", "size": size},
    }


def _patch_net(monkeypatch, entry, head=None):
    """把验证链路的两个外部调用打成桩；is_newer/resolve_package_url 用真实实现"""
    monkeypatch.setattr("core.updater.fetch_latest",
                        lambda *a, **k: dict(entry))
    monkeypatch.setattr("requests.head",
                        lambda *a, **k: head or _HeadResp(
                            size=int(entry["package"]["size"])))


def test_version_advanced_requires_client_update(release_mod, monkeypatch,
                                                 capsys):
    """正常版本前进：旧客户端必须判定需更新，验证全绿"""
    _patch_net(monkeypatch, _entry())
    release_mod.verify_online("3.14.409", "full", "3.14.380")
    out = capsys.readouterr().out
    assert "[OK] 旧客户端(3.14.380)判定需更新 = True" in out
    assert "线上验证全部通过" in out
    assert "[FAIL]" not in out


def test_force_same_version_skips_client_update(release_mod, monkeypatch,
                                                capsys):
    """回归：--force 同号重发，客户端不更新是预期结果，不得判失败"""
    _patch_net(monkeypatch, _entry())
    release_mod.verify_online("3.14.409", "full", "3.14.409",
                              allow_same=True)
    out = capsys.readouterr().out
    assert "[SKIP] 同号重发" in out
    assert "不会自动更新" in out
    assert "[FAIL]" not in out
    assert "ERROR" not in out


def test_same_version_without_force_still_fails(release_mod, monkeypatch,
                                                capsys):
    """守卫：未授权的同号重发仍要报错，不能因为改了 SKIP 就一律放行"""
    _patch_net(monkeypatch, _entry())
    with pytest.raises(SystemExit):
        release_mod.verify_online("3.14.409", "full", "3.14.409")
    out = capsys.readouterr().out
    assert "[FAIL] 旧客户端(3.14.409)判定需更新 = True" in out
    assert "线上验证存在失败项" in out


def test_same_version_branch_suffix_is_recognized(release_mod, monkeypatch,
                                                  capsys):
    """线上版本带分支后缀时按数字三段比较，仍应识别为同号"""
    _patch_net(monkeypatch, _entry())
    release_mod.verify_online("3.14.409", "full",
                              "3.14.409-refactor/UI-rebuild", allow_same=True)
    assert "[SKIP] 同号重发" in capsys.readouterr().out


def test_version_mismatch_still_fails_even_with_allow_same(
        release_mod, monkeypatch, capsys):
    """守卫：SKIP 分支不能掩盖 latest.json 没切换到期望版本的真故障"""
    _patch_net(monkeypatch, _entry(version="3.14.380"))
    with pytest.raises(SystemExit):
        release_mod.verify_online("3.14.409", "full", "3.14.409",
                                  allow_same=True)
    out = capsys.readouterr().out
    assert "[FAIL] 线上版本 = 3.14.380（期望 3.14.409）" in out


def test_package_size_mismatch_still_fails(release_mod, monkeypatch, capsys):
    """守卫：同号重发时包体大小/HTTP 校验依然生效"""
    _patch_net(monkeypatch, _entry(size=123), head=_HeadResp(size=1))
    with pytest.raises(SystemExit):
        release_mod.verify_online("3.14.409", "full", "3.14.409",
                                  allow_same=True)
    assert "[FAIL] 包体大小一致" in capsys.readouterr().out


@pytest.mark.parametrize("local,force", [
    ("3.14.408", True), ("3.14.409", False), ("bad-3.14.410", True),
])
def test_version_rejected_before_upload(local, force):
    with pytest.raises(SystemExit):
        release.check_version(local, "3.14.409", force)


def test_server_failure_stops_release(monkeypatch):
    def unavailable(*args):
        raise TimeoutError

    monkeypatch.setattr("core.updater.fetch_latest", unavailable)
    with pytest.raises(SystemExit):
        release.read_server_version()


def test_failed_build_restores_previous_dir(tmp_path, monkeypatch):
    app = tmp_path / "AutoWork"
    app.mkdir()
    (app / "version.json").write_bytes(b"previous")

    def fail_build(cmd):
        app.mkdir()
        (app / "version.json").write_bytes(b"partial")
        return 1

    monkeypatch.setattr(release, "DIST", str(app))
    monkeypatch.setattr(release, "run", fail_build)
    with pytest.raises(SystemExit):
        release.build()
    assert (app / "version.json").read_bytes() == b"previous"


def test_preview_skips_network_and_checks_local_version(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(release, "preflight", lambda **kw: None)
    monkeypatch.setattr(release, "validate_autowork", lambda path: None)
    monkeypatch.setattr(release, "read_local_version", lambda: "3.14.409-feature/test")
    monkeypatch.setattr(release, "read_server_version", lambda: pytest.fail("演练访问了线上版本"))
    monkeypatch.setattr(release, "publish", lambda *args: calls.append(args))
    monkeypatch.setattr(release, "OUT_DIR", str(tmp_path))
    options = ["release.py", "--skip-build", "--pack-only"]
    monkeypatch.setattr(sys, "argv", options)
    assert release.main() == 0
    assert calls[0][0] == "3.14.409"

    # 跳过构建时禁止改包外版本，否则客户端安装后还会提示同一更新。
    monkeypatch.setattr(sys, "argv", options + ["--version", "3.14.410"])
    with pytest.raises(SystemExit):
        release.main()
    assert len(calls) == 1

    preview = tmp_path / "preview" / "update_manifest_3.14.408.json"
    preview.parent.mkdir()
    preview.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", options + ["--incremental", "--base-version", "3.14.408"])
    assert release.main() == 0
    assert calls[-1][2:5] == ("incremental", str(preview), "3.14.408")


def test_same_version_rejects_old_zip_digest(tmp_path, monkeypatch):
    _patch_net(monkeypatch, _entry())
    package = tmp_path / "test.zip"
    package.write_bytes(b"new")
    with pytest.raises(SystemExit):
        release.verify_online("3.14.409", "full", "3.14.409", True, package)
