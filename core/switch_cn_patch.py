# -*- coding: utf-8 -*-
"""SwitchButton 状态文本中文化补丁。"""

_patched = False


def patch_switch_cn_text():
    """SwitchButton 状态文本统一改为中文「开/关」。"""
    global _patched
    if _patched:
        return
    # 函数内导入：本模块必须可在 qfluentwidgets 导入前被 main.py 顶部引用而不提前触发 qfw 初始化
    from qfluentwidgets.components.widgets.switch_button import SwitchButton

    # 取描述符本体，不能写 SwitchButton.__init__：类属性访问会触发 __get__(None, cls) 得到 obj=None 的闭包，补丁再手动把 self 作为第一个位置参数传进去，singledispatch 的分派键就成了实例自身的类型，永远命中默认的 parent 重载且实参整体错位——SwitchButton("", card) 里的 "" 落到 parent 上，QWidget.__init__ 直接 ValueError
    _orig = SwitchButton.__dict__["__init__"]

    def _cn_init(self, *args, **kwargs):
        # 按实例绑定后 args 只剩用户实参，分派键才是第一个构造参数；旧版描述符若是普通函数，__get__ 同样给出绑定方法，两种实现都兼容
        _orig.__get__(self, type(self))(*args, **kwargs)
        # setOnText 内部触发 _updateText → label 按 checked 态刷新为中文
        self.setOnText("开")
        self.setOffText("关")

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    SwitchButton.__init__ = _cn_init
    _patched = True
