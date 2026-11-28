# -*- coding: utf-8 -*-
"""兼容壳：PivotPage / CardPage 的实现已下沉到 windows/pivot_page.py

四个 windows 面板以 PivotPage 为基类，实现留在主窗口层会让它们反向
import main_window。旧导入路径继续可用，导入到的是同一个类。
"""
from windows.pivot_page import CardPage, PivotPage

__all__ = ["PivotPage", "CardPage"]
