# -*- coding: utf-8 -*-
"""应用版本号：基于 git 分支与提交次数自动计算。"""

import json
import os
import subprocess
import sys

from core.app_paths import get_app_dir

# 主.次版本：手工维护
BASE_VERSION = "3.14"

# 视为"主分支"的名称：主分支版本号不带分支后缀
_MAIN_BRANCHES = {"main", "master"}

# 构建期写入的版本文件名；打包环境无 .git，版本号在构建机算好后落盘，运行时优先读它，避免恒为 {BASE}.0
VERSION_FILENAME = "version.json"


def _read_frozen_version() -> str:
    """冻结环境读 exe 旁 version.json 的 version 字段；失败返回空串。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        path = os.path.join(get_app_dir(), VERSION_FILENAME)
        # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        v = str(data.get("version") or "").strip()
        return v
    except Exception:
        return ""


def _git(*args) -> str:
    """在应用目录执行 git 命令，返回去尾输出；失败返回空串。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        out = subprocess.run(
            ["git", *args], cwd=get_app_dir(), capture_output=True,
            text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception:
        pass
    return ""


def get_branch_name() -> str:
    """当前分支名；detached HEAD / 非 git 环境返回空串。"""
    b = _git("rev-parse", "--abbrev-ref", "HEAD")
    return "" if b == "HEAD" else b


def get_commit_count() -> int:
    """当前分支累计提交次数；失败返回 0。"""
    try:
        return int(_git("rev-list", "--count", "HEAD") or 0)
    except ValueError:
        return 0


def get_app_version() -> str:
    """完整版本号：BASE.提交数[-分支]，如 2.5.114 或 2.5.114-ai_build。优先级：① 冻结环境 exe 旁 version.json。② git 实时计算；③ 回退 {BASE_VERSION}.0。"""
    if getattr(sys, "frozen", False):
        v = _read_frozen_version()
        if v:
            return v
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    v = f"{BASE_VERSION}.{get_commit_count()}"
    b = get_branch_name()
    if b and b not in _MAIN_BRANCHES:
        v += f"-{b}"
    return v


# APP_VERSION 惰性计算：导入期不跑 git 子进程首次属性访问才算并缓存。注意 `from core.version import APP_VERSION` 仍会立即触发计算——启动路径上的消费方应改为模块引用、用时取值
_APP_VERSION_CACHE = None


def __getattr__(name):
    global _APP_VERSION_CACHE
    if name == "APP_VERSION":
        if _APP_VERSION_CACHE is None:
            _APP_VERSION_CACHE = get_app_version()
        return _APP_VERSION_CACHE
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
