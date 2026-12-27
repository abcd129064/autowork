# -*- coding: utf-8 -*-
"""兼容壳：实现已下沉到 core/single_shot_video.py。"""
import sys

from core import single_shot_video as _impl

sys.modules[__name__] = _impl
