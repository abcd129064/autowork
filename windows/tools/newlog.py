# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/newlog.py

worker 层要用这份纯逻辑，留在 windows 层会形成 workers → windows 的反向依赖。
这里把旧路径在 sys.modules 里直接指向实现模块，而不是逐个名字 re-export：
测试会 monkeypatch 模块属性，两个模块对象时打在旧路径上的桩对实现不生效。
"""
import sys

from core import newlog as _impl

if __name__ == "__main__":
    # python -m windows.tools.newlog 仍可独立运行；此时不能改写 sys.modules["__main__"]
    _impl.main(interactive=True)
else:
    sys.modules[__name__] = _impl
