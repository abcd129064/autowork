# -*- coding: utf-8 -*-
"""性能选项管理模块 —— 细粒度运行时开关，切换即时生效，无需重启。"""

from core import (app_settings, perf_diagnostics, perf_patch_acrylic,
    perf_patch_dialog, perf_patch_menu, perf_patch_mica, perf_patch_switch,
    perf_patch_table_hover, perf_patch_table_scroll, perf_settings)

# 模块级运行时状态：None 是「尚未加载」而不是 False，用来区分「用户关掉了」与「还没读过配置」；一旦写入 True/False 就不再回读，绘制路径不必碰磁盘
_acrylic_enabled: bool | None = None
_animation_enabled: bool | None = None
_table_smooth_enabled: bool | None = None
_lean_delegate_enabled: bool | None = None

# 表格平滑滚动的「面板级覆盖」：面板开关单独影响各自面板，未设置则回退全局。key 为面板标识，value 为 settings.json 字段名；用标识而不是字段名做键，调用方因此不必知道配置键长什么样，改名只动这一张表
_PANEL_TABLE_KEYS = {
    "aftersale": "perf_table_smooth_aftersale",   # 售后面板
    "video":     "perf_table_smooth_video",       # 跑视频面板
    "payment": "perf_table_smooth_payment",
    "management": "perf_table_smooth_management", # 管理面板
    "remote":    "perf_table_smooth_remote",      # 远程会话
}
_panel_table_overrides: dict | None = None  # {panel: bool}，None=尚未加载

# 弹出动画的「面板级覆盖」：与表格平滑滚动同模型
_PANEL_ANIMATION_KEYS = {
    "aftersale": "perf_animation_aftersale",   # 售后面板
    "video":     "perf_animation_video",       # 跑视频面板
}
_panel_animation_overrides: dict | None = None  # {panel: bool}，None=尚未加载

# 这些缓存只由 GUI 线程读写，因此不加锁；将来若有后台线程读开关，必须改成锁或一次性快照，否则会读到半更新的组合

# 面板窗口类名 → 面板标识。用类名字符串而不是 import 面板类：core 层不能反向依赖 windows 层，否则启动即循环导入，未装 qfluentwidgets 的解释器也会连 perf 都 import 不了
_PANEL_WINDOW_CLASSES = {
    "AftersalePanelWindow": "aftersale",
    "LedgerPanelWindow": "video",
    "ManagementPanelWindow": "management",
    "PaymentWindow": "payment",
    "PaymentHub": "payment",
    "TunnelPanelWindow": "remote",
    "ConnDiagPanel": "remote",
}

# HubPopoutWindow 一个窗口类可承载不同 Hub，不能静态写死在 _PANEL_WINDOW_CLASSES；按其 self.hub.objectName() 映射，保证弹出窗外层导航与内嵌 Pivot 读同一面板动画开关
_HUB_POPOUT_PANEL_KEYS = {
    "aftersaleHub": "aftersale",
    "ledgerHub": "video",
    "managementHub": "management",
    "paymentHub": "payment",
}


def _load_perf_settings():
    """从配置门面 perf 域加载性能选项。"""
    global _acrylic_enabled, _animation_enabled, _table_smooth_enabled
    global _lean_delegate_enabled
    try:
        cfg = perf_settings.resolve_global_settings(
            app_settings.get_domain("perf"))
    except Exception:
        cfg = perf_settings.default_global_settings()
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    _acrylic_enabled = cfg["acrylic"]
    _animation_enabled = cfg["animation"]
    _table_smooth_enabled = cfg["table_smooth"]
    _lean_delegate_enabled = cfg["lean_delegate"]


def is_acrylic_enabled() -> bool:
    """亚克力效果是否启用。"""
    if _acrylic_enabled is None:
        _load_perf_settings()
    return _acrylic_enabled


def is_animation_enabled() -> bool:
    """菜单弹出动画是否启用。"""
    if _animation_enabled is None:
        _load_perf_settings()
    return _animation_enabled


def is_table_smooth_scroll_enabled() -> bool:
    """TableWidget 平滑滚动动画是否启用。"""
    if _table_smooth_enabled is None:
        _load_perf_settings()
    return _table_smooth_enabled


def set_table_smooth_scroll_enabled(enabled: bool):
    """设置表格平滑滚动开关并立即持久化到 settings.json。只改内存值与配置，不动已打开的表格：刷新界面由调用方随后调 apply_table_smooth_globally，这样批量改多个开关时不必每改一项就全量重刷。"""
    global _table_smooth_enabled
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    _table_smooth_enabled = bool(enabled)
    _persist("perf_table_smooth", _table_smooth_enabled)


# 面板级覆盖

def _load_panel_table_overrides():
    """从配置门面 perf 域加载各面板的平滑滚动覆盖值。未设置的面板不进 dict，是 effective_value 区分「显式 False」与「没配过」的前提；若用 None 占位，两者就混在一起，面板再也回不到跟随全局。"""
    global _panel_table_overrides
    try:
        ov = perf_settings.panel_overrides(
            app_settings.get_domain("perf"), _PANEL_TABLE_KEYS)
    except Exception:
        ov = {}
    _panel_table_overrides = ov


def get_table_smooth(panel: str | None = None) -> bool:
    """生效的表格平滑滚动：指定面板优先读其覆盖值，未设置回退全局开关。全局值未加载时先加载；面板覆盖按需加载，主界面等不带 panel 的路径因此不必再读一次配置文件。"""
    if _table_smooth_enabled is None:
        _load_perf_settings()
    if panel and _panel_table_overrides is None:
        _load_panel_table_overrides()
    return perf_settings.effective_value(
        _table_smooth_enabled, _panel_table_overrides, panel)


def set_table_smooth(panel: str | None, enabled: bool | None):
    """设置面板级或全局平滑滚动开关并持久化：panel 非空且 enabled=None 表示清除该面板的覆盖：运行时缓存与落盘键一并移除，回到跟随全局。"""
    global _panel_table_overrides
    if panel:
        if _panel_table_overrides is None:
            _load_panel_table_overrides()
        if enabled is None:
            # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
            _panel_table_overrides.pop(panel, None)
            key = _PANEL_TABLE_KEYS.get(panel)
            if key:
                try:
                    app_settings.remove(key)
                except Exception:
                    pass
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        enabled = bool(enabled)
        _panel_table_overrides[panel] = enabled
        key = _PANEL_TABLE_KEYS.get(panel)
        if key:
            _persist(key, enabled)
    else:
        set_table_smooth_scroll_enabled(bool(enabled))


class _AftersaleSmoothController:
    """时间驱动滚轮平滑控制器。"""

    DURATION_WHEEL_MS = 150
    DURATION_TRACKPAD_MS = 90
    TICK_MS = 8

    def __init__(self, widget, vertical: bool = True):
        from PySide6.QtCore import QTimer, QElapsedTimer, Qt
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self.widget = widget
        self.vertical = vertical
        self.enabled = False
        self.target_value = None
        self._start_value = 0
        self._duration = self.DURATION_WHEEL_MS
        self._last_sent = None
        self._max_t = 0.0
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(widget)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        # tick 间隔对齐屏幕刷新率：原先固定 8ms 在 60Hz 屏上每秒发 125 次 setValue，约一半写入落在同一 vsync 内不会上屏，白做整视口光栅
        self._tick_ms = self._refresh_tick_ms(widget)
        self._timer.setInterval(self._tick_ms)
        self._timer.timeout.connect(self._tick)
        # 供外部主动控制的标记位，模块级 stop/is_animating 直接读取
        self.animating = False

    @staticmethod
    def _refresh_tick_ms(widget) -> int:
        """按当前屏幕 refreshRate 求 tick 毫秒间隔。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            scr = widget.screen() if hasattr(widget, "screen") else None
            hz = float(scr.refreshRate()) if scr is not None else 60.0
            if hz <= 0:
                hz = 60.0
            return max(4, min(16, int(round(1000.0 / hz))))
        except Exception:
            return 16

    def _bar(self):
        if self.vertical:
            return self.widget.verticalScrollBar()
        return self.widget.horizontalScrollBar()

    def _stop_internal(self):
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._timer.stop()
        self.target_value = None
        self._last_sent = None
        self.animating = False

    def stop(self):
        """立即停止动画并释放目标。"""
        self._stop_internal()

    @staticmethod
    def _clamp(v, lo, hi):
        return max(lo, min(hi, v))

    def wheel_event(self, e):
        """挂到 SmoothScroll 实例的 wheelEvent 属性上，替代库内 %120 分支与引擎。"""
        from PySide6.QtWidgets import QAbstractScrollArea, QApplication
        from PySide6.QtCore import Qt

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        angle = e.angleDelta()
        pixel = e.pixelDelta()
        if self.vertical:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            delta = angle.y()
            pd = pixel.y()
        else:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            delta = angle.x()
            pd = pixel.x()

        if not self.enabled or (e.modifiers() & Qt.KeyboardModifier.ControlModifier):
            # Ctrl+滚轮放行原生路径
            self._stop_internal()
            QAbstractScrollArea.wheelEvent(self.widget, e)
            return

        # 位移基准：angleDelta 按实测原生 0.9 像素比换算；纯触控板 pixelDelta 直接取像素
        if delta != 0:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            px = -delta * 0.9
            dur = (self.DURATION_WHEEL_MS if abs(delta) >= 120
                   else self.DURATION_TRACKPAD_MS)
        elif pd != 0:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            px = -float(pd)
            dur = self.DURATION_TRACKPAD_MS
        else:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._stop_internal()
            QAbstractScrollArea.wheelEvent(self.widget, e)
            return

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        sb = self._bar()
        lo, hi = sb.minimum(), sb.maximum()
        if hi <= lo:
            return
        # 当前已到达边界且没有正在运行的惯性目标时放行原生事件，让事件冒泡给外层
        cur_val = sb.value()
        base_target = self.target_value if self.target_value is not None else cur_val
        new_target = self._clamp(base_target + px, lo, hi)
        if new_target == base_target and self.target_value is None:
            return

        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        self._start_value = cur_val
        self.target_value = new_target
        self._duration = dur
        self._last_sent = cur_val
        self._max_t = 0.0
        self.animating = True
        self._elapsed.start()
        # 立即推进第一帧，消除起步迟滞
        self._tick(force_min_ratio=0.08)
        if self.animating and not self._timer.isActive():
            # 定时器仅在未运行时启动：连续滚轮若每次 start() 清零重启，高频输入会让 timeout 一直来不及触发
            self._timer.start()

    def _tick(self, force_min_ratio: float = 0.0):
        if self.target_value is None:
            self._stop_internal()
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        sb = self._bar()
        cur = sb.value()
        # 外部接管检测：上一帧写出的值若被外部改动超过 2px，立即让位不拽回
        if self._last_sent is not None and abs(cur - self._last_sent) > 2:
            self._stop_internal()
            return

        t = self._elapsed.elapsed() / float(self._duration)
        if t < self._max_t:
            t = self._max_t
        if force_min_ratio > 0 and t < force_min_ratio:
            t = force_min_ratio
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._max_t = t
        done = t >= 1.0
        if done:
            t = 1.0
        # OutCubic 缓动：起步响应快、收尾平滑减速
        ease = 1.0 - (1.0 - t) ** 3
        val = int(round(self._start_value
                        + (self.target_value - self._start_value) * ease))
        lo, hi = sb.minimum(), sb.maximum()
        val = self._clamp(val, lo, hi)
        sb.setValue(val)
        self._last_sent = sb.value()
        if done:
            self._stop_internal()


def _ensure_aftersale_smooth(table, on: bool):
    """在表格或 SmoothScrollArea 上安装/切换时间驱动控制器。"""
    from qfluentwidgets import SmoothMode
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    ctl_v = getattr(table, "_aw_smooth_v", None)
    ctl_h = getattr(table, "_aw_smooth_h", None)
    if ctl_v is None:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        ctl_v = _AftersaleSmoothController(table, vertical=True)
        table._aw_smooth_v = ctl_v
    if ctl_h is None:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        ctl_h = _AftersaleSmoothController(table, vertical=False)
        table._aw_smooth_h = ctl_h
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    ctl_v.enabled = bool(on)
    ctl_h.enabled = bool(on)
    if not on:
        # 集中处理资源的启动与释放，保证状态切换干净
        ctl_v.stop()
        ctl_h.stop()

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    dlg = table.scrollDelagate
    mode = SmoothMode.LINEAR if on else SmoothMode.NO_SMOOTH
    dlg.verticalSmoothScroll.setSmoothMode(mode)
    # 实例属性 wheelEvent 覆盖：SmoothScrollDelegate.eventFilter 直接调用实例属性的 wheelEvent，绕开库内 SmoothMode/非 120 硬跳与 FixedStep 队列动画
    dlg.verticalSmoothScroll.wheelEvent = ctl_v.wheel_event
    hs = (getattr(dlg, "horizonSmoothScroll", None)
          or getattr(dlg, "horizontalSmoothScroll", None))
    if hs is not None:
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        hs.setSmoothMode(mode)
        hs.wheelEvent = ctl_h.wheel_event
    # 清掉库内队列引擎遗留的在途任务与定时器：从旧 LINEAR 切到时间驱动引擎时，旧队列若不停，会在后台继续把滚动条推走造成「松手后还在滑」
    for ss in (dlg.verticalSmoothScroll, hs):
        if ss is None:
            continue
        for name in ("fixedStepScrollEngine", "adaptiveScrollEngine"):
            eng = getattr(ss, name, None)
            if eng is not None:
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    # 连续完成生命周期状态以及控件状态，每一步都在为下一句做铺垫
                    eng.smoothMoveTimer.stop()
                    eng.stepsLeftQueue.clear()
                except Exception:
                    pass


def make_smooth_wheel_controller(widget, vertical: bool = True):
    """为非表格滚动容器创建售后时间驱动滚轮控制器。"""
    return _AftersaleSmoothController(widget, vertical=vertical)


def stop_table_smooth_animation(table):
    """外部主动停止售后时间驱动平滑动画。"""
    for attr in ("_aw_smooth_v", "_aw_smooth_h"):
        ctl = getattr(table, attr, None)
        if ctl is not None:
            try:
                ctl.stop()
            except Exception:
                pass


def is_table_smooth_animating(table) -> bool:
    """售后时间驱动平滑动画是否正在播放。"""
    ctl = getattr(table, "_aw_smooth_v", None)
    return bool(ctl is not None and ctl.animating)


def apply_table_smooth_mode(table, panel: str | None = None):
    """把当前生效的平滑滚动设置应用到 TableWidget / SmoothScrollArea。"""
    from qfluentwidgets import SmoothMode
    on = get_table_smooth(panel)
    try:
        table._aw_smooth_panel = panel
    except Exception:
        pass
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        _ensure_aftersale_smooth(table, on)
        return
    except Exception:
        pass
    mode = SmoothMode.LINEAR if on else SmoothMode.NO_SMOOTH
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        dlg = table.scrollDelagate
        dlg.verticalSmoothScroll.setSmoothMode(mode)
        hs = (getattr(dlg, "horizonSmoothScroll", None)
              or getattr(dlg, "horizontalSmoothScroll", None))
        if hs is not None:
            hs.setSmoothMode(mode)
    except Exception:
        pass


def apply_table_smooth_globally():
    """全局开关变更后刷新所有已打开窗口的表格滚动模式。"""
    # 三个入口按鸭子类型探测而不是 isinstance：面板与独立窗口分属不同模块，这里 import 它们会形成 core 与 windows 的循环依赖
    from PySide6.QtWidgets import QApplication
    for w in QApplication.topLevelWidgets():
        rp = getattr(w, "records_page", None)
        if rp is not None and hasattr(rp, "_apply_smooth_mode"):
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                rp._apply_smooth_mode()
                continue
            except Exception:
                pass
        fn = getattr(w, "_apply_table_smooth_all", None)
        if fn is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                fn()
                continue
            except Exception:
                pass
        fn2 = getattr(w, "_apply_smooth_mode", None)
        if fn2 is not None:
            try:
                fn2()
            except Exception:
                pass
    # 兜底扫一遍所有存活表格：主窗口内嵌 Hub 的表、独立统计弹窗的表等不一定挂在上面三个窗口钩子里，只走钩子会出现「同一设置部分表格没生效」
    # apply_table_smooth_mode 幂等，已应用过的表再设一次同样的控制器状态没有副作用
    try:
        from PySide6.QtWidgets import QTableView
        seen = set()
        for w in QApplication.topLevelWidgets():
            for t in w.findChildren(QTableView):
                if id(t) in seen:
                    continue
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                seen.add(id(t))
                apply_table_smooth_mode(
                    t, panel=getattr(t, "_aw_smooth_panel", None))
    except Exception:
        pass


def _load_panel_animation_overrides():
    """从配置门面 perf 域加载各面板的动画覆盖值。"""
    global _panel_animation_overrides
    try:
        ov = perf_settings.panel_overrides(
            app_settings.get_domain("perf"), _PANEL_ANIMATION_KEYS)
    except Exception:
        ov = {}
    _panel_animation_overrides = ov


def get_animation(panel: str | None = None) -> bool:
    """生效的弹出动画：指定面板优先读其覆盖值，未设置回退全局开关。与表格平滑滚动同模型，但覆盖键是独立一张表：两类动画的取舍理由不同，允许面板分别关闭。"""
    if _animation_enabled is None:
        _load_perf_settings()
    if panel and _panel_animation_overrides is None:
        _load_panel_animation_overrides()
    return perf_settings.effective_value(
        _animation_enabled, _panel_animation_overrides, panel)


def set_animation(panel: str | None, enabled: bool):
    """设置面板级或全局动画开关并持久化。"""
    global _panel_animation_overrides
    enabled = bool(enabled)
    if panel:
        if _panel_animation_overrides is None:
            _load_panel_animation_overrides()
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        _panel_animation_overrides[panel] = enabled
        key = _PANEL_ANIMATION_KEYS.get(panel)
        if key:
            _persist(key, enabled)
    else:
        set_animation_enabled(enabled)


def _window_panel_key(widget) -> str | None:
    """沿父链向上找所属面板窗口。按父链而不是 QApplication.activeWindow()：菜单/弹窗可能还没有自己的窗口句柄，而父链在构造完成时就已稳定；找不到面板不是错误，返回 None 即走全局。"""
    w = widget
    while w is not None:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        cls_name = type(w).__name__
        panel = _PANEL_WINDOW_CLASSES.get(cls_name)
        if panel:
            return panel
        if cls_name == "HubPopoutWindow":
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            hub = getattr(w, "hub", None)
            name_fn = getattr(hub, "objectName", None)
            hub_name = name_fn() if callable(name_fn) else ""
            panel = _HUB_POPOUT_PANEL_KEYS.get(hub_name)
            if panel:
                return panel
        w = w.parentWidget() if hasattr(w, "parentWidget") else None
    return None


def _menu_panel_key(menu) -> str | None:
    """沿菜单父链向上找所属面板窗口。"""
    return _window_panel_key(menu)


def patch_table_hover_repaint():
    """表格 hover 条带重绘补丁。本模块只做门面转发：补丁实现按目标控件拆到 perf_patch_* 子模块，既能单独离线测试，也避免在本模块顶层 import Qt —— 纯逻辑单测因此不需要 GUI 依赖。"""
    perf_patch_table_hover.apply_table_hover_patch()


# 轻量表格委托

def is_lean_delegate_enabled() -> bool:
    """是否启用轻量表格委托。默认开是因为库自带委托对每个单元格都走完整的富文本布局，业务表动辄上千行时滚动明显掉帧；真出问题时可以关掉这一项做 A/B，不必回滚代码。"""
    if _lean_delegate_enabled is None:
        _load_perf_settings()
    return bool(_lean_delegate_enabled)


def set_lean_delegate_enabled(enabled: bool):
    """设置轻量委托开关并持久化；已打开的表格一并切换。"""
    global _lean_delegate_enabled
    # 下面几步连续调用方法把这段流程走完，顺序有先后
    _lean_delegate_enabled = bool(enabled)
    _persist("perf_lean_delegate", _lean_delegate_enabled)
    apply_lean_delegate_globally()


def patch_lean_table_delegate():
    """新建的 qfluentwidgets 表格自动挂轻量委托。"""
    try:
        from qfluentwidgets.components.widgets.table_view import TableBase
    except Exception:
        return
    # 幂等标记挂在类上而不是模块变量：热重载或重复调用 patch_* 时模块变量会重置，重复包 __init__ 会让每张表被套上两层委托
    if getattr(TableBase, "_perf_lean_patched", False):
        return

    _orig_init = TableBase.__init__

    def _init(self, *args, **kwargs):
        _orig_init(self, *args, **kwargs)
        try:
            if is_lean_delegate_enabled():
                from core.lean_table_delegate import LeanTableDelegate
                self.setItemDelegate(LeanTableDelegate(self))
        except Exception:
            pass

    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    TableBase.__init__ = _init
    TableBase._perf_lean_patched = True


def apply_lean_delegate_globally():
    """按当前开关刷新所有已存在表格的委托。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtWidgets import (QApplication, QTableView,
                                       QTableWidget)
        from qfluentwidgets.components.widgets.table_view import (
            TableBase, TableItemDelegate)
        from core.lean_table_delegate import LeanTableDelegate
    except Exception:
        return

    enabled = is_lean_delegate_enabled()
    try:  # 操作列文字链接委托需随开关换形态
        from core.ops_link_delegate import rebuild_ops_delegate
    except Exception:
        rebuild_ops_delegate = None
    # findChildren 查 QTableWidget 时也会命中同族的 QTableView 子类，用 id 去重，否则同一张表被刷新两次，白白多一轮重绘
    seen = set()
    tables = []
    for w in QApplication.topLevelWidgets():
        for cls in (QTableWidget, QTableView):
            for t in w.findChildren(cls):
                if id(t) not in seen and isinstance(t, TableBase):
                    # 这组调用配合完成一段连贯处理，结果留给后面接着用
                    seen.add(id(t))
                    tables.append(t)

    for t in tables:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 装了操作链接委托的表：由该模块按新开关重建同族委托后跳过，否则下面的通用重建会把链接绘制顶掉
            if rebuild_ops_delegate is not None and rebuild_ops_delegate(t):
                t.viewport().update()
                continue
            # 只替换精确的两类基础委托，绝不把业务自定义委托子类换成裸 Lean/TableItemDelegate：
            # 后者会顶掉只读编辑器或业务自绘逻辑
            cur = t.delegate
            if type(cur) is LeanTableDelegate and not enabled:
                t.setItemDelegate(TableItemDelegate(t))
            elif type(cur) is TableItemDelegate and enabled:
                t.setItemDelegate(LeanTableDelegate(t))
            t.viewport().update()
        except Exception:
            pass


# 大屏/超高 DPI 自动降级
# 背景：docs/大屏与超高 DPI 渲染性能调查报告.md —— qfw 四条逐帧整窗渲染路径的每帧成本 ≈ 线性于「物理像素数 = 逻辑尺寸 × 屏幕 DPR²」，829 万像素时弹窗单帧 ≥48ms，真机核显再放大 → 事件泵饥饿「未响应」
# 策略：阈值以下保持库原生体验，阈值以上自动降级保可用性
# 阈值可配，为设置页「大屏性能模式」一键项预留接口

_dpi_degrade_pixels: int | None = None  # None = 尚未从配置门面加载

# 默认阈值：600 万物理像素 ≈ 4K@150% 全屏触发降级；2K@100% 与 2K@150% 笔记本全屏不受影响
_DEFAULT_DEGRADE_PIXELS = 6_000_000


# 表格滚动位块搬移修复

_table_blit_enabled: "bool | None" = None

# 近纯黑守卫阈值：本项目真实页面底色最暗也在 qfw 深色主题 / Mica 的#1e1f1f~#1e2024 一带，恰好纯黑只可能是误采
_BLIT_BG_MIN_CHANNEL = 10
# 二次复核间隔：单次屏幕采样可能落在淡入动画、瞬时遮挡的画面上，间隔后再采一次、两次完全一致才启用，把瞬时误采挡在生效之前
_BLIT_CONFIRM_DELAY_MS = 300


def is_table_blit_enabled() -> bool:
    """表格滚动「位块搬移」修复开关：四边外 6px 屏幕采色要求多点 RGB 完全一致，子页滑入动画、悬浮条/tooltip 压边或间距不足时极易判 ``no_bg`` 失效，且失败后不再随滚动重试。现在标定必须过两道防线：近纯黑拒采 +间隔二次复核，两次采样完全一致才启用。"""
    global _table_blit_enabled
    if _table_blit_enabled is None:
        v = False
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            data = app_settings.get_domain("perf")
            if "perf_table_scroll_blit_v2" in data:
                v = str(data["perf_table_scroll_blit_v2"]).lower() not in (
                    "false", "0", "no", "")
        except Exception:
            pass
        _table_blit_enabled = bool(v)
    return _table_blit_enabled


def set_table_blit_enabled(enabled: bool):
    """设置位块搬移修复并持久化；已打开的表格即时生效。"""
    global _table_blit_enabled
    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
    _table_blit_enabled = bool(enabled)
    _persist("perf_table_scroll_blit_v2", _table_blit_enabled)
    if _table_blit_enabled:
        # 默认关闭时启动不挂包装；用户显式开启时补挂，保证后续重布局边距不丢
        patch_table_scroll_blit()
    if not _table_blit_enabled:
        # 关闭时清掉标定缓存，避免下次开启用旧主题/旧宿主的颜色
        try:
            from PySide6.QtWidgets import QApplication, QTableView
            for w in QApplication.topLevelWidgets():
                for t in w.findChildren(QTableView):
                    t._perf_blit_bg = None
                    t._perf_blit_bg_probe = None
        except Exception:
            pass
    apply_table_blit_globally()


def _blit_strip_width(table, orient: str = "vertical") -> int:
    """给 qfw 悬浮滚动条预留的条带宽度。两个方向的悬浮条都会压住 viewport 并挡掉位块搬移：竖向压右缘，横向压下缘。各自按「该方向滚动条是否可滚动」决定要不要留条带。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        vertical = (orient == "vertical")
        sb = (table.verticalScrollBar() if vertical
              else table.horizontalScrollBar())
        if sb is None or sb.maximum() <= sb.minimum():
            return 0
        dlg = getattr(table, "scrollDelagate", None)
        if dlg is None:
            return 0
        bar = getattr(dlg, "vScrollBar" if vertical else "hScrollBar", None)
        # 竖向条取宽、横向条取高；构造期尚未布局时会拿到退化值，夹到 12
        size = (int(bar.width()) if vertical else int(bar.height())) \
            if bar is not None else 0
        # 构造期尚未布局时滚动条只有 0 或离谱的默认尺寸，统一夹到 12；+1 是给滚动条与单元格之间的 1px 缝隙，少了会在边缘留一条没人擦的旧像素
        if size <= 0 or size > 64:
            size = 12
        return size + 1
    except Exception:
        return 0


def _platform_name() -> str:
    """当前 Qt 平台名。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtGui import QGuiApplication
        return QGuiApplication.platformName() or ""
    except Exception:
        return ""


def _screen_pixel(global_pt):
    """抓屏幕上某一点的 1×1 像素。这是唯一能拿到「用户真正看到的颜色」的途径 —— 渲染父级只能拿到父级自己的 palette 色，而本项目页面是「透明叠透明」，palette 色与实际观感无关。取不到返回 None。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtGui import QColor, QGuiApplication
        scr = QGuiApplication.screenAt(global_pt) or QGuiApplication.primaryScreen()
        if scr is None:
            return None
        pm = scr.grabWindow(0, global_pt.x(), global_pt.y(), 1, 1)
        if pm is None or pm.isNull():
            return None
        img = pm.toImage()
        if img.isNull() or img.width() < 1 or img.height() < 1:
            return None
        c = QColor(img.pixel(0, 0))
        return c if (c.isValid() and c.alpha() == 255) else None
    except Exception:
        return None


def _sample_table_bg(table):
    """取表格「背后」的实底颜色：真实平台：在表格四边各取一个紧贴表格外侧的全局点，抓屏幕 1×1 像素。多点必须互相一致才采信 —— 任何单点都可能落在别的控件/边缘上。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtCore import QPoint, QRect, QSize
        from PySide6.QtGui import QColor, QGuiApplication
        if not table.isVisible():
            return _blit_reason(table, "表格/窗口未显示")
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        geo = table.rect()
        offscreen = "offscreen" in _platform_name()
        if not offscreen:
            win = table.window()
            if win is not None and win.isMinimized():
                return _blit_reason(table, "窗口最小化")
            mid = geo.center()
            # 6px 是为了避开表格边框与阴影的过渡带：贴边太近会采到抗锯齿的半透明像素，alpha != 255 直接判失败，功能就不生效
            pts = [QPoint(mid.x(), geo.top() - 6),
                   QPoint(mid.x(), geo.bottom() + 6),
                   QPoint(geo.left() - 6, mid.y()),
                   QPoint(geo.right() + 6, mid.y())]
            uniq = []
            n_valid = 0
            for local in pts:
                c = _screen_pixel(table.mapToGlobal(local))
                if c is None:
                    continue
                n_valid += 1
                if c not in uniq:
                    uniq.append(c)
            # 至少两个有效采样且颜色完全一致才采信：单点可能落在别的控件上，多点不一致说明表格周围不是纯色→ 不标定
            if n_valid >= 2 and len(uniq) == 1:
                return uniq[0]
            return _blit_reason(
                table,
                f"表格四周取不到一致的实底颜色（有效采样 {n_valid}/4，"
                f"需 ≥6px 纯色间隙且无遮挡）")
        # offscreen 退化路径
        p = table.parentWidget()
        if p is None:
            return _blit_reason(table, "无父控件，取不到底色")
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        rect = QRect(table.mapTo(p, QPoint(0, 0)), table.size())
        mid = rect.center()
        for pt in (QPoint(mid.x(), rect.top() - 4),
                   QPoint(mid.x(), rect.bottom() + 4),
                   QPoint(rect.left() - 4, mid.y()),
                   QPoint(rect.right() + 4, mid.y())):
            if rect.contains(pt) or not p.rect().contains(pt):
                continue
            pm = p.grab(QRect(pt, QSize(1, 1)))
            if pm.isNull():
                continue
            c = QColor(pm.toImage().pixel(0, 0))
            if c.isValid() and c.alpha() == 255:
                return c
        return _blit_reason(table, "offscreen 退化路径取不到底色（仅回归用）")
    except Exception:
        pass
    return _blit_reason(table, "取色异常")


def _make_blit_filter(table):
    """造一个「绘制前先填实底」的 viewport 事件过滤器。"""
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtGui import QPainter

    class _BlitPaintFilter(QObject):
        def __init__(self, table):
            # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
            super().__init__(table)
            self.table = table

        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Type.Paint:
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    # 这几行连续准备后续要用的数据，中间变量都在这里算好
                    t = self.table
                    vp = t.viewport()
                    col = getattr(t, "_perf_blit_bg", None)
                    if (vp is not None and col is not None
                            and vp.testAttribute(
                                Qt.WidgetAttribute.WA_OpaquePaintEvent)):
                        painter = QPainter(vp)
                        try:
                            painter.fillRect(ev.rect(), col)
                        finally:
                            painter.end()
                except Exception:
                    pass
            return False

    return _BlitPaintFilter(table)


def _commit_blit_bg(table, col):
    """把标定结果落表并启用位块搬移。成功路径也要把颜色写进日志：本功能历史上两次事故都发生在标定环节，事后排查必须能回答「当时标到了什么颜色」。"""
    if getattr(table, "_perf_blit_bg", None) == col:
        return
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    table._perf_blit_bg = col
    table._perf_blit_bg_probe = None
    apply_table_blit(table)
    table.viewport().update()
    _log(f"[perf] 表格滚动加速：底色标定 {col.name()}（"
         f"{type(table).__name__}）")


def _reject_blit_bg(table, reason):
    """放弃本次标定。"""
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    table._perf_blit_bg_probe = None
    _set_blit_state(table, "no_bg", reason)


def _schedule_blit_bg(table):
    """延后标定底色：二次复核：间隔 _BLIT_CONFIRM_DELAY_MS 再采一次，两次一致才启用。"""
    if getattr(table, "_perf_blit_bg_pending", False):
        return
    table._perf_blit_bg_pending = True

    def _confirm(probe_col):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not is_table_blit_enabled():
                return
            # 已提交就不再复核：迟到的定时器无权把生效中的底色打回 no_bg
            if getattr(table, "_perf_blit_bg", None) is not None:
                return
            again = _sample_table_bg(table)
            if again is not None and again == probe_col:
                _commit_blit_bg(table, probe_col)
            else:
                _reject_blit_bg(table, "复核采样与首采不一致，待重标定")
        except Exception:
            pass

    def _do():
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            table._perf_blit_bg_pending = False
            if not is_table_blit_enabled():
                return
            if getattr(table, "_perf_blit_bg", None) is not None:
                return
            col = _sample_table_bg(table)
            if col is None:
                # 取不到 → 保持关闭，等下次重布局再试
                _reject_blit_bg(
                    table,
                    getattr(table, "_perf_blit_reason", "") or "取色失败")
                return
            if max(col.red(), col.green(), col.blue()) < _BLIT_BG_MIN_CHANNEL:
                _reject_blit_bg(
                    table,
                    f"采样色 {col.name()} 近纯黑，疑似淡入/遮挡瞬间误采，"
                    "拒绝标定")
                return
            prev = getattr(table, "_perf_blit_bg_probe", None)
            if prev is None:
                # 首采只挂探针不启用；既等复核定时器，也允许后续 _do 用一致的采样提前确认
                table._perf_blit_bg_probe = col
                # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
                try:
                    from PySide6.QtCore import QTimer
                    QTimer.singleShot(_BLIT_CONFIRM_DELAY_MS,
                                      lambda: _confirm(col))
                except Exception:
                    pass
                return
            if prev == col:
                _commit_blit_bg(table, col)
            else:
                _reject_blit_bg(table, "两次采样颜色不一致，待重标定")
        except Exception:
            pass

    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, _do)
    except Exception:
        table._perf_blit_bg_pending = False


# 位块搬移可观测性
# 位块搬移取不到底色时是静默不生效，用户与排查者都无法回答「我这张表现在到底走没走位块搬移」，只能看滚动是否还卡。这里给每张表打一个可读状态 + 一次状态转移日志，并提供存活表格的汇总口径
_BLIT_STATE_LABEL = {
    "applied": "已生效（位块搬移）",
    "no_bg": "未生效：未取到底色",
    "hidden": "未生效：表格/窗口未显示",
    "off": "未生效：加速已关闭",
}


def _blit_reason(table, text):
    """记下「这张表为什么没生效」的原因。"""
    try:
        table._perf_blit_reason = text
    except Exception:
        pass
    return None


def _set_blit_state(table, state, reason=""):
    """更新单表位块搬移状态。状态只供人排查，不参与控制流：任何异常都吞掉，绝不能让一次写日志失败影响表格布局或绘制。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        prev = getattr(table, "_perf_blit_state", None)
        table._perf_blit_state = state
        table._perf_blit_reason = reason
        if prev != state:
            # 连续完成中间变量计算以及日志和用户提示，每一步都在为下一句做铺垫
            label = _BLIT_STATE_LABEL.get(state, state)
            _log(f"[perf] 表格滚动加速：{type(table).__name__} → {label}"
                 + (f"（{reason}）" if reason else ""))
    except Exception:
        pass


def table_blit_status() -> dict:
    """汇总当前存活表格的位块搬移状态。判定以运行期事实为准，不看记账字段 —— 这样任何绕过 apply_table_blit 的路径都能被发现。遍历顶层窗口现场找表格，不缓存引用。"""
    out = {"enabled": is_table_blit_enabled(), "total": 0, "applied": 0,
           "no_bg": 0, "hidden": 0, "off": 0, "other": 0}
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QTableView
        seen = set()
        for w in QApplication.topLevelWidgets():
            try:
                tables = w.findChildren(QTableView)
            except Exception:
                continue
            for t in tables:
                if id(t) in seen:
                    continue
                seen.add(id(t))
                # total 统计「存活」表格：已关闭页面里的表随父窗口销毁，不在 topLevelWidgets 的子树里，所以这里现场遍历而不缓存引用
                out["total"] += 1
                if not out["enabled"]:
                    out["off"] += 1
                    continue
                # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
                vp = t.viewport()
                opaque = bool(vp is not None and vp.testAttribute(
                    Qt.WidgetAttribute.WA_OpaquePaintEvent))
                if opaque and getattr(t, "_perf_blit_bg", None) is not None:
                    out["applied"] += 1
                elif getattr(t, "_perf_blit_bg", None) is None:
                    reason = str(getattr(t, "_perf_blit_reason", "") or "")
                    if "未显示" in reason or "最小化" in reason:
                        out["hidden"] += 1
                    else:
                        out["no_bg"] += 1
                else:
                    out["other"] += 1
    except Exception:
        pass
    return out


def table_blit_status_text() -> str:
    """把 table_blit_status 汇总成一行中文。"""
    try:
        return perf_diagnostics.format_table_blit_status(table_blit_status())
    except Exception:
        return "表格滚动加速：状态读取失败"


def apply_table_blit(table):
    """把位块搬移修复应用到单个表格：条带必须在每次重布局后重新预留。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QAbstractScrollArea
        vp = table.viewport()
        if vp is None:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        on = is_table_blit_enabled()
        bg = getattr(table, "_perf_blit_bg", None) if on else None
        if on and bg is None:
            _schedule_blit_bg(table)
        # 填底过滤器：装上就一直挂着
        if getattr(table, "_perf_blit_filter", None) is None:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            flt = _make_blit_filter(table)
            table._perf_blit_filter = flt
            vp.installEventFilter(flt)
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        vp.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent,
                        bool(on and bg is not None))
        on = bool(on and bg is not None)
        want_r = _blit_strip_width(table, "vertical") if on else 0
        want_b = _blit_strip_width(table, "horizontal") if on else 0
        mg = table.viewportMargins()
        if mg.right() != want_r or mg.bottom() != want_b:
            QAbstractScrollArea.setViewportMargins(
                table, mg.left(), mg.top(), want_r, want_b)
        # 表头同步收窄/收短，避免表头钻到悬浮滚动条下面
        hh = (table.horizontalHeader()
              if hasattr(table, "horizontalHeader") else None)
        if hh is not None and hh.width() != vp.width():
            hh.resize(vp.width(), hh.height())
        vh = (table.verticalHeader()
              if hasattr(table, "verticalHeader") else None)
        if vh is not None and vh.height() != vp.height():
            vh.resize(vh.width(), vp.height())
        # 可观测性：状态 + 失败原因
        if bg is None:
            if is_table_blit_enabled():
                _set_blit_state(
                    table, "no_bg",
                    getattr(table, "_perf_blit_reason", "") or "尚未标定")
            else:
                _set_blit_state(table, "off", "总开关关闭")
        else:
            _set_blit_state(table, "applied", "")
    except Exception:
        pass


def apply_table_blit_globally():
    """按当前开关刷新所有已存在表格。现场遍历而不是维护弱引用注册表：表格随页面反复创建销毁，注册表很容易拖住已关闭的表格，遍历一次的成本远低于一次泄漏与一批幽灵表格。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtWidgets import QApplication, QTableView
        for w in QApplication.topLevelWidgets():
            for t in w.findChildren(QTableView):
                apply_table_blit(t)
    except Exception:
        pass


def patch_table_scroll_blit():
    """表格滚动位块搬移补丁。"""
    perf_patch_table_scroll.apply_table_scroll_blit_patch(apply_table_blit)


def get_dpi_degrade_pixels() -> int:
    """自动降级阈值。这里是「显式配置 → 静态默认」，不含自适应层。配置里没写 perf_dpi_degrade_pixels 时返回静态默认 600 万，并记下「未显式指定」，供自适应层判断能否接管。"""
    global _dpi_degrade_pixels, _dpi_degrade_pixels_explicit
    if _dpi_degrade_pixels is None:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        v = _DEFAULT_DEGRADE_PIXELS
        explicit = False
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            data = app_settings.get_domain("perf")
            if "perf_dpi_degrade_pixels" in data:
                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                v = int(data["perf_dpi_degrade_pixels"])
                explicit = True
        except Exception:
            pass
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        _dpi_degrade_pixels = max(0, v)
        _dpi_degrade_pixels_explicit = explicit
    return _dpi_degrade_pixels


# 自适应降级阈值
# 静态 600 万是在基准机上验证出的经验口径，而「每帧渲染成本 ≈ 线性于物理像素」的比例系数是机器相关的：核显机 / 老 CPU 在同样像素数下可以慢数倍。静态阈值对快机器会误降级，对慢机器会漏降级。本层用「本机光栅吞吐相对基准机的倍率」去缩放那个经验口径，判定口径不变，因此：
# * 基准机上倍率恒为 1 → 阈值仍是 600 万
# * 慢 X 倍的机器 → 阈值降到 600 万/X
# * 快 X 倍的机器 → 阈值升到 600 万×X
# 显式配置永远优先于本层
_AUTO_REF_MS_PER_MPX = 0.298   # 基准机实测速率，出处见 measure_raster_rate_ms_per_mpx
_AUTO_RATIO_MIN = 0.25         # 机器倍率夹取
_AUTO_RATIO_MAX = 4.0
_AUTO_LIMIT_MIN = 1_200_000
_AUTO_LIMIT_MAX = 24_000_000
_AUTO_CALIB_PIXELS = 2_000_000
_AUTO_CALIB_WARMUP = 2
_AUTO_CALIB_ROUNDS = 3

_raster_rate = None                    # 本机实测速率缓存
_raster_rate_failed = False            # 标定失败过
_auto_limit = None                     # 标定出的等效阈值
_dpi_degrade_pixels_explicit = None    # 配置里是否显式写了 perf_dpi_degrade_pixels


def is_degrade_adaptive_enabled() -> bool:
    """自适应阈值开关。默认开是因为静态阈值只在标定机上验证过，其它机器需要靠倍率纠偏；真出现标定异常时可以关掉它退回固定 600 万，作为应急逃生门。关掉 → 完全退回静态 600 万。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        data = app_settings.get_domain("perf")
        if "perf_dpi_degrade_adaptive" in data:
            return str(data["perf_dpi_degrade_adaptive"]).lower() not in (
                "false", "0", "no", "")
    except Exception:
        pass
    return True


def measure_raster_rate_ms_per_mpx():
    """实测本机「整面半透明合成」吞吐：工作量与基准机标定时逐条相同：1414×1414 ARGB32 源图以 painter.setOpacity(0.5) 混合到同尺寸目标图，热身 2 轮后取 3 轮中位。"""
    global _raster_rate, _raster_rate_failed
    if _raster_rate is not None:
        return _raster_rate
    if _raster_rate_failed:
        return None
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        import math
        import time

        from PySide6.QtGui import QColor, QPainter, QPixmap
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is None:
            return None
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        side = int(math.sqrt(_AUTO_CALIB_PIXELS))
        w = max(1, side)
        h = max(1, _AUTO_CALIB_PIXELS // side)
        src = QPixmap(w, h)
        src.fill(QColor(240, 240, 240, 160))
        dst = QPixmap(w, h)
        dst.fill(QColor(120, 120, 120, 255))
        if src.isNull() or dst.isNull():
            _raster_rate_failed = True
            return None
        samples = []
        for i in range(_AUTO_CALIB_WARMUP + _AUTO_CALIB_ROUNDS):
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            t0 = time.perf_counter()
            p = QPainter(dst)
            p.setOpacity(0.5)
            p.drawPixmap(0, 0, src)
            p.end()
            if i >= _AUTO_CALIB_WARMUP:
                samples.append((time.perf_counter() - t0) * 1000.0)
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        samples.sort()
        med = samples[len(samples) // 2]
        if med <= 0:
            _raster_rate_failed = True
            return None
        _raster_rate = med / ((w * h) / 1e6)
        return _raster_rate
    except Exception:
        _raster_rate_failed = True
        return None


def get_auto_degrade_pixels():
    """自适应阈值。方向刻意是「基准/本机」：本机越慢，rate 越大，倍率越小，阈值越低，于是更早进入降级。上下限夹取是防止一次异常标定把阈值推到 120 万以下或 2400 万以上，那等于永久降级或永久不降级。"""
    global _auto_limit
    if _auto_limit is not None:
        return _auto_limit
    if not is_degrade_adaptive_enabled():
        return None
    rate = measure_raster_rate_ms_per_mpx()
    if rate is None or rate <= 0:
        return None
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    ratio = _AUTO_REF_MS_PER_MPX / rate
    ratio = min(_AUTO_RATIO_MAX, max(_AUTO_RATIO_MIN, ratio))
    limit = int(min(_AUTO_LIMIT_MAX,
                    max(_AUTO_LIMIT_MIN, _DEFAULT_DEGRADE_PIXELS * ratio)))
    _auto_limit = limit
    _log(f"[perf] 自适应降级阈值：本机合成速率 {rate:.3f} ms/百万像素"
         f"（基准 {_AUTO_REF_MS_PER_MPX:.3f}，倍率 {ratio:.2f}×）→ 阈值 "
         f"{_DEFAULT_DEGRADE_PIXELS} → {limit} 物理像素")
    return _auto_limit


def get_effective_degrade_pixels() -> int:
    """当前实际生效的降级阈值：0 = 关闭降级。"""
    static = get_dpi_degrade_pixels()
    if _dpi_degrade_pixels_explicit:
        return static
    auto = get_auto_degrade_pixels()
    if auto is not None and is_degrade_adaptive_enabled():
        return auto
    return static


def degrade_diagnostics_text() -> str:
    """降级判定诊断摘要。"""
    try:
        return perf_diagnostics.format_degrade_diagnostics(
            get_effective_degrade_pixels(),
            _dpi_degrade_pixels_explicit,
            get_auto_degrade_pixels(),
            _raster_rate,
            _AUTO_REF_MS_PER_MPX,
            is_bigscreen_mode())
    except Exception:
        return "自动降级阈值：读取失败"


# 大屏性能模式一键项
_bigscreen_mode: bool | None = None  # None = 尚未从配置门面加载


def is_bigscreen_mode() -> bool:
    """「大屏性能模式」：True = 无视像素阈值强制全量降级。与阈值的组合语义：开启 → 弹窗/切换/菜单动画一律降级；关闭 → 回到自动判定。切换即时生效，供设置页一键开关使用。"""
    global _bigscreen_mode
    if _bigscreen_mode is None:
        v = False
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            data = app_settings.get_domain("perf")
            if "perf_bigscreen_mode" in data:
                v = str(data["perf_bigscreen_mode"]).lower() not in (
                    "false", "0", "no", "")
        except Exception:
            pass
        _bigscreen_mode = bool(v)
    return _bigscreen_mode


def set_bigscreen_mode(enabled: bool):
    """设置大屏性能模式并立即持久化。不刷新已打开窗口：所有判定都在下次绘制/弹窗/切页时现场读取，这里重刷只会重复一遍下次必然要做的工作。"""
    global _bigscreen_mode
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    _bigscreen_mode = bool(enabled)
    _persist("perf_bigscreen_mode", _bigscreen_mode)


# ：弹窗淡入淡出实现选择
_dialog_fade_mode: str | None = None
_FADE_MODE_EXPLICIT = ("card", "opacity", "snapshot", "direct")


def get_dialog_fade_mode() -> str:
    """- 'auto'：自动选择 —— 大屏性能模式 → 'direct'；超阈值→ 'snapshot'；其余 → 'card'。"""
    global _dialog_fade_mode
    if _dialog_fade_mode not in (("auto",) + _FADE_MODE_EXPLICIT):
        v = "auto"
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
            data = app_settings.get_domain("perf")
            raw = str(data.get("perf_dialog_fade_mode") or "").strip().lower()
            if raw in _FADE_MODE_EXPLICIT:
                v = raw
        except Exception:
            pass
        _dialog_fade_mode = v
    return _dialog_fade_mode


def resolve_dialog_fade_mode(dlg=None) -> str:
    """解析本次弹窗实际使用的实现：其余：显式四值照还，'auto' → 'card'。"""
    mode = get_dialog_fade_mode()
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        if is_bigscreen_mode():
            return "direct"
        if dlg is not None and _over_dpi_degrade(dlg):
            if mode == "snapshot":
                return "snapshot"
            if mode in _FADE_MODE_EXPLICIT:
                return "direct"
            return "snapshot"        # 'auto'：超阈值机器的自动落点
    except Exception:
        pass
    if mode in _FADE_MODE_EXPLICIT:
        return mode
    return "card"


# ：应用内缩放与系统缩放叠加告警
_dpi_stack_warning: str | None = None


def detect_system_scale_percent() -> "int | None":
    """读取系统缩放百分比。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Control Panel\Desktop\WindowMetrics") as k:
            v, _t = winreg.QueryValueEx(k, "AppliedDPI")
        return int(v) * 100 // 96
    except Exception:
        return None


def set_dpi_stack_warning(app_scale: int, sys_scale: int):
    """记录「应用内缩放 × 系统缩放」叠加告警。双 150% → 实际 dpr 2.25 → 物理像素 ×5，可把任何机器推入「未响应」量级。告警信息落连接日志 + 供设置页「界面缩放」行内提示。"""
    global _dpi_stack_warning
    # 先把中间变量计算准备好，再接着处理日志和用户提示，几步连着做完
    _dpi_stack_warning = (
        f"检测到系统缩放 {sys_scale}% 与应用内缩放 {app_scale}% 叠加"
        f"（实际 {round(sys_scale * app_scale / 100)}%），渲染负担成倍增加，"
        f"大屏场景建议将应用内缩放改回 100%")
    _log(f"[perf] {_dpi_stack_warning}")


def get_dpi_stack_warning() -> "str | None":
    """读取「应用内缩放 × 系统缩放」叠加告警。供设置页「界面缩放」行内提示消费。"""
    return _dpi_stack_warning


def _screen_dpr(widget) -> float:
    """widget 所在屏幕的设备像素比。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        scr = widget.screen()
        if scr is not None:
            dpr = scr.devicePixelRatio()
            if dpr and dpr > 0:
                return float(dpr)
    except Exception:
        pass
    return 1.0


def window_physical_pixels(widget) -> int:
    """widget 所属顶层窗口的物理像素数。DPR 平方而不是一次方：宽高都按设备像素比放大，整窗像素数是两个方向之积，所以 150% 缩放是 2.25 倍而不是 1.5 倍，这也是双重缩放会迅速压垮渲染的原因。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        win = widget.window() if widget is not None else None
        if win is None:
            return 0
        dpr = _screen_dpr(win)
        return int(win.width() * win.height() * dpr * dpr)
    except Exception:
        return 0


def screen_physical_pixels(widget) -> int:
    """widget 所在屏幕的物理像素数。"""
    try:
        scr = widget.screen()
    except Exception:
        scr = None
    if scr is None:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from PySide6.QtWidgets import QApplication
            scr = QApplication.primaryScreen()
        except Exception:
            return 0
    if scr is None:
        return 0
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        g = scr.geometry()
        dpr = scr.devicePixelRatio() or 1.0
        return int(g.width() * g.height() * dpr * dpr)
    except Exception:
        return 0


def _over_dpi_degrade(widget, use_screen: bool = False) -> bool:
    """是否应降级。优先级：大屏性能模式> 像素阈值。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        if is_bigscreen_mode():
            return True
        limit = get_effective_degrade_pixels()
        if limit <= 0:
            return False
        px = (screen_physical_pixels(widget) if use_screen
              else window_physical_pixels(widget))
        return px >= limit
    except Exception:
        return False


# follow-up：超阈值机器的「快照淡入」
# 超阈值机器用快照淡入替代整窗 200ms effect：把卡片渲染成透明位图后只做整区混合，避开卡片级离屏渲染
# 构建必须在 dialog 没有 graphics effect 时进行，否则 render/grab 会丢子控件且 QPainter 报 Painter not active
# 2) 只用 RenderFlag.DrawChildren：DrawWindowBackground 对半透明 dialog 会填成不透明黑，快照必须自己是透明底
_SNAPSHOT_MARGIN = 72        # 卡片外扩量：阴影 blur 60 + offset y10 需完整入图
_SNAPSHOT_MIN_ALPHA = 250    # 卡片中心像素低于此 alpha 视为内容不可信
_snapshot_logged = False


try:  # 快照图层是本模块唯一的类定义：Qt 其余部分一律函数内惰性导入，
    # 这里必须在类定义前拿到基类；无 Qt 环境退化为 object
    from PySide6.QtWidgets import QWidget as _QtWidgetBase
except Exception:  # pragma: no cover
    _QtWidgetBase = object


class _SnapshotOverlay(_QtWidgetBase):
    """快照淡入图层：自绘一张带透明边缘的位图，整区按 t 混合。刻意不挂任何 QGraphicsEffect，而是用 painter.setOpacity 在一次 drawPixmap 里完成混合。"""

    def __init__(self, parent, pixmap, rect):
        super().__init__(parent)
        from PySide6.QtCore import Qt as _Qt
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._pm = pixmap
        self._t = 0.0
        self.setGeometry(rect)
        self.setAttribute(_Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(_Qt.WidgetAttribute.WA_NoSystemBackground, True)

    def set_snapshot_opacity(self, t):
        """设置当前淡入进度，只重绘不重排。"""
        try:
            self._t = max(0.0, min(1.0, float(t)))
        except Exception:
            self._t = 1.0
        self.update()

    def paintEvent(self, _event):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from PySide6.QtGui import QPainter
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            p = QPainter(self)
            p.setOpacity(self._t)
            p.drawPixmap(0, 0, self._pm)
            p.end()
        except Exception:
            pass


def _restore_dialog_shadow(dlg, blur_radius):
    """恢复中央卡片的阴影 effect。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtGui import QColor
        dlg.setShadowEffect(int(blur_radius), (0, 10), QColor(0, 0, 0, 100))
    except Exception:
        pass


def _build_dialog_snapshot(dlg, card, margin: int = _SNAPSHOT_MARGIN):
    """把「卡片 + 阴影」渲染成透明底快照位图；返回 (pixmap, rect)。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from PySide6.QtCore import QPoint, QRect
        from PySide6.QtGui import QPixmap, QRegion, qAlpha
        from PySide6.QtWidgets import QWidget as _QWidget
        from PySide6.QtCore import Qt as _Qt
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        r = QRect(card.geometry()).adjusted(-margin, -margin, margin, margin)
        r = r.intersected(dlg.rect())
        if r.width() < 16 or r.height() < 16:
            return None, None
        try:
            dpr = float(dlg.devicePixelRatioF() or 1.0)
        except Exception:
            dpr = 1.0
        pm = QPixmap(int(round(r.width() * dpr)), int(round(r.height() * dpr)))
        if pm.isNull():
            return None, None
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        pm.setDevicePixelRatio(dpr)
        pm.fill(_Qt.GlobalColor.transparent)
        mask = getattr(dlg, "windowMask", None)
        mask_shown = bool(mask is not None and mask.isVisible())
        card_shown = bool(card.isVisible())
        import time
        t0 = time.perf_counter()
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if mask_shown:
                mask.setVisible(False)
            if not card_shown:
                card.setVisible(True)
            dlg.render(pm, QPoint(0, 0), QRegion(r),
                       _QWidget.RenderFlag.DrawChildren)
        finally:
            if not card_shown:
                card.setVisible(False)
            if mask_shown:
                mask.setVisible(True)
        cost_ms = (time.perf_counter() - t0) * 1000.0
        # 内容可信性：卡片中心必须是不透明像素
        c = card.geometry().center() - r.topLeft()
        probe = QRect(int(c.x() * dpr), int(c.y() * dpr), 1, 1)
        img = pm.copy(probe).toImage()
        if img.isNull() or qAlpha(img.pixel(0, 0)) < _SNAPSHOT_MIN_ALPHA:
            return None, None
        global _snapshot_logged
        if not _snapshot_logged:
            # 连续完成中间变量计算以及日志和用户提示，每一步都在为下一句做铺垫
            _snapshot_logged = True
            _log(f"[perf] 快照淡入已启用：快照 {r.width()}x{r.height()} @dpr "
                 f"{dpr:.2f}，构建 {cost_ms:.2f} ms（阈值 "
                 f"{_DEFAULT_DEGRADE_PIXELS} / 自适应口径，见 perf.ini）")
        return pm, r
    except Exception:
        return None, None


def _cleanup_snapshot_fade(dlg, blur_radius=None, show_card: bool = True,
                           overlay=None):
    """收尾：撤掉快照图层、可选恢复阴影/卡片。Qt 的 QAbstractAnimation.stop() 不触发 finished，所以「淡入在途时弹窗被 done / 被重新 show」这类路径必须显式调用本函数兜底。"""
    ov = overlay if overlay is not None else getattr(
        dlg, "_perf_snapshot_overlay", None)
    if ov is not None and getattr(dlg, "_perf_snapshot_overlay", None) is ov:
        try:
            dlg._perf_snapshot_overlay = None
        except Exception:
            pass
    if ov is not None:
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把控件状态和业务方法调用放在一起做，处理完的结果直接给后面用
            ov.hide()
            ov.deleteLater()
        except Exception:
            pass
    if blur_radius is not None:
        _restore_dialog_shadow(dlg, blur_radius)
    if show_card:
        try:
            dlg.widget.setVisible(True)
        except Exception:
            pass


def _animate_snapshot_fade(dlg, card, pm, rect, blur_radius):
    """把快照图层从 0 淡到 1。每帧比对卡片几何：布局或尺寸一旦变化，快照与真实卡片就不再对齐，立即收尾回到真卡片。"""
    from PySide6.QtCore import QEasingCurve, QVariantAnimation
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    ov = _SnapshotOverlay(dlg, pm, rect)
    dlg._perf_snapshot_overlay = ov
    card_geo = card.geometry()
    state = {"done": False}

    def _finish(*_a):
        if state["done"]:
            return
        state["done"] = True
        try:
            if getattr(dlg, "_perf_fade_ani", None) is ani:
                dlg._perf_fade_ani = None
        except Exception:
            pass
        _cleanup_snapshot_fade(dlg, blur_radius=blur_radius, overlay=ov)

    # 下面几步连续调用方法把这段流程走完，顺序有先后
    ani = QVariantAnimation(dlg)
    ani.setStartValue(0.0)
    ani.setEndValue(1.0)
    ani.setDuration(200)
    try:
        ani.setEasingCurve(QEasingCurve.Type.InSine)
    except Exception:
        pass

    def _on_value(v):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            ov.set_snapshot_opacity(v)
            if card.geometry() != card_geo:
                # 先把生命周期状态准备好，再接着处理业务方法调用，几步连着做完
                ani.stop()
                _finish()
        except Exception:
            try:
                ani.stop()
            except Exception:
                pass
            _finish()

    # 连续完成信号回调以及中间变量计算，每一步都在为下一句做铺垫
    ani.valueChanged.connect(_on_value)
    ani.finished.connect(_finish)
    dlg._perf_fade_ani = ani
    ov.show()
    ov.raise_()
    ani.start()


def _start_snapshot_fade(dlg, blur_radius) -> bool:
    """准备快照淡入：先藏卡片、再排定懒构建。为什么要等下一次事件循环才构建：showEvent 里弹窗还没真正显示完，此时渲染未必拿得到最终布局；卡片必须先保持隐藏，否则会先以全不透明度闪一帧再被快照接管。"""
    try:
        card = dlg.widget
    except Exception:
        return False
    if card is None:
        return False
    try:
        card.setVisible(False)
    except Exception:
        return False

    def _build():
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not dlg.isVisible():
                _cleanup_snapshot_fade(dlg)
                return
            pm, rect = _build_dialog_snapshot(dlg, card)
            if pm is None:
                _cleanup_snapshot_fade(dlg)
                return
            _animate_snapshot_fade(dlg, card, pm, rect, blur_radius)
        except Exception:
            _cleanup_snapshot_fade(dlg)

    from PySide6.QtCore import QTimer
    QTimer.singleShot(0, _build)
    return True


# 下面四个 patch_* 是启动期补丁的统一入口，参数全部是回调而不是常量：
# 补丁模块看不到 perf 的运行时缓存，必须每次判定时回调，开关才能即时生效
def patch_dialog_animation():
    """弹窗淡入/淡出降级补丁。"""
    perf_patch_dialog.apply_dialog_animation_patch(
        lambda w: get_animation(_window_panel_key(w)),
        lambda w: _over_dpi_degrade(w),
        lambda d: resolve_dialog_fade_mode(d),
        lambda d, r: _restore_dialog_shadow(d, r),
        lambda d, r: _start_snapshot_fade(d, r),
        lambda d, *a, **kw: _cleanup_snapshot_fade(d, *a, **kw))


def patch_menu_animation():
    """菜单弹出动画降级补丁。"""
    perf_patch_menu.apply_menu_animation_patch(
        lambda menu: get_animation(_menu_panel_key(menu)), _over_dpi_degrade)


def patch_switch_animation():
    """统一页面切换过渡补丁。"""
    perf_patch_switch.apply_switch_animation_patch(_over_dpi_degrade,
                                                   get_animation)


def patch_acrylic_downsample():
    """亚克力模糊降采样补丁。"""
    perf_patch_acrylic.apply_acrylic_downsample_patch()


def set_acrylic_enabled(enabled: bool):
    """设置亚克力开关并立即持久化到 settings.json。已有窗口的亚克力不在这里重刷：绘制时每次都查 is_acrylic_enabled()，下一次重绘自然换效果，省掉一次代价高昂的全窗口重建。"""
    global _acrylic_enabled
    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
    _acrylic_enabled = bool(enabled)
    _persist("perf_acrylic", _acrylic_enabled)


def set_animation_enabled(enabled: bool):
    """设置动画开关并立即持久化到 settings.json。"""
    global _animation_enabled
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    _animation_enabled = bool(enabled)
    _persist("perf_animation", _animation_enabled)


def _persist(key: str, value: bool):
    """将单个性能选项写入配置门面 perf 域。写盘失败只吞掉：设置页已经改了内存值并即时生效，磁盘写不进去最多是下次启动回到旧值，不值得为它弹错打断用户。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        app_settings.set(key, value)
        # 旧字段 performance_mode 与新分项字段并存时语义冲突，任何一次写入都顺手清掉它，保证文件里只剩一套权威开关
        app_settings.remove("performance_mode")
    except Exception:
        pass


# Mica 云母环境兜底
# 背景：qfluentwidgets 的 FluentWindow 全系在构造时自动 setMicaEffectEnabled(True)并把窗口背景置为全透明。但 DWM 在以下场景会静默不渲染 backdrop：
# 1. RDP 远程会话 —— Mica/Acrylic 在远程桌面里明确不支持
# 2. 系统「透明效果」关闭
# 结果就是"同一份产物，有的 Win11 有云母有的没有"——且没渲染的窗口只剩透明背景 + DwmExtendFrameIntoClientArea 的裸框架，观感生硬
# 兜底策略：启动时探测一次，命中即中央短路 setMicaEffectEnabled，窗口自动回退 qfw 纯主题色背景

_SM_REMOTESESSION = 0x1000  # GetSystemMetrics：非零=当前在 RDP 会话中
_TRANSPARENCY_KEY = (r"SOFTWARE\Microsoft\Windows\CurrentVersion"
                     r"\Themes\Personalize")


def _is_remote_session() -> bool:
    """当前是否处于 RDP/远程桌面会话。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetSystemMetrics(_SM_REMOTESESSION))
    except Exception:
        return False


def _is_transparency_disabled() -> bool:
    """系统「透明效果」是否被关闭。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            _TRANSPARENCY_KEY) as k:
            v, _t = winreg.QueryValueEx(k, "EnableTransparency")
            return not int(v)
    except Exception:
        return False


def mica_block_reason() -> str:
    """返回禁用 Mica 的原因标识：below-win11 : Win10，库本身就不启用。"""
    import sys as _sys
    if _sys.platform != "win32":
        return ""
    try:
        if _sys.getwindowsversion().build < 22000:
            return "below-win11"
    except Exception:
        return "unknown-version"
    if _is_remote_session():
        return "rdp-session"
    if _is_transparency_disabled():
        return "transparency-off"
    return ""


def patch_mica_policy():
    """云母环境兜底：按当前环境 reason 应用双层短路。实现放独立模块是为了让它能在没有任何 qfluentwidgets 的环境里被单测直接调用，本模块只负责把环境探测结果传进去。"""
    perf_patch_mica.apply_mica_policy(mica_block_reason(), _log)


def _log(message: str):
    """写连接日志。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        from core.conn_logger import conn_logger
        conn_logger._write("INFO", "PERF", message)
    except Exception:
        pass


# 向后兼容

def is_performance_mode() -> bool:
    """兼容旧接口：亚克力关闭即视为性能模式。旧版只有一个总开关，现在拆成亚克力/动画/表格三项；老调用方只关心「是否在省性能」，用亚克力代表即可，不额外引入第二套语义。"""
    return not is_acrylic_enabled()


def invalidate_cache():
    """兼容旧接口：重新从 settings.json 加载。这里漏掉任何一个缓存字段，症状都是「设置页改完要重启才生效」，而且很难归因；新增带缓存的开关时必须同步加进下面的列表。"""
    global _acrylic_enabled, _animation_enabled, _table_smooth_enabled
    global _panel_table_overrides, _panel_animation_overrides
    global _lean_delegate_enabled, _dpi_degrade_pixels
    global _bigscreen_mode, _dialog_fade_mode
    global _dpi_degrade_pixels_explicit, _auto_limit, _raster_rate
    global _raster_rate_failed, _snapshot_logged
    _acrylic_enabled = None
    _animation_enabled = None
    _table_smooth_enabled = None
    _lean_delegate_enabled = None
    _dpi_degrade_pixels = None
    _bigscreen_mode = None
    _dialog_fade_mode = None
    # 自适应降级阈值：配置可能刚改过，速率缓存与标定结果一并作废
    _dpi_degrade_pixels_explicit = None
    _auto_limit = None
    _raster_rate = None
    _raster_rate_failed = False
    _snapshot_logged = False
    _panel_table_overrides = None
    _panel_animation_overrides = None
