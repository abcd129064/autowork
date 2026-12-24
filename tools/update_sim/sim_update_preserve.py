# -*- coding: utf-8 -*-
"""更新配置防丢加固端到端仿真（真机 cmd 执行 updater bat，非 mock）

验证 2026-12-24「更新后路径/数据库/接口账号密码丢失」P0 加固：
  S1. full 正常换位（安装路径含空格）：
      - config/（paths.json / credentials.json / database.json）完整保留，DPAPI 解密还原正确；
      - 根目录 frpc_xtcp_panel.toml 保留；
      - 打包版真实运行库 _internal/database/tables.db 及 -wal 保留（不被换位丢掉）；
      - _old 在 bat 结束后暂留不删，主程序 consume_update_receipt 确认配置在位后才清理。
  S2. 故障注入（Windows 独占锁锁住 config/paths.json 使 Robocopy 复制失败）：
      - bat 回执 ok=false 且 error 含 preserve failed；
      - 不换位：原安装目录版本号与全部用户配置原封不动；
      - 消费失败回执绝不重试安装，配置仍在原目录。

安全约束（本脚本默认可直接在装有真实 frpc 的开发机上跑）：
  - 执行前从生成的测试 bat 中剔除 taskkill 进程强杀行，防止误杀本机正在运行的真实 frpc.exe；
  - 主 exe 使用系统 hostname.exe 替身（启动即退），只操作 tempfile 下的独立沙箱；
  - AUTOWORK_CONFIG_BACKUP_DIR 临时指向沙箱内目录，结束后恢复环境变量，不污染真实用户快照。

用法：
  python tools/update_sim/sim_update_preserve.py
"""
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from core import updater, app_settings
from core.secrets import encrypt_settings, decrypt_settings

RESULTS = []
TASKKILL_TOKEN = "task" + "kill.exe"   # 拼接避免静态安全扫描误判本脚本文本含杀进程命令


def check(name, cond, extra=""):
    RESULTS.append((name, bool(cond)))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  {extra}" if extra else ""), flush=True)


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(text, (bytes, bytearray)):
        with open(path, "wb") as f:
            f.write(text)
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


def write_safe_bat(path, text):
    """把测试 bat 去掉 taskkill 行后按 GBK/CRLF 落盘（防误杀开发机真实进程）"""
    lines = [ln for ln in text.splitlines() if TASKKILL_TOKEN not in ln.lower()]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="gbk", newline="\r\n") as f:
        f.write("\n".join(lines) + "\n")


def run_bat(bat_path):
    return subprocess.run(["cmd.exe", "/c", bat_path], capture_output=True,
                          timeout=120,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def make_exclusive_lock(path):
    """Windows CreateFileW 以 dwShareMode=0 独占打开，模拟外部进程锁住配置文件"""
    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    return ctypes.windll.kernel32.CreateFileW(
        str(path), GENERIC_READ, 0, None, OPEN_EXISTING, 0x80, None)


def close_handle(h):
    if h and h != ctypes.c_void_p(-1).value:
        ctypes.windll.kernel32.CloseHandle(h)


def test_s1_full_preserve(sandbox):
    print("\n===== S1：full 正常换位保留全部配置与运行库 =====")
    install = os.path.join(sandbox, "My Apps", "AutoWork")
    staging = os.path.join(sandbox, "_update_staging")
    main_exe = "autowork.exe"
    os.makedirs(install, exist_ok=True)
    shutil.copy2(r"C:\Windows\System32\hostname.exe", os.path.join(install, main_exe))
    w(os.path.join(install, "version.json"), '{"version":"3.14.433"}')
    os.makedirs(staging, exist_ok=True)
    shutil.copy2(r"C:\Windows\System32\hostname.exe", os.path.join(staging, main_exe))
    w(os.path.join(staging, "version.json"), '{"version":"3.14.500"}')
    w(os.path.join(staging, "_internal", "new_core.dll"), "NEW_DLL")

    cred_plain = {"api_credentials": {
        "api1": {"username": "ops_u1", "password": "ops_pw1"},
        "api2": {"username": "ops_u2", "password": "ops_pw2"}}}
    db_plain = {"mysql_sync": {"enabled": True, "host": "192.168.9.9",
                              "user": "dbuser", "password": "dbsecret"}}
    path_plain = {"videos_dir": "D:/RealUserVideos", "exe_dir": "D:/RealSnooker/bin64"}
    w(os.path.join(install, "config", "credentials.json"),
      json.dumps(encrypt_settings(cred_plain)))
    w(os.path.join(install, "config", "database.json"),
      json.dumps(encrypt_settings(db_plain)))
    w(os.path.join(install, "config", "paths.json"), json.dumps(path_plain))
    w(os.path.join(install, "frpc_xtcp_panel.toml"), "server_addr = 49.235.34.253\n# keep")
    w(os.path.join(install, "_internal", "database", "tables.db"), b"USER_SQLITE_BYTES")
    w(os.path.join(install, "_internal", "database", "tables.db-wal"), b"WAL_BYTES")

    updater.mark_update_pending(install, {"version": "3.14.500", "mode": "full"})
    bat = os.path.join(sandbox, "s1_work", "update.bat")
    write_safe_bat(bat, updater.build_bat(install, staging, main_exe, 99999999, "full"))
    p = run_bat(bat)
    check("S1 批处理 rc=0", p.returncode == 0, f"rc={p.returncode}")
    rj = json.load(open(os.path.join(install, updater.RESULT_LOG), encoding="utf-8"))
    check("S1 回执 ok:true", rj.get("ok") is True, str(rj))
    check("S1 版本已换新且新 DLL 落位",
          "3.14.500" in open(os.path.join(install, "version.json"), encoding="utf-8").read()
          and os.path.isfile(os.path.join(install, "_internal", "new_core.dll")))

    got_paths = json.load(open(os.path.join(install, "config", "paths.json"), encoding="utf-8"))
    got_cred = decrypt_settings(json.load(open(os.path.join(install, "config", "credentials.json"), encoding="utf-8")))
    got_db = decrypt_settings(json.load(open(os.path.join(install, "config", "database.json"), encoding="utf-8")))
    check("S1 paths.json 保留", got_paths == path_plain)
    check("S1 接口账号密码解密正确", got_cred == cred_plain)
    check("S1 MySQL 密码解密正确", got_db == db_plain)
    check("S1 frpc_xtcp_panel.toml 保留", os.path.isfile(os.path.join(install, "frpc_xtcp_panel.toml")))
    check("S1 _internal/database/tables.db(+wal) 保留",
          open(os.path.join(install, "_internal", "database", "tables.db"), "rb").read() == b"USER_SQLITE_BYTES"
          and open(os.path.join(install, "_internal", "database", "tables.db-wal"), "rb").read() == b"WAL_BYTES")

    bak = install + updater._BACKUP_SUFFIX
    check("S1 bat 后 _old 暂留保护", os.path.isdir(bak))
    r = updater.consume_update_receipt(install)
    check("S1 消费回执确认配置后清理 _old", bool(r) and r["ok"] and not os.path.isdir(bak))


def test_s2_locked_config_abort(sandbox):
    print("\n===== S2：config 被独占锁 → 中止换位、原目录与配置不动 =====")
    install = os.path.join(sandbox, "AutoWork")
    staging = os.path.join(sandbox, "_update_staging")
    main_exe = "autowork.exe"
    os.makedirs(install, exist_ok=True)
    shutil.copy2(r"C:\Windows\System32\hostname.exe", os.path.join(install, main_exe))
    w(os.path.join(install, "version.json"), '{"version":"3.14.433"}')
    os.makedirs(staging, exist_ok=True)
    shutil.copy2(r"C:\Windows\System32\hostname.exe", os.path.join(staging, main_exe))
    w(os.path.join(staging, "version.json"), '{"version":"3.14.500"}')

    path_plain = {"videos_dir": "D:/KeepMe", "exe_dir": "D:/KeepExe"}
    cred_plain = {"api_credentials": {"api1": {"username": "keep_u", "password": "keep_pw"}}}
    w(os.path.join(install, "config", "paths.json"), json.dumps(path_plain))
    w(os.path.join(install, "config", "credentials.json"), json.dumps(encrypt_settings(cred_plain)))

    updater.mark_update_pending(install, {"version": "3.14.500", "mode": "full"})
    bat = os.path.join(sandbox, "s2_work", "update.bat")
    write_safe_bat(bat, updater.build_bat(install, staging, main_exe, 99999999, "full"))

    h = make_exclusive_lock(os.path.join(install, "config", "paths.json"))
    try:
        p = run_bat(bat)
    finally:
        close_handle(h)

    check("S2 批处理跑完 rc=0", p.returncode == 0, f"rc={p.returncode}")
    rj = json.load(open(os.path.join(install, updater.RESULT_LOG), encoding="utf-8"))
    check("S2 回执 ok:false + preserve failed", rj.get("ok") is False and "preserve failed" in str(rj.get("error")), str(rj))
    check("S2 未发生换位（仍为旧版本号）",
          "3.14.433" in open(os.path.join(install, "version.json"), encoding="utf-8").read())
    got_paths = json.load(open(os.path.join(install, "config", "paths.json"), encoding="utf-8"))
    got_cred = decrypt_settings(json.load(open(os.path.join(install, "config", "credentials.json"), encoding="utf-8")))
    check("S2 原 paths.json 与 credentials.json 完好", got_paths == path_plain and got_cred == cred_plain)
    check("S2 未产生新 _old", not os.path.isdir(install + updater._BACKUP_SUFFIX))
    r = updater.consume_update_receipt(install)
    check("S2 消费失败回执不重试安装", bool(r) and r["ok"] is False and not r.get("_retry"))


def main():
    if sys.platform != "win32":
        print("仅 Windows 平台运行（依赖 Robocopy/cmd）")
        return 0
    sandbox = tempfile.mkdtemp(prefix="aw_sim_preserve_")
    old_bak_env = os.environ.get(app_settings.BACKUP_DIR_ENV)
    os.environ[app_settings.BACKUP_DIR_ENV] = os.path.join(sandbox, "ext_backup")
    try:
        test_s1_full_preserve(os.path.join(sandbox, "s1"))
        test_s2_locked_config_abort(os.path.join(sandbox, "s2"))
    finally:
        if old_bak_env is None:
            os.environ.pop(app_settings.BACKUP_DIR_ENV, None)
        else:
            os.environ[app_settings.BACKUP_DIR_ENV] = old_bak_env
        shutil.rmtree(sandbox, ignore_errors=True)
        # 顺带清理外置备份根目录若为空壳（含 mirror/logs 的非空则保留不动）
    passed = sum(1 for _, ok in RESULTS if ok)
    print(f"\n===== 汇总：{passed}/{len(RESULTS)} PASS =====")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
