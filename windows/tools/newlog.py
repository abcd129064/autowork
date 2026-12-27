# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/newlog.py。"""
import sys

from core import newlog as _impl

if __name__ == "__main__":
    # python -m windows.tools.newlog 仍可独立运行；此时不能改写 sys.modules["__main__"]
    _impl.main(interactive=True)
else:
    sys.modules[__name__] = _impl
