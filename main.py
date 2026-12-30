"""AutoWork 入口文件 - 所有业务逻辑已拆分到模块化包中：core/ - 路径、日志、工具函数 win_api/ - Windows ctypes 声明 workers/ - QThread Worker 类 windows/ - SFTP/SSH/RDP 独立窗口 main_window/ - MainWindow 主窗口 styles/ - QSS 主题样式文件。"""

import os
import sys
import threading
import traceback

# Qt 运行时引导
# 场景：conda base 激活后，PATH 会注入 conda 自带的 Qt DLL，它们与 PySide6 自带的 Qt 二进制冲突，导致 Qt 平台插件加载失败。必须在 import PySide6 之前用 os.add_dll_directory 固定 PySide6 自身的 Qt 搜索路径，并让其使用自带的插件目录
import os as _os
import importlib.util as _qt_iu
_qt_handles = []
# 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
try:
    _qt_spec = _qt_iu.find_spec('PySide6')
    if _qt_spec is not None:
        _qt_locs = list(getattr(_qt_spec, 'submodule_search_locations', None) or [])
        if _qt_locs:
            _qt_pkg = _qt_locs[0]
            for _d in (_qt_pkg, _os.path.dirname(_qt_pkg),
                       _os.path.join(_os.environ.get('SystemRoot', r'C:\Windows'), 'System32')):
                if _os.path.isdir(_d):
                    try:
                        _qt_handles.append(_os.add_dll_directory(_d))
                    except OSError:
                        pass
            # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
            _os.environ['QT_PLUGIN_PATH'] = _os.path.join(_qt_pkg, 'plugins')
            _os.environ.setdefault('QT_QPA_PLATFORM_PLUGIN_PATH',
                                   _os.path.join(_qt_pkg, 'plugins', 'platforms'))
except Exception:
    pass

# 【关键】在 qfluentwidgets 导入前注入亚克力 PIL 补丁
import core.acrylic_patch  # noqa: F401

from PySide6.QtWidgets import QApplication, QSplashScreen
from PySide6.QtCore import Qt, QRect, qInstallMessageHandler
from PySide6.QtGui import QFont, QIcon, QColor, QPainter, QPixmap

# 启动关键路径只留轻量导入：qfw / 性能 patch / MainWindow 全部挪进 run_app 的闪屏之后。conn_logger/app_paths/design_tokens 无重依赖，异常钩子与闪屏要用
from core.app_paths import get_resource_dir
from core.conn_logger import conn_logger, qt_message_handler
from core.design_tokens import pt_to_px


def _make_splash(app, is_dark):
    """启动闪屏：遮住主窗口首帧布局/样式预热过程，避免用户看到半成品界面。"""
    # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
    try:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        pm = QPixmap(420, 150)
        pm.fill(QColor("#202124") if is_dark else QColor("#ffffff"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        icon = app.windowIcon()
        if not icon.isNull():
            icon.paint(p, QRect(24, 24, 44, 44))
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        p.setPen(QColor("#e8ebef") if is_dark else QColor("#202124"))
        f = QFont(app.font())
        f.setPixelSize(20)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRect(84, 26, 320, 30), Qt.AlignmentFlag.AlignLeft
                   | Qt.AlignmentFlag.AlignVCenter, "AutoWork")
        f.setPixelSize(12)
        f.setBold(False)
        p.setFont(f)
        p.setPen(QColor("#9aa0a6"))
        p.drawText(QRect(84, 62, 320, 22), Qt.AlignmentFlag.AlignLeft
                   | Qt.AlignmentFlag.AlignVCenter, "正在启动…")
        p.end()
        sp = QSplashScreen(pm)
        sp.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        return sp
    except Exception:
        return None


def run_app():
    """启动入口：装异常钩子/敏感配置迁移/主题字体，再创建主窗口进事件循环。"""
    # 全局异常钩子：主线程/后台线程未捕获异常先落盘日志，确保崩溃可追踪
    def _global_exception_hook(exc_type, exc_value, exc_tb):
        try:
            conn_logger._write('FATAL', 'MAIN', '未捕获异常（主线程）',
                               error_type=exc_type.__name__,
                               detail=''.join(traceback.format_exception(exc_type, exc_value, exc_tb)))
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _thread_exception_hook(args):
        try:
            conn_logger._write('FATAL', 'THREAD',
                               f'未捕获异常（线程 {args.thread.name if args.thread else "?"}）',
                               error_type=args.exc_type.__name__,
                               detail=''.join(traceback.format_exception(
                                   args.exc_type, args.exc_value, args.exc_traceback)))
        except Exception:
            pass

    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    sys.excepthook = _global_exception_hook
    threading.excepthook = _thread_exception_hook

    # 先把标准 logging 落到 logs/autowork.log：运行期无根 Handler 时 logger.info 全丢、warning 只进不可见的 stderr
    try:
        from core.log_setup import setup_logging
        setup_logging()
    except Exception as exc:
        conn_logger._write('ERROR', 'LOG', '初始化文件日志失败', error_type=type(exc).__name__, detail=str(exc))

    # DPI 缩放系数必须先落到环境变量、再实例化 QApplication，晚一步就不生效；启动时自动迁移：旧整文件 settings.json 按域拆分到 config/ + 明文敏感字段 DPAPI 加密，用户无感
    try:
        from core import app_settings
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        app_settings.migrate_legacy()
        _settings = app_settings.get_merged()
    except Exception:
        _settings = {}
    # 与 MainWindow.apply_dpi_scale 同源，直调纯函数，避免闪屏前牵入主窗口导入链
    from core.ui_scale import apply_dpi_scale
    apply_dpi_scale(_settings)

    app = QApplication(list(sys.argv))

    # 安装 Qt 消息处理器：qFatal/critical/warning 落盘
    qInstallMessageHandler(qt_message_handler)

    # 样式基座固定用 Fusion，所有 QSS 主题都叠在它之上
    _style_base = "Fusion"
    app.setStyle(_style_base)

    # 设置应用图标
    _icon_path = os.path.join(get_resource_dir(), "app_icon.ico")
    if os.path.isfile(_icon_path):
        app.setWindowIcon(QIcon(_icon_path))

    # 主题判定走 core.theme_policy 纯函数，不依赖 qfw/主窗口——闪屏才能在重导入之前亮起来
    from core import theme_policy
    _is_dark = theme_policy.effective_is_dark(_settings, theme_policy.system_is_dark)

    # 闪屏尽早 show：遮住后续重导入 + 主窗口构建 + 首帧预热。此前重导入在闪屏之前跑，用户双击后约 1s 无任何反馈
    splash = _make_splash(app, _is_dark)
    if splash is not None:
        # 这一段连着处理控件状态和业务方法调用，前后顺序接起来看更清楚
        splash.show()
        app.processEvents()

    # 重导入区
    from qfluentwidgets import setTheme, setThemeColor, Theme, setFontFamilies
    # 【关键】在创建任何 Fluent 控件之前设定主题
    setTheme(Theme.DARK if _is_dark else Theme.LIGHT)
    setThemeColor(theme_policy.parse_theme_color(_settings), lazy=True)
    # 锁定 Qt 调色板，禁止 Windows 深色模式向应用注入深色调色板
    QApplication.styleHints().setColorScheme(
        Qt.ColorScheme.Dark if _is_dark else Qt.ColorScheme.Light)

    # 【关键】在创建窗口/控件之前应用用户自定义字体
    try:
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        _fam = _settings.get("font_family")
        _sz = _settings.get("font_size")
        if _fam or _sz:
            if _fam:
                setFontFamilies([_fam], save=False)
            _app_font = QFont()
            if _fam:
                _app_font.setFamilies([_fam])
            else:
                _app_font.setFamilies(app.font().families())
            if _sz:
                _px = pt_to_px(_sz)
            else:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                _cur_px = app.font().pixelSize()
                _px = _cur_px if _cur_px > 0 else 14
            # 把业务方法调用和样式外观放在一起做，处理完的结果直接给后面用
            _app_font.setPixelSize(_px)
            app.setFont(_app_font)
    except Exception:
        pass

    # 中央性能 patch。各 patch 语义与降级阈值见 core/perf 文档串：菜单/弹窗动画拦截、云母兜底、亚克力降采样、hover 条带重绘、轻量表格委托、位块搬移、Switch 中文
    from core.fluent_icons import install_icon_cache
    from core.perf import (patch_menu_animation, patch_dialog_animation,
                           patch_table_hover_repaint,
                           patch_lean_table_delegate,
                           is_table_blit_enabled, patch_table_scroll_blit,
                           patch_mica_policy,
                           patch_switch_animation,
                           patch_acrylic_downsample)
    # 在导航栏和页面创建前启用，首次显示和后续切页共享常用图标。
    install_icon_cache(app)
    patch_menu_animation()
    patch_mica_policy()
    patch_dialog_animation()
    patch_acrylic_downsample()
    patch_switch_animation()
    patch_table_hover_repaint()
    patch_lean_table_delegate()
    if is_table_blit_enabled():
        patch_table_scroll_blit()
    from core.switch_cn_patch import patch_switch_cn_text
    patch_switch_cn_text()
    if splash is not None:
        app.processEvents()

    # 本地售后面板 Web 服务：daemon 线程托管前端静态页 + 反代云端 API，
    # 浏览器访问 http://localhost:8787（settings.json local_web 节点可配置/关闭）
    try:
        from core.local_web_server import start_local_web_server
        _lw = start_local_web_server(_settings)
        if _lw.get("started"):
            print(f"[AutoWork] 本地售后面板: {_lw['url']}")
    except Exception:
        pass

    # 主窗口导入 + 构建
    from main_window import MainWindow
    main_window = MainWindow()
    # offscreen 预热：强制完成首帧布局，用户不会看到半成品第一帧
    # ⚠️ WA_DontShowOnScreen 下 show() 已把 isVisible 置 True，撤属性后再 show() 是空操作——必须先 hide() 复位可见态；try/finally 保证预热异常也一定走到真 show，闪屏不会把程序"带走"
    try:
        # 先把业务方法调用准备好，再接着处理控件状态，几步连着做完
        main_window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        main_window.show()
        for _ in range(10):
            app.processEvents()
    finally:
        # 连续完成业务方法调用以及控件状态，每一步都在为下一句做铺垫
        main_window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
        main_window.hide()  # 复位可见态，确保下面的 show() 真正创建原生窗口
    if splash is not None:
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        splash.showMessage("正在准备工作台…", Qt.AlignmentFlag.AlignLeft
                           | Qt.AlignmentFlag.AlignBottom,
                           QColor("#9aa0a6"))
        app.processEvents()
    # 这组调用配合完成一段连贯处理，结果留给后面接着用
    main_window.show()
    main_window.raise_()
    main_window.activateWindow()
    if splash is not None:
        splash.finish(main_window)

    # 自动更新：先消费上次安装的回执，再按配置静默自检新版本。两者都延后到事件循环起来之后，不抢启动资源
    try:
        from PySide6.QtCore import QTimer as _QTimer
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        _QTimer.singleShot(0, main_window.consume_update_receipt_on_startup)
        _QTimer.singleShot(0, main_window.auto_check_update_on_startup)
    except Exception:
        pass

    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
    rc = app.exec()
    sys.exit(rc)


if __name__ == "__main__":  # 仅直接执行本文件时进入事件循环
    run_app()
