# -*- coding: utf-8 -*-
"""性能选项纯解析。"""

# 默认值：亚克力/动画开启，表格平滑滚动关闭，轻量 delegate 开启
_DEFAULTS = {
    "acrylic": True,
    "animation": True,
    "table_smooth": False,
    "lean_delegate": True,
}


def default_global_settings() -> dict:
    """返回全局性能开关默认值副本。"""
    return dict(_DEFAULTS)


def resolve_global_settings(data) -> dict:
    """把 perf 域配置 dict 解析为全局开关。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    data = data if isinstance(data, dict) else {}
    acrylic, animation, table_smooth = True, True, False
    legacy_off = data.get("performance_mode") in (True, "true")
    if "perf_acrylic" in data:
        acrylic = bool(data["perf_acrylic"])
    elif legacy_off:
        acrylic = False
    if "perf_animation" in data:
        animation = bool(data["perf_animation"])
    elif legacy_off:
        animation = False
    if "perf_table_smooth" in data:
        table_smooth = bool(data["perf_table_smooth"])
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    lean = data.get("perf_lean_delegate", True)
    lean = lean if isinstance(lean, bool) else str(lean) != "false"
    return {"acrylic": acrylic, "animation": animation,
            "table_smooth": table_smooth, "lean_delegate": lean}


def panel_overrides(data, keys: dict) -> dict:
    """从 perf 域 dict 提取面板级覆盖：{panel: bool}，未设置的面板不出现。"""
    data = data if isinstance(data, dict) else {}
    return {panel: bool(data[key]) for panel, key in keys.items() if key in data}


def effective_value(global_value, overrides, panel):
    """生效值：指定面板有覆盖则用覆盖，否则回退全局值。"""
    if panel and overrides and panel in overrides:
        return overrides[panel]
    return global_value
