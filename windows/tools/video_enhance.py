# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/video_enhance.py。"""
import sys

from core import video_enhance as _impl

sys.modules[__name__] = _impl
