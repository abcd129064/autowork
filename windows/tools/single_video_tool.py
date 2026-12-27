# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/single_video_tool.py。"""
import sys

from core import single_video_tool as _impl

sys.modules[__name__] = _impl
