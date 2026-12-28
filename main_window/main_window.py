# -*- coding: utf-8 -*-
"""MainWindow 主类：组合所有 Mixin，包含初始化、信号连接、日志、列表加载、事件处理。"""

import os
import re
import glob
import time

from PySide6.QtWidgets import (QApplication, QWidget, QVBoxLayout,
    QListWidgetItem, QSplitter, QSizePolicy)
from PySide6.QtCore import Slot, QTimer, Qt, QDate, QDateTime, QThread, Signal
from PySide6.QtGui import QColor, QBrush, QShortcut, QKeySequence, QTextCharFormat, QPainter
from qfluentwidgets import (FluentTitleBar, FluentIcon,
    MessageBoxBase, BodyLabel, ComboBox, isDarkTheme)
# FluentWindow = FluentWindowBase + NavigationInterface
# 基类同层替换：FluentWindowBase 已自带 stackedWidget，只是 navigationInterface=None 且 addSubInterface 抛 NotImplementedError；FluentWindow 补上导航并接管页面切换
from qfluentwidgets.window.fluent_window import FluentWindow

from autowork_with_table import Ui_MainWindow
from core.utils import natural_sort_key, show_info_bar
from core.design_tokens import SEMANTIC, WINDOW_MIN_W, WINDOW_MIN_H
from core.perf import is_acrylic_enabled
from core.log_rules import DEFAULT_LOG_RULES, compile_log_rules

from .settings_mixin import SettingsMixin
from .process_mixin import ProcessMixin
from windows.remote_session.remote_mixin import RemoteMixin
from .ui_mixin import UIMixin
from .update_mixin import UpdateMixin
from .shutdown import shutdown_main_window
from workers.kd_status_worker import _KdStatusQueryWorker
from qfluentwidgets import Dialog


# 规则按顺序求值、首条命中即返回：排在后面的规则对同一行永远不会生效，所以更具体的规则必须排在更宽泛的规则之前，否则会被前面的规则整条吞掉
def _match_log_rule(line, rules):
    """返回首个命中规则的 (color, name, notify)，未命中返回 (None, None, False)。"""
    for r in rules:
        if r["regex"].search(line):
            return r["color"], r["name"], r["notify"]
    return None, None, False


class _DbSettingsDialog(MessageBoxBase):
    """数据库设置对话框：内嵌 MysqlSyncCard。"""

    def __init__(self, card, parent=None):
        # 这一段连着处理业务方法调用和实例字段赋值，前后顺序接起来看更清楚
        super().__init__(parent)
        self._card = card
        self.viewLayout.addWidget(card)
        # 卡片自带「测试连接/保存」，对话框只当容器用：隐藏 yesButton 是为了不让两个确认按钮并列，否则用户会以为点对话框按钮就会提交卡片里的修改
        self.yesButton.setText("关闭")
        self.yesButton.setVisible(False)
        self.cancelButton.setText("关闭")
        self.widget.setMinimumWidth(460)


class _LogLoadWorker(QThread):
    """后台读取日志文件并匹配高亮。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    loaded = Signal(list, int, bool, float)  # lines_data(line,color,name,notify), line_count, truncated, size_mb
    error = Signal(str)

    # tail_bytes 做成参数而不是常量，是为了让测试用很小的阈值验证截断路径，不必为了造一个超大文件而写几十 MB 的临时内容
    def __init__(self, path, rules, tail_bytes=2 * 1024 * 1024):
        # 把传入的文件路径和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__()
        self.path = path
        self.rules = rules
        self.tail_bytes = tail_bytes
    def run(self):
        """读日志尾部 → 逐行匹配高亮规则 → loaded 信号回传。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            file_size = os.path.getsize(self.path)
            truncated = False
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(self.path, 'rb') as f:
                if file_size > self.tail_bytes:
                    # 大文件只读尾部 tail_bytes(默认 2MB)：整读几十 MB 日志会卡住 UI
                    f.seek(-self.tail_bytes, os.SEEK_END)
                    raw = f.read()
                    truncated = True
                else:
                    raw = f.read()
            # errors='ignore' 容忍日志中的非法 UTF-8 字节，保证任何情况下都能展示已有内容而不是整批解码失败
            content = raw.decode('utf-8', errors='ignore')
            if truncated:
                # 尾部截断起点在任意字节处，首行必然不完整：丢弃到第一个换行为止
                first_nl = content.find('\n')
                if first_nl != -1:
                    content = content[first_nl + 1:]

            lines = content.splitlines()
            # 预计算高亮信息
            lines_data = []
            for line in lines:
                # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
                color, name, notify = _match_log_rule(line, self.rules)
                lines_data.append((line, color, name, notify))

            # 这一段连着处理中间变量计算和结果通知，前后顺序接起来看更清楚
            size_mb = file_size / (1024 * 1024)
            self.loaded.emit(lines_data, len(lines_data), truncated, size_mb)
        except Exception as e:
            self.error.emit(str(e))





class _LazyHubContainer(QWidget):
    """Hub 懒构建占位容器：objectName 即导航 routeKey，与真 Hub 同名。"""

    # 主窗口内的构建合并窗口：短于它的连续多级连点只构建最终停留的 Hub
    COALESCE_MS = 60

    def __init__(self, key, parent=None):
        # 把布局和间距和业务方法调用放在一起做，处理完的结果直接给后面用
        super().__init__(parent)
        self.setObjectName(key)
        self._key = key
        self._requested = False
        vbox = QVBoxLayout(self)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

    @property
    def _skip_switch_transition(self) -> bool:
        """骨架未填入真 Hub 时直切：避免 60ms 构建撞进 150ms 滑入动画中段引发卡顿/拉回。"""
        return self.layout().count() == 0

    def showEvent(self, event):
        super().showEvent(event)
        # 首次可见才排构建：普通宿主仍 singleShot(0) 下一轮构建；主窗口导航场景给 60ms 合并窗口，连点时划走的中间容器先返回骨架，真 Hub 不白建
        if not self._requested:
            # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
            self._requested = True
            win = self.window()
            delay = self.COALESCE_MS if (win is not None and hasattr(win, "stackedWidget")) else 0
            QTimer.singleShot(delay, self._build)

    def hideEvent(self, event):
        super().hideEvent(event)
        # 还没填入真 Hub 就切走：撤销待构建标记，下次真正停留可见时再排构建
        if self.layout().count() == 0:
            self._requested = False

    def _build(self):
        # 已填入真 Hub 不重复构建；已不可见或外层当前容器已不是自己时放弃本次延迟构建，避免用户快切走后后台还在建一个用不上的重型 Hub
        if self.layout().count() > 0:
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        win = self.window()
        stack = getattr(win, "stackedWidget", None)
        if not self.isVisible() or (stack is not None and stack.currentWidget() is not self):
            self._requested = False
            return
        if win is not None and hasattr(win, "_ensure_hub"):
            win._ensure_hub(self._key)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.layout().count() > 0:
            return  # 真 Hub 已填入，骨架让位
        # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # 中性半透明灰带：深浅主题都成立，不引入主题色硬编码
        band = QColor(255, 255, 255, 20) if isDarkTheme() else QColor(0, 0, 0, 14)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(band)
        w = max(200, self.width())
        p.drawRoundedRect(24, 24, w // 3, 28, 8, 8)
        p.drawRoundedRect(24, 72, w - 48, 120, 12, 12)
        p.drawRoundedRect(24, 208, w - 48, 120, 12, 12)
        p.end()


# Mixin 必须排在 FluentWindow 之前：MRO 从左到右解析，页面代码调到的 _load_settings/_save_settings 要先命中 SettingsMixin，基类放最后才不会被遮蔽
class MainWindow(SettingsMixin, ProcessMixin, RemoteMixin, UIMixin, UpdateMixin, FluentWindow):
    """主窗口：组合 SettingsMixin / ProcessMixin / RemoteMixin / UIMixin / UpdateMixin。"""

    def __init__(self):
        super().__init__()
        # Fluent 风格自定义标题栏
        self.setTitleBar(FluentTitleBar(self))
        # 压缩标题栏高度：默认 48px → 34px，与菜单栏/工具栏形成紧凑顶部
        self.titleBar.setFixedHeight(34)

        # 工作台页面容器
        # FluentWindow 的 hBoxLayout 已由基类装配为 [导航 | 页面区]；原写法把 vBoxLayout 直接 addLayout 进去会挤成三槽位[导航 | vBoxLayout | 空 stackedWidget]，导致内容错位、页面区留白。改为把内容装进 homeInterface 再注册为子页面
        self.homeInterface = QWidget(self)
        # 允许点击工作台空白处获得焦点，保证焦点从子控件移出后空格快捷键仍可用
        self.homeInterface.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # addSubInterface 强制要求非空 objectName，否则抛 ValueError
        self.homeInterface.setObjectName("homeInterface")
        self.home_vbox = QVBoxLayout(self.homeInterface)
        self.home_vbox.setContentsMargins(0, 0, 0, 0)
        self.home_vbox.setSpacing(0)
        # 兼容别名：Ui_MainWindow.setupUi 会把 centralwidget 加到 MainWindow.vBoxLayout 见 autowork_with_table.py:288-295 的非 QMainWindow 分支
        # 保留该分支不动，必要时可直接回退到无导航布局
        self.vBoxLayout = self.home_vbox

        # 构建 UI
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        # 统一最小窗口尺寸覆盖 setupUi 的旧值，并隔离一级页面栈的最小尺寸上传：
        # 子页内容高度不再顶高主窗口 minimumSize，窗口高度始终随用户拖拽可逆调整
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.stackedWidget.setSizePolicy(QSizePolicy.Policy.Expanding,
                                         QSizePolicy.Policy.Ignored)
        # 跑视频面板单例
        self._ledger_panel = None

        # 设置窗口标题
        self.setWindowTitle("AutoWork - 自动化工作工具")

        # 初始化 UI
        self.init_ui()
        # 入口按钮文案与侧边导航对齐：同一目的地只保留一个名字原「跑视频面板 / 售后面板 / 球桌管理」与侧边栏叫法不一致
        self.ui.btn_write_table.setText("跑视频")
        self.ui.btn_aftersale.setText("售后")
        self.ui.table_panel_btn.setText("运维管理")

        # 状态栏追加到最下方；菜单栏按需求整体移入统一设置页 _init_menubar 仍执行，只为复用 Action 对象与状态，不再插入工作台顶部
        self.vBoxLayout.addWidget(self._statusbar_widget)

        # 注册侧边导航
        self.addSubInterface(self.homeInterface, FluentIcon.HOME, "工作台")
        # 展开宽度 200px；窗口宽度不足时自动折叠为 48px qfw 1.11 的 NavigationInterface 无 setDisplayMode API
        self.navigationInterface.setExpandWidth(200)
        self.navigationInterface.setCollapsible(True)
        # 亚克力与「性能选项」联动
        self.navigationInterface.setAcrylicEnabled(is_acrylic_enabled())
        # 侧边导航占用横向空间，默认窗口加宽以容纳业务表格
        self.resize(1500, 900)

        # 业务域容器页 Hub 懒构建状态：占位容器先注册导航，真 Hub 按需构建
        self._hub_built = {}
        self._hub_containers = {}
        self._hub_failed = set()
        self._build_hub_pages()

        # 连接信号和槽
        self.connect_signals()

        self.titleBar.raise_()

    def showEvent(self, event):
        """显示事件：qfw 已在 showEvent 内 reapply 云母；主窗口构造流程复杂，DWM backdrop 可能被后续操作清掉——显示后 400ms 再补一次。"""
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().showEvent(event)
        QTimer.singleShot(400, self._reapply_mica)

    def _reapply_mica(self):
        """兜底重设云母。"""
        # 云母纯属观感：窗口销毁与这次重设存在竞态，winId 失效会抛 RuntimeError，吞掉即可，不该因为背景特效失败而中断显示流程
        try:
            if self.isMicaEffectEnabled() and self.isVisible():
                self.windowEffect.setMicaEffect(self.winId(), isDarkTheme())
        except Exception:
            pass

    def _build_hub_pages(self):
        """注册一级导航：工作台、运维管理、组件画廊、售后、跑视频、远程、相机、工具、工作留痕；底部为设置与关于。"""
        from core.frp_remote import get_session_manager
        from qfluentwidgets import NavigationItemPosition
        from main_window.hub_pages import AboutPage
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 可用性预检与旧行为一致：NetSDK 缺失时不注册相机导航；只导入不构建，构建成本仍摊到首次进入相机页
            from windows.camera import CameraHub  # noqa: F401
            _camera_ok = True
        except Exception as e:  # noqa: BLE001
            import logging
            # 这一段连着处理日志和用户提示和中间变量计算，前后顺序接起来看更清楚
            logging.getLogger(__name__).warning("相机面板加载失败（已跳过）: %s", e)
            _camera_ok = False

        # 页面通过 getattr(self.window(), "_remote_bridge", None) 取远程会话中心全局单例，与球桌面板/主窗口远程面板共享同一 frpc 进程
        # 工作台 P2P 面板初始化即需要会话管理器，此块保持 eager
        self._remote_bridge = get_session_manager()
        from windows.remote_session.tunnel_notice import install as _install_tunnel_notice
        _install_tunnel_notice(self._remote_bridge)
        # 会话面板/窗口工厂：core 只调 create_*，实现与重依赖留在 windows 层
        from windows.remote_session.session_ui import install as _install_session_ui
        _install_session_ui(self._remote_bridge)

        specs = [
            ("managementHub", FluentIcon.LIBRARY, "运维管理"),
            ("componentGalleryHub", FluentIcon.PALETTE, "组件画廊"),
            ("aftersaleHub", FluentIcon.PEOPLE, "售后"),
            ("ledgerHub", FluentIcon.VIDEO, "跑视频"),
            # 二期：远程会话中心，qfw 1.11.x 无 REMOTE 用 LINK
            ("remoteHub", FluentIcon.LINK, "远程"),
        ]
        if _camera_ok:
            specs.append(("cameraHub", FluentIcon.CAMERA, "相机"))
        specs += [
            ("toolHub", FluentIcon.DEVELOPER_TOOLS, "工具"),
            ("worklogHub", FluentIcon.EDIT, "工作留痕"),
        ]
        for key, icon, text in specs:
            # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
            container = _LazyHubContainer(key, self)
            self._hub_containers[key] = container
            self.addSubInterface(container, icon, text)

        self.navigationInterface.addSeparator()
        # 更新状态图标：必须在设置项之前加入，BOTTOM 位按加入顺序排 → 更新在设置上方；平时隐藏，发现新版才显示
        self.init_update_nav()
        settings_container = _LazyHubContainer("settingsHub", self)
        self._hub_containers["settingsHub"] = settings_container
        self.addSubInterface(settings_container, FluentIcon.SETTING, "设置",
                             NavigationItemPosition.BOTTOM)
        self.about_page = AboutPage(self)
        # 关于页「检查更新」按钮 → 主窗口编排
        self.about_page.on_check_update = self.check_for_update
        self.addSubInterface(self.about_page, FluentIcon.INFO, "关于",
                             NavigationItemPosition.BOTTOM)

        # 启动默认页面：
        # singleShot(0) 等事件循环起来再切，避开构造期副作用
        QTimer.singleShot(0, self._apply_startup_default_page)
        # 子页模块后台预热：1.5s 后避开首帧与启动任务高峰，消掉首次进 Hub 时 ~150ms 的模块冷导入阻塞
        QTimer.singleShot(1500, self._warmup_hub_modules)

    # Hub 懒构建：属性访问即按需构建
    # 测试/设置连线/跳转代码按旧名字取 Hub 的语义不变，只是把构建成本从启动期摊到首次真正使用时。构建失败缓存 None

    @property
    def management_hub(self):
        return self._ensure_hub("managementHub")

    @property
    def component_gallery_hub(self):
        return self._ensure_hub("componentGalleryHub")

    @property
    def aftersale_hub(self):
        return self._ensure_hub("aftersaleHub")

    @property
    def ledger_hub(self):
        return self._ensure_hub("ledgerHub")

    @property
    def remote_hub(self):
        return self._ensure_hub("remoteHub")

    @property
    def camera_hub(self):
        return self._ensure_hub("cameraHub")

    @property
    def tool_hub(self):
        return self._ensure_hub("toolHub")

    @property
    def worklog_hub(self):
        return self._ensure_hub("worklogHub")

    @property
    def settings_hub(self):
        return self._ensure_hub("settingsHub")

    def _ensure_hub(self, key):
        if key in self._hub_built:
            return self._hub_built[key]
        if key in self._hub_failed:
            return None
        try:
            hub = self._hub_factory(key)
        except Exception as e:  # noqa: BLE001
            self._hub_failed.add(key)
            import logging
            logging.getLogger(__name__).warning("面板构建失败（%s）: %s", key, e)
            return None
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._hub_built[key] = hub
        container = self._hub_containers.get(key)
        if container is not None:
            # 这一段连着处理中间变量计算和布局和间距，前后顺序接起来看更清楚
            container._requested = True
            container.layout().addWidget(hub)
            # switchTo(真 Hub) 经此映射回占位容器
            hub._lazy_container = container
        return hub

    def _hub_factory(self, key):
        # 构造期 parent 必须是 MainWindow：Settings/Tool/Remote Hub 把 parent 存成 _win 调 _load_settings 等服务
        # 构建后由 _ensure_hub 的 addWidget 重父到占位容器
        parent = self
        if key == "managementHub":
            from main_window.hub_pages import ManagementHub
            return ManagementHub(parent)
        if key == "componentGalleryHub":
            from windows.component_gallery import ComponentGalleryHub
            return ComponentGalleryHub(parent)
        if key == "aftersaleHub":
            from main_window.hub_pages import AftersaleHub
            return AftersaleHub(parent)
        if key == "ledgerHub":
            from main_window.hub_pages import LedgerHub
            return LedgerHub(parent)
        if key == "remoteHub":
            from windows.remote_session.remote_hub import RemoteHub
            return RemoteHub(parent)
        if key == "cameraHub":
            from windows.camera import CameraHub
            return CameraHub(parent)
        if key == "toolHub":
            from main_window.tool_hub import ToolHub
            return ToolHub(parent)
        if key == "worklogHub":
            from windows.worklog.hub import WorkLogHub
            return WorkLogHub(parent)
        if key == "settingsHub":
            from main_window.hub_pages import SettingsHubPage
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            hub = SettingsHubPage(parent)
            self._wire_settings_signals(hub)
            return hub
        raise KeyError(key)

    def _wire_settings_signals(self, settings_hub):
        """设置页信号 → 各 Hub。"""
        # 集中连接这批信号，后面不用在每个按钮点下去时手动分派
        settings_hub.aftersale_cycle_saved.connect(
            lambda: self.aftersale_hub.reload_cycles())
        settings_hub.aftersale_auto_refresh_changed.connect(
            lambda: self.aftersale_hub.apply_auto_refresh())
        settings_hub.ledger_auto_refresh_changed.connect(
            lambda: self.ledger_hub.apply_auto_refresh())
        settings_hub.table_smooth_changed.connect(self._apply_all_table_smooth)

    def switchTo(self, interface):
        """真 Hub 不在 stackedWidget 里，切页映射回容器。"""
        container = getattr(interface, "_lazy_container", None)
        if container is not None:
            interface = container
        # 切到懒占位容器立即完成：真 Hub 由 _LazyHubContainer 延后合并构建并填入容器，动画目标是容器自身 pos 不受子控件填入影响
        super().switchTo(interface)

    def _warmup_hub_modules(self):
        """后台预导入核心 Hub 的子页模块。Thread Safety: 仅做 importlib 纯模块导入，不触碰 Qt 对象；模块间 sleep 50ms 主动让出 GIL，避免与主线程首屏交互争用。"""
        import importlib
        import threading

        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        modules = (
            "main_window.hub_pages",
            "windows.management.table_page",
            "windows.management.room_page",
            "windows.management.install_page",
            "windows.management.device_page",
            "windows.management.health_page",
            "windows.management.moyu_page",
            "windows.component_gallery.hub",
            "windows.aftersale.entry",
            "windows.aftersale.records",
            "windows.aftersale.rank",
            "windows.run_video.entry",
            "windows.run_video.records",
        )
        stop_event = threading.Event()
        self._hub_warmup_stop = stop_event

        def _job():
            for mod in modules:
                if stop_event.is_set():
                    return
                try:
                    importlib.import_module(mod)
                except Exception as exc:  # noqa: BLE001
                    import logging
                    logging.getLogger(__name__).debug(
                        "子页模块预热跳过 %s: %s", mod, exc)
                time.sleep(0.05)

        threading.Thread(target=_job, name="aw-hub-mod-warmup",
                         daemon=True).start()

    def _apply_startup_default_page(self):
        """按配置 startup_default_page 切换启动展示的界面。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            key = str(self._load_settings().get(
                "startup_default_page", "homeInterface") or "homeInterface")
            # 占位容器即导航页：切到容器后 showEvent 触发真 Hub 构建，不在启动期按配置键连锁访问 Hub 属性
            pages = {"homeInterface": self.homeInterface}
            pages.update(self._hub_containers)
            target = pages.get(key)
            if target is not None and self.stackedWidget.currentWidget() is not target:
                self.switchTo(target)
        except Exception:
            pass

    def _apply_all_table_smooth(self, scope: str = "all"):
        """统一设置页平滑滚动开关变更 → 刷新受影响 Hub + 已打开顶层窗口表格。"""
        hub_map = {"aftersale": ("aftersaleHub",),
                   "management": ("managementHub",),
                   "video": ("ledgerHub",)}
        target_keys = None
        if scope and scope != "all" and scope in hub_map:
            target_keys = set(hub_map[scope])

        seen = set()
        for key, hub in list(self._hub_built.items()):
            if hub is None or (target_keys is not None and key not in target_keys):
                continue
            seen.add(id(hub))
            for name in ("_apply_table_smooth_all", "refresh_smooth"):
                fn = getattr(hub, name, None)
                if fn is not None:
                    try:
                        fn()
                    except Exception:
                        pass
                    break
        if scope in ("all", "", None, "management"):
            mgmt = self._hub_built.get("managementHub")
            if mgmt is not None:
                try:
                    mgmt._apply_remote_table_smooth()
                except Exception:
                    pass
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from PySide6.QtWidgets import QApplication
            for w in QApplication.topLevelWidgets():
                if w is self or id(w) in seen:
                    continue
                fn = getattr(w, "_apply_table_smooth_all", None)
                if fn is None or not callable(fn):
                    continue
                if target_keys is not None:
                    # 这段连续算出几个关键变量备用，后面几步直接引用结果
                    cls = type(w).__name__
                    ok = (scope in cls
                          or (scope == "aftersale" and cls in (
                              "AftersalePanelWindow", "AfterSaleStatsDialog"))
                          or (scope == "management" and cls == "ManagementPanelWindow"))
                    if not ok:
                        continue
                seen.add(id(w))
                try:
                    fn()
                except Exception:
                    pass
        except Exception:
            pass

    # 页面路由与既有调用兼容

    def switch_to_page(self, page):
        """统一页面路由：Hub 子页 → 切一级 Hub 再容器内切换；其余走 stackedWidget。页面代码里既有的 `win.switchTo(某子页)`在单窗口导航下必须经过此路由才能真正切换。"""
        if page is None:
            return
        # 用 _hub_container 属性而非 isinstance 判断：页面由各 Hub 注册，主窗口不该反过来 import 全部 Hub 类型；普通页没有该属性，直接切即可
        hub = getattr(page, "_hub_container", None)
        if hub is not None:
            outer = getattr(hub, "_lazy_container", None) or hub
            if self.stackedWidget.currentWidget() is not outer:
                # 先在外层未显示时把内页落位：目标子页随外层切入只 show 一次，不会先把 Hub 默认子页激活一遍再立刻换掉
                hub.switchTo(page)
                self.switchTo(hub)
            else:
                hub.switchTo(page)
        else:
            self.switchTo(page)

    def open_aftersale_records_for(self, table_no: str):
        """球桌右键「查看售后记录」→ 售后 Hub 记录页按桌号预筛选。"""
        hub = self.aftersale_hub
        if hub is None:
            return
        # 先写关键词再切记录页，再切外层容器，最后只补一次 refresh_async，口径与原方法一致
        hub.records_page.set_keyword(table_no)
        hub.switchTo(hub.records_page)
        self.switchTo(hub)
        hub.records_page.refresh_async()

    # 弹出面板

    # 交互整改：不再映射到旧独立面板窗口。所有 Hub 统一走 HubPopoutWindow 承载同一 Hub 页面集合；旧面板窗口仅保留给独立 shim 进程入口。字典保留为空以兼容外部读取
    _POPOUT_LEGACY = {}

    def open_hub_popout(self, hub):
        """Hub 右上「弹出面板」入口：把该面板复刻为独立窗口打开。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        key = hub.objectName()
        existing = getattr(self, "_hub_popouts", None)
        if existing is None:
            existing = self._hub_popouts = {}
        win = existing.get(key)
        if win is not None:
            # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
            try:
                # 这一段按顺序调用相关方法，把数据一步步处理到位
                win.show()
                win.raise_()
                win.activateWindow()
                return win
            except RuntimeError:
                existing.pop(key, None)  # C++ 已销毁，重建
        try:
            from main_window.hub_popout import HubPopoutWindow
            from qfluentwidgets import FluentIcon
            title = {"toolHub": "工具面板",
                     "remoteHub": "远程面板",
                     "cameraHub": "相机面板",
                     "videoEnhanceHub": "画质提升工作台",
                     "worklogHub": "工作留痕面板",
                     "managementHub": "运维管理面板",
                     "componentGalleryHub": "组件画廊",
                     "aftersaleHub": "售后面板",
                     "ledgerHub": "跑视频面板"}.get(key, "面板")
            # 远程/工具面板：
            # 弹出后各视图改管理面板式左侧子导航；其余 Hub 维持内嵌 Pivot⚠️ nav_icons 的键必须覆盖该 Hub 全部注册页
            nav_icons = {
                # 收敛：管理/售后/跑视频弹窗改承载同一 Hub 的页面，不再开旧面板窗口
                "managementHub": {"球桌管理": FluentIcon.LIBRARY,
                                  "球房管理": FluentIcon.HOME,
                                  "安装清单": FluentIcon.CALENDAR,
                                  "设备状态": FluentIcon.IOT,
                                  "设备健康度": FluentIcon.PIE_SINGLE,
                                  "小游戏": FluentIcon.GAME},
                # 四键与 ComponentGalleryHub 的 addPage 文本逐字一致，弹窗走左侧子导航
                "componentGalleryHub": {"样式与令牌": FluentIcon.PALETTE,
                                        "图标库": FluentIcon.BRUSH,
                                        "qfw 组件": FluentIcon.VIEW,
                                        "自定义控件": FluentIcon.DEVELOPER_TOOLS},
                "aftersaleHub": {"填写录入": FluentIcon.EDIT,
                                 "记录与统计": FluentIcon.LIBRARY,
                                 "售后排行": FluentIcon.CERTIFICATE},
                "ledgerHub": {"填写录入": FluentIcon.EDIT,
                              "记录与统计": FluentIcon.LIBRARY},
                "remoteHub": {"会话总览": FluentIcon.HOME,
                              "连接": FluentIcon.PEOPLE,
                              "frps 代理": FluentIcon.GLOBE,
                              "隧道配置": FluentIcon.SETTING},
                "toolHub": {"单杆视频": FluentIcon.VIDEO,
                            "端口占用": FluentIcon.CONNECT,
                            "上传清单": FluentIcon.LIBRARY,
                            "视频与日志批量整理": FluentIcon.FOLDER,
                            "视频修复": FluentIcon.MOVIE,
                            # 切帧训练集：七键逐字对齐 ToolHub 的 addPage 文本，少一个弹出面板就退回内嵌 Pivot
                            "切帧训练集": FluentIcon.PHOTO,
                            "画质提升": FluentIcon.BRUSH},
                # 画质提升：五键必须与 VideoEnhanceHub 的五个 addPage 文本逐字一致，少一个就退回内嵌 Pivot 形态
                "videoEnhanceHub": {"增强任务": FluentIcon.VIDEO,
                                    "滤镜调参": FluentIcon.FILTER,
                                    "编码输出": FluentIcon.SAVE_AS,
                                    "环境检测": FluentIcon.COMMAND_PROMPT,
                                    "质量对比": FluentIcon.PIE_SINGLE},
                # 工作留痕：五键必须与 WorkLogHub 的五个 addPage 文本逐字一致，少一个就退回内嵌 Pivot 形态
                "worklogHub": {"记录量化": FluentIcon.DOCUMENT,
                               "时间轴": FluentIcon.HISTORY,
                               "思维导图": FluentIcon.VIEW,
                               "统计汇总": FluentIcon.PIE_SINGLE,
                               "成员与分类": FluentIcon.PEOPLE},
            }.get(key)
            win = HubPopoutWindow(type(hub), self, title,
                                  nav_icons=nav_icons)
        except Exception as e:
            self._show_info_bar(f"面板弹出失败：{e}", "error", duration=5000)
            return None
        # 这一段连着处理中间变量计算和信号回调，前后顺序接起来看更清楚
        existing[key] = win
        win.destroyed.connect(lambda _o=None, k=key: existing.pop(k, None))
        win.show()
        self._append_log(f"[面板] 「{win.windowTitle()}」已弹出为独立窗口")
        return win

    # 统计图表不单独建页：售后/跑视频记录页工具栏按钮直开图表窗口，与重构前呈现一致

    # 既有页面代码的宿主属性别名
    # 页面通过 getattr(self.window(), "table_page" / "records_page" ...) 反查兄弟页面
    # 面板迁入后 window() 是主窗口，用 property 把调用转发到对应 Hub

    @property
    def table_page(self):
        """ManagementHub.table_page。"""
        return getattr(self.management_hub, "table_page", None)

    @property
    def device_page(self):
        """ManagementHub.device_page。"""
        return getattr(self.management_hub, "device_page", None)

    @property
    def health_page(self):
        """ManagementHub.health_page。"""
        return getattr(self.management_hub, "health_page", None)

    @property
    def records_page(self):
        """AftersaleHub.records_page。"""
        return getattr(self.aftersale_hub, "records_page", None)


    # 初始化

    def init_ui(self):
        """初始化 UI 组件。"""
        # 一次性加载 settings.json 到缓存
        self._reload_settings_cache()
        # 加载路径配置
        self._load_paths()
        # 初始化日志控件智能自动滚动
        self._init_log_auto_scroll()

        # 设置默认日期为昨天
        yesterday = QDate.currentDate().addDays(-1)
        self.ui.date.blockSignals(True)
        self.ui.date.setDate(yesterday)
        self.ui.date.blockSignals(False)

        # 日历预热挪到窗口可见之后：构建 CalendarView 整棵月历控件要几百 ms，压在 init_ui 里会拖慢首帧。800ms 内用户就点日历的概率极低，即便点了也只是走 qfw 原始慢路径，预热完成后自动切快路径
        QTimer.singleShot(800, self._warmup_calendar_view)

        # 初始化程序下拉框 - 扫描 snooker/bin64 目录下的 SnookerTracking*.exe
        self._load_exe_list()
        # 恢复上次选择的程序
        self._restore_exe_selection()

        # 初始化设备代码列表 - 扫描 videos 目录下的设备文件夹
        self._load_device_list()

        # 欢迎信息只进日志区、不弹 InfoBar：启动阶段弹窗会挡住用户先去点设备，而路径这类排查信息留在日志里，事后还能翻
        self._append_log("欢迎使用 AutoWork 工具！")
        self._append_log(f"程序目录: {self.exe_dir}")
        self._append_log(f"视频目录: {self.videos_dir}")
        self._append_log("请选择程序并开始工作...")

        # 存储当前选中的视频和帧数
        self.current_video = None
        self.current_frame = None

        # 存储运行的程序进程
        self.running_process = None

        # 存储当前日志文件路径
        self._current_log_path = None

        # 异步日志加载 worker
        self._log_worker = None

        # 异步解码相关
        self._decode_process = None
        self._pending_exe_path = None
        self._pending_detect_json = None

        # 进程挂起状态
        self._process_suspended = False

        # 三端启动切换状态
        self._three_running = False
        self._three_saved_mode = None  # 启动前捕获的原始分辨率，关闭时恢复

        # 初始化状态栏、右键菜单、快捷键、菜单栏
        self._init_statusbar()
        # 初始为「空闲」：暂停按钮在识别端真正运行前禁用，避免点了没有任何反应
        self._apply_play_phase()
        self._init_context_menus()
        self._init_menubar()
        self._init_shortcuts()
        # B5: 帧偏移持久化恢复
        self._restore_frame_offset()
        # B3: 第三列日志内容过滤框
        self._init_log_filter()
        # 从 settings.json 加载并应用用户自定义设置
        self._apply_theme_color()
        # 日志高亮规则
        cfg_rules = self._load_settings().get("log_highlight_rules")
        self._log_rules = compile_log_rules(cfg_rules or DEFAULT_LOG_RULES)
        self._rule_last_notify = {}  # 规则名 -> 上次通知时间
        self._apply_font_size()
        self._apply_font_family()
        self._apply_theme()
        self._init_system_theme_monitor()
        self._apply_layout()
        # Fluent ComboBox 使用自定义弹出视图，无需 setView
        self.ui.choose_exe.setMinimumWidth(150)  # 保证下拉框不被压成一条线
        # 远程状态
        self._p2p_visitors = []
        self._p2p_current_index = -1
        self._tcp_worker = None
        self._remote_session_window = None
        self._init_p2p_panel()
        # 恢复上次关闭前的远程会话
        self._restore_remote_sessions()
        # MySQL 主模式：启动周备份+ 后端状态监控
        self._init_fallback_backup()
        self._init_backend_state_monitor()
        # 数据保留自动清理：xqzg/kd 过期分区 + 其余流水表按大小清理
        self._init_data_retention()

    # 兜底备份与后端状态监控

    def _init_fallback_backup(self):
        """启动周备份：启动后延迟首次检查 + 每 24h 重复。"""
        # worker 引用挂在实例上而不是用局部变量：QThread 一旦被 GC 回收，正在运行的 run() 会连带析构，Windows 上表现为进程直接异常退出
        self._backup_worker = None
        self._backup_timer = QTimer(self)
        self._backup_timer.setInterval(24 * 60 * 60 * 1000)  # 24h
        self._backup_timer.timeout.connect(self._start_backup_worker)
        # 启动后延迟 5s 首次检查，避开启动高峰
        QTimer.singleShot(5000, self._start_backup_worker)
        self._backup_timer.start()

    def _start_backup_worker(self):
        """后台执行周备份。"""
        from database import backend
        if not backend.is_mysql_test_mode():
            return
        # 单飞守卫：24h 定时器与启动延迟检查可能撞在一起，两个备份线程并发会重复读写同一批表，结果提示也会连弹两次
        if self._backup_worker and self._backup_worker.isRunning():
            return
        from workers.backup_worker import BackupWorker
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._backup_worker = BackupWorker(self)
        self._backup_worker.result.connect(self._on_backup_result)
        self._backup_worker.start()

    def _on_backup_result(self, ok, msg, count):
        """周备份结果提示。"""
        if not ok:
            self._show_info_bar(f"MySQL 周备份失败：{msg}", "warning", duration=4000)
        # count == 0 是「本周未到期、正常跳过」，天天报成功会让成功提示贬值，所以只有真的写了数据才提示
        elif count > 0:
            self._show_info_bar(f"MySQL 周备份完成：{msg}", "success", duration=3000)

    # 数据保留自动清理

    def _init_data_retention(self):
        """数据保留清理：启动延迟首次检查 + 每 24h 重复。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._cleanup_worker = None
        self._cleanup_timer = QTimer(self)
        self._cleanup_timer.setInterval(24 * 60 * 60 * 1000)  # 24h
        self._cleanup_timer.timeout.connect(self._start_cleanup_worker)
        # 启动后延迟 8s 首次检查，与周备份的 5s 首查错开 3s：两个扫表线程撞在一起会把启动后头几秒的界面拖到明显卡顿
        QTimer.singleShot(8000, self._start_cleanup_worker)
        self._cleanup_timer.start()

    def _start_cleanup_worker(self):
        """后台执行数据保留清理。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from database.data_retention import is_enabled
            if not is_enabled():
                return
        except Exception:
            # 读取开关失败时仍执行：清理只删过期数据，静默停掉保留策略的风险大于多跑一次的代价
            pass
        if self._cleanup_worker and self._cleanup_worker.isRunning():
            return
        from workers.cleanup_worker import CleanupWorker
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._cleanup_worker = CleanupWorker(self)
        self._cleanup_worker.result.connect(self._on_cleanup_result)
        self._cleanup_worker.start()

    def _on_cleanup_result(self, ok, msg, count):
        """数据清理结果提示。"""
        if not ok:
            self._show_info_bar(f"数据清理失败：{msg}", "warning", duration=4000)
        elif count > 0:
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log(f"[数据清理] {msg}")
            self._show_info_bar(f"数据清理完成：{msg}", "success", duration=3000)

    def _init_backend_state_monitor(self):
        """后端状态轮询：降级/恢复时提示用户，并同步更新右侧数据库状态标签。"""
        from database import backend
        # 先记录当前状态作基线：少了它，首轮轮询会把「本来就在线」误判成一次状态变化，程序一启动就弹提示
        self._last_backend_state = backend.get_state()
        self._backend_state_timer = QTimer(self)
        self._backend_state_timer.setInterval(3000)
        self._backend_state_timer.timeout.connect(self._poll_backend_state)
        self._backend_state_timer.start()
        # 系统时间标签：每秒刷新
        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(1000)
        self._clock_timer.timeout.connect(self._refresh_clock)
        self._clock_timer.start()
        self._refresh_clock()
        self._refresh_db_status_text()

    def _refresh_clock(self):
        """工具栏右侧时间标签：按系统时间刷新 HH:mm:ss。"""
        try:
            # 标签缺失不该中断这个 1s 定时器，异常直接吞掉，避免每秒刷一条错误日志
            self.ui.time_label.setText(
                QDateTime.currentDateTime().toString("HH:mm:ss"))
        except Exception:
            pass

    def _refresh_db_status_text(self):
        """数据库状态标签：MySQL 在线 / SQLite 兜底。"""
        from database import backend
        label = self.ui.db_status_label
        if backend.get_state() == backend.STATE_ONLINE:
            # 连续完成显示文案以及样式外观，每一步都在为下一句做铺垫
            label.setText("数据库: MySQL 在线")
            label.setStyleSheet("color: #1D9E75;")
        else:
            # 兜底态用琥珀色而不是故障红：走 SQLite 时功能仍然可用，用红色会让人误判成「数据库不可用」而去停业务
            label.setText("数据库: SQLite 兜底")
            label.setStyleSheet("color: #BA7517;")

    def _poll_backend_state(self):
        """轮询后端状态，变化时提示并刷新右侧标签。"""
        # 3s 轮询而不是等事件通知：MySQL 空闲断连与恢复都不会主动告知客户端，只能靠定期读一次 backend 状态来发现
        from database import backend
        cur = backend.get_state()
        if cur != self._last_backend_state:
            # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
            prev = self._last_backend_state
            self._last_backend_state = cur
            if cur == backend.STATE_DEGRADED:
                self._show_info_bar("MySQL 不可用，已切换本地 SQLite 兜底",
                                    "warning", duration=5000)
            # 只在「从降级恢复」时提示：首次启动本来就在线，不该弹「已恢复在线」
            elif cur == backend.STATE_ONLINE and prev == backend.STATE_DEGRADED:
                self._show_info_bar("MySQL 已恢复在线", "success", duration=3000)
            self._refresh_db_status_text()

    def _db_test_cfg(self) -> dict:
        """从 settings 读取 mysql_sync 连接配置。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 配置文件里的 mysql_sync 密码是 DPAPI 密文，不解密直接交给 MysqlTestWorker 只会得到认证失败，让人误以为密码配错了
            from core.secrets import decrypt_settings
            raw = self._load_settings()
            if isinstance(raw, dict) and "mysql_sync" in raw:
                dec = decrypt_settings(raw)
                return dict(dec.get("mysql_sync") or {})
            return dict(raw.get("mysql_sync") or {})
        except Exception:
            return {}

    def _on_db_status_clicked(self):
        """左键点击数据库状态：后台测试 MySQL 连通性并提示。"""
        if getattr(self, "_db_test_worker", None) and self._db_test_worker.isRunning():
            self._show_info_bar("已有测试进行中，请稍候", "warning", duration=2000)
            return
        # 标签立刻切到「检测中」：测试要等网络超时，标签不变的话用户会以为点击没生效而反复点；完成后由 _on_db_test_done 统一恢复状态文案
        label = self.ui.db_status_label
        label.setText("数据库: 检测中…")
        label.setStyleSheet("color: #6B7280;")
        cfg = self._db_test_cfg()
        from workers.mysql_sync_worker import MysqlTestWorker
        # 引用留在实例上，上面那条「已有测试进行中」的守卫才有对象可查；否则连点状态标签会并发打开多个连接去测同一台库
        self._db_test_worker = MysqlTestWorker(cfg, self)
        self._db_test_worker.finished.connect(self._on_db_test_done)
        self._db_test_worker.start()
        self._append_log("[数据库] 正在测试连接...")

    def _on_db_test_done(self, ok, msg):
        # 显式测试成功 = 确定性恢复：mark_online 注释里「保留给设置页显式测试连接成功」的场景此前无人调用——用户点标签测试成功后状态机仍卡 DEGRADED，标签一直显示「SQLite 兜底」，只能等业务查询触发两次 probe 才自然翻回
        # 测试成功即回写，并同步轮询基线避免 3s 后重复弹「已恢复在线」
        if ok:
            from database import backend
            if backend.mark_online():
                self._last_backend_state = backend.STATE_ONLINE
        self._refresh_db_status_text()
        # 最近一次测试结果写进 tooltip，避免 3 秒 InfoBar 消失后无从回看；用 getattr 取 setToolTip：测试替身标签只实现了 setText/setStyleSheet
        label = self.ui.db_status_label
        set_tip = getattr(label, "setToolTip", None)
        if callable(set_tip):
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            now = QDateTime.currentDateTime().toString("HH:mm:ss")
            verdict = "连接成功" if ok else "连接失败"
            set_tip(f"最近测试 {now}：{verdict}（{msg}）\n"
                    "左键：测试数据库连通性；右键：打开数据库设置")
        if ok:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[数据库] 连接成功: {msg}")
            self._show_info_bar(msg, "success", title="MySQL 连接成功",
                                duration=3000)
        else:
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log(f"[数据库] 连接失败: {msg}")
            self._show_info_bar(msg, "error", title="MySQL 连接失败",
                                duration=4000)

    def _on_open_db_settings(self):
        """右键点击数据库状态：打开数据库设置对话框。"""
        from windows.mysql_sync_card import MysqlSyncCard
        # 连接参数编辑/保存/测试全部复用 MysqlSyncCard，主窗口不重复实现一份；sync_scope="ops" 表示这里改的是运维侧库，与业务域的库分开管理
        card = MysqlSyncCard(self, sync_scope="ops")
        card.load()
        dlg = _DbSettingsDialog(card, self)
        dlg.exec()

    def connect_signals(self):
        """连接信号和槽。"""
        # 按钮点击事件
        self.ui.flush.clicked.connect(self.on_flush_clicked)
        self.ui.start.clicked.connect(self.on_start_clicked)
        self.ui.open_daily.clicked.connect(self.on_open_daily_clicked)
        self.ui.write_table.clicked.connect(self.on_open_dir_clicked)
        self.ui.pause_btn.clicked.connect(self._on_pause_clicked)
        # 球桌管理面板入口
        # 延迟到事件循环下一轮再切页/建窗：在 clicked 的处理栈里直接切换，按钮会一直保持按下态，面板构造期间的忙碌也会卡住这次点击的重绘
        self.ui.table_panel_btn.clicked.connect(lambda: QTimer.singleShot(0, self._on_open_table_panel))
        # 售后面板入口
        self.ui.btn_aftersale.clicked.connect(
            lambda: QTimer.singleShot(0, self._on_open_aftersale))
        # 数据库状态标签：左键测连通性 / 右键进数据库设置
        self.ui.db_status_label.leftClicked.connect(self._on_db_status_clicked)
        self.ui.db_status_label.rightClicked.connect(
            lambda: QTimer.singleShot(0, self._on_open_db_settings))
        # 列表项选择事件
        self.ui.id_list.currentItemChanged.connect(self._on_id_current_changed)
        self.ui.local_video_list.currentItemChanged.connect(self._on_video_current_changed)
        # 单击只解析帧号并写 cfg.json，双击才真正拉起程序，这样浏览日志不会误触发播放
        self.ui.log_list.itemClicked.connect(self.on_log_selected)
        self.ui.log_list.itemDoubleClicked.connect(self.on_log_double_clicked)

        # 日期改变时重新加载第二列
        self.ui.date.dateChanged.connect(self._on_date_changed)

        # 程序下拉框切换时自动保存选择
        self.ui.choose_exe.currentTextChanged.connect(self._on_exe_changed)

        # 右键菜单信号
        self.ui.id_list.customContextMenuRequested.connect(self._id_list_context_menu)
        self.ui.log_list.customContextMenuRequested.connect(self._log_list_context_menu)
        self.ui.local_video_list.customContextMenuRequested.connect(self._local_video_list_context_menu)

        # 远程面板信号
        self.ui.p2p_btn.toggled.connect(self._on_p2p_toggled)
        self.ui.p2p_add_btn.clicked.connect(self._on_p2p_add)
        self.ui.p2p_delete_btn.clicked.connect(self._on_p2p_delete)
        self.ui.p2p_connect_btn.clicked.connect(self._on_p2p_connect)
        self.ui.p2p_disconnect_btn.clicked.connect(self._on_p2p_disconnect)
        self.ui.p2p_visitor_list.currentRowChanged.connect(self._on_p2p_visitor_selected)
        self.ui.p2p_mode_combo.currentIndexChanged.connect(self._on_p2p_mode_changed)
        self.ui.p2p_sftp_btn.clicked.connect(self._on_sftp_btn_clicked)
        self.ui.p2p_ssh_terminal_btn.clicked.connect(self._on_ssh_terminal_btn_clicked)
        self.ui.p2p_rdp_btn.clicked.connect(self._on_rdp_btn_clicked)

        # 启动三端按钮
        self.ui.start_three_btn.clicked.connect(self.on_start_three_clicked)

        # 跑视频面板按钮
        self.ui.btn_write_table.clicked.connect(self._on_open_ledger)

        # 帧数输入框回车确认：恢复焦点到原位，便于空格直接播放
        self.ui.input_frame.returnPressed.connect(self._on_frame_input_confirmed)

        # 设备列表实时搜索
        self.ui.id_search.textChanged.connect(self._on_id_search_debounce)
        # 日志文件列表实时搜索
        self.ui.video_search.textChanged.connect(self._on_video_search_debounce)
        # 远程面板列表实时搜索
        self.ui.p2p_search.textChanged.connect(self._on_p2p_search_changed)
        # 搜索防抖定时器
        self._search_debounce_timer = QTimer(self)
        self._search_debounce_timer.setInterval(150)
        self._search_debounce_timer.setSingleShot(True)
        self._search_debounce_callback = None
        self._search_debounce_timer.timeout.connect(self._search_debounce_fire)
        # Ctrl+F 与 Esc 全窗口各只保留一个 QShortcut：同键多个 QShortcut 会互判歧义导致都不触发
        self._id_search_sc = QShortcut(QKeySequence('Ctrl+F'), self)
        self._id_search_sc.activated.connect(self._on_search_shortcut)
        self._id_search_esc = QShortcut(QKeySequence('Escape'), self)
        self._id_search_esc.activated.connect(self._on_escape_shortcut)
        self._id_search_esc.setEnabled(False)
        self._init_search_shortcut_watcher()

        # A1: 监听 SFTP 下载完成全局信号
        self._connect_sftp_download_signal()

        # 工具栏改造须在全部信号连接后执行
        self._upgrade_toolbar()

    # 日志智能自动滚动

    _LOG_MAX_LINES = 5000  # 日志控件最大行数，超出后截断旧内容

    def _init_log_auto_scroll(self):
        """初始化日志控件的智能自动滚动功能。"""
        self._log_at_bottom = True
        # 新日志到达而用户停在历史位置时，不立刻抢滚动条，而是 1s 后再回到底部：
        # 给「想看刚刷过去那条」留出时间，期间用户自己滚回底部就取消这次强制滚动
        self._log_scroll_timer = QTimer(self)
        self._log_scroll_timer.setSingleShot(True)
        self._log_scroll_timer.setInterval(1000)
        self._log_scroll_timer.timeout.connect(self._scroll_log_to_bottom)
        self.ui.show_log.verticalScrollBar().valueChanged.connect(self._on_log_scroll_changed)
        # 批量追加定时器：将 50ms 内的多次 _append_log 合并为一次 UI 更新
        self._log_batch_timer = QTimer(self)
        self._log_batch_timer.setInterval(50)
        self._log_batch_timer.setSingleShot(True)
        self._log_batch_timer.timeout.connect(self._flush_log_batch)
        # 缓冲只存文本，高亮规则在 flush 时才统一求值：规则改了以后新入队的行立刻按新规则着色，不必等下一次重建控件
        self._log_batch_buf: list[str] = []

    def _is_log_at_bottom(self):
        """判断日志滚动条是否在底部。"""
        sb = self.ui.show_log.verticalScrollBar()
        return sb.value() >= sb.maximum() - 2

    def _on_log_scroll_changed(self, value):
        """滚动条值变化时更新底部状态标志。"""
        # 连续完成中间变量计算以及实例字段赋值，每一步都在为下一句做铺垫
        sb = self.ui.show_log.verticalScrollBar()
        self._log_at_bottom = (value >= sb.maximum() - 2)
        # 用户自己滚回底部就撤销待执行的滚动：否则 1s 后那次强制滚动会打断正在进行的拖动，表现为滚动条被"抢"回底部
        if self._log_at_bottom and self._log_scroll_timer.isActive():
            self._log_scroll_timer.stop()

    def _scroll_log_to_bottom(self):
        """将日志控件滚动到底部。"""
        # 连续完成中间变量计算以及控件状态，每一步都在为下一句做铺垫
        sb = self.ui.show_log.verticalScrollBar()
        sb.setValue(sb.maximum())

    # frp 相关日志前缀：
    # [frpc] = frpc 进程 stdout/stderr 持续噪音；[远程会话] = frpc 启停/热重载等操作日志
    _FRP_LOG_PREFIXES = ("[frpc]", "[远程会话]")

    def _append_log(self, text):
        """向日志控件追加文本，带批量合并 + 智能自动滚动 + 行数上限。"""
        # 设置开启「排除 frp 日志」时在批量缓冲入口直接丢弃；读 _settings_cache 而非另存标志位：_save_settings 重建缓存后即时生效
        if text.startswith(self._FRP_LOG_PREFIXES):
            exclude = getattr(self, "_settings_cache", {}).get(
                "home_log_exclude_frp")
            if exclude is None:
                # 缓存尚未建立：走门面兜底读一次
                exclude = self._load_settings().get("home_log_exclude_frp")
            if exclude:
                return
        # 只入队不直接渲染：frpc 输出可能瞬间几百行，逐条写控件会让布局反复重算，UI 明显卡顿，50ms 合并一次是实时感与流畅度之间的折中
        self._log_batch_buf.append(text)
        if not self._log_batch_timer.isActive():
            self._log_batch_timer.start()

    def _flush_log_batch(self):
        """将缓冲区内所有日志一次性写入控件。"""
        if not self._log_batch_buf:
            return
        # 拷贝后清空：直接 clear() 会把引用同源的 lines 一并清空
        lines = list(self._log_batch_buf)
        self._log_batch_buf.clear()

        # 逐行写入 + 字符格式着色
        # 同一规则命中多行只记一次：一次异常刷屏会连弹十几个 InfoBar
        hit_names = []
        cur = self.ui.show_log.textCursor()
        # 先移到文档末尾：用户可能把光标停在历史行上看内容，不归位的话新日志会插进历史中间，顺序全乱
        cur.movePosition(cur.MoveOperation.End)
        # 光标不在块首则先补一个块：否则 insertText 会与末行尾字符粘在同一行
        if not cur.atBlockStart():
            cur.insertBlock()
        for line in lines:
            color, name, notify = _match_log_rule(line, self._log_rules)
            if notify and name not in hit_names:
                hit_names.append(name)
            fmt = QTextCharFormat()
            if color:
                fmt.setForeground(QColor(color))
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            cur.setCharFormat(fmt)
            cur.insertText(line)
            cur.insertBlock()
        self.ui.show_log.setTextCursor(cur)

        # 行数上限截断
        doc = self.ui.show_log.document()
        if doc.blockCount() > self._LOG_MAX_LINES:
            # 从文档头选中「超出上限的行数」，整体移除最早的历史行
            cursor = self.ui.show_log.textCursor()
            cursor.movePosition(cursor.Start)
            cursor.movePosition(cursor.Down, cursor.KeepAnchor,
                                doc.blockCount() - self._LOG_MAX_LINES)
            # 一次性选中整段再删，而不是逐块 removeBlock：几千行逐块删除每次都触发一次文档重排，截断本身就成了卡顿源
            cursor.removeSelectedText()
            cursor.deleteChar()  # 删除选区末尾残留的换行符

        # 命中通知规则 → InfoBar
        now = time.time()
        for name in hit_names:
            if now - self._rule_last_notify.get(name, 0) >= 10:
                # 先把账号凭据收进实例字段，后面的方法直接读这些成员
                self._rule_last_notify[name] = now
                self._show_info_bar(f"日志命中「{name}」规则", "warning",
                                    duration=3000)

        if self._log_at_bottom:
            self._scroll_log_to_bottom()
        else:
            self._log_scroll_timer.start()

    def _show_info_bar(self, message, message_type="info", title=None, duration=2500):
        """弹出 Fluent InfoBar 消息条（右下角），与 _append_log 互不干涉。"""
        show_info_bar(message, message_type=message_type, title=title,
                      duration=duration, parent=self)

    # 列表加载

    def _update_empty_hint(self, list_widget):
        """更新列表空状态提示：无可见项时显示灰色占位文字，有可见项时隐藏。"""
        hint = getattr(list_widget, '_empty_hint', None)
        if hint is None:
            return
        # 用 setHidden 过滤的列表项不会从 count 里消失，所以不能只判 count == 0，还要看有没有可见项，否则搜索无结果时列表区是空白而非占位提示
        n = list_widget.count()
        if n == 0:
            hint.show()
            return
        for i in range(n):
            if not list_widget.item(i).isHidden():
                hint.hide()
                return
        hint.show()

    def _load_exe_list(self):
        """加载 snooker/bin64 目录下的 SnookerTracking*.exe 到程序下拉框。"""
        exe_dir = self.exe_dir
        if not os.path.exists(exe_dir):
            self._append_log(f"[警告] 目录不存在: {exe_dir}")
            return

        # 查找所有匹配的 exe 文件
        # 只认名字含 SnookerTracking 的 exe：同目录还放着调试版/旧版程序，全列出来会导致选错程序，帧号与视频对不上
        pattern = os.path.join(exe_dir, "*SnookerTracking*.exe")
        exe_files = glob.glob(pattern)

        if not exe_files:
            self._append_log(f"[警告] 未找到 SnookerTracking*.exe 文件")
            return

        # 清空并添加文件列表
        self.ui.choose_exe.clear()
        # 按文件名排序：glob 的返回顺序不保证，不排的话每次刷新同一程序会跳位
        for exe_path in sorted(exe_files):
            # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
            exe_name = os.path.basename(exe_path)
            self.ui.choose_exe.addItem(exe_name)
        # 限制下拉列表最多显示 8 项，超出自动滚动
        self.ui.choose_exe.setMaxVisibleItems(8)

        self._append_log(f"[程序] 找到 {len(exe_files)} 个可执行文件")

    def _load_device_list(self):
        """加载 videos 目录下的设备代码文件夹到 id_list。"""
        videos_dir = self.videos_dir
        if not os.path.exists(videos_dir):
            self._append_log(f"[警告] 目录不存在: {videos_dir}")
            return

        # 获取所有子目录
        device_codes = []
        try:
            for item in os.listdir(videos_dir):
                item_path = os.path.join(videos_dir, item)
                if os.path.isdir(item_path):
                    device_codes.append(item)
        except OSError as e:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[警告] 无法读取目录 {videos_dir}: {e}")
            self._show_info_bar(f"无法读取 videos 目录: {e}", "warning", duration=4000)
            return

        if not device_codes:
            # 先把日志和用户提示准备好，再接着处理业务方法调用，几步连着做完
            self._append_log(f"[警告] videos 目录下没有找到设备文件夹")
            self._update_empty_hint(self.ui.id_list)
            return

        # 清空并添加设备代码列表；批量填充期间关掉重绘——几百个设备逐项 addItem 会闪屏，耗时也翻几倍
        self.ui.id_list.setUpdatesEnabled(False)
        self.ui.id_list.clear()
        # 自然排序而非字典序：设备码带数字序号，字典序会把 1001 排到 999 前面，找设备时容易看漏
        for code in sorted(device_codes, key=natural_sort_key):
            self.ui.id_list.addItem(code)
        self.ui.id_list.setUpdatesEnabled(True)

        # 先把业务方法调用准备好，再接着处理日志和用户提示，几步连着做完
        self._update_empty_hint(self.ui.id_list)
        self._append_log(f"[设备] 找到 {len(device_codes)} 个设备代码")

    def _load_videos_for_device(self, device_code):
        """根据设备代码和选中日期加载日志文件到 local_video_list。"""
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        videos_dir = self.videos_dir
        device_dir = os.path.join(videos_dir, device_code)

        if not os.path.exists(device_dir):
            self._append_log(f"[警告] 设备目录不存在: {device_dir}")
            return

        # 获取选中日期，构建日期子目录路径
        date_str = self._get_selected_date_str()
        date_dir = os.path.join(device_dir, date_str)

        # 清空第二列
        self.ui.local_video_list.clear()

        log_files = []

        # 路径 1：日期子目录下的 txt 和 log 文件两种扩展名都收：.txt 是程序按天汇总的文本日志，.log 是旧版直接落盘的原始输出，只收一种就会漏掉另一批
        if os.path.exists(date_dir):
            # 把这几项的统计值一起累加起来，后面统一取总数
            log_files += glob.glob(os.path.join(date_dir, '*.txt'))
            log_files += glob.glob(os.path.join(date_dir, '*.log'))

        # 路径 2：设备根目录下文件名以 YYYYMMDD_ 开头的日志文件路径 2 兼容历史版本：早期程序把日志直接写在设备根目录、文件名带 YYYYMMDD_ 前缀，不扫这里就看不到那批老日志
        date_prefix = date_str.replace('-', '')  # e.g. "20251128"
        try:
            for fname in os.listdir(device_dir):
                fpath = os.path.join(device_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                if not (fname.endswith('.txt') or fname.endswith('.log')):
                    continue
                # 匹配 YYYYMMDD_ 前缀
                if fname.startswith(date_prefix + '_'):
                    # 同一文件可能同时命中路径 1 与路径 2，按 basename 判重，否则第二列会出现两条一模一样的记录
                    if not any(os.path.basename(p) == fname for p in log_files):
                        log_files.append(fpath)
        except OSError as e:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[警告] 扫描设备目录失败: {device_code} ({e})")
            self._show_info_bar(f"扫描 {device_code} 设备目录失败: {e}", "warning", duration=4000)

        if not log_files:
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._update_empty_hint(self.ui.local_video_list)
            self._append_log(f"[提示] {device_code} 下没有 {date_str} 的日志 (查找路径: {date_dir} 及设备根目录)")
            self._show_info_bar(f"{device_code} 下未找到 {date_str} 的日志", "warning")
            return

        # 与设备列表同理：关掉重绘再批量填充，几百条日志时差别肉眼可见
        self.ui.local_video_list.setUpdatesEnabled(False)
        # 按完整路径排序：日期子目录的条目排在根目录之前，组内文件名本身带 YYYYMMDD_HHMMSS，天然就是时间序，不必再解析时间
        for log_path in sorted(log_files):
            # 只显示文件名，如 20260705_131009.log
            self.ui.local_video_list.addItem(os.path.basename(log_path))
        self.ui.local_video_list.setUpdatesEnabled(True)

        # 重建列表会清掉 setHidden 状态：不按当前关键字重放一次过滤，就会出现搜索框有关键字、列表却显示全量
        self._on_video_search_changed(self.ui.video_search.text())
        self._update_empty_hint(self.ui.local_video_list)

        self._append_log(f"[日志目录] {device_code}/{date_str} 下有 {len(log_files)} 个日志文件")

    # 切换设备时必须立刻清空第三列：残留下来的上一台设备日志会被误读成当前设备的记录，接着算出的帧号也就跟着错
    def _load_logs_for_device(self, device_code):
        """初始化第三列为空，等待点击日志后展示内容。"""
        # 把控件状态和业务方法调用放在一起做，处理完的结果直接给后面用
        self.ui.log_list.clear()
        self._update_empty_hint(self.ui.log_list)

    # 列表搜索

    def _on_id_search_debounce(self, text):
        """id_search 输入防抖：150ms 内的连续输入合并为一次过滤。"""
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._search_debounce_callback = lambda: self._on_id_search_changed(text)
        self._search_debounce_timer.start()

    def _on_video_search_debounce(self, text):
        """video_search 输入防抖。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._search_debounce_callback = lambda: self._on_video_search_changed(text)
        self._search_debounce_timer.start()

    def _search_debounce_fire(self):
        """防抖到期：执行最近一次注册的搜索回调。"""
        if self._search_debounce_callback:
            # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
            self._search_debounce_callback()
            self._search_debounce_callback = None

    def _init_search_shortcut_watcher(self):
        """挂接搜索框显隐与焦点变化监听，用来按需启停 Esc 快捷键。"""
        from main_window.shortcut_policy import SearchShortcutWatcher
        watched = [self.ui.id_search, self.ui.video_search,
                   getattr(self.ui, "log_filter", None), self.ui.p2p_search]
        self._search_shortcut_watcher = SearchShortcutWatcher(
            self, watched, self.stackedWidget, self._sync_search_esc_shortcut)

    def _escape_search_target(self):
        """计算当前按 Esc 应收起的搜索区域（p2p 或 workbench）；返回 None 时 Esc 不拦截。"""
        try:
            if (QApplication.activeModalWidget() is not None
                    or QApplication.activePopupWidget() is not None):
                return None
            focus = QApplication.focusWidget()
            if focus is None:
                return None
            p2p_panel = self.ui.p2p_panel
            if p2p_panel.isVisible() and (focus is p2p_panel or p2p_panel.isAncestorOf(focus)):
                return "p2p" if self.ui.p2p_search.isVisible() else None
            home = self.homeInterface
            if self.stackedWidget.currentWidget() is not home:
                return None
            if focus is not home and not home.isAncestorOf(focus):
                return None
            for edit in (self.ui.id_search, self.ui.video_search, getattr(self.ui, "log_filter", None)):
                if edit is not None and edit.isVisible():
                    return "workbench"
        except RuntimeError:
            return None
        return None

    def _sync_search_esc_shortcut(self):
        if getattr(self, "_id_search_esc", None) is None:
            return
        want = self._escape_search_target() is not None
        try:
            if self._id_search_esc.isEnabled() != want:
                self._id_search_esc.setEnabled(want)
        except RuntimeError:
            pass

    def _on_escape_shortcut(self):
        """Esc：只在 P2P 或工作台搜索框展开时收起搜索，其他情况不启用 Esc 快捷键以免吞掉控件原生取消行为。"""
        target = self._escape_search_target()
        if target == "p2p":
            self._hide_p2p_search()
        elif target == "workbench":
            self._hide_all_search()
        self._sync_search_esc_shortcut()

    def _on_search_shortcut(self):
        """Ctrl+F：焦点在 P2P 面板切 P2P 搜索；在工作台切对应搜索框；在其他 Hub 聚焦当前页搜索框。"""
        focused = QApplication.focusWidget()
        p2p_panel = self.ui.p2p_panel
        if p2p_panel.isVisible() and (focused is p2p_panel or p2p_panel.isAncestorOf(focused)):
            self._toggle_p2p_search()
            self._sync_search_esc_shortcut()
            return
        if self.stackedWidget.currentWidget() is not self.homeInterface:
            self._focus_current_page_search()
            self._sync_search_esc_shortcut()
            return
        # 焦点在日志内容列表→ 操作 log_filter
        if focused is self.ui.log_list or focused is self.ui.log_filter:
            if self.ui.log_filter.isVisible():
                self._hide_log_filter()
            else:
                self._log_filter_shown = True
                self.ui.log_filter.show()
                self.ui.log_filter.setFocus()
        # 焦点在日志文件列表→ 操作 video_search
        elif (self.ui.local_video_list.isAncestorOf(focused)
                or focused is self.ui.local_video_list
                or focused is self.ui.video_search):
            if self.ui.video_search.isVisible():
                self._hide_video_search()
            else:
                self.ui.video_search.show()
                self.ui.video_search.setFocus()
        # 焦点在设备列表及其他情况 → 操作 id_search
        else:
            if self.ui.id_search.isVisible():
                self._hide_id_search()
            else:
                self.ui.id_search.show()
                self.ui.id_search.setFocus()
        self._sync_search_esc_shortcut()

    def _focus_current_page_search(self):
        """非工作台页面的 Ctrl+F：聚焦当前可见子页签的 _search_edit，没有则找可见的 SearchLineEdit。"""
        from qfluentwidgets import SearchLineEdit
        try:
            root = self.stackedWidget.currentWidget()
            if root is None:
                return
            for cand in [root] + root.findChildren(QWidget):
                edit = getattr(cand, "_search_edit", None)
                if edit is not None and hasattr(edit, "setFocus") and edit.isVisible():
                    edit.setFocus()
                    if hasattr(edit, "selectAll"):
                        edit.selectAll()
                    return
            for cand in root.findChildren(SearchLineEdit):
                if cand.isVisible() and cand.isEnabled():
                    cand.setFocus()
                    cand.selectAll()
                    return
        except RuntimeError:
            return

    def _hide_id_search(self):
        """隐藏设备搜索框，清空内容并恢复完整设备列表。"""
        # 屏蔽信号再 clear：clear 会触发 textChanged → 先全部清空再恢复显示，中间那一帧列表会闪一下
        self.ui.id_search.blockSignals(True)
        self.ui.id_search.clear()
        self.ui.id_search.blockSignals(False)
        self.ui.id_search.hide()
        for i in range(self.ui.id_list.count()):
            self.ui.id_list.item(i).setHidden(False)
        self._update_empty_hint(self.ui.id_list)

    def _hide_video_search(self):
        """隐藏日志文件搜索框，清空内容并恢复完整列表。"""
        # 同样先屏蔽信号：clear 触发的 textChanged 会走一遍全列表过滤，紧接着又要逐项恢复显示，等于白做两次遍历
        self.ui.video_search.blockSignals(True)
        self.ui.video_search.clear()
        self.ui.video_search.blockSignals(False)
        self.ui.video_search.hide()
        for i in range(self.ui.local_video_list.count()):
            self.ui.local_video_list.item(i).setHidden(False)
        self._update_empty_hint(self.ui.local_video_list)

    def _hide_log_filter(self):
        """隐藏日志内容过滤框，清空关键字并恢复全部行显示。"""
        # 状态位先置 False：布局切换钩子按它恢复可见性，晚置会把刚隐藏的过滤框又显示回来
        self._log_filter_shown = False
        self.ui.log_filter.blockSignals(True)
        self.ui.log_filter.clear()
        self.ui.log_filter.blockSignals(False)
        self.ui.log_filter.hide()
        for i in range(self.ui.log_list.count()):
            self.ui.log_list.item(i).setHidden(False)
        self._update_empty_hint(self.ui.log_list)

    def _hide_all_search(self):
        """隐藏所有搜索框。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._hide_id_search()
        self._hide_video_search()
        self._hide_log_filter()

    def _on_id_search_changed(self, text):
        """实时过滤设备列表：不区分大小写子串匹配，用 setHidden 控制显隐。"""
        kw = text.strip().lower()
        for i in range(self.ui.id_list.count()):
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            item = self.ui.id_list.item(i)
            item.setHidden(bool(kw) and kw not in item.text().lower())
        self._update_empty_hint(self.ui.id_list)

    def _on_video_search_changed(self, text):
        """实时过滤日志文件列表：不区分大小写子串匹配。"""
        kw = text.strip().lower()
        for i in range(self.ui.local_video_list.count()):
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            item = self.ui.local_video_list.item(i)
            item.setHidden(bool(kw) and kw not in item.text().lower())
        self._update_empty_hint(self.ui.local_video_list)

    # 第三列日志内容过滤

    def _init_log_filter(self):
        """B3: 在第三列顶部安装过滤输入框。"""
        from autowork_with_table import _create_search_line_edit
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        filt = _create_search_line_edit()
        filt.setObjectName(u"log_filter")
        filt.setPlaceholderText("过滤日志内容...")
        filt.setClearButtonEnabled(True)
        filt.setVisible(False)
        self.ui.log_filter = filt

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        container = QWidget()
        container.setObjectName(u"log_list_container")
        lay = QVBoxLayout(container)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(filt)
        # 注意：log_list 不在此处装入容器——若先装入，下方 _place_log_list_container 会因 parent is container 直接 return，导致容器永远不被放回布局
        self.ui.log_list_container = container

        # 先把信号回调准备好，再接着处理实例字段赋值，几步连着做完
        filt.textChanged.connect(self._on_log_filter_debounce)
        self._log_filter_shown = False  # 过滤框显示状态
        self._place_log_list_container()

        # 钩住布局切换：原 switch_layout 会把 log_list 直接搬进新布局，切换完成后需重新装回容器并放回原位
        orig_switch = self.ui.switch_layout

        def _switch_layout_with_log_container(classic=False):
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            orig_switch(classic)
            self._place_log_list_container()
            # 容器曾被旧布局 removeWidget 连带标记为隐藏，需显式恢复可见
            container = self.ui.log_list_container
            container.show()
            self.ui.log_filter.setVisible(
                getattr(self, '_log_filter_shown', False))

        self.ui.switch_layout = _switch_layout_with_log_container

    def _place_log_list_container(self):
        """把 log_list 装回过滤容器，并将容器放回 log_list 原位置。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        container = self.ui.log_list_container
        log_list = self.ui.log_list
        parent = log_list.parentWidget()
        if parent is container:
            return
        lay = container.layout()
        if isinstance(parent, QSplitter):
            # 经典布局：log_list 直接挂在 splitter 中，记录索引原位放回
            idx = parent.indexOf(log_list)
            lay.addWidget(log_list)
            parent.insertWidget(idx, container)
        elif parent is not None and parent.layout() is not None:
            # 面板布局：log_list 在带 header 的容器 layout 末尾
            lay.addWidget(log_list)
            parent.layout().addWidget(container, 1)

    def _on_log_filter_debounce(self, text):
        """log_filter 输入防抖：150ms 内的连续输入合并为一次过滤。"""
        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self._search_debounce_callback = lambda: self._on_log_filter_changed(text)
        self._search_debounce_timer.start()

    def _on_log_filter_changed(self, text):
        """实时过滤日志内容列表：不区分大小写子串匹配。"""
        kw = text.strip().lower()
        for i in range(self.ui.log_list.count()):
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            item = self.ui.log_list.item(i)
            item.setHidden(bool(kw) and kw not in item.text().lower())
        self._update_empty_hint(self.ui.log_list)

    def _reapply_log_filter(self):
        """日志内容重载后重新应用当前过滤条件。"""
        filt = getattr(self.ui, 'log_filter', None)
        if filt is not None:
            self._on_log_filter_changed(filt.text())

    def _on_p2p_search_changed(self, text):
        """实时过滤远程面板 visitor/服务器列表：不区分大小写子串匹配。"""
        kw = text.strip().lower()
        for i in range(self.ui.p2p_visitor_list.count()):
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            item = self.ui.p2p_visitor_list.item(i)
            item.setHidden(bool(kw) and kw not in item.text().lower())

    # 日历预热

    def _warmup_calendar_view(self):
        """预热日历面板：缓存 CalendarView 实例并复用，避免每次点击都重新创建。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from qfluentwidgets.components.date_time.calendar_view import CalendarView
            from PySide6.QtCore import QPoint

            picker = self.ui.date
            # 创建缓存实例
            cached_view = CalendarView(self.window())
            cached_view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
            cached_view.hide()

            def _fast_show_calendar_view():
                import warnings
                cached_view.setResetEnabled(picker.isRestEnabled())
                # 重新连接信号
                with warnings.catch_warnings():
                    # 下面几步连续调用方法把这段流程走完，顺序有先后
                    warnings.simplefilter("ignore", RuntimeWarning)
                    cached_view.resetted.disconnect()
                    cached_view.dateChanged.disconnect()
                # 把这组控件的事件信号一次性绑好，处理逻辑都放在各自的函数里
                cached_view.resetted.connect(picker.reset)
                cached_view.dateChanged.connect(picker._onDateChanged)

                if picker.date.isValid():
                    cached_view.setDate(picker.date)

                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                x = int(picker.width() / 2 - cached_view.sizeHint().width() / 2)
                y = picker.height()
                cached_view.exec(picker.mapToGlobal(QPoint(x, y)))

            # 替换原始方法
            # 替换私有方法而不是加事件过滤器：qfw 的日历每次点击都新建一个 CalendarView 再 exec，首帧要重建整棵月历控件，实测 0.5s 起步
            picker._showCalendarView = _fast_show_calendar_view
            # 保存引用防止 GC
            picker._cached_calendar_view = cached_view
        except Exception:
            pass

    # 日期/帧数工具

    def _restore_frame_offset(self):
        """B5: 启动时从 settings.json 恢复帧偏移，并挂接持久化。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        settings = self._load_settings()
        saved = settings.get("frame_offset")
        try:
            if saved is not None:
                self.ui.input_frame.setText(str(int(saved)))
        except (TypeError, ValueError):
            pass
        # 单次防抖 500ms：输入停止后才落盘一次，因为 _save_settings 每次都要走 DPAPI 解密旧文件→合并→再加密的全流程，每敲一键就写盘开销太大
        self._frame_offset_save_timer = QTimer(self)
        self._frame_offset_save_timer.setInterval(500)
        self._frame_offset_save_timer.setSingleShot(True)
        self._frame_offset_save_timer.timeout.connect(self._save_frame_offset)
        # 接 start 而不是直接连 _save_frame_offset：每次输入都重新计时，实现「停止输入 500ms 才落盘一次」
        self.ui.input_frame.textChanged.connect(self._frame_offset_save_timer.start)

    def _save_frame_offset(self):
        """帧偏移输入框防抖结束：合法整数才写入 settings.json。"""
        try:
            val = int(self.ui.input_frame.text().strip())
        except ValueError:
            return
        # 与已存值比较后再写：_save_settings 要整份解密-合并-加密，光标移动等不改变数值的触发不该白白多一次写盘
        if val != self._load_settings().get("frame_offset"):
            # 把业务方法调用和日志和用户提示放在一起做，处理完的结果直接给后面用
            self._save_settings({"frame_offset": val})
            self._append_log(f"[配置] 已保存帧偏移: {val}")

    def _get_selected_date_str(self):
        """获取日期选择器中的日期，格式如。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        qdate = self.ui.date.date
        date_str = qdate.toString("yyyy-MM-dd")
        return date_str

    def _get_frame_input_value(self):
        """获取输入框中的帧数值，默认 400。"""
        # 回退 400 而不是 0：0 是合法起始帧，会被原样写进 cfg.json，三端程序从片头开播，与日志里的实际帧号差出整段视频
        try:
            return int(self.ui.input_frame.text().strip())
        except (ValueError, AttributeError):
            return 400

    def _compute_video_start_frame(self, log_frame_id):
        """根据单选按钮模式计算 video_start_frame。"""
        if self.ui.input_frame_before.isChecked():
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            offset = self._get_frame_input_value()
            result = log_frame_id - offset
            # 起始帧不允许为负：负值会直接写进 video_start_frame，三端程序按负帧定位会失败，钳到 0 保底
            if result < 0:
                # 这一段连着处理日志和用户提示和中间变量计算，前后顺序接起来看更清楚
                self._append_log(
                    f"  [警告] 帧前偏移后起始帧为负值({result})，已修正为 0。"
                    f"log_frame_id={log_frame_id}, offset={offset}")
                result = 0
            self._append_log(f"  [模式] 帧前: {log_frame_id} - {offset} = {result}")
            return result
        elif self.ui.input_frame_set.isChecked():
            offset = self._get_frame_input_value()
            # 帧后只加偏移、不做负值钳制：偏移由用户显式输入，真的算成负数说明输入本身异常，保留原值才能在下游报错里看出来源，钳成 0 会掩盖问题
            result = log_frame_id + offset
            self._append_log(f"  [模式] 帧后: {log_frame_id} + {offset} = {result}")
            return result
        elif self.ui.input_frame_custom.isChecked():
            # 把中间变量计算和日志和用户提示放在一起做，处理完的结果直接给后面用
            custom = self._get_frame_input_value()
            self._append_log(f"  [模式] 自定义: {custom}")
            return custom
        else:
            # 兜底分支：三个单选全未选中时的防御性默认，按「帧前」语义处理，这是刻意兜底而不是复制粘贴的疏忽
            offset = self._get_frame_input_value()
            result = log_frame_id - offset
            if result < 0:
                # 把日志和用户提示和中间变量计算放在一起做，处理完的结果直接给后面用
                self._append_log(
                    f"  [警告] 帧前偏移后起始帧为负值({result})，已修正为 0。"
                    f"log_frame_id={log_frame_id}, offset={offset}")
                result = 0
            return result

    # 事件处理

    @Slot()
    def on_flush_clicked(self):
        """刷新按钮点击事件。"""
        self._append_log("\n[操作] 刷新数据...")

        # 先记住当前选中的设备代码和程序
        current_device = self.ui.id_list.currentItem()
        saved_device_code = current_device.text() if current_device else None
        saved_exe = self.ui.choose_exe.currentText()

        # 1. 重新扫描可执行程序下拉框
        self.ui.choose_exe.blockSignals(True)
        self._load_exe_list()
        # 恢复程序选择
        for i in range(self.ui.choose_exe.count()):
            if self.ui.choose_exe.itemText(i) == saved_exe:
                self.ui.choose_exe.setCurrentIndex(i)
                break
        self.ui.choose_exe.blockSignals(False)

        # 2. 重新扫描设备列表
        self._load_device_list()

        # 3. 恢复之前选中的设备，并重新加载其日志目录
        if saved_device_code:
            # 刷新后列表项都是新建的，只能按文本重新定位；找不到就保持无选中，不要退而选第一项，否则用户会莫名跳到别的设备上
            for i in range(self.ui.id_list.count()):
                if self.ui.id_list.item(i).text() == saved_device_code:
                    # 这组调用配合完成一段连贯处理，结果留给后面接着用
                    self.ui.id_list.setCurrentItem(self.ui.id_list.item(i))
                    self._load_videos_for_device(saved_device_code)
                    break
            # 设备重载后第三列内容已经失效，清空避免旧日志挂在新设备名下
            self.ui.log_list.clear()

        # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
        self._append_log("[刷新] 完成")
        self._show_info_bar("数据刷新完成", "success")

    @Slot()
    def on_open_daily_clicked(self):
        """打开 CPP 日志文件。"""
        if not self.ui.id_list.currentItem():
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log("[提示] 请先选择设备代码")
            self._show_info_bar("请先选择设备代码", "warning")
            return

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        device_code = self.ui.id_list.currentItem().text()
        date_str = self._get_selected_date_str()
        # 文件名由采集端按天固定为 daily_{日期}.txt，这里直接拼而不扫目录：
        # 扫目录会把同目录的历史日志也当成当天的 CPP 日志打开
        daily_path = os.path.join(
            self.videos_dir, device_code, f"daily_{date_str}.txt"
        )

        if not os.path.exists(daily_path):
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log(f"[提示] CPP 日志文件不存在: {daily_path}")
            self._show_info_bar(f"CPP 日志文件不存在: {daily_path}", "warning")
            return

        # 交给系统默认程序打开，不自己读文件：daily_*.txt 可能几百 MB，读进内存再渲染会把整个界面拖住
        os.startfile(daily_path)
        self._append_log(f"[CPP日志] 已打开: {daily_path}")

    @Slot()
    def on_open_dir_clicked(self):
        """打开目录按钮点击事件 - 打开当前选中设备的目录。"""
        if not self.ui.id_list.currentItem():
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log("[提示] 请先选择设备代码")
            self._show_info_bar("请先选择设备代码", "warning")
            return

        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        device_code = self.ui.id_list.currentItem().text()
        device_dir = os.path.join(self.videos_dir, device_code)

        if not os.path.exists(device_dir):
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._append_log(f"[提示] 目录不存在: {device_dir}")
            self._show_info_bar("目录不存在", "warning")
            return

        # 直接打开设备目录而不是视频根目录：排查问题的下一步基本都是把日志/视频拖出来，少一层层点进去
        os.startfile(device_dir)
        self._append_log(f"[打开目录] {device_dir}")

    # 跑视频面板

    def _current_ledger_context(self) -> dict:
        """收集当前球桌会话上下文。"""
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        device_code = (self.ui.id_list.currentItem().text()
                       if self.ui.id_list.currentItem() else "")
        video_item = self.ui.local_video_list.currentItem()
        video_name = video_item.text() if video_item else ""
        # 需求 3：帧数与当前选中的日志行同步——优先取 on_log_selected 解析的 frame_id；从未点击时回退 input_frame 帧偏移输入框
        if self.current_frame is not None:
            frame = str(int(self.current_frame))
        else:
            try:
                frame = str(int(self.ui.input_frame.text().strip() or 400))
            except ValueError:
                frame = "400"
        sig = ""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core import app_settings
            sig = str(app_settings.get("newlog_target_name", "") or "")
        except Exception:
            pass
        return {
            "category": "问题",
            "room_name": device_code,
            "video_name": video_name,
            "frame": frame,
            "signer": sig,
        }

    @Slot()
    def _on_open_ledger(self):
        """跑视频：切到主窗口「跑视频」Hub 的填写录入页并预填当前球桌会话。"""
        hub = getattr(self, 'ledger_hub', None)
        if hub is None:
            return
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        ctx = self._current_ledger_context()
        self.switchTo(hub)
        hub.open_entry_with_context(ctx)
        self._append_log(
            f"[跑视频] 已切换到跑视频页并预填会话: 球房={ctx['room_name'] or '-'} "
            f"视频={ctx['video_name'] or '-'} 帧={ctx['frame']}")

    @Slot()
    def _open_config_file(self, name: str):
        """打开指定配置文件。"""
        if name == "settings.json":
            # 拆分后配置位于 config/ 目录；打开目录而不是单个文件——真正的配置已拆成多个文件，逐个看才全
            try:
                from core import app_settings
                path = app_settings.config_dir()
            except Exception:
                path = os.path.join(self._get_app_dir(), "config")
            if not os.path.exists(path):
                self._append_log(f"[配置] 目录不存在: {path}")
                return
            # 先把业务方法调用准备好，再接着处理日志和用户提示，几步连着做完
            os.startfile(path)
            self._append_log(f"[配置] 已打开配置目录: {path}")
            return
        # cfg.json 跟着 exe 目录走而不是跟着用户配置走：它是程序侧的帧号/视频路径，换一个程序版本就该读那一份，混进 config/ 会串版本
        elif name == "cfg.json":
            path = os.path.join(self.exe_dir, "cfg.json")
        else:  # frpc_xtcp_panel.toml
            path = os.path.join(self._get_app_dir(), "frpc_xtcp_panel.toml")

        if not os.path.exists(path):
            self._append_log(f"[配置] 文件不存在: {path}")
            return

        # 把业务方法调用和日志和用户提示放在一起做，处理完的结果直接给后面用
        os.startfile(path)
        self._append_log(f"[配置] 已打开: {path}")

    def _step_date(self, delta_days: int):
        """日期步进：负数前移、正数后移；setDate 触发 dateChanged → 现有加载链路。"""
        self.ui.date.setDate(self.ui.date.date.addDays(delta_days))

    def _upgrade_toolbar(self):
        """工具栏接线补充：日期步进键点击。刷新按钮与日期步进键已在 Ui_MainWindow 中直接创建为图标按钮，不在运行时改动布局结构。「配置」按钮已迁移至菜单栏「配置」下拉菜单。"""
        # 把这几个信号和对应的处理函数接上，触发时各自走自己的回调
        self.ui.date_prev.clicked.connect(lambda _=False: self._step_date(-1))
        self.ui.date_next.clicked.connect(lambda _=False: self._step_date(1))

    @Slot()
    def _on_id_current_changed(self, current, previous):
        """第一列当前项改变。"""
        if current is not None:
            self.on_id_selected(current)

    def on_id_selected(self, item):
        """ID 列表项选中事件 - 加载对应设备的日志目录。"""
        # 把日志和用户提示和中间变量计算放在一起做，处理完的结果直接给后面用
        device_code = item.text()
        self._append_log(f"\n[设备选中] {device_code}")
        self._show_info_bar(f"设备选中：{device_code}", "success")
        self._update_status_device(device_code)

        # 加载该设备下的日志目录到第二列
        self._load_videos_for_device(device_code)
        # 清空第三列
        self._load_logs_for_device(device_code)

    def _on_video_current_changed(self, current, previous):
        """第二列当前项改变。"""
        if current is not None:
            self.on_video_selected(current)

    @Slot()
    def on_video_selected(self, item):
        """日志目录项选中事件 - 在第三列展示日志内容。"""
        # 先把中间变量计算准备好，再接着处理日志和用户提示，几步连着做完
        log_filename = item.text()
        self._append_log(f"\n[日志选中] {log_filename}")

        # 获取当前选中的设备代码
        if not self.ui.id_list.currentItem():
            return
        device_code = self.ui.id_list.currentItem().text()

        # 拼接完整路径：优先从日期子目录查找，找不到则尝试设备根目录
        date_str = self._get_selected_date_str()
        full_log_path = os.path.join(self.videos_dir, device_code, date_str, log_filename)
        if not os.path.exists(full_log_path):
            alt_path = os.path.join(self.videos_dir, device_code, log_filename)
            if os.path.exists(alt_path):
                full_log_path = alt_path

        # 保存路径供回调使用
        self._current_log_path = full_log_path

        # C6: 用时间戳前缀反查 kd_status，状态栏显示对应 kd 记录分类
        self._update_kd_record_status(device_code, log_filename)

        # 取消前一个正在运行的 worker
        if self._log_worker is not None and self._log_worker.isRunning():
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self._log_worker.requestInterruption()
            self._log_worker.wait(500)

        # 先占位再启动线程：后台读文件要几百毫秒，界面空着用户会以为点了没反应，往往连点几次，反而触发多次加载
        self.ui.log_list.clear()
        self.ui.log_list.addItem("加载中...")

        # 启动后台加载
        worker = _LogLoadWorker(full_log_path, self._log_rules)
        worker.loaded.connect(self._on_log_loaded)
        worker.error.connect(self._on_log_load_error)
        self._log_worker = worker  # 防止 GC
        worker.start()

    # C6: 日志↔kd 记录双向跳转

    # kd 分类 → 状态栏醒目色
    _KD_STATUS_ACCENTS = {"accuracy_files": SEMANTIC["warning"],
                          "already_files": SEMANTIC["danger"]}

    def _update_kd_record_status(self, device_code, log_filename):
        """C6 正向：选中日志时用时间戳前缀反查 kd_status 文件分类并展示。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from workers.collect_worker import clip_base_name
            base = clip_base_name(log_filename)
            # 取不到时间戳前缀就无法反查，直接放弃比拿空串去查库省一次往返
            if not base:
                return
            date_str = self._get_selected_date_str()
            # 引用挂到实例上：局部变量出作用域后 worker 会被 GC 回收，正在跑的查询会随机丢失结果
            self._kd_status_worker = _KdStatusQueryWorker(
                device_code, date_str, base, self)
            self._kd_status_worker.done.connect(self._on_kd_status_queried)
            self._kd_status_worker.start()
        except Exception as e:
            self._append_log(f"[警告] kd 记录反查启动失败: {e}")

    def _on_kd_status_queried(self, info):
        """kd 反查结果回主线程：状态栏展示。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 查无记录是常态，只更新状态栏不弹 InfoBar，否则逐条点日志会被弹窗糊满屏
            if not info:
                self._show_kd_status_message("未找到对应 kd 记录")
                return
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            cn = info.get("category_cn") or info.get("category") or ""
            accent = self._KD_STATUS_ACCENTS.get(info.get("category"))
            self._show_kd_status_message(f"对应 kd 记录：已标【{cn}】", accent)
            if accent:
                # 已标精度/问题：InfoBar 醒目提示
                self._show_info_bar(
                    f"对应 kd 记录：已标【{cn}】（{info.get('file_name')}）",
                    "warning", title="kd 记录", duration=3500)
        except Exception as e:
            self._append_log(f"[警告] kd 记录反查结果处理失败: {e}")

    def _show_kd_status_message(self, msg, accent=None, timeout=6000):
        """状态栏显示 kd 反查结果；accent 非空时临时醒目着色，超时恢复。"""
        self._show_status_message(msg, timeout)
        if accent:
            # 着色只在这条消息的有效期内：到点清样式，否则下一条普通状态会继承上次的强调色，红的黄的混在一起就分不清严重程度了
            self._status_message.setStyleSheet(f"color: {accent}; font-weight: 600;")
            QTimer.singleShot(timeout, self._status_message.clearStyleSheet)

    def focus_log_file(self, device_dir, date_str, log_fname):
        """C6 反向跳转入口：切换到指定设备+日期并选中日志文件。"""
        # 最小化时先还原再激活：窗口还停在任务栏里，raise_ 与 activateWindow 都不会把它带回屏幕，用户只会听到提示音却看不到窗口
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self.raise_()
        self.activateWindow()

        # 1. 选中设备
        target = None
        # 最多重试两次：设备目录可能是刚创建的，本地列表还没刷新；刷新一次仍找不到就是真的不存在，继续循环只是空转
        for _ in range(2):
            for i in range(self.ui.id_list.count()):
                if self.ui.id_list.item(i).text() == device_dir:
                    target = self.ui.id_list.item(i)
                    break
            if target is not None:
                break
            self._load_device_list()
        if target is None:
            self._show_info_bar(f"设备列表中未找到: {device_dir}", "warning")
            return
        if self.ui.id_list.currentItem() is not target:
            self.ui.id_list.setCurrentItem(target)

        # 2. 对齐日期
        reload_pending = True
        qdate = QDate.fromString(str(date_str), "yyyy-MM-dd")
        if qdate.isValid() and qdate != self.ui.date.date:
            # 先把业务方法调用准备好，再接着处理中间变量计算，几步连着做完
            self.ui.date.setDate(qdate)
            reload_pending = False
        if reload_pending and self.ui.id_list.currentItem() is target:
            # 设备/日期均未变化 → 手动刷新第二列
            self._load_videos_for_device(device_dir)

        # 3. 定位并选中日志文件先清除第二列搜索过滤，避免目标项被隐藏而无法定位
        self._on_video_search_changed("")
        search = getattr(self.ui, 'video_search', None)
        if search is not None and search.text():
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            search.blockSignals(True)
            search.clear()
            search.blockSignals(False)
        self._locate_video_item(str(log_fname))

    def _on_log_loaded(self, lines_data, line_count, truncated, size_mb):
        """日志加载完成，填充 UI。"""
        # 几千行逐条 addItem，不关重绘会看到列表从头滚到尾的闪烁，耗时也是数倍
        self.ui.log_list.setUpdatesEnabled(False)
        self.ui.log_list.clear()
        # 颜色在 worker 里算好、随行一起带回来：主线程只负责套 QBrush，不重跑正则，几千行也不会卡住界面
        for line, color, _name, _notify in lines_data:
            item = QListWidgetItem(line)
            if color:
                item.setForeground(QBrush(QColor(color)))
            self.ui.log_list.addItem(item)
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.ui.log_list.setUpdatesEnabled(True)
        self._update_empty_hint(self.ui.log_list)
        # 命中通知规则 → InfoBar。放到渲染循环之后单独扫一遍：在批量填充里弹窗会打断填充，拖慢整次加载
        now = time.time()
        for _line, _color, name, notify in lines_data:
            if notify and name and now - self._rule_last_notify.get(name, 0) >= 10:
                # 构造时把账号凭据存到 self 上，整个对象生命周期都能用
                self._rule_last_notify[name] = now
                self._show_info_bar(f"日志文件命中「{name}」规则", "warning",
                                    duration=3000)
        # B3: 重载后重新应用过滤条件
        self._reapply_log_filter()

        # 截断时必须说明「只显示尾部」：否则用户会以为日志从第一行开始，照着缺失的开头去排查问题
        if truncated:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[日志内容] 文件 {size_mb:.1f}MB 过大，仅显示尾部 {line_count} 行")
            self._show_info_bar(f"大文件仅加载尾部 {line_count} 行", "warning")
        else:
            # 把当前结果反馈给用户并记进日志，出了问题好回溯
            self._append_log(f"[日志内容] 已加载 {line_count} 行")
            self._show_info_bar(f"日志已加载 {line_count} 行", "success")
        self._update_status_logs(line_count)
        # 线程已结束，置空引用让它及时被回收；下次选中同一文件也要新建线程，否则会对着一个已结束的 QThread 调 isRunning 做无意义的等待
        self._log_worker = None

    def _on_log_load_error(self, error_msg):
        """日志加载失败。"""
        # 失败也要清空第三列并复位当前路径：留着上一次的日志内容会让用户以为这次打开成功了，后续右键定位还会指向旧文件
        self._append_log(f"[错误] 无法读取日志文件: {error_msg}")
        self._show_info_bar(f"无法读取日志文件: {error_msg}", "error")
        self.ui.log_list.clear()
        self._update_empty_hint(self.ui.log_list)
        self._current_log_path = None
        self._log_worker = None

    @Slot()
    def on_log_selected(self, item):
        """日志列表项选中事件 - 解析日志并更新 cfg.json。"""
        # 这一段连着处理中间变量计算和日志和用户提示，前后顺序接起来看更清楚
        log_line = item.text()
        self._append_log(f"\n[日志选中] {log_line}")

        # 解析日志：提取帧数
        # 只认 frame_id：同一行里还有时间和其它数字，用宽松正则会把时间戳当成帧号，算出来的起始帧完全错位
        frame_match = re.search(r'frame_id:(\d+)', log_line)
        if not frame_match:
            self._append_log("[警告] 日志中未找到 frame_id")
            return

        # 把中间变量计算和实例字段赋值放在一起做，处理完的结果直接给后面用
        log_frame_id = int(frame_match.group(1))
        self.current_frame = log_frame_id

        # 获取当前选中的设备代码
        if not self.ui.id_list.currentItem():
            self._append_log("[警告] 未选择设备代码")
            return

        # 从第二列获取当前选中的日志文件名，推断视频文件名
        if not self.ui.local_video_list.currentItem():
            self._append_log("[警告] 未选择日志文件")
            return

        log_filename = self.ui.local_video_list.currentItem().text()
        # 日志与录屏由采集端同名落盘，只差扩展名：直接换后缀就能找到配套视频，不必在视频目录里再搜一遍
        video_name = os.path.splitext(log_filename)[0] + '.mp4'
        # 视频查找路径：优先 videos/videos/，其次 videos/{device_code}/
        video_path_primary = os.path.join(self.videos_dir, "videos", video_name)
        device_code = self.ui.id_list.currentItem().text()
        video_path_device = os.path.join(self.videos_dir, device_code, video_name)
        if os.path.exists(video_path_primary):
            video_path = video_path_primary.replace(os.sep, '/')
        elif os.path.exists(video_path_device):
            video_path = video_path_device.replace(os.sep, '/')
        else:
            # 两处都不存在也写主路径：cfg.json 里留一个明确路径，好过留空让三端程序沿用上一局的视频
            video_path = video_path_primary.replace(os.sep, '/')
        self.current_video = video_path

        # 根据单选按钮模式计算实际起始帧
        video_start_frame = self._compute_video_start_frame(log_frame_id)

        # 更新 cfg.json
        self._update_cfg_json(video_path, video_start_frame)

    @Slot()
    def on_log_double_clicked(self, item):
        """日志列表项双击事件 - 解析日志、更新 cfg.json 并启动程序。"""
        # 如果已有程序在运行，先自动结束旧程序
        # 先结束旧进程再开新的：两个播放实例会抢同一份 cfg.json，后启动的读到的是被前一个改过的帧号
        if self.running_process is not None:
            # 先把日志和用户提示准备好，再接着处理业务方法调用，几步连着做完
            self._append_log("\n[双击] 检测到已有程序运行，自动结束旧程序...")
            self.on_end_clicked()

        # 先触发选中逻辑
        self.on_log_selected(item)

        # 然后启动播放
        self.on_start_clicked()

    def _on_date_changed(self, date):
        """日期改变时重新加载第二列日志列表。"""
        # 日期一变，当天日志集合就是另一批文件，只能整体重扫；没选设备时直接跳过，否则会用空设备码去拼路径
        current_device = self.ui.id_list.currentItem()
        if current_device:
            # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
            device_code = current_device.text()
            self._load_videos_for_device(device_code)
            # 换日期后第二列整体换了内容，第三列留着旧日志会与所选文件对不上
            self.ui.log_list.clear()

    def _on_exe_changed(self, exe_name):
        """程序下拉框改变时保存选择到配置文件。"""
        # 下拉框清空重建时会短暂给出空字符串，空值不该覆盖上次保存的选择
        if exe_name:
            # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
            self._save_settings({"last_exe": exe_name})
            self._append_log(f"[配置] 已保存程序选择: {exe_name}")
            self._show_info_bar(f"已保存程序选择: {exe_name}", "success")

    # SFTP 下载联动

    def _connect_sftp_download_signal(self):
        """A1: 连接 SFTP 下载完成全局信号。"""
        # 延迟导入不是风格问题：sftp_window 反过来依赖主窗口侧的工具函数，放到模块顶层会形成循环导入，主窗口直接起不来
        try:
            from windows.remote_session.sftp_window import GLOBAL_SIGNALS
        except Exception as e:
            self._append_log(f"[警告] SFTP 下载联动信号连接失败: {e}")
            return
        # 信号可能从 SFTP 面板的其他线程上下文发射，强制排队到主线程执行
        GLOBAL_SIGNALS.file_downloaded.connect(
            self._on_sftp_file_downloaded, Qt.QueuedConnection)

    @Slot(str, str, int)
    def _on_sftp_file_downloaded(self, device_code, file_path, batch_count):
        """A1 接收端槽：刷新设备/日志文件列表并定位高亮刚下载的文件。"""
        # 连续把过程信息落到日志或界面提示里，用户和排障都能看到
        fname = os.path.basename(file_path) if file_path else ""
        self._append_log(f"[SFTP] 接收到下载文件: {file_path}")
        self._show_info_bar(f"已接收 SFTP 下载文件 {fname}", "success")

        # 1. 设备目录名非空且不在列表 → 刷新设备列表，然后选中该设备切设备与切日期都会让第二列自动重载，用标志位记录是否还需要手动刷，避免同一份列表被重建两次
        reload_pending = True  # 是否需要手动刷新第二列
        if device_code:
            names = [self.ui.id_list.item(i).text()
                     for i in range(self.ui.id_list.count())]
            if device_code not in names:
                self._load_device_list()
            for i in range(self.ui.id_list.count()):
                item = self.ui.id_list.item(i)
                if item.text() == device_code:
                    if self.ui.id_list.currentItem() is not item:
                        # 选中变化 → on_id_selected 会自动加载第二列
                        self.ui.id_list.setCurrentItem(item)
                        reload_pending = False
                    break

        # 2. 日期选择器对齐下载文件所属日期
        qdate = self._parse_download_file_date(file_path, device_code)
        if qdate is not None and qdate.isValid() and qdate != self.ui.date.date:
            # 把业务方法调用和中间变量计算放在一起做，处理完的结果直接给后面用
            self.ui.date.setDate(qdate)
            reload_pending = False

        # 3. 设备/日期均未变化 → 手动复用现有逻辑刷新第二列
        current_device = self.ui.id_list.currentItem()
        if reload_pending and current_device is not None:
            self._load_videos_for_device(current_device.text())

        # 4. 仅日志类型文件才定位高亮，其他类型只刷新不定位
        if fname.lower().endswith(('.log', '.txt')):
            self._locate_video_item(fname)

    def _parse_download_file_date(self, file_path, device_code):
        """从下载路径推断文件所属日期：videos/{设备}/YYYY-MM-DD/xxx 或 videos/{设备}/YYYYMMDD_xxx，解析失败返回 None。"""
        if not file_path:
            return None
        if device_code:
            # relpath 跨盘符会抛 ValueError，降级成只解析文件名，避免下载目标落在别的磁盘时丢掉日期对齐能力
            try:
                rel = os.path.relpath(
                    file_path, os.path.join(self.videos_dir, device_code))
            except ValueError:
                rel = os.path.basename(file_path)
        else:
            rel = os.path.basename(file_path)
        parts = rel.replace('\\', '/').split('/')
        # 只有落在日期子目录里的文件，路径第一段才是 YYYY-MM-DD；根目录文件 parts 只有文件名一段，不能拿它当日录解析
        if len(parts) >= 2:
            qdate = QDate.fromString(parts[0], "yyyy-MM-dd")
            if qdate.isValid():
                return qdate
        fname = parts[-1]
        # 日期子目录解析失败时再按文件名前缀兜底：根目录那批老日志的时间只体现在 YYYYMMDD_ 前缀里
        if len(fname) >= 9 and fname[8] == '_':
            qdate = QDate.fromString(fname[:8], "yyyyMMdd")
            if qdate.isValid():
                return qdate
        return None

    def _locate_video_item(self, fname):
        """在第二列定位并闪烁高亮匹配 basename 的项。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        list_w = self.ui.local_video_list
        target = None
        for i in range(list_w.count()):
            item = list_w.item(i)
            # 只定位可见项：关键字过滤还在时目标可能被隐藏，选中它看起来像没反应
            if item.text() == fname and not item.isHidden():
                target = item
                break
        if target is None:
            self._append_log(f"[SFTP] 第二列未找到下载文件: {fname}（可能不属于当前日期）")
            return
        # 选中后必须 scrollToItem：刚下载的文件按名字排序往往落在列表末尾，不滚动的话只剩背景闪烁在屏幕外，用户看不到定位结果
        list_w.setCurrentItem(target)
        list_w.scrollToItem(target)
        self._flash_list_item(target)

    def _flash_list_item(self, item, times=4, interval=250):
        """列表项背景色闪烁提示。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        accent = QBrush(QColor(self._theme_color))  # 与主题强调色一致
        orig = item.data(Qt.BackgroundRole)
        # 计数放进可变容器：闭包里对局部变量赋值只会新建绑定，_tick 读到的永远是初始值，闪烁就不会停止
        state = {'n': 0}

        def _tick():
            state['n'] += 1
            if state['n'] > times:
                item.setData(Qt.BackgroundRole, orig)
                return
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            item.setData(Qt.BackgroundRole,
                         accent if state['n'] % 2 == 1 else orig)
            QTimer.singleShot(interval, _tick)

        _tick()

    # 窗口关闭清理

    def closeEvent(self, event):
        """主窗口关闭时统一释放所有子进程和远程会话资源，防止孤儿进程。"""
        # 停止可能仍在跑的子页模块后台预热线程，避免关窗后还在 import 模块
        stop = getattr(self, "_hub_warmup_stop", None)
        if stop is not None:
            stop.set()
        self._cleanup_shortcut_hooks()
        # 必须先释放业务资源再交给 Qt 销毁窗口：顺序反了，shutdown 里的回调可能打到已销毁的控件上，Windows 下直接是 access violation
        shutdown_main_window(self)

        super().closeEvent(event)
