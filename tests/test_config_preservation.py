# -*- coding: utf-8 -*-
"""更新后配置丢失 P0 加固回归测试

覆盖：
- app_settings 原子写、.bak 备份与损坏自动回退、只读文件去只读重试；
- 写盘 PermissionError 记日志且不假报成功、原文件不动；
- 读盘 PermissionError / 无备份损坏时拒绝合并覆写（防残缺 dict 洗白原配置）；
- 外置镜像自动同步、更新前快照保留最近 5 份、config 缺失启动自愈（含从 _old 恢复）；
- 三处 UI 保存入口写失败返回 False / 弹 error 红条，绝不弹「已保存」；
- updater 回执结算 _old：成功且配置在才删、失败保留、缺配置先从 _old 抢救。

隔离：app_dir 由 monkeypatch 指向 tmp_path，AUTOWORK_CONFIG_BACKUP_DIR 由
tests/conftest.py 全局隔离到 tmp_path，绝不触碰真实 config/ 或 %LOCALAPPDATA%。
"""
import builtins
import json
import os
import stat
from types import SimpleNamespace

import pytest

import core.app_paths
import core.app_settings as fas
import core.updater as updater
from main_window.settings_mixin import SettingsMixin


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(core.app_paths, "get_app_dir", lambda: str(tmp_path))
    monkeypatch.setenv(fas.BACKUP_DIR_ENV, str(tmp_path / "_ext_backup"))
    fas.invalidate_cache()
    fas._migrated = False
    fas._recover_done = False
    yield tmp_path
    fas.invalidate_cache()
    fas._migrated = False
    fas._recover_done = False


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _read_log(env):
    p = env / "logs" / "autowork_conn.log"
    return p.read_text(encoding="utf-8") if p.is_file() else ""


# ==================== 1. 原子写与 .bak 备份恢复 ====================

def test_atomic_write_creates_bak_and_no_tmp_left(env):
    assert fas.set("videos_dir", r"D:\videos_v1") is True
    # 第二次写入：.bak 保存第一次的值，主文件是第二次的值
    assert fas.set("videos_dir", r"D:\videos_v2") is True
    cfg = env / "config"
    assert _read_json(cfg / "paths.json")["videos_dir"] == r"D:\videos_v2"
    assert _read_json(cfg / "paths.json.bak")["videos_dir"] == r"D:\videos_v1"
    assert not list(cfg.glob("*.tmp"))


def test_corrupt_main_falls_back_to_bak_and_recovers_on_next_write(env):
    fas.set("videos_dir", r"D:\good_v1")
    fas.set("videos_dir", r"D:\good_v2")   # 此时 .bak 里是 good_v1
    # 人为制造半截主文件（模拟断电/截断写坏）
    (env / "config" / "paths.json").write_text('{"videos_dir": "D:\\go', encoding="utf-8")
    fas.invalidate_cache()
    # 主文件损坏 → 自动从 .bak 读到 good_v1（不是默认路径、不是空）
    assert fas.get("videos_dir") == r"D:\good_v1"
    # 回退 .bak 非致命错误：下一次正常写入可以成功修复主文件
    assert fas.set("videos_dir", r"D:\healed") is True
    assert _read_json(env / "config" / "paths.json")["videos_dir"] == r"D:\healed"


# ==================== 2. 权限失败不静默、防洗白 ====================

def test_write_permission_error_returns_false_keeps_file_and_logs(env, monkeypatch):
    fas.set("videos_dir", r"D:\original")
    original_bytes = (env / "config" / "paths.json").read_bytes()
    cfg_dir = os.path.normcase(str(env / "config"))

    real_open = builtins.open

    def deny_cfg_write(file, mode="r", *a, **kw):
        # 模拟目录无写权限：目录内任何写模式创建/打开都抛 PermissionError
        fpath = os.path.normcase(os.path.abspath(os.fspath(file)))
        if os.path.dirname(fpath) == cfg_dir and ("w" in mode or "a" in mode):
            raise PermissionError(13, "Permission denied (simulated dir ACL)", fpath)
        return real_open(file, mode, *a, **kw)

    monkeypatch.setattr(builtins, "open", deny_cfg_write)
    try:
        ok = fas.set("videos_dir", r"E:\should_not_land")
    finally:
        monkeypatch.setattr(builtins, "open", real_open)

    assert ok is False
    assert (env / "config" / "paths.json").read_bytes() == original_bytes
    log = _read_log(env)
    assert "[CFG]" in log and "PermissionError" in log and "paths.json" in log


def test_readonly_attribute_cleared_and_saved(env):
    fas.set("videos_dir", r"D:\before")
    p = env / "config" / "paths.json"
    os.chmod(str(p), stat.S_IREAD)   # 真实只读属性：直接 open(...,'w') 或 os.replace 会被拒
    try:
        ok = fas.set("videos_dir", r"D:\after_readonly")
        assert ok is True
        assert _read_json(p)["videos_dir"] == r"D:\after_readonly"
    finally:
        os.chmod(str(p), stat.S_IWRITE | stat.S_IREAD)


def test_unreadable_main_without_bak_blocks_overwrite(env, monkeypatch):
    # 直接在磁盘放入用户配置（无 .bak），再模拟读权限被拒
    cfg = env / "config"
    cfg.mkdir(parents=True)
    user_data = {"videos_dir": r"D:\user_real_videos", "exe_dir": r"D:\user_exe"}
    (cfg / "paths.json").write_text(json.dumps(user_data), encoding="utf-8")
    fas.invalidate_cache()

    real_open = builtins.open
    target = os.path.normcase(str((cfg / "paths.json").resolve()))

    def deny_read_main(file, mode="r", *a, **kw):
        if os.path.normcase(os.path.abspath(os.fspath(file))) == target and "r" in mode:
            raise PermissionError(13, "Permission denied read (simulated ACL)", target)
        return real_open(file, mode, *a, **kw)

    monkeypatch.setattr(builtins, "open", deny_read_main)
    try:
        # get 返回空（带默认值），但更重要的是随后的 set 被拒绝写盘，不能把原文件覆盖
        assert fas.get("videos_dir") is None
        assert fas.set("videos_dir", r"E:\new_val") is False
        assert fas.set("font_size", 16) is True   # 其他正常域不受影响
        assert fas.remove("videos_dir") is False
    finally:
        monkeypatch.setattr(builtins, "open", real_open)

    # 权限恢复重读：原磁盘文件里的路径和 exe_dir 一个键都没被洗掉
    fas.invalidate_cache()
    assert fas.get("videos_dir") == r"D:\user_real_videos"
    assert fas.get("exe_dir") == r"D:\user_exe"
    assert "PermissionError" in _read_log(env)


# ==================== 3. 外置快照、镜像与启动自愈 ====================

def test_snapshot_for_update_keeps_latest_5_and_copies_toml(env):
    fas.set("videos_dir", r"D:\snap_videos")
    (env / "frpc_xtcp_panel.toml").write_text("server_addr = 1.2.3.4", encoding="utf-8")
    dirs = [fas.snapshot_for_update(str(env)) for _ in range(7)]
    base = env / "_ext_backup" / "pre_update"
    kept = sorted(p.name for p in base.iterdir() if p.is_dir())
    assert len(kept) == 5
    # 最新 5 份保留（按定长时间戳字典序即时间序），最老的 2 份已删除
    assert sorted(os.path.basename(d) for d in dirs[2:]) == kept
    # 抽查快照内容完整（含根目录 frp 配置）
    sample = base / kept[-1]
    assert (sample / "config" / "paths.json").is_file()
    assert (sample / "frpc_xtcp_panel.toml").read_text(encoding="utf-8") == \
        "server_addr = 1.2.3.4"


def test_self_heal_from_mirror_when_config_wiped_without_old_dir(env):
    """模拟旧版 bat 更新把 config 弄丢且连 _old 都删了：从外置 mirror 自愈恢复"""
    fas.set("videos_dir", r"D:\user_custom_videos")
    fas.set("api_credentials", {"api1": {"username": "u1", "password": "p1"}})
    mirror = env / "_ext_backup" / "mirror"
    assert (mirror / "paths.json").is_file()   # 每次写盘已自动同步镜像

    # 最坏情况：config 整个没了，也没有 _old（旧版 bat cleanup 删掉），
    # 但目录里有本次更新的 .update-pending / update_result.log 痕迹（真实更新重启特征）
    import shutil
    shutil.rmtree(str(env / "config"))
    (env / updater.RESULT_LOG).write_text('{"ok": true}', encoding="utf-8")
    fas.invalidate_cache()
    fas._migrated = False
    fas._recover_done = False

    # 首次读配置触发 _ensure_migrated → 启动自愈
    assert fas.get("videos_dir") == r"D:\user_custom_videos"
    assert fas.get("api_credentials")["api1"]["username"] == "u1"


def test_self_heal_from_old_install_dir_also_restores_frp_toml(env, tmp_path_factory):
    app = tmp_path_factory.mktemp("install") / "AutoWork"
    old_cfg = app.parent / "AutoWork_old" / "config"
    old_cfg.mkdir(parents=True)
    (old_cfg / "paths.json").write_text(
        json.dumps({"videos_dir": r"F:\old_videos"}), encoding="utf-8")
    (app.parent / "AutoWork_old" / "frpc_xtcp_panel.toml").write_text(
        "toml-content", encoding="utf-8")
    app.mkdir()

    import core.app_paths as ap
    orig = core.app_paths.get_app_dir
    core.app_paths.get_app_dir = lambda: str(app)
    fas.invalidate_cache()
    fas._migrated = False
    fas._recover_done = False
    try:
        assert fas.get("videos_dir") == r"F:\old_videos"
        assert (app / "frpc_xtcp_panel.toml").read_text(encoding="utf-8") == "toml-content"
    finally:
        core.app_paths.get_app_dir = orig


def test_main_startup_order_migrate_then_get_recovers_before_legacy(env):
    """真实启动顺序 main.py：先 migrate_legacy() 再 get_merged() 也必须先完成自愈。

    场景：更新后 config/ 丢了、_old/config 有用户新配置；同时目录里还留着一份旧
    settings.json（含旧的 videos_dir 默认值 + 独有键 web_port）。
    期望：videos_dir 用 _old 恢复的用户值（不被 legacy 覆盖），独有键 web_port 正常迁移。
    """
    import os as _os
    import shutil
    # _old 目录名固定为 app_dir + '_old'（与 updater._BACKUP_SUFFIX 一致）
    old_cfg_dir = _os.path.join(str(env) + "_old", "config")
    _os.makedirs(old_cfg_dir, exist_ok=True)
    with open(_os.path.join(old_cfg_dir, "paths.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"videos_dir": "D:/recovered_user_videos"}))
    # 旧 settings.json 里有一份过时的 videos_dir 和一个独有键
    (env / "settings.json").write_text(json.dumps({
        "videos_dir": "C:/stale_legacy_videos", "web_port": 8787}), encoding="utf-8")
    # 确保当前 app_dir/config 不存在
    shutil.rmtree(str(env / "config"), ignore_errors=True)

    # 完全复刻 main.py 启动顺序：先显式 migrate_legacy()，再 get_merged()
    fas.migrate_legacy()
    merged = fas.get_merged()
    assert merged["videos_dir"] == "D:/recovered_user_videos"
    assert merged["web_port"] == 8787
    # 迁移后旧 settings.json 正常改名为 .bak
    assert not (env / "settings.json").is_file()
    assert (env / "settings.json.bak").is_file()


def test_dev_dir_without_update_trace_not_polluted_by_mirror(env):
    """非 frozen 开发目录且无更新痕迹时：即使外置 mirror 有内容也不擅自恢复"""
    mdir = env / "_ext_backup" / "mirror"
    mdir.mkdir(parents=True)
    (mdir / "paths.json").write_text(
        json.dumps({"videos_dir": r"Z:\should_not_inject"}), encoding="utf-8")
    assert fas.get("videos_dir") is None
    assert not (env / "config").exists()


# ==================== 4. 三处 UI 保存入口拦截假保存 ====================

class _FakeHost(SettingsMixin):
    DEFAULT_PATHS = SettingsMixin.DEFAULT_PATHS

    def __init__(self):
        self._settings_cache = {}
        self.logs = []
        self.bars = []

    def _append_log(self, text):
        self.logs.append(text)

    def _show_info_bar(self, msg, kind="info"):
        self.bars.append((kind, msg))


def test_settings_mixin_save_failure_pops_error_and_returns_false(monkeypatch):
    from core import app_settings
    monkeypatch.setattr(app_settings, "set", lambda k, v: False)
    monkeypatch.setattr(app_settings, "get_merged", lambda: {})
    h = _FakeHost()
    assert h._save_settings({"videos_dir": r"D:\x"}) is False
    assert h.bars and h.bars[-1][0] == "error"
    assert "写入磁盘失败" in h.bars[-1][1]

    monkeypatch.setattr(app_settings, "set", lambda k, v: True)
    assert h._save_settings({"videos_dir": r"D:\ok"}) is True


def test_admin_settings_page_on_save_no_success_bar_when_write_fails(monkeypatch):
    import windows.management.settings_page as sp
    errs = []

    class _Edit:
        def __init__(self, t=""): self._t = t
        def text(self): return self._t

    fake = SimpleNamespace(
        _user_edits={"api1": _Edit("u1"), "api2": _Edit("u2")},
        _pass_edits={"api1": _Edit("p1"), "api2": _Edit("p2")},
        _source_combo=SimpleNamespace(currentIndex=lambda: 0),
        _SOURCE_OPTIONS=sp.AdminSettingsPage._SOURCE_OPTIONS,
        _edit_upload_host=None,
    )
    monkeypatch.setattr(sp, "_save_settings", lambda d: False)
    monkeypatch.setattr(sp, "show_info_bar",
                        lambda msg, kind, **kw: errs.append((kind, kw.get("title"))))
    sp.AdminSettingsPage._on_save(fake)
    assert errs == [("error", "保存失败")]


def test_mysql_sync_card_on_save_no_success_when_write_fails(monkeypatch):
    import windows.mysql_sync_card as msc
    events = []
    monkeypatch.setattr(msc, "_save_settings", lambda d: False)
    monkeypatch.setattr(msc, "show_info_bar",
                        lambda msg, kind, **kw: events.append(("bar", kind)))
    monkeypatch.setattr(msc.backend, "invalidate_mysql_settings_cache",
                        lambda: events.append(("invalidate",)))
    fake = SimpleNamespace(_collect_cfg=lambda: {"host": "h", "password": "p"})
    msc.MysqlSyncCard._on_save(fake)
    assert ("bar", "error") in events
    assert ("bar", "success") not in events


# ==================== 5. updater 回执结算 _old ====================

def test_settle_bak_dir_kept_on_failure_and_removed_on_ok(tmp_path):
    d = str(tmp_path)
    install = tmp_path / "AutoWork"
    (install / "config").mkdir(parents=True)
    (install / "config" / "paths.json").write_text('{"videos_dir": "D:/ok"}')
    bak = tmp_path / "AutoWork_old"
    (bak / "config").mkdir(parents=True)
    (bak / "config" / "old.json").write_text("{}")

    # 失败回执：_old 保留
    updater.mark_update_pending(str(install), {"version": "9.9.9"})
    (install / updater.RESULT_LOG).write_text('{"ok": false, "error": "boom"}', encoding="utf-8")
    r = updater.consume_update_receipt(str(install))
    assert r["ok"] is False and bak.is_dir()

    # 成功回执且当前 config 在：_old 清理，当前 config 不动
    updater.mark_update_pending(str(install), {"version": "9.9.9"})
    (install / updater.RESULT_LOG).write_text('{"ok": true}', encoding="utf-8")
    r2 = updater.consume_update_receipt(str(install))
    assert r2["ok"] is True and not bak.exists()
    assert (install / "config" / "paths.json").is_file()


def test_settle_bak_dir_rescues_config_before_cleanup(tmp_path):
    install = tmp_path / "AutoWork"
    install.mkdir()
    bak = tmp_path / "AutoWork_old"
    (bak / "config").mkdir(parents=True)
    (bak / "config" / "paths.json").write_text(
        json.dumps({"videos_dir": "D:/rescued"}), encoding="utf-8")
    # 当前安装目录 config 缺失，但回执 ok=True → 先从 _old 抢救再清理 _old
    updater.mark_update_pending(str(install), {"version": "9.9.9"})
    (install / updater.RESULT_LOG).write_text('{"ok": true}', encoding="utf-8")
    updater.consume_update_receipt(str(install))
    assert not bak.exists()
    assert _read_json(install / "config" / "paths.json")["videos_dir"] == "D:/rescued"
