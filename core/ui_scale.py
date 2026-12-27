# -*- coding: utf-8 -*-
"""启动期 DPI 缩放策略：应用内缩放 × 系统缩放叠加告警，只告警不阻断。"""

import os


def apply_dpi_scale(settings):
    """按合并配置 dict 应用 DPI 缩放；任何异常都静默，不阻断启动。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        scale = settings.get("dpi_scale", 100)
        if scale != 100:
            os.environ["QT_SCALE_FACTOR"] = str(scale / 100.0)
            # P1-2 叠加告警：系统缩放 ≥150% 时应用内缩放与之相乘，可把任何机器推入「未响应」量级。策略=告警不阻断：注册表探测系统缩放，命中则落连接日志 + 供设置页「界面缩放」行内提示
            try:
                from core.perf import (detect_system_scale_percent,
                                       set_dpi_stack_warning)
                sys_pct = detect_system_scale_percent()
                if sys_pct and sys_pct >= 150:
                    set_dpi_stack_warning(int(scale), sys_pct)
            except Exception:
                pass
    except Exception:
        pass
