# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/video_repair.py。"""
import sys

from core import video_repair as _impl

sys.modules[__name__] = _impl
