# -*- coding: utf-8 -*-
"""业务域容器页—— 把原独立 FluentWindow 面板降层嵌入主窗口。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFontDatabase, QColor
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame,
                               QScrollArea, QSizePolicy,
                               QStackedWidget)
from qfluentwidgets import (TitleLabel, CaptionLabel, BodyLabel, CardWidget,
                            FluentIcon, SegmentedWidget, CheckableMenu,
                            ComboBox, LineEdit, SwitchButton, PushButton, qconfig)

from core.design_tokens import UI_V2
from core.theme_qss import set_transparent_bg
from core.endpoints import DEFAULT_SERVER_HOST
from windows.pivot_page import PivotPage
from main_window.setting_cards import (SettingGroup, SettingRow, make_switch,
                                       make_combo, make_button, make_spinbox)
from main_window.ui.about_view import AboutView


# 运维管理

class ManagementHub(PivotPage):
    """运维管理 Hub：球桌、球房、安装清单、设备、健康度、小游戏六个子页。设置统一放在设置页，主窗口把平滑滚动开关转发到这里刷新各表；「健康趋势」与原面板一样隐藏不挂；安装清单在弹出的独立面板里也会另建一套实例。原「组件测试」已独立为一级页「组件画廊」。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("managementHub")

        # 子页延迟导入：windows.* 会反向依赖主窗口服务，顶层导入直接成环；顺带把图表组件的导入开销摊到首次进入运维页
        from windows.management.table_page import TablePage
        from windows.management.room_page import RoomPage
        from windows.management.install_page import InstallPage
        from windows.management.device_page import DevicePage
        from windows.management.health_page import HealthPage
        from windows.management.moyu_page import GamePage

        self.table_page = TablePage(self)
        self.table_page.setObjectName("tablePage")
        self.room_page = RoomPage(self)
        self.room_page.setObjectName("roomPage")
        # 安装清单页
        self.install_page = InstallPage(self)
        self.install_page.setObjectName("installPage")
        self.device_page = DevicePage(self)
        self.device_page.setObjectName("devicePage")
        self.health_page = HealthPage(self)
        self.health_page.setObjectName("healthPage")
        self.game_page = GamePage(self)
        self.game_page.setObjectName("gamePage")

        # 注册顺序即标签顺序；lock_pivot_width 固定标签宽度，否则各页标题字数不同会让导航条在切换时左右抖动
        self.addPage(self.table_page, "球桌管理", FluentIcon.LIBRARY)
        self.addPage(self.room_page, "球房管理", FluentIcon.HOME)
        self.addPage(self.install_page, "安装清单", FluentIcon.CALENDAR)
        self.addPage(self.device_page, "设备状态", FluentIcon.IOT)
        self.addPage(self.health_page, "设备健康度", FluentIcon.PIE_SINGLE)
        self.addPage(self.game_page, "小游戏", FluentIcon.GAME)
        self.lock_pivot_width()

    def _apply_table_smooth_all(self):
        """刷新各子页表格滚动模式。子页只有部分实现该钩子，故按可选方法探测；单个子页抛错不能拦住其余页面，否则一处异常就让整批表格停在旧滚动模式上。"""
        for page in (self.table_page, self.room_page, self.install_page,
                     self.device_page, self.health_page):
            fn = getattr(page, "_apply_smooth_mode", None)
            if fn is not None:
                try:
                    fn()
                except Exception:
                    pass

    def _apply_remote_table_smooth(self):
        """刷新已打开的远程会话窗口表格。这些窗口不在主窗口导航树里，只能遍历顶层窗口去找；按类名判型而不是 import，避免本模块反向依赖远程会话包。"""
        from PySide6.QtWidgets import QApplication
        for w in QApplication.topLevelWidgets():
            if type(w).__name__ in ("TunnelPanelWindow", "ConnDiagPanel"):
                fn = getattr(w, "_apply_smooth_mode", None)
                if fn is not None:
                    try:
                        fn()
                    except Exception:
                        pass


# 售后

class AftersaleHub(PivotPage):
    """售后：三页 Pivot。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("aftersaleHub")

        # 三个子页共享同一批数据库连接与筛选状态，因此跳转只在本 Pivot 内切页；独立弹出的 AftersalePanelWindow 是另一套实例
        from windows.aftersale.entry import EntryPage
        from windows.aftersale.rank import RankPage
        from windows.aftersale.records import RecordsPage

        self.entry_page = EntryPage(self)
        self.entry_page.setObjectName("aftersaleEntryPage")
        self.records_page = RecordsPage(self)
        self.records_page.setObjectName("aftersaleRecordsPage")
        self.rank_page = RankPage(self)
        self.rank_page.setObjectName("aftersaleRankPage")

        self.addPage(self.entry_page, "填写录入", FluentIcon.EDIT)
        self.addPage(self.records_page, "记录与统计", FluentIcon.LIBRARY)
        self.addPage(self.rank_page, "售后排行", FluentIcon.CERTIFICATE)
        # 明细跳转走结构化精确筛选，避免纯桌号在 8 字段 LIKE 里跨球房串数据；字符串入口保留兼容旧调用
        self.rank_page.use_structured_jump = True
        self.rank_page.jump_to_records_filtered.connect(self._on_rank_jump_records)
        self.rank_page.jump_to_records.connect(self._on_rank_jump_records)
        self.lock_pivot_width()

    def _on_rank_jump_records(self, payload):
        """排行页「明细」跳转：dict 走精确筛选，字符串按关键词搜。必须先把条件写进记录页再切页，不然切页先按旧条件查一遍全量白闪一下。dict 分支的 apply_external_filter 内部已经查过一次，这里不用再刷新。"""
        if isinstance(payload, dict):
            self.records_page.apply_external_filter(payload)
            self.switchTo(self.records_page)
            return
        self.records_page.set_keyword(str(payload or ""))
        self.switchTo(self.records_page)
        self.records_page.refresh_async()

    def reload_cycles(self):
        """周期设置保存成功：记录页重建周期下拉并重查，排行页选项重置。必须先清 _cycles_loaded 再调加载：只有该标志为 False 才会重新拉周期列表，否则新周期进了下拉、表格却还停在旧账期。"""
        self.records_page._cycles_loaded = False
        self.records_page._load_cycles_then_data()
        self.rank_page.reload_options()

    def apply_auto_refresh(self):
        """自动刷新开关/间隔变更：记录页即时启停定时器。记录页可能晚于设置页构建完成，这里吞掉异常，保证设置开关本身永远不会因为子页未就绪而报错。"""
        try:
            self.records_page._sync_auto_timer()
        except Exception:
            pass

    def refresh_smooth(self):
        """平滑滚动开关变更后，把记录页和排行页两张表一起刷新。"""
        for page in (self.records_page, self.rank_page):
            try:
                page._apply_smooth_mode()
            except Exception:
                pass

    def _apply_table_smooth_all(self):
        """主窗口平滑开关广播协议同名入口。"""
        self.refresh_smooth()

    def open_records_for_table(self, table_no: str):
        """球桌管理右键入口：跳转记录页并按桌号预筛选。复用记录页的通用关键词过滤而不新增筛选参数：右键只传桌号，记录页不必知道调用方来自球桌页还是排行页。"""
        self.records_page.set_keyword(table_no)
        self.switchTo(self.records_page)
        self.records_page.refresh_async()


# 跑视频

class LedgerHub(PivotPage):
    """跑视频：两页 Pivot。设置项已迁到统一设置界面，本类只留业务页，不再自建配置卡片。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ledgerHub")

        from windows.run_video.entry import EntryPage
        from windows.run_video.records import RecordsPage

        self.entry_page = EntryPage(self)
        self.entry_page.setObjectName("ledgerEntryPage")
        self.records_page = RecordsPage(self)
        self.records_page.setObjectName("ledgerRecordsPage")

        self.addPage(self.entry_page, "填写录入", FluentIcon.EDIT)
        self.addPage(self.records_page, "记录与统计", FluentIcon.LIBRARY)
        self.lock_pivot_width()
        # 提交成功后静默刷新记录页：内嵌 Hub 与弹出 Hub 的宿主都是本类，在 Hub 内连线两处同时生效
        self.entry_page.saved.connect(self.records_page.refresh_async)

    def _apply_table_smooth_all(self):
        """刷新记录页表格滚动模式；与其他 Hub 同名，供主窗口统一回调。主窗口只按方法名广播，同名是这套协议的约定，改名会让该页静默漏刷。"""
        try:
            self.records_page._apply_smooth_mode()
        except Exception:
            pass

    def apply_auto_refresh(self):
        """自动刷新开关/间隔变更：记录页即时启停定时器。与售后页同名方法保持同一套计时口径，改一处时另一处要跟着改。"""
        try:
            self.records_page._sync_auto_timer()
        except Exception:
            pass

    def open_entry_with_context(self, ctx: dict):
        """主界面「跑视频」入口：切到填写录入页并预填会话上下文。预填只覆盖非空会话字段，不改用户当前分类，也不清空用户已手输内容。"""
        self.switchTo(self.entry_page)
        self.entry_page.prefill(ctx or {})


# 设置底部，Watt Toolkit 式分组卡片

class _PersistentCheckableMenu(CheckableMenu):
    """点击勾选项后不关闭菜单的多选菜单。qfw RoundMenu._onItemClicked 无差别先 _hideMenu(False) 再触发 action；checkable 场景重写为只 trigger，菜单维持打开。"""

    def _onItemClicked(self, item):
        from PySide6.QtCore import Qt as _Qt
        action = item.data(_Qt.UserRole)
        if action not in self._actions or not action.isEnabled():
            return
        action.trigger()  # 翻转勾选 + 发 toggled；不隐藏菜单


class _ThemeColorChip(QFrame):
    """显示用户选定的原色，深色模式下也不调亮。"""

    def __init__(self, color, parent):
        super().__init__(parent)
        # 更改和还原默认都会发出同一个信号，色块随本次主题刷新一起重绘。
        self._set_color(QColor(color))
        qconfig.themeColorChanged.connect(self._set_color)

    def _set_color(self, color):
        self.setStyleSheet(
            f"border-radius: {UI_V2['radius']['control']}px; background: {color.name()};"
            f" border: {UI_V2['line']['width']}px solid rgba(128,128,128,0.5);")


class SettingsHubPage(QWidget):
    """统一设置页：左标题 + 右 SegmentedWidget 分页切换。"""

    aftersale_cycle_saved = Signal()
    aftersale_auto_refresh_changed = Signal()
    # 跑视频自动刷新开关/间隔变更
    ledger_auto_refresh_changed = Signal()
    table_smooth_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsHub")
        # 父对象就是主窗口：读写配置、触发菜单 Action 全走主窗口门面，本页不自持配置句柄，保证「改完即存」只有一条落盘路径
        self._win = parent

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 24, 28, 24)
        outer.setSpacing(12)

        # 头部：「设置」标题 + 单行描述；右侧分段切换
        # 用户反馈：删除左侧图标块，「设置」即标题；副标题一行
        header = QHBoxLayout()
        header.setSpacing(16)

        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        title_col.addWidget(TitleLabel("设置", self))
        d = CaptionLabel("修改后立即生效并自动保存", self)
        d.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
        d.setWordWrap(False)  # 副标题固定一行，不随分段控件挤压换行
        title_col.addWidget(d)
        header.addLayout(title_col)
        header.addStretch(1)

        # 右侧 SegmentedWidget：切换下方内容页
        self._seg = SegmentedWidget(self)
        self._stack = QStackedWidget(self)
        pages = (
            # 二期反馈：顺序应用配置→工具→性能→数据库→面板设置→外观；配置文件自工具页迁入应用配置；手动添加球桌记录自数据库页迁入面板设置；：收集与上传自应用配置迁入面板设置「运维」组内
            ("config", "应用配置", (self._group_paths, self._group_startup,
                                    self._group_log_rules, self._group_files)),
            # 三期衔接：远程连接独立分页，为二期远程会话页预留落点
            ("remote", "远程连接", (self._group_remote,)),
            # ：AI 分析自应用配置迁入工具页
            ("tools", "工具", (self._group_tools, self._group_ai)),
            ("perf", "性能", (self._group_perf,)),
            ("database", "数据库", (self._group_database,)),
            ("panels", "面板设置", (self._group_aftersale, self._group_ledger,
                                    self._group_management)),
            ("appearance", "外观", (self._group_appearance,)),
        )
        # key 只作 SegmentedWidget 的路由标识，页面位置由 pages 顺序决定；调整分页顺序不需要动路由名
        self._keys = []
        for index, (key, text, builders) in enumerate(pages):
            self._keys.append(key)

            def _go(*_args, i=index):
                # SegmentedItem 继承 PivotItem，itemClicked 以位置参数回传 bool，必须 *args 吞掉，否则默认值 i 被覆盖→ setCurrentIndex(True) → TypeError
                self._stack.setCurrentIndex(i)

            self._seg.addItem(routeKey=key, text=text, onClick=_go)
            self._stack.addWidget(self._make_page(builders))
        self._seg.setCurrentItem("config")
        header.addWidget(self._seg, 0, Qt.AlignTop)
        outer.addLayout(header)

        outer.addWidget(self._stack, 1)

    def _make_page(self, builders):
        """一组构建函数 → 独立滚动页。每页一个 QScrollArea：共用滚动条时，切到更高的页会把滚动位置带过去，短页立刻露出大片空白。"""
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 滚动区自身不参与焦点，避免点击后 ensureVisible 自动滚动
        scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        body = QWidget(scroll)
        scroll.setWidget(body)
        # setWidget() 会重建视口，透明设置必须在其后补
        set_transparent_bg(scroll.viewport())
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 8, 8, 8)
        lay.setSpacing(12)
        for build in builders:
            lay.addWidget(build(body))
        lay.addStretch(1)
        return scroll

    # 组构建

    def _group_appearance(self, parent):
        win = self._win
        settings = win._load_settings()
        g = SettingGroup("外观", parent)

        # 主题模式下拉复用菜单栏的 Action 回调，不另写一套；两处入口共用同一个 Action 对象，勾选状态才不会一处改、另一处还停在旧值
        mode = win._get_theme_mode(settings)
        acts = {"auto": win._act_theme_auto, "light": win._act_theme_light,
                "dark": win._act_theme_dark}
        g.addRow(SettingRow(
            FluentIcon.SYNC, "主题模式", "切换浅色、深色或跟随系统",
            make_combo([("跟随系统", "auto"), ("浅色", "light"),
                        ("深色", "dark")],
                       list(acts).index(mode if mode in acts else "auto"),
                       lambda m: win._on_theme_selected(acts[m]))))

        # 预览沿用已保存的颜色，取消选色时保持原样。
        self._color_chip = _ThemeColorChip(win._theme_color, parent)
        self._color_chip.setFixedSize(22, 22)
        g.addRow(SettingRow(
            FluentIcon.PALETTE, "主题颜色",
            "按钮、选中态和进度条的强调色，即时生效",
            [self._color_chip,
             make_button("更改…", win._on_theme_color, width=76),
             make_button("还原默认", win._on_theme_color_reset, width=88)]))

        # 字号限定 10-20pt：更小中文会糊，更大设置页自身排版先溢出，上下限是实测结论而不是随手取的
        self._spin_font_size = make_spinbox(
            int(settings.get("font_size", 10)), 10, 20, " pt",
            win._set_font_size_inline)
        g.addRow(SettingRow(
            FluentIcon.FONT_SIZE, "字号大小", "界面文字大小",
            self._spin_font_size))

        # 字体：ComboBox 内联
        families = sorted(set(QFontDatabase.families()))
        current_family = settings.get("font_family", "")
        font_items = [("默认", "")]
        cur_idx = 0
        # 首位「默认」代表空串，所以字体族下标要 +1，否则回显会错位到上一个字体
        for i, fam in enumerate(families):
            font_items.append((fam, fam))
            if fam == current_family:
                cur_idx = i + 1
        self._combo_font_family = make_combo(
            font_items, cur_idx,
            lambda v: win._set_font_family_inline(v), width=230)
        g.addRow(SettingRow(
            FluentIcon.FONT, "字体", "界面文字使用的字体",
            self._combo_font_family))

        # 缩放只给固定档位：Qt 在非整数比例下会出现半像素边框错位，档位制是绕过该渲染缺陷最省事的做法
        dpi = int(settings.get("dpi_scale", 100))
        dpi_options = [100, 125, 150, 175, 200]
        # 系统缩放 ≥150% 且同时设了应用内缩放时，说明文案里加一句告警告警在 apply_dpi_scale 启动时经注册表探测写入，见 core/perf.py
        dpi_desc = "整体缩放界面，重启后生效"
        try:
            from core.perf import get_dpi_stack_warning
            if get_dpi_stack_warning() and dpi != 100:
                dpi_desc = ("整体缩放界面，重启后生效（⚠ 检测到与系统缩放"
                            "叠加，渲染负担成倍增加，建议改回 100%）")
        except Exception:
            pass
        self._combo_dpi = make_combo(
            [(f"{o}%", o) for o in dpi_options],
            dpi_options.index(dpi) if dpi in dpi_options else 0,
            lambda v: win._set_dpi_scale_inline(v), width=110)
        g.addRow(SettingRow(
            FluentIcon.ZOOM, "界面缩放", dpi_desc,
            self._combo_dpi))

        # 默认经典布局：老用户升级后按钮位置保持不变，面板布局作为可选项
        classic = bool(settings.get("classic_layout", True))
        g.addRow(SettingRow(
            FluentIcon.TILES, "布局模式", "面板布局或经典布局",
            make_combo([("面板布局", False), ("经典布局", True)],
                       1 if classic else 0,
                       lambda v: win._on_layout_selected(
                           win._act_layout_classic if v
                           else win._act_layout_panel))))
        return g

    def _group_perf(self, parent):
        from qfluentwidgets import (Action,
                                    TransparentDropDownPushButton)
        from core.perf import (is_acrylic_enabled, is_animation_enabled,
                               get_table_smooth, set_acrylic_enabled,
                               set_animation_enabled, set_table_smooth,
                               is_bigscreen_mode, set_bigscreen_mode,
                               is_table_blit_enabled, set_table_blit_enabled)
        # 用户反馈定稿：三项亚克力 / 动画 / 表格平滑滚动
        # 平滑滚动方案演进：ExpandSettingCard 折叠卡范围下拉+开关→ 本版单一下拉控件：点开 CheckableMenu 列出各面板勾选子项，勾选即写所选范围，按钮文本为状态摘要
        g = SettingGroup("性能", parent)

        # 效果类开关一律即改即生效、不设「应用」按钮：看不到结果就无法判断该不该开，也让调参变成反复开关的试错
        g.addRow(SettingRow(
            FluentIcon.TRANSPARENT, "亚克力效果",
            "导航栏背景模糊效果，低配电脑建议关闭",
            make_switch(is_acrylic_enabled(), set_acrylic_enabled)))
        g.addRow(SettingRow(
            FluentIcon.QUIET_HOURS, "动画效果",
            "菜单和弹窗的过渡动画，关闭后立即显示",
            make_switch(is_animation_enabled(), set_animation_enabled)))
        # 大屏性能模式：像素阈值自动降级的手动覆盖
        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "大屏性能模式",
            "4K/高缩放大屏卡顿时开启：动画自动降级保流畅"
            "（默认按分辨率智能判定，此开关强制生效）",
            make_switch(is_bigscreen_mode(), set_bigscreen_mode)))
        # 位块搬移实验项默认关闭，保留开关供纯色背景页面显式开启与回退
        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "表格滚动加速（实验）",
            "默认关闭。开启后预留滚动条边距并填充实测底色尝试条带重绘；"
            "复杂布局/云母背景下可能不生效或出现底色差，异常时关闭即可恢复",
            make_switch(is_table_blit_enabled(), set_table_blit_enabled)))

        # 表格平滑滚动：「全部面板」为主控——勾选=全部开启并清空面板覆盖，取消=全部关闭并清空覆盖；单独勾选某面板则只写该面板的覆盖
        scopes = (("全部面板", None), ("售后面板", "aftersale"),
                  ("跑视频面板", "video"), ("运维管理", "management"),
                  ("设备收款", "payment"), ("远程会话", "remote"))

        def _summary_text():
            # 只统计各面板的生效值，不把主控的全局值算进来：面板覆盖优先于全局，主控开而面板关时摘要必须显示「自定义」而不是「全部开启」
            n = sum(get_table_smooth(p) for _l, p in scopes[1:])
            if n == 0:
                return "全部关闭"
            if n == len(scopes) - 1:
                return "全部开启"
            return f"自定义　{n} 项开启"

        def _apply(panel, on):
            if panel is None:
                # 主控联动：全局开/关 + 清空全部面板覆盖
                set_table_smooth(None, on)
                for _label, p in scopes[1:]:
                    set_table_smooth(p, None)
            else:
                set_table_smooth(panel, on)
            # 单独勾选面板后同样刷新：主控按 all(全局+各面板生效值) 判定自动翻转，消除主控与子项状态脱节
            _refresh_checked()
            self.table_smooth_changed.emit("all")
            smooth_btn.setText(_summary_text())

        def _refresh_checked():
            """按当前配置回显：主控=全局开且全部面板生效开；blockSignals 防程序性 setChecked 触发 toggled 造成递归写盘。"""
            master = (get_table_smooth(None) and all(
                get_table_smooth(p) for _l, p in scopes[1:]))
            for a, (_label, panel) in zip(smooth_menu.actions(), scopes):
                v = master if panel is None else get_table_smooth(panel)
                if a.isChecked() != v:
                    a.blockSignals(True)
                    a.setChecked(v)
                    a.blockSignals(False)

        smooth_btn = TransparentDropDownPushButton(_summary_text())
        smooth_btn.setFixedWidth(170)

        smooth_menu = _PersistentCheckableMenu(parent=smooth_btn)
        smooth_menu.setItemHeight(33)
        for label, panel in scopes:
            act = Action(label, smooth_menu)
            act.setCheckable(True)
            # 初值只求近似：菜单每次弹出前都会按最新配置重刷，这里不特意读盘，避免构建设置页时反复访问配置文件
            act.setChecked(get_table_smooth(panel))
            act.toggled.connect(lambda on, p=panel: _apply(p, on))
            smooth_menu.addAction(act)

        # PySide6/Shiboken 劫持：实例级 menu.exec 会解析到 C++ QMenu.exec()，子类 Python exec 永不执行 _showMenu 内 menu.exec(pd, aniType=...) 直接报"unsupported keyword 'aniType'"，菜单弹不出
        # 同 ui_mixin._patch_acrylic_exec 结论：实例绑定 Python 级 exec 属性即可绕过劫持
        from qfluentwidgets import MenuAnimationType, RoundMenu

        def _menu_exec(pos, ani=True, aniType=None):
            RoundMenu.exec(smooth_menu, pos, ani=ani,
                           aniType=aniType or MenuAnimationType.DROP_DOWN)

        smooth_menu.exec = _menu_exec

        # 刷新挂菜单 Show 事件。PySide6 installEventFilter 只收 QObject，函数式过滤器不可用
        from PySide6.QtCore import QObject, QEvent

        class _MenuShowFilter(QObject):
            def __init__(self, target_menu, refresh, parent):
                super().__init__(parent)
                self._m, self._refresh = target_menu, refresh

            def eventFilter(self, obj, ev):
                if obj is self._m and ev.type() == QEvent.Show:
                    self._refresh()
                return False

        smooth_menu.installEventFilter(
            _MenuShowFilter(smooth_menu, _refresh_checked, smooth_menu))
        smooth_btn.setMenu(smooth_menu)  # mouseReleaseEvent 自动弹出

        # 按钮定宽 170：摘要文本在「全部关闭 / 自定义　N 项」之间变长变短，不定宽会让整行在每次勾选时左右跳动
        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "表格平滑滚动",
            "下拉勾选各面板的平滑滚动，可多选；全部面板为总控",
            smooth_btn))

        # 渲染加速状态：把两处「静默生效」的机制
        # 摊开——自适应降级阈值与表格滚动加速的实际命中张数。按钮点开时实时读取，避免静态文本随页面切换过期
        def _show_render_status():
            from core.perf import (degrade_diagnostics_text,
                                   table_blit_status_text)
            from qfluentwidgets import MessageBox
            hint = ("自动降级阈值：超过该物理像素数的窗口只保留最省成本的\n"
                    "动画路径。此值按本机光栅速率自动标定（基准机仍为 600\n"
                    "万像素）；配置里显式指定 perf_dpi_degrade_pixels 则以\n"
                    "其为准，写 0 = 关闭降级。\n\n"
                    "表格滚动加速：只有取到表格背后实底颜色（四周需有\n"
                    "≥6px 纯色间隙、无遮挡）的表格才会生效；「已生效 N/M\n"
                    "张」只统计当前打开的窗口，随页面切换而变化。")
            box = MessageBox(
                "渲染加速状态",
                f"{degrade_diagnostics_text()}\n\n{table_blit_status_text()}"
                f"\n\n{hint}", parent)
            box.yesButton.setText("关闭")
            box.cancelButton.hide()
            box.exec()

        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "渲染加速状态",
            "查看自动降级阈值（本机标定）与表格滚动加速的实际命中情况",
            make_button("查看", _show_render_status, width=76)))
        return g

    def _group_tools(self, parent):
        win = self._win
        g = SettingGroup("快捷键与工具", parent)

        def row(icon, title, desc, btn_text, cb):
            """同形状的动作行；按钮定宽 76 让左侧图标列纵向对齐。按钮列宽度不一致时，右侧按钮的左边线会参差，整组看起来像没对齐。"""
            return g.addRow(SettingRow(
                icon, title, desc, make_button(btn_text, cb, width=76)))

        # 单杆视频/端口占用/上传清单/批量整理已迁到独立的「工具」页这里只留纯动作入口，不再重复造按钮
        row(FluentIcon.EDIT, "修改快捷键", "自定义工作台与面板快捷键",
            "修改…", win._on_modify_shortcuts)
        row(FluentIcon.DEVELOPER_TOOLS, "连接诊断", "查看连接日志与失败记录",
            "打开", win._on_open_conn_diag)
        row(FluentIcon.CODE, "打开工具页",
            "单杆视频 / 端口占用 / 上传清单 / 批量整理 / 视频修复 / 切帧训练集 / 画质提升",
            "前往", win._on_open_tool_hub)

        # 工具页行为开关
        settings = win._load_settings()

        def _persist(key, value):
            # 统一转 bool：SwitchButton 部分版本回传 int，直接落盘会让配置里出现 1/0，读回时类型与开关语义对不上
            win._save_settings({key: bool(value)})

        g.addRow(SettingRow(
            FluentIcon.SYNC, "随机生成 session_code",
            "选择日志文件后自动随机生成 session_code（关闭则保留当前值）",
            make_switch(bool(settings.get("single_random_session_code", True)),
                        lambda on: _persist("single_random_session_code", on))))
        g.addRow(SettingRow(
            FluentIcon.FOLDER, "生成后自动打开所在目录",
            "单杆视频生成完成后自动用资源管理器打开输出目录",
            make_switch(bool(settings.get("single_auto_open_dir", False)),
                        lambda on: _persist("single_auto_open_dir", on))))
        return g

    def _group_database(self, parent):
        g = SettingGroup("数据库与接口", parent)
        # 内嵌原管理设置页，复用同一份表单实现；embedded=True 时它不构建收集上传与手动添加球桌两张卡——这两张已挂在面板设置页，重复构建会出现两个控件写同一个配置键，互相覆盖
        from windows.management.settings_page import AdminSettingsPage
        self.admin_settings = AdminSettingsPage(parent, embedded=True)
        self.admin_settings.table_smooth_changed.connect(
            lambda _v: self.table_smooth_changed.emit("all"))
        self.admin_settings.remote_smooth_changed.connect(
            lambda _v: self.table_smooth_changed.emit("all"))
        g.addWidget(self.admin_settings)
        return g

    def _group_aftersale(self, parent):
        g = SettingGroup("售后", parent)
        from database import aftersale_db
        from windows.aftersale.settings import CycleSettingsPage
        self.cycle_page = CycleSettingsPage(parent)
        self.cycle_page.saved.connect(self.aftersale_cycle_saved.emit)
        g.addWidget(self.cycle_page)
        # 记住上次发生日期：上一条填 9/14，下一条新增默认仍是 9/14
        g.addRow(SettingRow(
            FluentIcon.CALENDAR, "记住上次发生日期",
            "新增售后记录时，「发生时间」默认沿用上一条填写的日期，"
            "而不是回到当天（关闭后恢复默认当日）",
            make_switch(aftersale_db.remember_occurred_enabled(),
                        aftersale_db.set_remember_occurred)))
        # 自动刷新：定时比对全表指纹，有变化即静默重查，免手动点同步即可看到他人新填记录；开关/间隔变更即时转发记录页生效
        def _apply():
            self.aftersale_auto_refresh_changed.emit()
        g.addRow(SettingRow(
            FluentIcon.SYNC, "自动刷新记录",
            "定时检查数据库变化（他人填写的记录自动出现，无需手动同步）；"
            "仅在数据真正变化时刷新，不打扰当前浏览",
            make_switch(aftersale_db.auto_refresh_enabled(),
                        lambda on: (aftersale_db.set_auto_refresh(on),
                                    _apply()))))
        _interval_items = [("15 秒", 15), ("30 秒", 30),
                           ("1 分钟", 60), ("5 分钟", 300)]
        # 配置里存了预设之外的间隔时回落到 30 秒：比 15 秒更接近历史默认，也少一份数据库轮询压力
        _cur_iv = aftersale_db.auto_refresh_interval()
        _iv_idx = next((i for i, (_l, v) in enumerate(_interval_items)
                        if v == _cur_iv), 1)
        g.addRow(SettingRow(
            FluentIcon.DATE_TIME, "自动刷新间隔",
            "两次数据库检查之间的时间",
            make_combo(_interval_items, _iv_idx,
                       lambda v: (aftersale_db.set_auto_refresh_interval(v),
                                  _apply()))))
        return g

    def _group_ledger(self, parent):
        g = SettingGroup("跑视频", parent)
        from database import ledger_db
        from windows.run_video.settings import SignerSettingsCard
        self.signer_card = SignerSettingsCard(parent)
        g.addWidget(self.signer_card)
        # 记住上次视频日期：连续补录同一天的多条记录免重复拨日期
        g.addRow(SettingRow(
            FluentIcon.CALENDAR, "记住上次视频日期",
            "新增跑视频记录时，「日期」默认沿用上一条填写的日期，"
            "而不是回到当天（关闭后恢复默认当日）",
            make_switch(ledger_db.remember_occurred_enabled(),
                        ledger_db.set_remember_occurred)))
        # 自动刷新：定时比对全表指纹，有变化即静默重查，免手动点刷新即可看到他人新填记录；开关/间隔变更即时转发记录页生效
        def _apply():
            self.ledger_auto_refresh_changed.emit()
        g.addRow(SettingRow(
            FluentIcon.SYNC, "自动刷新记录",
            "定时检查数据库变化（他人填写的记录自动出现，无需手动同步）；"
            "仅在数据真正变化时刷新，不打扰当前浏览",
            make_switch(ledger_db.auto_refresh_enabled(),
                        lambda on: (ledger_db.set_auto_refresh(on),
                                    _apply()))))
        _interval_items = [("15 秒", 15), ("30 秒", 30),
                           ("1 分钟", 60), ("5 分钟", 300)]
        # 与售后同款：间隔值不在预设列表里时回落到 30 秒
        _cur_iv = ledger_db.auto_refresh_interval()
        _iv_idx = next((i for i, (_l, v) in enumerate(_interval_items)
                        if v == _cur_iv), 1)
        g.addRow(SettingRow(
            FluentIcon.DATE_TIME, "自动刷新间隔",
            "两次数据库检查之间的时间",
            make_combo(_interval_items, _iv_idx,
                       lambda v: (ledger_db.set_auto_refresh_interval(v),
                                  _apply()))))
        return g

    def _group_management(self, parent):
        """运维组：手动添加球桌记录与收集上传。两者都是运维跑现场的即时动作，放在一组便于与只读的设备数据分开找。"""
        from windows.management.settings_page import AddTableRecordCard
        g = SettingGroup("运维", parent)
        self.add_record_card = AddTableRecordCard(parent)
        g.addWidget(self.add_record_card)
        self._add_upload_rows(g)
        return g

    def _group_files(self, parent):
        win = self._win
        g = SettingGroup("配置文件", parent)

        def row(icon, title, desc, name):
            # 只提供「用外部程序打开」：这些配置里混有 DPAPI 密文，内嵌编辑器改坏一行就会让整域配置读回失败
            return g.addRow(SettingRow(
                icon, title, desc,
                make_button("打开", lambda: win._open_config_file(name),
                            width=76)))

        row(FluentIcon.FOLDER, "配置目录", "应用分域配置目录",
            "settings.json")
        row(FluentIcon.DOCUMENT, "cfg.json", "识别端程序的配置文件",
            "cfg.json")
        row(FluentIcon.DOCUMENT, "frpc_xtcp_panel.toml", "远程会话穿透配置",
            "frpc_xtcp_panel.toml")
        return g

    # 应用配置

    @staticmethod
    def _safe_int(value, default):
        """安全整数转换，失败时返回默认值。端口字段允许随手输入，抛异常会中断整个编辑结束回调，连带丢掉同一次写回里的其他字段。"""
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _group_paths(self, parent):
        """路径配置：程序/视频/工具路径与批量整理目录，编辑即存。默认值取自主窗口 DEFAULT_PATHS：没存过也要显示真实可用路径，否则首次打开是一排空行，用户不知道该填什么。"""
        from main_window.setting_cards import make_path_row
        win = self._win
        settings = win._load_settings()
        defaults = getattr(win, "DEFAULT_PATHS", {})
        g = SettingGroup("路径配置", parent)
        items = [
            ("exe_dir", "程序目录", "dir"),
            ("videos_dir", "视频/日志目录", "dir"),
            ("cipher_tool", "加密工具", "file"),
            ("front_exe", "前端程序", "file"),
            ("backend_exe", "后端程序", "file"),
            ("newlog_excel_dir", "整理Excel目录", "dir"),
            ("newlog_out_dir", "整理输出目录", "dir"),
            # 画质提升：留空即用 PATH 里的 ffmpeg，工具页「环境检测」也有同样两个输入框，这里只是给全局设置一个入口
            ("ffmpeg_path", "ffmpeg", "file"),
            ("ffprobe_path", "ffprobe", "file"),
        ]
        for key, title, mode in items:
            value = str(settings.get(key, "") or defaults.get(key, "") or "")
            g.addRow(make_path_row(key, title, value, mode, win))
        return g

    def _group_remote(self, parent):
        """远程连接：会话恢复开关 + SSH/SFTP 凭据 + FRP 穿透服务器。凭据写 credentials 域，落盘由门面自动 DPAPI 加密；FRP 为嵌套 dict，三个控件任一编辑结束都整副本写回。"""
        from main_window.setting_cards import make_line_edit
        win = self._win
        settings = win._load_settings()
        g = SettingGroup("远程连接", parent)

        g.addRow(SettingRow(
            FluentIcon.SYNC, "启动时恢复远程会话",
            "重启后自动恢复上次未退出的 SSH 与远程桌面会话",
            make_switch(bool(settings.get("restore_remote_sessions", True)),
                        lambda v: win._save_settings(
                            {"restore_remote_sessions": v}))))

        g.addRow(SettingRow(
            FluentIcon.PEOPLE, "SSH 用户名", "远程主机的登录用户名",
            make_line_edit(str(settings.get("ssh_user", "") or ""),
                           lambda t: win._save_settings(
                               {"ssh_user": t.strip()}),
                           "SSH 用户名")))

        g.addRow(SettingRow(
            FluentIcon.VPN, "SSH 密码", "落盘自动加密",
            make_line_edit(str(settings.get("ssh_pass", "") or ""),
                           lambda t: win._save_settings(
                               {"ssh_pass": t.strip()}),
                           "SSH 密码", password=True)))

        g.addRow(SettingRow(
            FluentIcon.FOLDER, "SFTP 默认路径", "远程文件传输的起始目录",
            make_line_edit(str(settings.get("sftp_default_remote_path", "") or ""),
                           lambda t: win._save_settings(
                               {"sftp_default_remote_path": t.strip()}),
                           "如 /home/user/project")))

        # FRP 穿透服务器
        frpc = dict(settings.get("frpc_server", {}) or {})
        e_addr = make_line_edit(str(frpc.get("serverAddr", "") or ""),
                                placeholder="服务器 IP")
        e_port = make_line_edit(str(frpc.get("serverPort", 7000)),
                                placeholder="端口号")
        e_token = make_line_edit(str(frpc.get("auth_token", "") or ""),
                                 placeholder="认证 Token", password=True)

        def _save_frpc():
            # 三个控件共用一份 frpc_server 嵌套 dict：任一控件编辑结束都基于原副本整份写回，只写当前键会把另外两个键抹掉
            merged = dict(frpc)
            merged.update({
                "serverAddr": e_addr.text().strip(),
                "serverPort": self._safe_int(e_port.text().strip(), 7000),
                "auth_method": "token",
                "auth_token": e_token.text().strip(),
            })
            win._save_settings({"frpc_server": merged})

        for _e in (e_addr, e_port, e_token):
            _e.editingFinished.connect(_save_frpc)

        g.addRow(SettingRow(
            FluentIcon.CONNECT, "FRP 服务器地址", "内网穿透服务器地址", e_addr))
        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "FRP 服务器端口", "默认 7000", e_port))
        g.addRow(SettingRow(
            FluentIcon.CERTIFICATE, "FRP 认证 Token", "落盘自动加密", e_token))
        return g

    def _group_ai(self, parent):
        """AI 分析：总开关 + 厂商/Key/模型联动。"""
        from core.ai_providers import AI_PROVIDERS, get_provider
        from main_window.setting_cards import make_line_edit
        win = self._win
        settings = win._load_settings()
        g = SettingGroup("AI 分析", parent)

        g.addRow(SettingRow(
            FluentIcon.ROBOT, "启用 AI 日志分析",
            "对采集的 SSH 日志做智能分析",
            make_switch(bool(settings.get("forensic_ai_analysis", True)),
                        lambda v: win._save_settings(
                            {"forensic_ai_analysis": v}))))

        saved_keys = dict(settings.get("ai_api_keys", {}) or {})
        saved_model = str(settings.get("ai_model", "") or "").strip()
        cur_vendor = str(settings.get("ai_vendor", "deepseek") or "deepseek")
        provider = get_provider(cur_vendor)

        combo = ComboBox()
        for p in AI_PROVIDERS:
            # qfw addItem 第二参是 icon，userData 必须关键字传参
            combo.addItem(p["label"], userData=p["id"])
        idx = next((i for i in range(combo.count())
                    if combo.itemData(i) == provider["id"]), 0)
        combo.setCurrentIndex(idx)  # 先回显再连接，初始化不误触发
        combo.setFixedWidth(170)

        e_key = make_line_edit(
            str(saved_keys.get(provider["id"]) or ""),
            placeholder="各厂商开放平台创建的 API Key", password=True)
        e_model = make_line_edit(
            saved_model or provider["default_model"],
            placeholder="模型名")

        url_row = SettingRow(FluentIcon.GLOBE, "接口地址",
                             provider["base_url"])

        # initial 区分「首次回显」与「用户手动切厂商」：两种情况都要刷新 Key，但只有后者才该把模型重置成官方默认值
        state = {"vendor": provider["id"], "initial": True}

        def _apply_vendor(vendor_id):
            p = get_provider(vendor_id)
            state["vendor"] = p["id"]
            e_key.setText(str(saved_keys.get(p["id"]) or ""))
            if state["initial"]:
                # 首次回显：保留已保存的自定义模型
                e_model.setText(saved_model or p["default_model"])
            else:
                # 手动切换厂商：重置为官方默认模型并保存选择
                e_model.setText(p["default_model"])
                win._save_settings({"ai_vendor": p["id"]})
            if getattr(url_row, "desc_label", None) is not None:
                url_row.desc_label.setText(p["base_url"])
            state["initial"] = False

        def _save_key():
            v = e_key.text().strip()
            if v:
                saved_keys[state["vendor"]] = v
            else:
                saved_keys.pop(state["vendor"], None)
            win._save_settings({"ai_api_keys": dict(saved_keys)})

        def _save_model():
            win._save_settings({"ai_model": e_model.text().strip()})

        combo.currentIndexChanged.connect(
            lambda _i: _apply_vendor(combo.currentData()))
        e_key.editingFinished.connect(_save_key)
        e_model.editingFinished.connect(_save_model)

        g.addRow(SettingRow(FluentIcon.PALETTE, "模型厂商",
                            "OpenAI 兼容接口的服务商", combo))
        g.addRow(SettingRow(FluentIcon.VPN, "API Key",
                            "按厂商分别保存，清空即删除当前厂商的 Key",
                            e_key))
        g.addRow(SettingRow(FluentIcon.FONT, "模型",
                            "留空使用所选厂商的默认模型", e_model))
        g.addRow(url_row)
        return g

    def _add_upload_rows(self, g):
        """收集与上传行：精度/问题文件打包上传的 SFTP 目标。沿用旧卡的 upload_* 键，独立窗口模式的管理设置页仍在写同一批键；换键名会让老用户已存好的服务器与密码全部读回空值。"""
        from main_window.setting_cards import make_line_edit
        win = self._win
        settings = win._load_settings()

        def _int_or(text, default):
            try:
                return int(text)
            except (TypeError, ValueError):
                return default

        g.addRow(SettingRow(
            FluentIcon.CONNECT, "上传服务器",
            "精度/问题文件收集打包上传的目标主机",
            make_line_edit(str(settings.get("upload_host", DEFAULT_SERVER_HOST) or ""),
                           lambda t: win._save_settings(
                               {"upload_host": t.strip()}),
                           "上传服务器 IP")))
        g.addRow(SettingRow(
            FluentIcon.SPEED_HIGH, "上传端口", "SFTP 端口，默认 22",
            make_line_edit(str(settings.get("upload_port", 22)),
                           lambda t: win._save_settings(
                               {"upload_port": _int_or(t.strip(), 22)}),
                           "端口号（默认 22）", width=120)))
        g.addRow(SettingRow(
            FluentIcon.FOLDER, "远程目录", "服务器上的存储路径",
            make_line_edit(
                str(settings.get("upload_remote_dir",
                                 "/lhcos-data/videos") or ""),
                lambda t: win._save_settings(
                    {"upload_remote_dir": t.strip()}),
                "如 /lhcos-data/videos")))
        g.addRow(SettingRow(
            FluentIcon.PEOPLE, "上传用户名", "留空使用 root",
            make_line_edit(str(settings.get("upload_user", "root") or ""),
                           lambda t: win._save_settings(
                               {"upload_user": t.strip() or "root"}),
                           "上传用户名（默认 root）")))
        g.addRow(SettingRow(
            FluentIcon.VPN, "上传密码", "落盘自动加密",
            make_line_edit(str(settings.get("upload_pass", "") or ""),
                           lambda t: win._save_settings({"upload_pass": t}),
                           "上传密码", password=True)))

    def _group_startup(self, parent):
        """启动：设定打开程序时默认展示的界面。持久值存页面 objectName 而不是索引或标题：改名、换序、插新页都不会把用户上次的选择指到别的页面上。"""
        win = self._win
        settings = win._load_settings()
        g = SettingGroup("启动", parent)
        items = [
            ("工作台", "homeInterface"),
            ("运维管理", "managementHub"),
            ("组件画廊", "componentGalleryHub"),
            ("设备收款", "paymentHub"),
            ("售后", "aftersaleHub"),
            ("跑视频", "ledgerHub"),
            ("远程", "remoteHub"),
            ("相机", "cameraHub"),
            ("工具", "toolHub"),
            ("工作留痕", "worklogHub"),
        ]
        valid = {obj for _label, obj in items}
        cur = str(settings.get("startup_default_page", "homeInterface")
                  or "homeInterface")
        if cur not in valid:
            cur = "homeInterface"
        idx = [obj for _label, obj in items].index(cur)
        g.addRow(SettingRow(
            FluentIcon.HOME, "默认启动页面",
            "打开程序时自动切换到该界面（下次启动生效）",
            make_combo(items, idx,
                       lambda v: win._save_settings(
                           {"startup_default_page": v}),
                       width=180)))
        # ：「面板入口默认弹出」开关随双入口收敛下线——工作台入口按钮一律切到主窗口内同一个 Hub，需要独立窗口时用 Hub 右上角「弹出面板」
        return g

    def _group_log_rules(self, parent):
        """日志高亮规则：列表 + 添加/编辑/删除，变更即时落盘并重编译生效。列表顺序就是匹配优先级，顺序一变同样输入的高亮结果也会变。"""
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QDialog
        from PySide6.QtWidgets import QFormLayout as _QForm
        from core.log_rules import DEFAULT_LOG_RULES, compile_log_rules
        win = self._win
        settings = win._load_settings()
        g = SettingGroup("日志高亮", parent)
        # 首页日志工作台可单独排除 frp 日志：frpc 进程输出噪音量大，会淹没业务日志；该开关只影响首页展示，不改日志文件也不影响远程页状态
        g.addRow(SettingRow(
            FluentIcon.REMOVE, "排除 frp 日志",
            "首页日志工作台不再显示 [frpc] 进程输出与 [远程会话] 操作日志"
            "（仅影响首页展示，不影响远程页状态与日志文件）",
            make_switch(bool(settings.get("home_log_exclude_frp", False)),
                        lambda v: win._save_settings(
                            {"home_log_exclude_frp": bool(v)}))))

        tip = CaptionLabel(
            "按序匹配，命中行整行着色\n"
            "正则写法与 Python re 一致，示例 ERROR|Exception", parent)
        # 说明必须换行：窄窗口下不换行会被直接截断，用户看不到正则写法约定
        tip.setWordWrap(True)
        tip.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
        g.addWidget(tip)

        # 编辑副本而不是配置里的原列表：弹窗取消或正则非法时要能回到改动前，直接改配置对象会让半成品规则立刻参与匹配
        self._log_rules_state = list(
            settings.get("log_highlight_rules") or DEFAULT_LOG_RULES)
        rules_list = QListWidget(parent)
        # 固定高度：规则条数从 1 条到十几条都会变，不定高会把整页布局顶来顶去
        rules_list.setFixedHeight(150)
        g.addWidget(rules_list)

        btn_host = QWidget(parent)
        btn_lay = QHBoxLayout(btn_host)
        btn_lay.setContentsMargins(0, 0, 0, 0)
        btn_lay.setSpacing(8)
        btn_lay.addWidget(make_button("添加", lambda: _add_rule(), width=76))
        btn_lay.addWidget(make_button("编辑", lambda: _edit_rule(), width=76))
        btn_lay.addWidget(make_button("删除", lambda: _del_rule(), width=76))
        btn_lay.addStretch(1)
        g.addWidget(btn_host)

        def _persist():
            """规则变更落盘 + 重编译。重编译不能省：渲染与通知各自缓存了一份编译后的规则对象。"""
            win._save_settings(
                {"log_highlight_rules": list(self._log_rules_state)})
            win._log_rules = compile_log_rules(
                self._log_rules_state or DEFAULT_LOG_RULES)

        def _refresh():
            rules_list.clear()
            for r in self._log_rules_state:
                name = r.get("name", "") or ""
                pat = r.get("pattern", "") or ""
                notify = "通知" if r.get("notify") else "静默"
                item = QListWidgetItem(f"{name}　{pat}　{notify}")
                try:
                    item.setForeground(QColor(r.get("color", "#ff5252")))
                except Exception:
                    pass
                item.setData(1, r)
                rules_list.addItem(item)

        def _current_rule():
            item = rules_list.currentItem()
            return item.data(1) if item is not None else None

        def _add_rule():
            rule = _edit_rule_dialog({"name": "", "pattern": "",
                                      "color": "#ff5252", "notify": True})
            if rule:
                self._log_rules_state.append(rule)
                _refresh()
                _persist()

        def _edit_rule():
            rule = _current_rule()
            if rule is None:
                return
            new_rule = _edit_rule_dialog(dict(rule))
            if new_rule:
                i = self._log_rules_state.index(rule)
                self._log_rules_state[i] = new_rule
                _refresh()
                _persist()

        def _del_rule():
            rule = _current_rule()
            if rule is None:
                return
            self._log_rules_state.remove(rule)
            _refresh()
            _persist()

        def _edit_rule_dialog(rule):
            """规则编辑弹窗：确定返回新规则 dict，取消或正则非法返回 None。非法正则返回 None 而不是抛错：调用方据此保持原规则，不会清空已有高亮。"""
            import re as _re
            from qfluentwidgets import ColorDialog
            dlg = QDialog(self)
            dlg.setWindowTitle("编辑规则" if rule.get("name") else "添加规则")
            dlg.resize(460, 250)
            v = QVBoxLayout(dlg)
            form = _QForm()
            form.setSpacing(8)

            name_edit = LineEdit(dlg)
            name_edit.setText(rule.get("name", "") or "")
            name_edit.setPlaceholderText("规则名，如：错误")
            form.addRow("规则名:", name_edit)

            pat_edit = LineEdit(dlg)
            pat_edit.setText(rule.get("pattern", "") or "")
            pat_edit.setPlaceholderText("正则，如 ERROR|Exception")
            form.addRow("匹配正则:", pat_edit)

            color = QColor(rule.get("color", "#ff5252") or "#ff5252")
            color_lbl = BodyLabel(color.name(), dlg)
            color_lbl.setStyleSheet(f"color:{color.name()}; font-weight:bold;")
            btn_color = PushButton("选择颜色…", dlg)

            def _pick():
                nonlocal color
                cd = ColorDialog(color, "选择高亮颜色", dlg)
                if cd.exec():
                    color = cd.color
                    color_lbl.setText(color.name())
                    color_lbl.setStyleSheet(
                        f"color:{color.name()}; font-weight:bold;")

            btn_color.clicked.connect(_pick)
            h = QHBoxLayout()
            h.addWidget(btn_color)
            h.addWidget(color_lbl)
            h.addStretch(1)
            form.addRow("颜色:", h)

            # 语义由 form 行标签「命中通知:」承载；SwitchButton 自身只作状态指示
            notify_sw = SwitchButton(dlg)
            notify_sw.setChecked(bool(rule.get("notify")))
            form.addRow("命中通知:", notify_sw)
            v.addLayout(form)

            btns = QHBoxLayout()
            btns.addStretch(1)
            btn_ok = PushButton("确定", dlg)
            btn_ok.clicked.connect(dlg.accept)
            btn_cancel = PushButton("取消", dlg)
            btn_cancel.clicked.connect(dlg.reject)
            btns.addWidget(btn_ok)
            btns.addWidget(btn_cancel)
            v.addLayout(btns)

            if dlg.exec() != QDialog.DialogCode.Accepted:
                return None
            pat = pat_edit.text().strip()
            if not pat:
                return None
            try:
                _re.compile(pat)
            except _re.error:
                return None
            return {"name": name_edit.text().strip() or pat,
                    "pattern": pat,
                    "color": color.name(),
                    "notify": notify_sw.isChecked()}

        _refresh()
        return g


# 关于底部

class AboutPage(AboutView):
    """关于：概要卡 + 许可证带 + 链接与开放源代码库网格。「检查更新」由主窗口注入的 on_check_update 回调执行；本类继承视图提供的按钮状态与结果文案接口，不持有更新逻辑。"""

    def __init__(self, parent=None):
        super().__init__(parent, compact=False, show_update=True)
        self.setObjectName("aboutPage")
