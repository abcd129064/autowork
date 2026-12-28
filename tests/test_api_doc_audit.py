# -*- coding: utf-8 -*-
"""API 文档审计工具准确性回归：声明口径判删除、作用域截断、继承/常量不冤枉。"""

import subprocess
import sys

import tools.api_doc_audit as ada


def test_real_api_md_passes_strict_gate():
    root = ada.ROOT
    r = subprocess.run(
        [sys.executable, "tools/api_doc_audit.py", "--strict"],
        cwd=root, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, f"--strict 门禁失败：\n{r.stdout[-2000:]}"


def test_non_module_h3_heading_resets_scope():
    text = (
        "### core.app_paths\n"
        "| `get_app_dir()` | `() -> str` | 路径 |\n"
        "### api_credentials 子结构（credentials.json）\n"
        "| `ssh_user` | `str` | 不是上一模块函数 |\n"
        "### REST API（web/aftersale_api/app.py）\n"
        "| `login()` | `() -> dict` | 也不是 |\n"
    )
    doc_syms, doc_order = ada.discover_doc_modules(text=text)
    assert doc_order == ["core.app_paths"]
    assert doc_syms["core.app_paths"] == {"get_app_dir"}


def test_constants_signals_imports_and_mixin_methods_not_marked_deleted(tmp_path):
    (tmp_path / "m.py").write_text(
        "from base_mod import BaseMixin\n"
        "class SigHolder:\n"
        "    value_changed = Signal(object)\n"
        "CONST_VAL = 123\n"
        "class Child(BaseMixin, SigHolder):\n"
        "    def own_method(self):\n"
        "        pass\n"
        "def public_func():\n"
        "    pass\n",
        encoding="utf-8")
    (tmp_path / "base_mod.py").write_text(
        "class BaseMixin:\n"
        "    def inherited_method(self):\n"
        "        return 1\n",
        encoding="utf-8")
    # code_symbols 依赖 ROOT 下相对路径解析 import；用仓库内 tools/_scratch 临时子目录验证真实跨文件继承
    import os
    scratch = os.path.join(ada.ROOT, "tools", "_scratch", "_audit_unit_cls")
    os.makedirs(scratch, exist_ok=True)
    try:
        with open(os.path.join(scratch, "base_m.py"), "w", encoding="utf-8") as f:
            f.write("class BaseMixin:\n    def inherited_method(self):\n        return 1\n")
        with open(os.path.join(scratch, "target_m.py"), "w", encoding="utf-8") as f:
            f.write(
                "from tools._scratch._audit_unit_cls.base_m import BaseMixin\n"
                "class SigHolder:\n"
                "    value_changed = 1\n"
                "CONST_VAL = 123\n"
                "class Child(BaseMixin, SigHolder):\n"
                "    def own_method(self):\n"
                "        pass\n"
                "def public_func():\n"
                "    pass\n")
        funcs, classes, attrs, imported = ada.code_symbols("tools/_scratch/_audit_unit_cls/target_m.py")
        docd = {"CONST_VAL", "value_changed", "inherited_method", "own_method", "public_func"}
        assert ada.find_deleted_symbols(docd, funcs, classes, attrs, imported) == []
        assert ada.find_deleted_symbols({"gone_func"}, funcs, classes, attrs, imported) == ["gone_func"]
    finally:
        for fn in ("base_m.py", "target_m.py"):
            p = os.path.join(scratch, fn)
            if os.path.isfile(p):
                os.remove(p)


def test_iter_source_modules_covers_subpackages():
    mods = ada.iter_source_modules()
    assert "windows.aftersale.form" in mods
    assert "windows.management.health_page" in mods
    assert "main_window.ui.appearance" in mods
