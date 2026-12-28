# -*- coding: utf-8 -*-
"""API.md 与实际代码的一致性审计（默认只读报告，rc=0；加 --strict 可启用门禁退出码）。

对比 docs/API.md 中登记的模块与符号和各模块 AST 实际符号，输出：
1. 文档中有、代码中已删的函数/类/属性（剔除常量、Signal、导入别名与继承方法等误报）
2. 代码中有、文档未登记的顶层公开函数/类
3. API.md 未覆盖的源码模块（递归覆盖全部子包）
4. 文档登记但找不到源文件的模块

用法：
    python tools/api_doc_audit.py [--json OUT] [--strict]
退出码：默认恒为 0（报告模式）；--strict 下 deleted 或 no_source 非空返回 1（这两项已清零，可作提交前门禁）。
"""
import ast
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
DOC = os.path.join(ROOT, "docs", "API.md")

LAYERS = ("core", "database", "workers", "main_window", "windows", "win_api")

# module -> 源文件相对路径
MODULE_FILES = {}

_COMMON_METHOD_NOISE = {
    "get", "set", "run", "start", "stop", "close", "load", "save",
    "init", "show", "test", "main", "emit",
}

# 模块小节标题：### core.app_paths 或 ### windows.xxx（中文备注），不匹配「### api_credentials 子结构…」
_H3_MODULE_RE = re.compile(
    r"^###\s+([a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*)\s*(?:（.*）)?\s*$")
_H2_PY_RE = re.compile(r"^##\s+([\w/]+\.py)(?:\s+.*)?$")


def _register(mod):
    path = mod.replace(".", "/") + ".py"
    if os.path.isfile(os.path.join(ROOT, path)):
        MODULE_FILES[mod] = path


def discover_doc_modules(text=None):
    """解析 API.md 登记的模块与符号；遇到非模块的 ##/### 标题立即清空当前模块作用域，防串模块。"""
    if text is None:
        with open(DOC, encoding="utf-8") as f:
            text = f.read()
    doc_syms = {}
    doc_mentions = {}
    doc_order = []
    cur = None
    for line in text.splitlines():
        if line.startswith("## ") or line.startswith("### "):
            cur = None
            m3 = _H3_MODULE_RE.match(line)
            m2 = _H2_PY_RE.match(line)
            if m3:
                mod = m3.group(1)
            elif m2:
                mod = m2.group(1)[:-3].replace("/", ".")
            else:
                continue
            cur = mod
            if mod not in doc_syms:
                doc_syms[mod] = set()
                doc_mentions[mod] = set()
                doc_order.append(mod)
                _register(mod)
            continue
        if cur is None:
            continue
        # 声明口径（用于 deleted 判定）：表格首列的函数签名 + #### 类 标题
        for m in re.finditer(r"^\|\s*`([A-Za-z_]\w*)\s*\(", line):
            doc_syms[cur].add(m.group(1))
        if line.startswith("#### 类"):
            for tok in re.findall(r"`([^`]+)`", line):
                if tok.isidentifier():
                    doc_syms[cur].add(tok)
            mc = re.match(r"^#### 类\s+([A-Za-z_]\w*)", line)
            if mc:
                doc_syms[cur].add(mc.group(1))
        # 提及口径（用于 undocumented 核销）：正文任意反引号 name(，避免正文引用过的接口被误报未登记
        for s in re.findall(r"`([A-Za-z_]\w*)\s*\(", line):
            doc_mentions[cur].add(s)
    # 内部额外字段挂到函数返回值里供 main 使用，不污染调用方的二返回值契约
    discover_doc_modules.last_mentions = doc_mentions
    return doc_syms, doc_order


_TREES = {}
_CLASSES_IN_FILE = {}


def _load_tree(rel_path):
    if rel_path not in _TREES:
        full = os.path.join(ROOT, rel_path)
        with open(full, encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=rel_path)
        _TREES[rel_path] = (tree, open(full, encoding="utf-8").read())
        cmap = {}
        for n in tree.body:
            if isinstance(n, ast.ClassDef):
                cmap[n.name] = n
        _CLASSES_IN_FILE[rel_path] = cmap
    return _TREES[rel_path]


def _rel_import_target(from_rel, level, module):
    """把相对 import 解析为仓库内目标文件相对路径（找不到返回 None）。"""
    parts = from_rel[:-3].split("/")
    is_pkg_init = parts[-1] == "__init__"
    if is_pkg_init:
        parts = parts[:-1]
    else:
        parts = parts[:-1]
    base_parts = parts[:len(parts) - (level - 1)] if level > 1 else parts
    if module:
        base_parts = base_parts + module.split(".")
    cand = "/".join(base_parts) + ".py"
    if os.path.isfile(os.path.join(ROOT, cand)):
        return cand
    pkg_init = "/".join(base_parts) + "/__init__.py"
    if os.path.isfile(os.path.join(ROOT, pkg_init)):
        return pkg_init
    return None


def _resolve_class_node(cls_name, from_rel, seen_files):
    """跨模块解析类定义节点（处理 from x import Y 一层转发）。"""
    if from_rel in seen_files:
        return None, None
    seen_files = seen_files | {from_rel}
    tree, _ = _load_tree(from_rel)
    for n in tree.body:
        if isinstance(n, ast.ClassDef) and n.name == cls_name:
            return n, from_rel
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                bound = a.asname or a.name
                if bound == cls_name and a.name != "*":
                    if n.level > 0:
                        tgt = _rel_import_target(from_rel, n.level, n.module)
                    elif n.module:
                        tgt = n.module.replace(".", "/") + ".py"
                        if not os.path.isfile(os.path.join(ROOT, tgt)):
                            tgt = n.module.replace(".", "/") + "/__init__.py"
                    else:
                        tgt = None
                    if tgt and os.path.isfile(os.path.join(ROOT, tgt)):
                        return _resolve_class_node(a.name, tgt, seen_files)
        if isinstance(n, ast.Import):
            for a in n.names:
                if (a.asname or a.name.split(".")[0]) == cls_name:
                    return None, None
    return None, None


def _methods_of_class(cls_node, from_rel, depth=0, seen=None):
    """收集类自身方法/属性以及沿基类继承的方法（含跨文件 Mixin）。"""
    seen = set(seen or set())
    key = (from_rel, cls_node.name)
    if key in seen or depth > 8:
        return {}
    seen.add(key)
    methods = {}
    bases = []
    for sub in cls_node.body:
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods[sub.name] = sub.lineno
        elif isinstance(sub, (ast.Assign, ast.AnnAssign)):
            targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
            for t in targets:
                if isinstance(t, ast.Name):
                    methods[t.id] = sub.lineno
    for b in cls_node.bases:
        bname = b.id if isinstance(b, ast.Name) else (b.attr if isinstance(b, ast.Attribute) else None)
        if not bname:
            continue
        # 先看本文件直接定义的基类，再看 import 进来的基类
        local_map = _CLASSES_IN_FILE.get(from_rel) or {}
        if not local_map and os.path.isfile(os.path.join(ROOT, from_rel)):
            _load_tree(from_rel)
            local_map = _CLASSES_IN_FILE.get(from_rel, {})
        base_cls = local_map.get(bname)
        base_rel = from_rel
        if base_cls is None:
            # 显式查 import 来源，避免误取同名类
            tree, _ = _load_tree(from_rel)
            for imp in tree.body:
                if isinstance(imp, ast.ImportFrom):
                    for a in imp.names:
                        if (a.asname or a.name) == bname:
                            tgt = (_rel_import_target(from_rel, imp.level, imp.module)
                                   if imp.level > 0 else
                                   (imp.module or "").replace(".", "/") + ".py")
                            if tgt and os.path.isfile(os.path.join(ROOT, tgt)):
                                base_cls, base_rel = _resolve_class_node(a.name, tgt, set())
            if base_cls is None:
                continue
        if base_cls is not None:
            methods.update(_methods_of_class(base_cls, base_rel, depth + 1, seen))
    # 本类方法覆盖父类同名方法（顺序不能反）
    own = {}
    for sub in cls_node.body:
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
            own[sub.name] = sub.lineno
        elif isinstance(sub, (ast.Assign, ast.AnnAssign)):
            for t in (sub.targets if isinstance(sub, ast.Assign) else [sub.target]):
                if isinstance(t, ast.Name):
                    own[t.id] = sub.lineno
    methods.update(own)
    return methods


def _assign_names(targets):
    out = set()
    for t in targets:
        if isinstance(t, ast.Name):
            out.add(t.id)
        elif isinstance(t, ast.Tuple) or isinstance(t, ast.List):
            out |= _assign_names(t.elts)
    return out


def code_symbols(path):
    """AST 提取顶层函数/类（含继承方法与 Signal 属性）、模块常量赋值、__getattr__ 动态名与导入名。

    返回 (funcs, classes, attrs, imported)，classes 值形如 (lineno, methods_dict)。
    """
    abs_path = path if os.path.isabs(path) else os.path.join(ROOT, path)
    rel = os.path.relpath(abs_path, ROOT).replace("\\", "/")
    tree, _src = _load_tree(rel)
    funcs, classes, attrs, imported = {}, {}, set(), set()
    has_getattr = False
    getattr_lines = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node.lineno
            if node.name == "__getattr__":
                has_getattr = True
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value.isidentifier():
                        attrs.add(sub.value)
                    elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load) and sub.id not in ("name",):
                        getattr_lines.add(sub.lineno)
        elif isinstance(node, ast.ClassDef):
            methods = _methods_of_class(node, rel)
            classes[node.name] = (node.lineno, methods)
        elif isinstance(node, ast.Assign):
            attrs |= _assign_names(node.targets)
        elif isinstance(node, ast.AnnAssign):
            attrs |= _assign_names([node.target])
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name != "*":
                    imported.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                imported.add(a.asname or a.name.split(".")[0])
    _ = has_getattr, getattr_lines
    return funcs, classes, attrs, imported


def iter_source_modules():
    """递归枚举六个运行层下全部非 __init__.py 源码模块（跳过 __pycache__ 与 _archive）。"""
    out = []
    for layer in LAYERS:
        d = os.path.join(ROOT, layer)
        if not os.path.isdir(d):
            continue
        for dp, dn, fn in os.walk(d):
            dn[:] = sorted(x for x in dn if x != "__pycache__" and not x.endswith("_archive"))
            for f in sorted(fn):
                if f.endswith(".py") and f != "__init__.py":
                    rel = os.path.relpath(os.path.join(dp, f), ROOT).replace("\\", "/")
                    out.append(rel[:-3].replace("/", "."))
    return out


def find_deleted_symbols(docd, funcs, classes, attrs, imported):
    """判断登记符号是否在当前模块中不存在（排除顶层/类常量、继承方法、Signal、导入别名）。"""
    gone = []
    for s in sorted(docd):
        if s in funcs or s in classes or s in attrs or s in imported:
            continue
        if any(s in methods for _, methods in classes.values()):
            continue
        if s in _COMMON_METHOD_NOISE:
            continue
        gone.append(s)
    return gone


def main():
    doc_syms, doc_order = discover_doc_modules()
    doc_mentions = getattr(discover_doc_modules, "last_mentions", doc_syms)
    report = {"deleted": {}, "undocumented": {}, "missing_modules": [], "no_source": []}
    for mod in doc_order:
        rel = MODULE_FILES.get(mod)
        if rel is None:
            if os.path.isdir(os.path.join(ROOT, mod.replace(".", "/"))):
                continue  # 包小节（类分布在多个子文件），不做单文件符号断言
            report["no_source"].append(mod)
            continue
        funcs, classes, attrs, imported = code_symbols(rel)
        gone = find_deleted_symbols(doc_syms[mod], funcs, classes, attrs, imported)
        if gone:
            report["deleted"][mod] = gone
        mentioned = doc_mentions.get(mod, set()) | doc_syms[mod]
        miss = [s for s in sorted(list(funcs) + list(classes))
                if not s.startswith("_") and s not in mentioned]
        if miss:
            report["undocumented"][mod] = miss

    doc_modules_set = set(doc_syms.keys())
    for mod in iter_source_modules():
        if mod not in doc_modules_set:
            report["missing_modules"].append(mod)

    out = json.dumps(report, ensure_ascii=False, indent=1)
    if "--json" in sys.argv:
        out_path = sys.argv[sys.argv.index("--json") + 1]
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(out)
        print(f"written -> {out_path}")
    print(out)
    if "--strict" in sys.argv and (report["deleted"] or report["no_source"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
