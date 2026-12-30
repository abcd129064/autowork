# -*- coding: utf-8 -*-
"""外观服务：主题应用、全局字体、系统主题轮询与布局切换。"""

from contextlib import contextmanager

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
from qfluentwidgets import Theme, setFontFamilies, qconfig

from core import ui_scale
from core.design_tokens import pt_to_px

# AppearanceMixin 的 QSS 委托落在 qss_runtime；按模块属性调用而非 from-import，运行期才解析，测试对 qss_runtime 的 monkeypatch 才会生效
from . import qss_runtime


def apply_theme_color(host):
    """从配置门面加载强调色到 host._theme_color 内存缓存。"""
    host._theme_color = host._parse_theme_color(host._load_settings())


def apply_global_font(host):
    """统一应用全局字体到所有顶层窗口。两项都没配就保持 qfw 按 DPI 自算的默认字体，不去覆盖。"""
    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    settings = host._load_settings()
    family = settings.get("font_family", None)
    size = settings.get("font_size", None)
    # 两项都没配就整段跳过：用空配置覆盖 qfw 按 DPI 算好的默认字体只会更糟
    if not family and not size:
        return
    if family:
        # save=False：字体真源只认 settings.json，不让 qfw 顺手再写一份自己的配置
        try:
            if list(qconfig.get(qconfig.fontFamilies)) != [family]:
                setFontFamilies([family], save=False)
        except Exception:
            setFontFamilies([family], save=False)
    app_font = QFont()
    if family:
        app_font.setFamilies([family])
    else:
        app_font.setFamilies(QApplication.font().families())
    if size:
        # 令牌里存的是 pt，Qt 的 setPixelSize 要 px，必须过一次 pt_to_px
        pixel_size = pt_to_px(size)
    else:
        # pixelSize 为 -1 表示该字体是按 pt 设置的，此时退回 14 兜底
        cur_px = QApplication.font().pixelSize()
        pixel_size = cur_px if cur_px > 0 else 14
    app_font.setPixelSize(pixel_size)
    # setFont 只对之后新建的控件生效，已存在的窗口靠下面的递归补；应用字体本身没变就不重复 setFont
    if QApplication.font() != app_font:
        QApplication.setFont(app_font)
    # QApplication.topLevelWidgets 里混着非 QWidget 对象，先过滤再套字体
    for window in QApplication.topLevelWidgets():
        if not isinstance(window, QWidget):
            continue
        set_widget_font_recursive(window, app_font)


def set_widget_font_recursive(widget, app_font):
    """递归给顶层窗口及其全部子控件套字体。"""
    targets = [widget] + list(widget.findChildren(QWidget))
    for w in targets:
        try:
            if w.font() != app_font:
                w.setFont(app_font)
                # 用基类实现：qfw 的 MenuActionListWidget 等把 update 覆写成 update(self, index)，直接 w.update() 会 TypeError
                QWidget.update(w)
        except RuntimeError:
            continue


def _iter_mica_windows():
    """收集启用了 Mica 云母的 FluentWindow 顶层实例。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    out = []
    top_fn = getattr(QApplication, "topLevelWidgets", None)
    if not callable(top_fn):
        return out
    for w in top_fn():
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not isinstance(w, QWidget):
                continue
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            eff = getattr(w, "windowEffect", None)
            mica_fn = getattr(w, "isMicaEffectEnabled", None)
            if eff is not None and callable(mica_fn) and mica_fn():
                out.append(w)
        except RuntimeError:
            continue
    return out


def _set_mica_dark_no_transition(is_dark):
    """把各 Mica 窗口切到目标深浅色，同时绕开 Windows DWM 自带的云母颜色交叉淡化。"""
    import sys as _sys
    if _sys.platform != "win32":
        return
    targets = _iter_mica_windows()
    if not targets:
        return
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        import ctypes
        from ctypes import byref, c_int
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        dwm = ctypes.windll.dwmapi
        dwmsbt_none = 1
        dwmwa_immersive_dark = 20
        dwmwa_system_backdrop_type = 38
        dark_val = 1 if is_dark else 0
        for w in targets:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 下面几步连续调用方法把这段流程走完，顺序有先后
                hwnd = int(w.winId())
                dwm.DwmSetWindowAttribute(
                    hwnd, dwmwa_system_backdrop_type, byref(c_int(dwmsbt_none)), 4)
                dwm.DwmSetWindowAttribute(
                    hwnd, dwmwa_immersive_dark, byref(c_int(dark_val)), 4)
                # 恢复 accent/usedarkmodecolors/backdrop 等完整 qfw Mica 状态；immersive dark 此时已是目标值，重设同值不会重新触发 DWM 动画
                w.windowEffect.setMicaEffect(hwnd, is_dark)
            except Exception:
                continue
    except Exception:
        pass


@contextmanager
def _suppress_plain_mica_reset():
    """在 emit themeChangedFinished 期间临时拦截普通 setMicaEffect。"""
    try:
        from qframelesswindow.windows.window_effect import WindowsWindowEffect
    except Exception:
        yield
        return
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    orig_set_mica = WindowsWindowEffect.setMicaEffect
    WindowsWindowEffect.setMicaEffect = lambda self, *a, **k: None
    try:
        yield
    finally:
        WindowsWindowEffect.setMicaEffect = orig_set_mica


def _repaint_visible_toplevels():
    """同步重绘所有可见普通顶层窗口。"""
    top_fn = getattr(QApplication, "topLevelWidgets", None)
    if not callable(top_fn):
        return
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    mask = getattr(Qt, "WindowType_Mask", 0xFF)
    skip_types = {int(Qt.WindowType.Popup), int(Qt.WindowType.ToolTip),
                  int(Qt.WindowType.SplashScreen)}
    for w in top_fn():
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            if not isinstance(w, QWidget) or not w.isVisible():
                continue
            if int(w.windowFlags() & mask) in skip_types:
                continue
            w.repaint()
        except RuntimeError:
            continue


@contextmanager
def _instant_background_colors():
    """主题切换期间把 qfw BackgroundAnimationWidget 的 120ms 背景过渡改为直落终色。"""
    try:
        from qfluentwidgets.components.widgets.card_widget import (
            BackgroundAnimationWidget)
    except Exception:
        yield
        return

    orig_update = BackgroundAnimationWidget._updateBackgroundColor

    def _direct_update(self):
        if not self.isEnabled():
            color = self._disabledBackgroundColor()
        elif isinstance(self, QLineEdit) and self.hasFocus():
            color = self._focusInBackgroundColor()
        elif self.isPressed:
            color = self._pressedBackgroundColor()
        elif self.isHover:
            color = self._hoverBackgroundColor()
        else:
            color = self._normalBackgroundColor()
        # 这一段连着处理生命周期状态和业务方法调用，前后顺序接起来看更清楚
        self.backgroundColorAni.stop()
        self.setBackgroundColor(color)

    BackgroundAnimationWidget._updateBackgroundColor = _direct_update
    try:
        yield
    finally:
        BackgroundAnimationWidget._updateBackgroundColor = orig_update


def apply_theme(host):
    """按 settings.json 的 theme_mode 原子应用 Fluent 主题、强调色与业务 QSS。"""
    settings = host._load_settings()
    # 用 effective 而不是 system：手动模式下要按用户选择，不能跟着系统跑
    is_dark = host._effective_is_dark(settings)
    target_theme = Theme.DARK if is_dark else Theme.LIGHT
    target_color = QColor(host._parse_theme_color(settings))
    target_scheme = Qt.ColorScheme.Dark if is_dark else Qt.ColorScheme.Light

    with _instant_background_colors():
        with _suppress_plain_mica_reset():
            # save=False：主题偏好真源是 settings.json，不写 qfw 自己的 config/config.json，也不触发它的全量 QSS 轮询
            cur_color = qconfig.get(qconfig.themeColor)
            if not isinstance(cur_color, QColor) or cur_color != target_color:
                qconfig.set(qconfig.themeColor, target_color, save=False)

            # qconfig.set(themeMode) 在 themeMode 值未变时会直接 return，所以把两种脱节情形分开处理补齐
            if qconfig.themeMode.value != target_theme:
                qconfig.set(qconfig.themeMode, target_theme, save=False)
                if qconfig.theme != target_theme:
                    qconfig.theme = target_theme
            elif qconfig.theme != target_theme:
                # 这一段连着处理中间变量计算和结果通知，前后顺序接起来看更清楚
                qconfig.theme = target_theme
                qconfig.themeChanged.emit(target_theme)

            # 所有可见窗口同步换色。主窗口未显示的模块按页分批刷新。
            host._apply_business_qss()
            pages = getattr(host, "_page_styles", None)
            if pages is None:
                qss_runtime.apply_stylesheet_once(target_theme)
            else:
                qss_runtime.apply_stylesheet_once(target_theme, pages)

            # 字体必须放在主题之后；高度强制同步做完，避免首帧后再跳一次行高
            host._apply_global_font()
            host._enforce_toolbar_radio_height()
            vis_fn = getattr(host, "isVisible", None)
            if callable(vis_fn) and vis_fn():
                host._enforce_toolbar_button_height()
            else:
                # 构造期 _apply_theme 早于 show，qfw 在 show polish 时才把按钮 min-height 覆盖回 35/45，仍需排队到事件循环末尾压回 32px
                QTimer.singleShot(0, host._enforce_toolbar_button_height)

            # setColorScheme 管原生标题栏/非客户区：
            # 放在无淡化 Mica 序列之前，后续 Mica 序列会直接把背底钉在目标色，消除任何淡化
            try:
                hints = QApplication.styleHints()
            except Exception:
                hints = None
            if hints is not None:
                try:
                    cur_scheme = hints.colorScheme()
                except Exception:
                    cur_scheme = None
                if cur_scheme != target_scheme:
                    hints.setColorScheme(target_scheme)

            # 通知主题流程完成：表格滚动底色缓存等非 Mica 监听照常执行；Mica 窗口的普通 setMicaEffect 已被上面的上下文短路，下面统一做无淡化重建
            qconfig.themeChangedFinished.emit()

        _set_mica_dark_no_transition(is_dark)

    # 离开事件循环前同步重绘可见顶层窗口：把所有脏 QSS/字体一次性刷进窗口表面，不让 Qt 分多个 UpdateRequest 批次绘制不同区域
    _repaint_visible_toplevels()


def init_system_theme_monitor(host):
    """初始化系统主题变化轮询。"""
    # 先立哨兵：首轮轮询必然与之不等，从而立刻对齐真实系统态
    host._last_applied_dark = None
    host._theme_poll_timer = QTimer(host)
    # 2s 是折中：再快就是空转耗电，再慢用户能看出主题变化有延迟
    host._theme_poll_timer.setInterval(2000)
    host._theme_poll_timer.timeout.connect(host._poll_system_theme)
    host._sync_theme_polling()


def sync_theme_polling(host):
    """按主题模式启停轮询：auto 才轮询，手动模式停表。"""
    settings = host._load_settings()
    if host._get_theme_mode(settings) == "auto":
        # 进 auto 先把基准对齐系统态，否则启动后第一个 tick 会误判成「刚变化」再刷一次
        host._last_applied_dark = host._effective_is_dark(settings)
        if not host._theme_poll_timer.isActive():
            host._theme_poll_timer.start()
    else:
        # 手动模式下停表：每 2s 查一次系统毫无意义
        host._theme_poll_timer.stop()


def poll_system_theme(host):
    """轮询系统深浅色：变化时自动重应用主题并记日志。只在 auto 模式下由定时器调到，手动模式已经停表。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        sys_dark = host._system_is_dark()
        # 值真变了才重应用：_apply_theme 要重建整棵 QSS 合并树，代价不低
        if sys_dark != host._last_applied_dark:
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            host._last_applied_dark = sys_dark
            host._apply_theme()
            actual = "深色" if sys_dark else "浅色"
            host._append_log(f"[主题] 检测到系统主题变化，已自动切换为{actual}")
    except KeyboardInterrupt:
        # 轮询跑在 GUI 线程，Ctrl-C 会从这里冒出来；吞掉它，别让它打断整个事件循环
        pass


def on_theme_selected(host, action):
    """主题子菜单互斥选择。"""
    if action == host._act_theme_dark:
        mode = "dark"
    elif action == host._act_theme_light:
        mode = "light"
    else:
        # 既不是深色也不是浅色就是「跟随系统」，菜单里只有这三个互斥项
        mode = "auto"
    # 写盘后立刻生效；轮询启停也要跟着新模式走，否则手动模式下仍在空转
    host._save_settings({"theme_mode": mode})
    host._apply_theme()
    host._sync_theme_polling()
    if mode == "dark":
        host._append_log("[主题] 已切换为深色主题")
    elif mode == "light":
        host._append_log("[主题] 已切换为浅色主题")
    else:
        # 连续完成中间变量计算以及日志和用户提示，每一步都在为下一句做铺垫
        actual = "深色" if host._system_is_dark() else "浅色"
        host._append_log(f"[主题] 已切换为跟随系统（当前系统为{actual}）")


def on_layout_selected(host, action):
    """布局子菜单互斥选择。"""
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    is_classic = (action == host._act_layout_classic)
    host._save_settings({"classic_layout": is_classic})
    # switch_layout 重建页面后 QSS 合并树全部失效，必须重跑 _apply_theme
    host.ui.switch_layout(classic=is_classic)
    host._apply_theme()
    layout_name = "经典布局" if is_classic else "面板布局"
    host._append_log(f"[布局] 已切换为{layout_name}")


def apply_layout(host):
    """从 settings.json 加载并应用布局偏好。只在启动时应用一次；之后用户切换走 on_layout_selected。"""
    settings = host._load_settings()
    # 老配置里没有这个键，缺省按经典布局，和升级前的观感一致
    classic = settings.get("classic_layout", True)
    if classic:
        host.ui.switch_layout(classic=True)


class AppearanceMixin:
    """UIMixin 的外观入口：方法体仍转交本模块的函数，入口名保持不变。"""

    def _apply_theme_color(self):
        """从 settings.json 加载主题强调色。"""
        return apply_theme_color(self)

    def _apply_font_size(self):
        """字号变更入口，与字族一起收敛到全局字体应用。不逐控件套字体：qfw 会持续新建控件与弹窗，逐个设置必然漏掉，同一界面就会出现两种字号，只能整体下发。"""
        self._apply_global_font()

    def _apply_font_family(self):
        """字体变更入口。"""
        self._apply_global_font()

    def _apply_global_font(self):
        """统一应用全局字体。"""
        return apply_global_font(self)

    def _set_widget_font_recursive(self, widget, app_font):
        """递归套字体。"""
        return set_widget_font_recursive(widget, app_font)

    def _apply_theme(self):
        """应用 Fluent 主题 + 业务 QSS。"""
        return apply_theme(self)

    def _apply_business_qss(self):
        """加载页面业务样式。"""
        return qss_runtime.apply_business_qss(self)

    def _reset_qss_compose_trees(self):
        """清掉 qfw 的 StyleSheetCompose 嵌套膨胀。qfw 每次 setStyleSheet 都会再包一层 compose 节点，反复切换主题后树深只增不减，绘制逐次变慢，所以要主动清一次。"""
        return qss_runtime.reset_qss_compose_trees()

    def _enforce_toolbar_radio_height(self):
        """把工具栏 RadioButton 固定到 32px。QSS 给的高度常被带图标 RadioButton 的 sizeHint 顶掉，只能建完后用代码兜底，否则工具栏会一高一低。"""
        return qss_runtime.enforce_toolbar_radio_height(self.ui)

    def _enforce_toolbar_button_height(self):
        """工具栏按钮/输入控件固定 32px。"""
        return qss_runtime.enforce_toolbar_button_height(self.ui)

    def _load_qss(self, theme_name):
        """读取 styles 下对应主题的 qss 文本。每次现读文件而不缓存内容：样式文件是可直接改的调试入口，缓存住以后改样式必须重启才能看到效果。"""
        return qss_runtime.load_qss(theme_name)

    # Qt 不暴露系统主题变更消息，只能定时轮询；手动指定深浅色时轮询会停掉

    def _init_system_theme_monitor(self):
        """初始化系统主题变化轮询。"""
        return init_system_theme_monitor(self)

    def _sync_theme_polling(self):
        """按主题模式启停轮询。"""
        return sync_theme_polling(self)

    def _poll_system_theme(self):
        """轮询系统深浅色。"""
        return poll_system_theme(self)

    def _on_theme_selected(self, action):
        """主题子菜单互斥选择。"""
        return on_theme_selected(self, action)

    def _on_layout_selected(self, action):
        """布局子菜单互斥选择。"""
        return on_layout_selected(self, action)

    def _apply_layout(self):
        """从 settings.json 加载布局偏好。"""
        return apply_layout(self)

    @staticmethod
    def apply_dpi_scale(settings):
        """在 QApplication 建起来之前设置 DPI 缩放。做成 staticmethod 是因为此刻还没有 MainWindow 实例可依附；晚于 QApplication 再设就来不及了，Qt 已按旧缩放建好内部尺寸。"""
        return ui_scale.apply_dpi_scale(settings)
