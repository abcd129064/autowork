# -*- coding: utf-8 -*-
"""分层守卫：用 AST 断言运行时代码不出现向上的 import

背景：B2 当时用一条 AST 断言保证 core 不 import windows，但只覆盖一层。之后
新增的面板又带进 windows → main_window 的反向依赖，没有任何检查能发现。本文件
把守卫推广到全部层；仍待处理的边登记在 KNOWN_EDGES，每消除一条就删一行。

判定口径：模块内任何位置的 Import / ImportFrom 都算，含函数内的延迟导入。
延迟导入只是把循环 import 推迟到运行期，依赖方向并没有变。
"""
import ast
import os
from functools import lru_cache

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 守卫覆盖的运行时包；vendor 是第三方绑定，不参与
PACKAGES = ("core", "database", "win_api", "workers", "windows", "main_window")

# 每个包不许 import 的上层包
FORBIDDEN = {
    "core": {"workers", "windows", "main_window"},
    "database": {"workers", "windows", "main_window"},
    "win_api": {"workers", "windows", "main_window"},
    "workers": {"windows", "main_window"},
    "windows": {"main_window"},
}

# 仍待处理的已知反向依赖，键为（相对路径, 目标包）：每消除一条就删一行
KNOWN_EDGES = {
    # 重排清单第 5 项：_trigger_merge_back 起合并 worker
    ("database/table_db.py", "workers"),
}


@lru_cache(maxsize=None)
def _import_tops(rel_path):
    """该模块 import 到的全部顶层包，含相对导入的解析"""
    with open(os.path.join(ROOT, rel_path), encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=rel_path)
    parts = rel_path[:-3].split("/")
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts = parts[:-1]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    found.add(node.module.split(".")[0])
                continue
            base = parts[:len(parts) - node.level + (1 if is_pkg else 0)]
            if node.module:
                base = base + node.module.split(".")
            if base:
                found.add(base[0])
    return frozenset(found)


def _violations(package, forbidden):
    """包内所有 .py 里指向 forbidden 的 import，返回 {(相对路径, 目标包)}"""
    out = set()
    for dp, dn, fn in os.walk(os.path.join(ROOT, package)):
        dn[:] = [d for d in dn if d != "__pycache__" and not d.endswith("_archive")]
        for f in fn:
            if not f.endswith(".py"):
                continue
            rel = os.path.relpath(os.path.join(dp, f), ROOT).replace("\\", "/")
            for target in _import_tops(rel) & forbidden:
                out.add((rel, target))
    return out


@pytest.mark.parametrize("package", sorted(FORBIDDEN))
def test_no_upward_imports(package):
    """下层包不得 import 上层包，已知待处理的边逐条登记"""
    found = _violations(package, FORBIDDEN[package])
    known = {edge for edge in KNOWN_EDGES if edge[0].split("/")[0] == package}
    assert not found - known, sorted(found - known)
    # 已消除的边必须从 KNOWN_EDGES 删掉，否则白名单会悄悄变宽
    assert not known - found, sorted(known - found)


@pytest.mark.parametrize("package", PACKAGES)
def test_runtime_never_imports_tools(package):
    """运行时代码不依赖开发脚本目录（AGENTS.md §3.2）"""
    assert not _violations(package, {"tools"})


ROOT_ENTRY_FILES = (
    "main.py", "autowork_with_table.py", "p2p.py", "video_ai_enhance.py",
)


@pytest.mark.parametrize("rel", ROOT_ENTRY_FILES)
def test_root_entry_modules_never_import_tools(rel):
    """PACKAGES 之外的根目录运行入口同样不得依赖 tools/。"""
    assert not (_import_tops(rel) & {"tools"})


# core 属基础层，不应反向 import database；现存唯一一条历史边登记在此，新增即失败
CORE_TO_DATABASE_EDGES = {
    ("core/wecom_clip.py", "database"),
}


def test_core_does_not_gain_database_imports():
    """冻结 core → database 的历史反向边，防止基础层继续向数据层渗透。"""
    found = _violations("core", {"database"})
    assert found == CORE_TO_DATABASE_EDGES, (
        "新增 core→database 边或白名单未清理", sorted(found ^ CORE_TO_DATABASE_EDGES))


# 跨 windows/<子面板> 私有符号（下划线开头）直接 import 的存量白名单；消除一条删一条，新增报错
KNOWN_CROSS_PANEL_PRIVATE = {
    ("windows/component_gallery/custom_catalog.py", "windows.management.common", "_ReadOnlySelectDelegate"),
    ("windows/component_gallery/qfw_catalog.py", "windows.management.widget_page", "_MediaPlayerDialog"),
    ("windows/remote_session/remote_hub.py", "windows.aftersale.common", "_style_cand_list"),
    ("windows/run_video/common.py", "windows.aftersale.common", "_default_creator"),
    ("windows/run_video/common.py", "windows.aftersale.common", "_hex_rgba"),
    ("windows/run_video/common.py", "windows.aftersale.common", "_inline_error"),
    ("windows/tools/dahua_camera.py", "windows.camera.camera_page", "_DIR_KEYS"),
    ("windows/tools/dahua_camera.py", "windows.camera.camera_page", "_PreviewCanvas"),
    ("windows/tools/dahua_camera.py", "windows.camera.camera_page", "_SerialCaller"),
}


def _cross_panel_private_imports():
    out = set()
    base = os.path.join(ROOT, "windows")
    for dp, dn, fn in os.walk(base):
        dn[:] = [d for d in dn if d != "__pycache__" and not d.endswith("_archive")]
        for f in fn:
            if not f.endswith(".py"):
                continue
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, ROOT).replace("\\", "/")
            parts = rel.split("/")
            if len(parts) < 3:
                continue
            my_panel = parts[1]
            with open(full, encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=rel)
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or node.level != 0 or not node.module:
                    continue
                mp = node.module.split(".")
                if len(mp) < 3 or mp[0] != "windows" or mp[1] == my_panel:
                    continue
                for alias in node.names:
                    if alias.name.startswith("_"):
                        out.add((rel, node.module, alias.name))
    return out


def test_no_new_cross_panel_private_imports():
    """ARCHITECTURE.md 禁止跨面板直接 import 内部模块：存量登记、增量拦截。"""
    found = _cross_panel_private_imports()
    assert found == KNOWN_CROSS_PANEL_PRIVATE, (
        "新增跨面板私有符号引用或白名单未清理",
        sorted(found - KNOWN_CROSS_PANEL_PRIVATE),
        sorted(KNOWN_CROSS_PANEL_PRIVATE - found))
