# -*- coding: utf-8 -*-
"""应用程序路径工具。"""

import sys
import os


def get_app_dir():
    """获取应用程序所在目录：开发环境：main.py 所在目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    # 开发环境：本文件位于 core/ 子目录，向上一级即项目根目录
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_resource_dir():
    """获取只读打包资源目录。- 打包环境：sys._MEIPASS。- 开发环境：与 get_app_dir() 相同。"""
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return get_app_dir()
