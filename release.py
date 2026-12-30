# -*- coding: utf-8 -*-
"""AutoWork 一键发布脚本：构建 → 版本校验 → 上传发布 → 线上验证

把 docs/auto_update_research.md §7.4 的发布 SOP 固化成一条命令。

用法（项目根目录执行）：
  # 标准全流程（构建 + 发布 + 验证），发布前会显示摘要并要确认
  # 先在环境中设置 AFT_SSH_PASS
  python release.py --notes "修复xxx；新增yyy"

  # 免确认（CI / 脚本化）
  python release.py --notes "..." --yes

  # 跳过构建，直接发布现有 dist/AutoWork
  python release.py --notes "..." --skip-build

  # 只演练：走完构建与校验，发布环节仅本地打包不上传
  python release.py --notes "..." --pack-only

  # 增量热修：自动以线上当前版本为基线（找 out/update_manifest_<线上版>.json）
  python release.py --notes "热修xxx" --incremental

全量演练不访问服务器，增量演练可用 --base-version 指定本地基线。
--force 只允许同号重发。线上清单切换后验证失败时，须核对实际发布状态。
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from build_exe import validate_autowork
from core.endpoints import DEFAULT_UPDATE_BASE_URL as _DEFAULT_UPDATE_URL

PY = sys.executable
DIST = os.path.join(ROOT, "dist", "AutoWork")
VERSION_JSON = os.path.join(DIST, "version.json")
OUT_DIR = os.path.join(ROOT, "out")
PUBLIC_BASE_URL = _DEFAULT_UPDATE_URL


def log(msg):
    print(f"[release] {msg}", flush=True)


def fail(msg, code=1):
    print(f"[release] ERROR: {msg}", flush=True)
    sys.exit(code)


def run(cmd, **kw):
    """跑子命令并透传输出，返回 returncode"""
    log("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, cwd=ROOT, **kw).returncode


# ==================== 1. 预检 ====================

def preflight(need_pass):
    if need_pass and not os.environ.get("AFT_SSH_PASS"):
        fail("未设置 AFT_SSH_PASS（上传需要 SSH 密码）。"
             "bash: AFT_SSH_PASS='***' python release.py ...\n"
             "         cmd: set AFT_SSH_PASS=*** 后再运行")
    if not os.path.isfile(os.path.join(ROOT, "build_exe.py")):
        fail("build_exe.py 不存在，请在项目根目录运行")
    # 在移动旧产物前加载 Qt，构建环境缺依赖时保留原目录。
    chk = subprocess.run([PY, "build_exe.py", "--qt-check"], cwd=ROOT,
                         capture_output=True, text=True, errors="replace", timeout=60)
    if chk.returncode != 0 or "qt-ok" not in (chk.stdout or ""):
        detail = ((chk.stdout or "").strip().splitlines()
                  + (chk.stderr or "").strip().splitlines())
        detail = " | ".join(detail[-4:]) if detail else "无输出"
        fail(f"当前解释器不可用于构建（{PY}）：{detail}\n"
             f"  请用项目标准环境重试（见 docs/Qt内联引导说明.md）：\n"
             f"  C:\\Users\\...\\.workbuddy\\binaries\\python\\envs\\default\\Scripts\\python.exe release.py ...")
    else:
        log(f"解释器自检通过：{PY.split(os.sep)[-1]} → {chk.stdout.strip()}")
    # git 状态提示（版本号 = BASE + 提交数，未提交的改动不会体现在版本里）
    try:
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
            text=True, timeout=15).stdout.strip()
        if dirty:
            n = len(dirty.splitlines())
            log(f"提示：工作区有 {n} 个未提交变更。版本号只由提交数决定，"
                f"未提交内容会打进包但不会让版本号前进。")
    except Exception:
        pass  # 无 git 环境（纯构建机）不阻塞


# ==================== 2. 构建 ====================

def build(version=""):
    log("==== 步骤 2/5：构建（约 6 分钟，AutoWork + AfterSale）====")
    # 构建失败时把半成品移开，原目录仍能用于下一次发布。
    stale = ""
    if os.path.isdir(DIST):
        stale = DIST.rstrip("\\/") + "_stale_" + time.strftime("%Y%m%d_%H%M%S")
        os.rename(DIST, stale)
        log(f"旧产物已挪开 → {os.path.basename(stale)}")

    try:
        cmd = [PY, "build_exe.py"]
        if version:
            cmd += ["--version", version]
        rc = run(cmd)
        if rc:
            fail(f"build_exe.py 失败（exit={rc}）")
        validate_autowork(DIST)
    except (OSError, SystemExit, KeyboardInterrupt):
        if stale:
            if os.path.exists(DIST):
                os.rename(DIST, stale + "_failed")
            os.rename(stale, DIST)
            log("已恢复旧版 AutoWork 目录")
        raise

    if stale:
        try:
            shutil.rmtree(stale, ignore_errors=False)
            log("旧产物备份已清理")
        except Exception:
            log(f"提示：旧备份 {os.path.basename(stale)} 自动清理未成功，"
                f"可手动删除（不影响发布）")


# ==================== 3. 版本校验 ====================

def read_local_version():
    with open(VERSION_JSON, encoding="utf-8") as f:
        info = json.load(f)
    v = str(info.get("version") or "").strip()
    if not v:
        fail("version.json 里 version 为空")
    log(f"本地产物版本：{v}（branch={info.get('branch')} "
        f"built_at={info.get('built_at')}）")
    return v


def numeric_version(v):
    """'3.11.276-refactor/fluent-window' → (3,11,276)，与 core/updater 同规则"""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(v or ""))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def release_number(value):
    """分支后缀只用于显示，文件名和线上比较只用数字三段。"""
    match = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)(?:-.+)?", value)
    if not match:
        fail(f"版本号格式错误：{value!r}")
    return match[1]


def read_server_version():
    """读取失败时停止发布，避免把网络故障当成首次发布。"""
    from core.updater import fetch_latest

    try:
        entry = fetch_latest(PUBLIC_BASE_URL, "autowork")
    except Exception as exc:
        fail(f"读取线上版本失败，已停止发布：{exc}")
    return release_number(str(entry.get("version") or ""))


def check_version(local_v, server_v, force):
    log("==== 步骤 3/5：版本校验 ====")
    version = release_number(local_v)
    if not server_v:
        return version
    log(f"线上或演练基线版本：{server_v}")
    lv, sv = numeric_version(version), numeric_version(release_number(server_v))
    if lv < sv:
        fail(f"本地版本 {local_v} 低于基线 {server_v}，已停止发布")
    if lv == sv:
        if not force:
            fail("版本号未前进，同号重发仅支持全量发布并加 --force")
        log("同号重发，已安装该版本的客户端不会自动更新")
    return version


# ==================== 4. 发布 ====================

def find_base_manifest(server_v, preview=False):
    """增量模式：找上一版（线上版）的 manifest 作基线"""
    name = f"update_manifest_{release_number(server_v)}.json"
    if preview:
        candidate = os.path.join(OUT_DIR, "preview", name)
        if os.path.isfile(candidate):
            return candidate
    p = os.path.join(OUT_DIR, name)
    if os.path.isfile(p):
        return p
    cands = sorted(glob.glob(os.path.join(OUT_DIR, "update_manifest_*.json")))
    if cands:
        fail(f"找不到线上版 {server_v} 的 manifest（{p}）。\n"
             f"         本地现有基线：{[os.path.basename(c) for c in cands]}\n"
             f"         可改用全量发布（去掉 --incremental）")
    fail(f"找不到增量基线 manifest，且 out/ 为空。请改用全量发布")


def publish(version, notes, mode, base_manifest, min_version,
            pack_only, yes):
    log("==== 步骤 4/5：发布 ====")
    output = os.path.join(OUT_DIR, "preview") if pack_only else OUT_DIR
    print("-" * 62)
    print(f"  发布版本   : {version}")
    print(f"  发布模式   : {mode}"
          + (f"（基线 {os.path.basename(base_manifest)}）" if base_manifest else ""))
    print(f"  产物目录   : dist/AutoWork")
    print(f"  更新说明   : {notes or '(空)'}")
    print(f"  目标       : {PUBLIC_BASE_URL}"
          + ("（--pack-only 仅本地打包，不上传）" if pack_only else ""))
    print("-" * 62)
    if not yes and not pack_only:
        ans = input("[release] 确认发布？(y/N) ").strip().lower()
        if ans not in ("y", "yes"):
            fail("已取消发布（线上未做任何改动）", code=0)

    cmd = [PY, os.path.join("tools", "deploy", "publish_update.py"),
           "--source", os.path.join("dist", "AutoWork"),
           "--version", version, "--mode", mode]
    if notes:
        cmd += ["--notes", notes]
    if base_manifest:
        cmd += ["--base-manifest", base_manifest]
    if min_version:
        cmd += ["--min-version", min_version]
    if pack_only:
        cmd.append("--pack-only")
    rc = run(cmd)
    if rc != 0:
        fail(f"publish_update.py 失败（exit={rc}），重试前请核对发布状态")
    return os.path.join(output, f"autowork-{version}-{mode}.zip")


# ==================== 5. 线上验证 ====================

def verify_online(version, mode, server_v_old, allow_same=False, package_path=None):
    """核对线上 latest.json 与包体；同号重发时不要求客户端判定需更新。

    --force 重发同号时线上版本没有前进，is_newer 必然为 False，
    这是预期结果而非发布失败。此时改为 SKIP 并显式提示业务后果，避免把
    已完成的发布误判成需要回滚。
    """
    log("==== 步骤 5/5：线上验证 ====")
    try:
        from core.updater import fetch_latest, is_newer, resolve_package_url
        import requests
    except Exception as e:
        fail(f"无法验证线上版本：{e}")

    same_version = bool(server_v_old) and \
        numeric_version(server_v_old) == numeric_version(version)
    ok = True
    try:
        entry = fetch_latest(PUBLIC_BASE_URL, "autowork")
    except Exception as e:
        fail(f"线上 latest.json 拉取失败：{e}")

    got = str(entry.get("version") or "")
    ok &= _assert(got == version, f"线上版本 = {got}（期望 {version}）")
    pkg = entry.get("package") or {}
    ok &= _assert(pkg.get("mode") == mode, f"发布模式 = {pkg.get('mode')}")
    # 同号重发时，版本和文件大小都可能相同，核对包摘要才能发现旧清单。
    if package_path:
        with open(package_path, "rb") as package:
            digest = hashlib.file_digest(package, "sha256").hexdigest()
        ok &= _assert(digest == pkg.get("sha256"), "线上清单与本地 ZIP 摘要一致")
    if server_v_old:
        if same_version and allow_same:
            print(f"  [SKIP] 同号重发：线上 {server_v_old} → {got}，"
                  f"客户端不触发更新（预期行为）", flush=True)
        else:
            ok &= _assert(is_newer(got, server_v_old),
                          f"旧客户端({server_v_old})判定需更新 = True")

    url = resolve_package_url(PUBLIC_BASE_URL, entry)
    try:
        r = requests.head(url, timeout=20, allow_redirects=True)
        ok &= _assert(r.status_code == 200, f"包体 HTTP {r.status_code} {url}")
        clen = int(r.headers.get("Content-Length") or 0)
        ok &= _assert(clen == int(pkg.get("size") or 0),
                      f"包体大小一致 = {clen / 1048576:.1f} MB")
        ok &= _assert("zip" in str(r.headers.get("Content-Type") or "").lower()
                      or "octet" in str(r.headers.get("Content-Type") or "").lower(),
                      f"Content-Type = {r.headers.get('Content-Type')}")
    except Exception as e:
        ok &= _assert(False, f"包体可达性检查异常：{e}")

    if not ok:
        fail("线上验证存在失败项，请检查上方输出（必要时回滚 latest.json）")
    if same_version and allow_same:
        log("线上验证通过（同号重发）：包体已上线，但已装该版本的客户端不会自动更新")
        log("  若需让客户端升级，请先让版本号前进（提交代码 → 重新构建 → 发布）")
    else:
        log("线上验证全部通过")
    log(f"客户端更新源：{PUBLIC_BASE_URL}/latest.json")


def _assert(cond, msg):
    print(f"  [{'OK' if cond else 'FAIL'}] {msg}", flush=True)
    return bool(cond)


# ==================== main ====================

def main():
    ap = argparse.ArgumentParser(
        description="AutoWork 一键发布：构建 → 校验 → 上传 → 线上验证")
    ap.add_argument("--notes", default="", help="更新说明（客户端弹窗展示）")
    ap.add_argument("--version", default="",
                    help="指定构建版本，跳过构建时须与产物版本一致")
    ap.add_argument("--skip-build", action="store_true",
                    help="跳过构建，直接发布现有 dist/AutoWork")
    ap.add_argument("--incremental", action="store_true",
                    help="增量发布（自动以线上当前版本的 manifest 为基线，"
                         "min-version 自动设为线上版本）")
    ap.add_argument("--pack-only", action="store_true",
                    help="只本地打包不上传（演练/自查）")
    ap.add_argument("--force", action="store_true",
                    help="允许全量重发同号版本")
    ap.add_argument("--yes", "-y", action="store_true", help="免确认直接发布")
    ap.add_argument("--base-version", default="", help="增量演练使用的本地基线版本")
    args = ap.parse_args()

    if args.base_version and not (args.pack_only and args.incremental):
        ap.error("--base-version 仅限 --pack-only --incremental")
    for value in (args.version, args.base_version):
        if value and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
            ap.error("版本号须为三段数字")
    if not args.notes and not args.pack_only and not args.yes:
        log("提示：未提供 --notes，客户端更新弹窗将没有说明文案")

    t0 = time.time()
    log("==== 步骤 1/5：预检 ====")
    preflight(need_pass=not args.pack_only)

    if not args.skip_build:
        build(args.version)
    else:
        log("==== 步骤 2/5：检查现有构建 ====")
        validate_autowork(DIST)

    local_v = read_local_version()
    if args.version and args.version != release_number(local_v):
        fail("--version 与产物 version.json 不一致，请重新构建")

    # 正式发布总是读取线上版本，演练可指定本地基线离线完成。
    server_v = args.base_version
    if not args.pack_only or (args.incremental and not server_v):
        server_v = read_server_version()
    version = check_version(local_v, server_v, args.force and not args.incremental)
    mode = "incremental" if args.incremental else "full"
    base_manifest = find_base_manifest(server_v, preview=bool(args.base_version)) if args.incremental else ""
    package = publish(version, args.notes, mode, base_manifest,
                      server_v if args.incremental else "", args.pack_only, args.yes)
    if args.pack_only:
        log(f"演练完成，未上传：{package}")
    else:
        verify_online(version, mode, server_v, allow_same=args.force, package_path=package)

    log(f"全部完成，用时 {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
