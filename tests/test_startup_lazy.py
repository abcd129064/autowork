# -*- coding: utf-8 -*-
"""启动懒加载回归（2026-12-21 启动优化 P0/P1）

锁定三条懒语义与两处关键路径契约：
- core.version.APP_VERSION 首次访问才计算（PEP 562），未知属性抛 AttributeError；
- paramiko 不在 core.utils / core.frp_remote / workers.network_workers 的
  导入链上（子进程干净解释器验证，避免被其他测试的导入污染）；
- _LazyHubContainer 首次可见才构建、构建一次缓存；_ensure_hub 失败不重试；
- main.py 闪屏 show 先于 qfw/主窗口重导入；日历预热延迟出构建关键路径。
MainWindow 整体构造不在单测里做（依赖真实配置/目录扫描），机制用
fake host 行为级验证 + 源码契约兜底。
"""
import importlib
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QApplication, QWidget, QLabel

_qapp = None


def _ensure_qapp():
    global _qapp
    _qapp = QApplication.instance() or QApplication(sys.argv[:1])
    return _qapp


@pytest.fixture(scope="module")
def qapp():
    return _ensure_qapp()


_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(_ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ==================== version 懒计算 ====================

def test_version_lazy_first_access():
    import core.version as v
    importlib.reload(v)  # 清掉其他测试可能留下的缓存，回到刚导入态
    try:
        assert v._APP_VERSION_CACHE is None
        ver = v.APP_VERSION
        assert isinstance(ver, str) and ver
        assert v._APP_VERSION_CACHE == ver
        assert v.APP_VERSION == ver  # 二次访问走缓存
    finally:
        importlib.reload(v)


def test_version_unknown_attr_raises():
    import core.version as v
    with pytest.raises(AttributeError):
        _ = v.NO_SUCH_ATTRIBUTE_XYZ


# ==================== paramiko 懒导入（干净子进程） ====================

def test_paramiko_not_on_import_chain():
    """导入核心模块与网络 worker 模块不得拉起 paramiko（约 0.4s 导入成本）"""
    code = (
        "import sys, json\n"
        "import core.utils\n"
        "import core.frp_remote\n"
        "import workers.network_workers\n"
        "import workers\n"
        "print(json.dumps({\n"
        "  'paramiko_loaded': 'paramiko' in sys.modules,\n"
        "  'available_flag': core.utils.PARAMIKO_AVAILABLE,\n"
        "  'network_submodule_loaded': 'workers.network_workers' in sys.modules,\n"
        "}))\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                          capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["paramiko_loaded"] is False
    # find_spec 探针：可用性为 True 但模块本体不加载
    assert data["available_flag"] is True


def test_workers_package_lazy_exports():
    """import workers 本身不连带网络子模块；按名访问才解析（PEP 562）"""
    code = (
        "import sys, json\n"
        "import workers\n"
        "before = 'workers.network_workers' in sys.modules\n"
        "cls = workers.TCPWorker\n"
        "after = 'workers.network_workers' in sys.modules\n"
        "print(json.dumps({'before': before, 'after': after,\n"
        "                  'name': cls.__name__}))\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.run([sys.executable, "-c", code], cwd=_ROOT,
                          capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["before"] is False
    assert data["after"] is True
    assert data["name"] == "TCPWorker"


# ==================== Hub 懒构建机制 ====================

def test_lazy_container_builds_once_on_show(qapp):
    from main_window.main_window import _LazyHubContainer
    host = QWidget()
    calls = []

    def _ensure(key):
        calls.append(key)
        container.layout().addWidget(QLabel("真 Hub"))

    host._ensure_hub = _ensure
    container = _LazyHubContainer("managementHub", host)
    try:
        assert container.objectName() == "managementHub"
        assert container.layout().count() == 0
        host.resize(600, 400)
        host.show()
        qapp.processEvents()  # singleShot(0) 的构建落在下一轮
        assert calls == ["managementHub"]
        assert container.layout().count() == 1
        # 再次显隐不重复构建
        host.hide()
        host.show()
        qapp.processEvents()
        assert calls == ["managementHub"]
    finally:
        host.close()


def test_lazy_container_skeleton_paint_smoke(qapp):
    """构建前 grab 不崩：占位骨架可绘制（只验几何不验像素）"""
    from main_window.main_window import _LazyHubContainer
    host = QWidget()
    host._ensure_hub = lambda key: None
    c = _LazyHubContainer("toolHub", host)
    try:
        host.resize(600, 400)
        c.resize(600, 400)  # 无布局托管时子控件默认零尺寸，grab 会得 null
        host.show()
        qapp.processEvents()
        pm = c.grab()
        assert not pm.isNull()
    finally:
        host.close()


def test_ensure_hub_cache_reparent_and_failure(qapp):
    """_ensure_hub：缓存 / 重父到容器 / _lazy_container 映射 / 失败不重试"""
    from main_window.main_window import MainWindow, _LazyHubContainer
    host = QWidget()
    container = _LazyHubContainer("k", host)
    factory_calls = []

    class _FakeWin:
        pass

    fw = _FakeWin()
    fw._hub_built = {}
    fw._hub_failed = set()
    fw._hub_containers = {"k": container}

    def _factory(key):
        factory_calls.append(key)
        return QLabel("hub")

    fw._hub_factory = _factory
    hub = MainWindow._ensure_hub(fw, "k")
    assert hub is not None
    assert MainWindow._ensure_hub(fw, "k") is hub  # 缓存
    assert factory_calls == ["k"]
    assert hub.parent() is container  # addWidget 重父
    assert hub._lazy_container is container
    assert container._requested is True

    # 失败路径：工厂抛异常 → 记入 _hub_failed，后续调用不再试
    def _bad_factory(key):
        factory_calls.append(key)
        raise RuntimeError("构建失败")

    fw._hub_factory = _bad_factory
    assert MainWindow._ensure_hub(fw, "bad") is None
    assert "bad" in fw._hub_failed
    assert MainWindow._ensure_hub(fw, "bad") is None
    assert factory_calls == ["k", "bad"]  # bad 只试一次
    host.close()


# ==================== 源码契约 ====================

def test_main_window_lazy_contracts():
    text = _read("main_window/main_window.py")
    assert "self._hub_built = {}" in text
    assert "self._hub_containers = {}" in text
    assert "self._hub_failed = set()" in text
    # 8 个 Hub 属性全部委托 _ensure_hub，不在启动期直接构造
    assert text.count("return self._ensure_hub(") >= 8
    # 构造期 parent 必须是 MainWindow（Hub 把 parent 存成 _win 调服务）
    factory = text.split("def _hub_factory(")[1].split("\n    def ")[0]
    assert "parent = self" in factory
    # switchTo 把真 Hub 映射回占位容器
    switch = text.split("def switchTo(")[1].split("\n    def ")[0]
    assert "_lazy_container" in switch
    # 日历预热移出构建关键路径
    assert "QTimer.singleShot(800, self._warmup_calendar_view)" in text


def test_shutdown_only_detaches_built_hubs():
    text = _read("main_window/shutdown.py")
    assert 'built = getattr(host, "_hub_built", None)' in text
    assert "built.values()" in text


def test_main_py_splash_before_heavy_imports():
    import re
    text = _read("main.py")
    head = text.split("def run_app(")[0]
    # 顶层不得有 qfw / 主窗口的真实 import（docstring/注释提及不算）
    assert not re.search(r"^\s*(?:from|import)\s+qfluentwidgets", head, re.M)
    assert not re.search(r"^\s*(?:from|import)\s+main_window", head, re.M)
    body = text.split("def run_app(")[1]
    i_splash = body.index("splash.show()")
    i_qfw = body.index("from qfluentwidgets import")
    i_mw = body.index("from main_window import MainWindow")
    assert i_splash < i_qfw < i_mw