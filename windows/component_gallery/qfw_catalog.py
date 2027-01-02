# -*- coding: utf-8 -*-
"""qfluentwidgets 组件目录：13 个类别，条目含名称、用途与可交互预览工厂。"""

from PySide6.QtCore import Qt, QSize, QTimer, QRectF
from PySide6.QtGui import QPixmap, QColor, QPainter, QFont, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                              QTreeWidgetItem, QSizePolicy)

from qfluentwidgets import (FluentIcon, SearchLineEdit, ScrollArea, TitleLabel,
    SubtitleLabel, LargeTitleLabel, DisplayLabel, StrongBodyLabel, BodyLabel,
    CaptionLabel, CardWidget, SimpleCardWidget, ElevatedCardWidget,
    HeaderCardWidget, GroupHeaderCardWidget, ToolButton, PushButton,
    PrimaryPushButton, ToggleButton, TogglePushButton, RadioButton, CheckBox,
    SwitchButton, HyperlinkButton, SplitPushButton, TransparentDropDownPushButton,
    PillPushButton, LineEdit, PasswordLineEdit, PlainTextEdit, ComboBox,
    EditableComboBox, SpinBox, DoubleSpinBox, CompactSpinBox, CompactDoubleSpinBox,
    CalendarPicker, DateEdit, TimeEdit, DateTimeEdit, CompactDateEdit,
    CompactTimeEdit, CompactDateTimeEdit, DatePicker, TimePicker, InfoBadge,
    DotInfoBadge, AvatarWidget, IconWidget, ProgressBar, IndeterminateProgressBar,
    ProgressRing, IndeterminateProgressRing, Slider, ClickableSlider,
    SegmentedWidget, MessageBox, StateToolTip, ToolTipFilter, PipsPager, Pivot,
    TabBar, TabWidget, ListWidget, ListView, TreeWidget, TableWidget, RoundMenu,
    Action, PrimaryToolButton, TransparentToolButton, ToggleToolButton,
    TransparentToggleToolButton, TransparentPushButton,
    TransparentTogglePushButton, DropDownPushButton, PrimaryDropDownPushButton,
    SplitToolButton, PrimarySplitPushButton, PillToolButton, CommandButton,
    BreadcrumbBar, NavigationToolButton, NavigationPushButton,
    NavigationSeparator, SmoothScrollArea, SplashScreen, SettingCardGroup,
    SwitchSettingCard, ComboBoxSettingCard, OptionsSettingCard,
    RangeSettingCard, PushSettingCard, HyperlinkCard, ColorSettingCard,
    OptionsConfigItem, RangeConfigItem, OptionsValidator, RangeValidator,
    ColorConfigItem, ImageLabel, IconInfoBadge, TableView,
    SingleDirectionScrollArea, SegmentedToolWidget, SegmentedToggleToolWidget,
    CommandBar, CommandBarView, CheckableMenu, SystemTrayMenu, TeachingTip,
    PopupTeachingTip, Flyout, TeachingTipView, FlyoutView, Dialog, ColorDialog,
    MessageDialog, MessageBoxBase, FlipView, AdaptiveFlowLayout, FluentWindow,
    SplitFluentWindow, setCustomStyleSheet)

from core.theme_qss import set_transparent_bg, current_accent_hex
from core.utils import show_info_bar
from windows.component_gallery.cards import (
    CopyTile, RADIUS, SIZE, SPACE, button_height_qss, entry, gallery_grid,
    make_secondary_label, search_bar,
)

# 顶层演示窗口强引用表：无父窗口只靠局部变量会被 GC 立即回收，表现为一闪而过
_DEMO_WINDOWS = []

_ICON_CARD_W = SIZE["overview_card"] + SPACE["sm"]


def _safe_remove(lst, obj):
    try:
        if obj in lst:
            lst.remove(obj)
    except (RuntimeError, ValueError):
        pass


class _DemoFluentWindow(FluentWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FluentWindow 示例")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        for objname, icon, text in (("galleryFwHome", FluentIcon.HOME, "首页"),
                                    ("galleryFwData", FluentIcon.LINK, "数据"),
                                    ("galleryFwSetting", FluentIcon.SETTING, "设置")):
            page = QWidget()
            page.setObjectName(objname)
            lay = QVBoxLayout(page)
            lay.addWidget(SubtitleLabel(f"这是 {text} 页面", page))
            lay.addWidget(CaptionLabel("子页面需全局唯一 objectName", page))
            self.addSubInterface(page, icon, text)


class _DemoSplitWindow(SplitFluentWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("SplitFluentWindow 示例")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        left = QWidget()
        left.setObjectName("gallerySplitLeft")
        lay = QVBoxLayout(left)
        lay.addWidget(BodyLabel("左侧工作区", left))
        self.addSubInterface(left, FluentIcon.HOME, "左侧")
        right = QWidget()
        right.setObjectName("gallerySplitRight")
        rlay = QVBoxLayout(right)
        rlay.addWidget(BodyLabel("右侧辅助区", right))
        self.addSubInterface(right, FluentIcon.SETTING, "右侧")


class _GalleryMessageBoxBase(MessageBoxBase):
    def __init__(self, parent):
        super().__init__(parent)
        self.viewLayout.addWidget(SubtitleLabel("自定义消息框", self))
        self.viewLayout.addWidget(BodyLabel(
            "继承 MessageBoxBase 后向 viewLayout 添加任意控件", self))
        self.yesButton.setText("确定")
        self.cancelButton.setText("取消")
        self.widget.setMinimumWidth(380)


def _track_window(win):
    win.destroyed.connect(lambda: _safe_remove(_DEMO_WINDOWS, win))
    _DEMO_WINDOWS.append(win)
    return win


def _win_of(anchor):
    return anchor.window() if anchor is not None else None


def _open_fluent_window(anchor):
    _track_window(_DemoFluentWindow()).show()


def _open_split_window(anchor):
    win = _track_window(_DemoSplitWindow())
    win.resize(960, 620)
    win.show()


def _open_splash(anchor):
    win = _track_window(_DemoFluentWindow())
    splash = SplashScreen(FluentIcon.PALETTE.qicon(), win)
    splash.show()

    def _finish():
        try:
            splash.finish()
            win.resize(1100, 720)
            win.show()
        except RuntimeError:
            pass

    QTimer.singleShot(1500, _finish)


def _open_media_player(anchor):
    try:
        from windows.management.widget_page import _MediaPlayerDialog
    except Exception as e:
        show_info_bar(f"播放器组件不可用：{e}", "warning", parent=_win_of(anchor))
        return
    _MediaPlayerDialog(_win_of(anchor)).exec()


def _exec_dialog(factory):
    factory().exec()


def _show_message_box(anchor):
    box = MessageBox("操作确认", "这是 MessageBox，用于确认类交互", _win_of(anchor))
    box.yesButton.setText("确定")
    box.cancelButton.setText("取消")
    box.exec()


def _show_message_dialog(anchor):
    dlg = MessageDialog("提示", "这是 MessageDialog 纯文本提示框", _win_of(anchor))
    dlg.yesButton.setText("确定")
    dlg.cancelButton.setText("取消")
    dlg.exec()


def _show_state_tooltip(anchor):
    tip = StateToolTip("执行中", "正在演示 StateToolTip…", _win_of(anchor))
    tip.show()
    QTimer.singleShot(2500, tip.hide)


def _show_teaching_tip(anchor):
    view = TeachingTipView("教学提示", "这是一条 TeachingTip 提示",
                           FluentIcon.INFO, isClosable=False)
    TeachingTip(view, anchor, duration=2200, isDeleteOnClose=True).show()


def _show_popup_tip(anchor):
    view = TeachingTipView("弹出教学", "PopupTeachingTip 带箭头浮层",
                           FluentIcon.INFO, isClosable=False)
    PopupTeachingTip(view, anchor, duration=2200, isDeleteOnClose=True).show()


def _show_flyout(anchor):
    view = FlyoutView("飞出面", "点击外部区域即可关闭这条 Flyout",
                      FluentIcon.INFO, isClosable=False)
    Flyout.make(view, anchor, parent=anchor)


# 通用小部件构造函数
def _btn(text, handler=None, icon=None, parent=None):
    b = PushButton(icon, text, parent) if icon is not None else PushButton(text, parent)
    if handler is not None:
        b.clicked.connect(lambda *_a, h=handler, ref=b: h(ref))
    return b


def _style_button(button):
    """预览按钮使用画廊的控件尺寸，浅色主题加深实心底色。"""
    # 浅色下 Fluent 用白字和白图标，按用户主题色派生更深的填充色。
    style = (
        f"PushButton, ToolButton {{ border-radius: {RADIUS['control']}px; }}"
        + button_height_qss("PushButton[hasIcon=false]"))
    solid = (
        "PrimaryPushButton:enabled, PrimaryToolButton:enabled, "
        "ToggleButton:checked:enabled, ToggleToolButton:checked:enabled {"
        " background-color: --ThemeColorDark2; border-color: --ThemeColorDark2; }"
        "PrimaryPushButton:hover, PrimaryToolButton:hover, "
        "ToggleButton:checked:hover, ToggleToolButton:checked:hover {"
        " background-color: --ThemeColorDark3; border-color: --ThemeColorDark3; }")
    setCustomStyleSheet(button, style + solid, style)


def _icon_btn(cls, icon, parent=None, checked=False):
    b = cls(icon, parent)
    b.setFixedSize(SIZE["icon"], SIZE["icon"])
    if cls is not PillToolButton:
        _style_button(b)
    if checked:
        b.setChecked(True)
    return b


def _demo_menu(parent):
    menu = RoundMenu(parent=parent)
    menu.addAction(Action(FluentIcon.COPY, "复制"))
    menu.addAction(Action(FluentIcon.CUT, "剪切"))
    return menu


def _row(*widgets, spacing=8, fixed_w=None):
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for child in widgets:
        lay.addWidget(child)
    lay.addStretch(1)
    if fixed_w:
        w.setFixedWidth(fixed_w)
    return w


def _mini_card(cls, text, parent):
    w = cls(parent)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(12, 8, 12, 8)
    lay.addWidget(BodyLabel(text, w))
    w.setFixedWidth(160)
    return w


def _mini_scroll(parent):
    sc = SmoothScrollArea(parent)
    inner = QWidget()
    lay = QVBoxLayout(inner)
    for i in range(1, 5):
        lay.addWidget(BodyLabel(f"滚动行 {i}", inner))
    sc.setWidget(inner)
    sc.setFixedSize(170, 76)
    return sc


def _list_model(rows):
    m = QStandardItemModel()
    for r in rows:
        m.appendRow([QStandardItem(str(c)) for c in r])
    return m


def _flow_demo(parent):
    from qfluentwidgets.components.layout.flow_layout import FlowLayout
    box = QWidget(parent)
    box.setFixedSize(224, 64)
    fl = FlowLayout(box, needAni=False, isTight=True)
    fl.setContentsMargins(4, 4, 4, 4)
    fl.setSpacing(4)
    for t in ("标签一", "标签二", "标签三", "标签四", "标签五"):
        b = PushButton(t, box)
        b.setFixedHeight(24)
        fl.addWidget(b)
    return box


def _sidebar_demo(parent):
    """NavigationInterface 迷你示意：窄侧栏 + 图标行。"""
    from core.design_tokens import ui_color
    from qfluentwidgets import isDarkTheme
    dark = isDarkTheme()
    box = QWidget(parent)
    box.setObjectName("gallerySideMock")
    box.setFixedSize(148, 88)
    accent = current_accent_hex()
    box.setStyleSheet(
        f"QWidget#gallerySideMock {{ background: {ui_color('card', dark)}; "
        f"border: 1px solid {ui_color('line', dark)}; border-radius: 6px; }}")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(8, 8, 8, 8)
    lay.setSpacing(4)
    for icon, text, active in ((FluentIcon.HOME, "工作台", True),
                               (FluentIcon.LIBRARY, "运维管理", False),
                               (FluentIcon.PALETTE, "组件画廊", False)):
        row = QWidget(box)
        rlay = QHBoxLayout(row)
        rlay.setContentsMargins(6, 1, 6, 1)
        rlay.setSpacing(6)
        row.setFixedHeight(22)
        if active:
            row.setStyleSheet(
                f"QWidget {{ background: rgba(0,188,212,36); border-radius: 4px; }}")
        ib = QLabel(row)
        ib.setPixmap(icon.icon().pixmap(14, 14))
        tl = QLabel(text, row)
        tl.setStyleSheet("color: %s;" % (accent if active else
                                        ui_color("body", dark)))
        rlay.addWidget(ib)
        rlay.addWidget(tl)
        lay.addWidget(row)
    return box


def _flip_images():
    out = []
    for idx, hx in enumerate(("#1a9e6c", "#0078d4", "#7c3aed", "#c98a2d"), 1):
        pm = QPixmap(160, 92)
        pm.fill(QColor(hx))
        p = QPainter(pm)
        p.setPen(QColor("#ffffff"))
        f = QFont("Arial", 22, QFont.Weight.Bold)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 160, 92), Qt.AlignmentFlag.AlignCenter, f"{idx}")
        p.end()
        out.append(pm)
    return out


def _color_setting_card(title, icon):
    item = ColorConfigItem("GalleryDemo", title, "#00BCD4")
    card = ColorSettingCard(item, icon, title)
    # 断开 qfw 自带写盘槽，颜色选择只改内存预览，不写 config/config.json
    try:
        card.colorPicker.colorChanged.disconnect(
            card._ColorSettingCard__onColorChanged)
        item.valueChanged.disconnect(card.setValue)
    except Exception:
        pass
    card.colorPicker.colorChanged.connect(card.colorPicker.setColor)
    return card


# 分组构造
def _buttons_group():
    def p(cls, text, checked=False):
        def _mk(parent):
            b = cls(text, parent)
            b.setMinimumWidth(SIZE["button_min_w"])
            b.setFixedHeight(SIZE["control"])
            if cls is not PillPushButton:
                _style_button(b)
            if checked:
                b.setChecked(True)
            return b
        return _mk

    entries = [
        entry("PushButton", "刷新、查询、导出等常规操作", p(PushButton, "普通按钮")),
        entry("PrimaryPushButton", "用于提交、保存等页面主操作", p(PrimaryPushButton, "主要按钮"), show_desc=True),
        entry("TransparentPushButton", "适合卡片与工具栏内的次要操作", p(TransparentPushButton, "透明按钮"), show_desc=True),
        entry("CommandButton", "图标与文字并列的功能入口",
              lambda par: _command_btn(par)),
        entry("ToolButton", "用于工具栏与行内快捷操作",
              lambda par: _icon_btn(ToolButton, FluentIcon.ADD, par)),
        entry("PrimaryToolButton", "突出工具栏中的首要操作",
              lambda par: _icon_btn(PrimaryToolButton, FluentIcon.ADD, par), show_desc=True),
        entry("TransparentToolButton", "适合操作密集的工具栏",
              lambda par: _icon_btn(TransparentToolButton, FluentIcon.MAIL, par), show_desc=True),
        entry("ToggleButton", "切换工作模式并保留选中状态", p(ToggleButton, "切换按钮", True), show_desc=True),
        entry("TogglePushButton", "用于可独立开关的选项", p(TogglePushButton, "自动更新", True), show_desc=True),
        entry("ToggleToolButton", "播放、锁定、置顶等双态操作",
              lambda par: _icon_btn(ToggleToolButton, FluentIcon.PLAY, par, checked=True), show_desc=True),
        entry("TransparentToggleToolButton", "适合在多个视图间切换",
              lambda par: _icon_btn(TransparentToggleToolButton, FluentIcon.BOOK_SHELF, par, checked=True),
              show_desc=True),
        entry("TransparentTogglePushButton", "用于工具栏的快捷筛选",
              p(TransparentTogglePushButton, "透明切换", True), show_desc=True),
        entry("DropDownPushButton", "带下拉箭头的按钮，点击展开关联操作菜单",
              lambda par: _drop_btn(DropDownPushButton, "下拉按钮", par)),
        entry("PrimaryDropDownPushButton", "主色下拉按钮，主区直接执行默认动作，下拉选择其他方式",
              lambda par: _drop_btn(PrimaryDropDownPushButton, "主下拉", par), show_desc=True),
        entry("TransparentDropDownPushButton", "透明底下拉按钮，用于工具栏次级菜单入口",
              lambda par: _drop_btn(TransparentDropDownPushButton, "透明下拉", par), show_desc=True),
        entry("SplitPushButton", "左右分区按钮，左侧执行默认动作，右侧展开备选方式",
              lambda par: _split_push(par), show_desc=True),
        entry("SplitToolButton", "图标形式的拆分按钮，将默认动作与下拉菜单组合",
              lambda par: _split_tool(par), show_desc=True),
        entry("PrimarySplitPushButton", "主色填充的拆分按钮，用于主流程附带多分支执行选项",
              lambda par: _primary_split(par), show_desc=True),
        entry("PillPushButton", "胶囊形按钮，用于标签筛选与分类切换", p(PillPushButton, "胶囊按钮"), show_desc=True),
        entry("PillToolButton", "圆胶囊图标按钮，用于收藏、标记等轻量切换",
              lambda par: _icon_btn(PillToolButton, FluentIcon.HEART, par), show_desc=True),
        entry("HyperlinkButton", "文字链接式按钮，点击打开外部网页或文档地址",
              lambda par: _hyperlink(par)),
        entry("RadioButton", "单选按钮，同一组内互斥，仅允许选中一项",
              lambda par: _row(RadioButton("选项A", par), RadioButton("选项B", par), fixed_w=130)),
        entry("CheckBox", "复选框，用于多项勾选或表格批量选择",
              lambda par: _check(par)),
        entry("SwitchButton", "即时生效的布尔开关；项目已全局将状态文字汉化为「开」「关」",
              lambda par: _switch(par), show_desc=True),
    ]
    return {"key": "buttons", "title": "按钮", "desc": "常规操作、状态切换与菜单", "entries": entries}


def _command_btn(parent):
    cmd = CommandButton(FluentIcon.COPY.qicon(), parent)
    cmd.setText("命令按钮")
    cmd.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    return cmd


def _drop_btn(cls, text, parent):
    b = cls(FluentIcon.MENU, text, parent)
    b.setFixedSize(SIZE["field_narrow"], SIZE["control"])
    _style_button(b)
    b.setMenu(_demo_menu(b))
    return b


def _split_push(parent):
    b = SplitPushButton("拆分按钮", parent, FluentIcon.SAVE.qicon())
    b.addAction(Action(FluentIcon.COPY, "按日期导出"))
    b.addAction(Action(FluentIcon.FOLDER, "按球房导出"))
    b.clicked.connect(lambda: show_info_bar("点击了主按钮区域", "info",
                                          parent=_win_of(parent)))
    return b


def _split_tool(parent):
    b = SplitToolButton(FluentIcon.SAVE.qicon(), parent)
    b.setFixedSize(52, 36)
    b.addAction(Action(FluentIcon.COPY, "另存为副本"))
    b.addAction(Action(FluentIcon.FOLDER, "保存到目录"))
    return b


def _primary_split(parent):
    b = PrimarySplitPushButton("主拆分", parent)
    b.addAction(Action(FluentIcon.COPY, "执行方案一"))
    b.addAction(Action(FluentIcon.FOLDER, "执行方案二"))
    return b


def _hyperlink(parent):
    link = HyperlinkButton(parent)
    link.setText("超链接")
    link.setUrl("https://qfluentwidgets.com")
    return link


def _check(parent):
    cb = CheckBox("复选框", parent)
    cb.setChecked(True)
    return cb


def _switch(parent, checked=True):
    sw = SwitchButton(parent)
    sw.setOnText("开")
    sw.setOffText("关")
    sw.setChecked(checked)
    return sw


def _inputs_group():
    def fixed_line(cls, ph, w=160, text=""):
        def _mk(par):
            e = cls(par)
            e.setPlaceholderText(ph)
            if text:
                e.setText(text)
            e.setFixedWidth(w)
            return e
        return _mk

    def combo(cls, items):
        def _mk(par):
            c = cls(par)
            c.addItems(items)
            c.setFixedWidth(152)
            return c
        return _mk

    def spin(cls, val, lo=0, hi=100, step=1, dec=None):
        def _mk(par):
            s = cls(par)
            if dec is not None:
                s.setDecimals(dec)
            s.setRange(lo, hi)
            s.setSingleStep(step)
            s.setValue(val)
            return s
        return _mk

    return {"key": "inputs", "title": "输入", "desc": "文本、下拉、数值与紧凑日期时间等输入控件", "entries": [
        entry("LineEdit", "单行文本输入框，用于名称、路径与参数录入",
              fixed_line(LineEdit, "输入内容")),
        entry("SearchLineEdit", "带搜索图标与清空按钮的输入框，用于关键词检索",
              fixed_line(SearchLineEdit, "搜索关键词")),
        entry("PasswordLineEdit", "密码输入框，右侧图标支持切换明文显示",
              fixed_line(PasswordLineEdit, "输入密码"), show_desc=True),
        entry("PlainTextEdit", "多行纯文本输入框，用于备注、描述与长文本录入",
              lambda par: _plain_edit(par), height=232),
        entry("ComboBox", "非编辑下拉框，仅允许从预置选项中选择",
              combo(ComboBox, ["选项 1", "选项 2", "选项 3"]), show_desc=True),
        entry("EditableComboBox", "可编辑下拉框，支持选择预置项或直接输入新值",
              combo(EditableComboBox, ["可编辑 1", "可编辑 2"]), show_desc=True),
        entry("SpinBox", "整数微调框，支持键盘输入与上下按钮步进调节", spin(SpinBox, 42)),
        entry("DoubleSpinBox", "小数微调框，用于阈值、系数等浮点参数录入",
              spin(DoubleSpinBox, 0.5, 0, 1, 0.1, dec=1)),
        entry("CompactSpinBox", "紧凑型整数框，占用宽度较小，适合表格内嵌或窄工具栏", spin(CompactSpinBox, 42), show_desc=True),
        entry("CompactDoubleSpinBox", "紧凑型小数框，适合窄空间内的小数参数输入",
              spin(CompactDoubleSpinBox, 0.5), show_desc=True),
        entry("CompactDateEdit", "紧凑型日期输入框，用于宽度受限的表单",
              lambda par: CompactDateEdit(par), width=196, show_desc=True),
        entry("CompactTimeEdit", "紧凑型时间输入框，仅录入时分秒",
              lambda par: CompactTimeEdit(par), width=190, show_desc=True),
        entry("CompactDateTimeEdit", "紧凑型日期时间输入框，窄宽度下同时录入日期与时分",
              lambda par: CompactDateTimeEdit(par), width=240, height=200, show_desc=True),
    ]}


def _plain_edit(parent):
    te = PlainTextEdit(parent)
    te.setPlaceholderText("输入备注说明")
    te.setFixedSize(200, 76)
    return te


def _display_group():
    def bar(val):
        def _mk(par):
            b = ProgressBar(par)
            b.setValue(val)
            b.setFixedWidth(168)
            return b
        return _mk

    def ring(cls, val=None):
        def _mk(par):
            r = cls(par)
            r.setFixedSize(54, 54)
            if val is not None:
                r.setValue(val)
            return r
        return _mk

    def slider(cls):
        def _mk(par):
            s = cls(par)
            s.setRange(0, 100)
            s.setValue(60)
            s.setFixedWidth(140)
            return s
        return _mk

    def icon_widget(par):
        icon = IconWidget(FluentIcon.BRUSH, par)
        icon.setFixedSize(SIZE["icon"], SIZE["icon"])
        return icon

    def image_label(par):
        il = ImageLabel(par)
        pm = QPixmap(112, 64)
        pm.fill(QColor("#0078d4"))
        p = QPainter(pm)
        p.setPen(QColor("#ffffff"))
        p.drawText(QRectF(0, 0, 112, 64), Qt.AlignmentFlag.AlignCenter, "QImage")
        p.end()
        il.setImage(pm)
        return il

    return {"key": "display", "title": "显示", "desc": "文字标签、状态徽标、头像图标与进度滑杆", "entries": [
        entry("LargeTitleLabel", "特大字号标题标签，用于页面顶层主标题", lambda par: LargeTitleLabel("大标题", par), height=196,
              show_desc=True),
        entry("TitleLabel", "大标题标签，用于一级页面或对话框标题", lambda par: TitleLabel("标题", par), height=196, show_desc=True),
        entry("SubtitleLabel", "副标题标签，用于卡片标题与分组标题", lambda par: SubtitleLabel("副标题", par), height=196, show_desc=True),
        entry("DisplayLabel", "展示型大字标签，用于概览页突出关键数值或状态", lambda par: DisplayLabel("展示文本", par), show_desc=True),
        entry("StrongBodyLabel", "加粗正文标签，用于字段名或需强调的文本", lambda par: StrongBodyLabel("强调正文", par)),
        entry("BodyLabel", "标准正文标签，用于常规说明与表单字段名称", lambda par: BodyLabel("正文", par)),
        entry("CaptionLabel", "小号辅助标签，用于次要说明、计数与脚注", lambda par: CaptionLabel("说明文字", par), show_desc=True),
        entry("InfoBadge", "语义色徽标，内置成功、信息、警告、错误四种样式",
              lambda par: _row(InfoBadge.success("成功"), InfoBadge.info("信息"),
                               InfoBadge.warning("警告"), InfoBadge.error("错误"), fixed_w=236),
              width=292),
        entry("DotInfoBadge", "圆点徽标，用于表示在线状态或未读标记", lambda par: DotInfoBadge(par), show_desc=True),
        entry("AvatarWidget", "圆形头像控件，可显示文字首字或头像图片", lambda par: AvatarWidget("台", par)),
        entry("IconWidget", "图标展示标签，按 Fluent 尺寸直接渲染图标", icon_widget),
        entry("ImageLabel", "圆角图片展示标签，内置圆角裁切，用于缩略图预览", image_label, width=200, show_desc=True),
        entry("IconInfoBadge", "带图标的提示徽标，用于标记提醒等级或状态", lambda par: IconInfoBadge(par)),
        entry("ProgressBar", "线性进度条，用于展示已知总量的任务进度", bar(60), width=236),
        entry("IndeterminateProgressBar", "不定进度条，用于时长未知任务的进行中提示",
              lambda par: _indet_bar(par), width=230, show_desc=True),
        entry("ProgressRing", "环形进度条，环形展示完成比例，适合紧凑卡片区域", ring(ProgressRing, 65), width=180),
        entry("IndeterminateProgressRing", "旋转加载环，用于短耗时任务的加载占位提示",
              ring(IndeterminateProgressRing), width=180, show_desc=True),
        entry("Slider", "滑块控件，用于在连续数值区间内拖动取值", slider(Slider), width=220),
        entry("ClickableSlider", "支持点击跳值的滑块，点击轨道任意位置直接定位",
              slider(ClickableSlider), width=220, show_desc=True),
    ]}


def _indet_bar(par):
    b = IndeterminateProgressBar(par)
    b.setFixedWidth(168)
    return b


def _feedback_group():
    def seg(par):
        s = SegmentedWidget(par)
        for i in range(3):
            s.addItem(f"gseg{i + 1}", f"分段 {i + 1}")
        s.setCurrentItem("gseg1")
        s.setFixedWidth(220)
        return s

    def pips(par):
        p = PipsPager(par)
        p.setPageNumber(5)
        return p

    entries = [
        entry("InfoBar", "右下角通知条，项目经 show_info_bar 统一封装，支持四种语义类型",
              lambda par: _infobar_demo(par), width=328, height=204, wide=True, show_desc=True),
        entry("MessageBox", "确认对话框，包含标题、正文以及确定与取消按钮",
              lambda par: _btn("弹出确认框", _show_message_box), height=184, show_desc=True),
        entry("MessageDialog", "纯文本提示对话框，仅展示文字内容，不支持自定义控件",
              lambda par: _btn("弹出提示框", _show_message_dialog), height=184, show_desc=True),
        entry("StateToolTip", "右下角状态浮窗，展示后台任务执行状态，需手动关闭",
              lambda par: _btn("显示状态浮窗", _show_state_tooltip), height=184, show_desc=True),
        entry("ToolTip", "悬停提示气泡，鼠标停留后显示辅助说明",
              lambda par: _tooltip_btn(par), height=184),
        entry("SegmentedWidget", "分段选择器，用于少量互斥选项切换，设置页顶部常用",
              seg, width=280),
        entry("PipsPager", "圆点页码指示器，用于轮播图或多页引导的位置提示", pips, width=220, show_desc=True),
    ]
    return {"key": "feedback", "title": "反馈", "desc": "通知弹条、确认对话框与状态提示等反馈组件", "entries": entries}


def _infobar_demo(parent):
    box = QWidget(parent)
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    for label, mtype in (("成功", "success"), ("信息", "info"),
                         ("警告", "warning"), ("错误", "error")):
        b = PushButton(label, box)
        b.setFixedWidth(56)
        b.clicked.connect(lambda _=False, t=mtype, host=box: show_info_bar(
            f"这是一条 {t} 类型的 InfoBar 通知", t, parent=_win_of(host)))
        lay.addWidget(b)
    lay.addStretch(1)
    return box


def _tooltip_btn(par):
    b = PushButton("悬停查看提示", par)
    b.setToolTip("这是 ToolTip 提示内容")
    return b


def _containers_group():
    def list_w(par):
        l = ListWidget(par)
        l.addItems(["列表条目 1", "列表条目 2", "列表条目 3"])
        l.setFixedSize(176, 96)
        return l

    def list_view(par):
        lv = ListView(par)
        lv.setModel(_list_model([("模型行 1",), ("模型行 2",), ("模型行 3",)]))
        lv.setFixedSize(160, 96)
        return lv

    def tree_w(par):
        tree = TreeWidget(par)
        for p, kids in (("父节点 1", ["子节点 1-1", "子节点 1-2"]),
                        ("父节点 2", ["子节点 2-1", "子节点 2-2"])):
            node = QTreeWidgetItem([p])
            for k in kids:
                node.addChild(QTreeWidgetItem([k]))
            tree.addTopLevelItem(node)
        tree.expandAll()
        tree.setFixedSize(176, 100)
        return tree

    def table_w(par):
        t = TableWidget(par)
        t.setColumnCount(3)
        t.setRowCount(3)
        for r in range(3):
            for c in range(3):
                from PySide6.QtWidgets import QTableWidgetItem
                t.setItem(r, c, QTableWidgetItem(f"{r + 1},{c + 1}"))
        t.setFixedSize(184, 100)
        return t

    def tab_bar(par):
        tab = TabBar(par)
        tab.addTab("tab1", "标签 1", FluentIcon.FOLDER.qicon())
        tab.addTab("tab2", "标签 2", FluentIcon.DOCUMENT.qicon())
        tab.addTab("tab3", "标签 3", FluentIcon.VIEW.qicon())
        tab.setFixedWidth(248)
        return tab

    def tab_widget(par):
        tw = TabWidget(par)
        for i in range(2):
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.addWidget(BodyLabel(f"标签页内容 {i + 1}", page))
            tw.addTab(page, f"页 {i + 1}")
        tw.setFixedSize(196, 92)
        return tw

    def table_view(par):
        tv = TableView(par)
        tv.setModel(_list_model([("A1", "B1"), ("A2", "B2"), ("A3", "B3")]))
        tv.setFixedSize(176, 96)
        return tv

    def one_way_scroll(par):
        scd = SingleDirectionScrollArea(par)
        scd.setFixedSize(168, 76)
        inner = QWidget()
        il = QVBoxLayout(inner)
        for i in range(4):
            il.addWidget(BodyLabel(f"单向滚动行 {i + 1}", inner))
        scd.setWidget(inner)
        return scd

    return {"key": "containers", "title": "容器", "desc": "卡片、列表、树、表格与滚动等容器组件", "entries": [
        entry("CardWidget", "基础圆角卡片，带悬停反馈，作为通用内容容器",
              lambda par: _mini_card(CardWidget, "CardWidget", par), show_desc=True),
        entry("SimpleCardWidget", "静态圆角卡片，无悬停动画，适合纯展示区域",
              lambda par: _mini_card(SimpleCardWidget, "SimpleCard", par), show_desc=True),
        entry("ElevatedCardWidget", "带阴影的悬浮卡片，用于需要从背景区分的面板",
              lambda par: _mini_card(ElevatedCardWidget, "Elevated", par), show_desc=True),
        entry("HeaderCardWidget", "带独立标题栏的卡片，标题与正文分区展示",
              lambda par: _header_card(par), show_desc=True),
        entry("GroupHeaderCardWidget", "分组头卡片，分组标题下方直接挂载子项控件",
              lambda par: _group_header_card(par), width=276, show_desc=True),
        entry("ListWidget", "基于 item 的列表控件，适合静态文本条目展示与选择", list_w, height=232, show_desc=True),
        entry("ListView", "基于 Model 的列表视图，适合数据量较大的列表场景", list_view, height=232, show_desc=True),
        entry("TreeWidget", "树形控件，用于层级数据的展开与折叠浏览", tree_w, height=236),
        entry("TableWidget", "基于单元格 item 的表格控件，按行列直接填充数据", table_w, height=236, show_desc=True),
        entry("TableView", "基于 Model/View 的表格视图，适合大数据量与自定义委托", table_view, height=232, show_desc=True),
        entry("TabBar", "独立标签栏，仅提供标签切换，需自行配合内容栈", tab_bar, width=280, show_desc=True),
        entry("TabWidget", "标签栏与页面栈一体的容器控件，无需额外组装", tab_widget, width=232, height=232, show_desc=True),
        entry("SmoothScrollArea", "平滑滚动区域，用于长表单与多卡片工作区容器",
              _mini_scroll, width=230, height=224, show_desc=True),
        entry("SingleDirectionScrollArea", "单方向滚动容器，仅允许横向或纵向滚动",
              one_way_scroll, width=232, height=224, show_desc=True),
    ]}


def _header_card(par):
    w = HeaderCardWidget(par)
    w.setTitle("HeaderCardWidget")
    w.viewLayout.addWidget(BodyLabel("卡片正文内容", w))
    w.setFixedSize(176, 96)
    return w


def _group_header_card(par):
    w = GroupHeaderCardWidget(par)
    w.setTitle("GroupHeaderCardWidget")
    w.addGroup(FluentIcon.SETTING.qicon(), "分组项", "右侧挂内联控件",
               _switch(w, True))
    w.setFixedSize(236, 116)
    return w


def _navigation_group():
    def bread(par):
        b = BreadcrumbBar(par)
        b.addItem("home", "首页")
        b.addItem("category", "分类")
        b.addItem("detail", "详情")
        b.setCurrentItem("detail")
        b.setFixedWidth(248)
        return b

    def nav_push(par):
        b = NavigationPushButton(FluentIcon.HOME, "首页", True, par)
        b.setFixedWidth(132)
        return b

    def sep(par):
        return _row(CaptionLabel("上方", par), NavigationSeparator(par),
                    CaptionLabel("下方", par), fixed_w=150)

    def piv(par):
        p = Pivot(par)
        for i, t in enumerate(("概览", "明细", "统计")):
            p.addItem(f"gpn{i}", t)
        p.setCurrentItem("gpn1")
        p.setFixedWidth(216)
        return p

    def seg_tool(cls, texts):
        def _mk(par):
            s = cls(par)
            for i, t in enumerate(texts):
                s.addItem(f"st{i}", t)
            s.setFixedWidth(192)
            return s
        return _mk

    return {"key": "navigation", "title": "导航", "desc": "面包屑、导航按钮、Pivot 与分段工具控件", "entries": [
        entry("BreadcrumbBar", "面包屑导航，展示当前层级路径并支持点击上级回跳", bread, width=280),
        entry("NavigationToolButton", "左侧导航折叠态的纯图标按钮，FluentWindow 内部使用",
              lambda par: NavigationToolButton(FluentIcon.HOME, par), show_desc=True),
        entry("NavigationPushButton", "左侧导航展开态的图标文字按钮，FluentWindow 默认导航项",
              nav_push, width=200, show_desc=True),
        entry("NavigationSeparator", "导航分隔线，用于分隔左侧导航的功能分组", sep, width=200),
        entry("Pivot", "横排文字页签控件，项目各 Hub 二级导航标准组件",
              piv, width=260, show_desc=True),
        entry("SegmentedToolWidget", "工具栏专用紧凑分段控件，用于多视图紧凑切换",
              seg_tool(SegmentedToolWidget, ("工具 1", "工具 2", "工具 3")), width=252, show_desc=True),
        entry("SegmentedToggleToolWidget", "支持取消选中的分段工具控件，允许无选中状态",
              seg_tool(SegmentedToggleToolWidget, ("开关 1", "开关 2")), width=252, show_desc=True),
    ]}


def _datetime_group():
    def date_picker(parent):
        # 月份列按字体和语言选宽，先让内部布局算完再决定画廊列数。
        picker = DatePicker(parent)
        picker.layout().activate()
        return picker

    return {"key": "datetime", "title": "日期时间", "desc": "弹出选择与内联编辑两种形式的日期时间控件", "entries": [
        entry("CalendarPicker", "日历弹出选择器，项目工具栏日期筛选标准组件",
              lambda par: _cal_picker(par), width=260, show_desc=True),
        entry("DatePicker", "滚轮式日期选择器，弹出年月日三列滚轮选择",
              date_picker, show_desc=True),
        entry("TimePicker", "滚轮式时间选择器，用于选择小时与分钟",
              TimePicker, show_desc=True),
        entry("DateEdit", "内联日期编辑框，支持键盘逐段输入与步进调节",
              lambda par: _set_width(DateEdit(par), 152), width=210),
        entry("TimeEdit", "内联时间编辑框，支持键盘逐段输入与微调",
              lambda par: _set_width(TimeEdit(par), 136), width=200),
        entry("DateTimeEdit", "内联日期时间编辑框，一次录入完整日期与时分秒",
              lambda par: _set_width(DateTimeEdit(par), 196), width=250),
    ]}


def _set_width(w, width):
    w.setFixedWidth(width)
    return w


def _cal_picker(par):
    c = CalendarPicker(par)
    c.setFixedWidth(188)
    return c


# 内存态设置卡辅助：演示绑定临时内存配置，不触发 qconfig.save 落盘
def _memory_cfg(key, default, validator=None, cls_name="ConfigItem"):
    if cls_name == "OptionsConfigItem":
        item = OptionsConfigItem("Gallery", key, default, validator)
    elif cls_name == "RangeConfigItem":
        item = RangeConfigItem("Gallery", key, default, validator)
    else:
        from qfluentwidgets import ConfigItem, BoolValidator
        item = ConfigItem("Gallery", key, default, validator or BoolValidator())
    return item


def _sw_setting(parent, title="自动刷新"):
    card = SwitchSettingCard(FluentIcon.SETTING, title, "开启后定时拉取最新数据",
                             configItem=None, parent=parent)
    card.switchButton.setOnText("开")
    card.switchButton.setOffText("关")

    # SwitchSettingCard 原生 setValue 会把文案写回 On/Off，这里保持中文且只动内存
    def _set_checked(checked, c=card):
        c.switchButton.setChecked(bool(checked))
        c.switchButton.setText("开" if checked else "关")

    card.setValue = _set_checked
    card.setValue(True)
    card.setFixedSize(312, 72)
    return card


def _combo_setting(parent):
    item = _memory_cfg("Mode", "std", OptionsValidator(["std", "pro"]), "OptionsConfigItem")
    card = ComboBoxSettingCard(item, FluentIcon.MUSIC, "运行模式", texts=["标准模式", "专业模式"])
    # 断开 qfw 内部 qconfig.set 槽：ComboBox 自身已完成显示切换，演示只记录内存值
    card.comboBox.currentIndexChanged.disconnect(card._onCurrentIndexChanged)
    item.valueChanged.disconnect(card.setValue)
    card.comboBox.currentIndexChanged.connect(
        lambda i: setattr(card, "_demo_value", card.comboBox.itemData(i)))
    card.setFixedSize(312, 72)
    card._demo_cfg = item
    return card


def _opt_setting(parent):
    item = _memory_cfg("Quality", "中", OptionsValidator(["低", "中", "高"]), "OptionsConfigItem")
    card = OptionsSettingCard(item, FluentIcon.SETTING, "画质档位", texts=["低", "中", "高"])
    card.buttonGroup.buttonClicked.disconnect(
        card._OptionsSettingCard__onButtonClicked)
    item.valueChanged.disconnect(card.setValue)

    def _pick(btn):
        card.choiceLabel.setText(btn.text())
        card.choiceLabel.adjustSize()
        card._demo_value = btn.property(card.configName)

    card.buttonGroup.buttonClicked.connect(_pick)
    card.setFixedSize(312, 72)
    card._demo_cfg = item
    return card


def _range_setting(parent):
    item = _memory_cfg("Volume", 60, RangeValidator(0, 100), "RangeConfigItem")
    card = RangeSettingCard(item, FluentIcon.VOLUME, "音量大小", None)
    card.slider.valueChanged.disconnect(card._RangeSettingCard__onValueChanged)
    item.valueChanged.disconnect(card.setValue)

    def _slide(v):
        card.valueLabel.setNum(v)
        card.valueLabel.adjustSize()
        card._demo_value = v

    card.slider.valueChanged.connect(_slide)
    card.setFixedSize(468, 72)
    card._demo_cfg = item
    return card


def _setting_group(parent):
    group = SettingCardGroup("通用设置", parent)
    group.addSettingCard(_sw_setting(group, "自动刷新"))
    group.addSettingCard(_sw_setting(group, "异常提醒"))
    group.setFixedWidth(316)
    return group


def _windows_group():
    entries = [
        entry("SwitchSettingCard", "开关设置卡，由标题、说明与右侧开关组成；演示仅改内存",
              _sw_setting, width=348, height=168, wide=True, show_desc=True),
        entry("ComboBoxSettingCard", "下拉设置卡，右侧内嵌下拉框用于切换固定配置项",
              _combo_setting, width=348, height=168, wide=True),
        entry("OptionsSettingCard", "选项设置卡，右侧按钮组单选，同步显示当前档位",
              _opt_setting, width=348, height=168, wide=True),
        entry("RangeSettingCard", "滑杆设置卡，右侧拖动滑块调节连续数值",
              _range_setting, width=520, height=176, wide=True),
        entry("PushSettingCard", "按钮设置卡，右侧带操作按钮，用于进入子级设置",
              lambda par: _set_width(PushSettingCard("进入", FluentIcon.SETTING, "高级设置", "配置子项与参数"), 312),
              width=348, height=168, wide=True),
        entry("HyperlinkCard", "链接设置卡，用于放置外部文档或反馈入口",
              lambda par: _set_width(HyperlinkCard("https://qfluentwidgets.com", "查看", FluentIcon.LINK, "组件文档"), 312),
              width=348, height=168, wide=True),
        entry("ColorSettingCard", "颜色设置卡，点击色块弹出取色器；演示只改内存色值",
              lambda par: _set_width(_color_setting_card("标记颜色", FluentIcon.BRUSH), 312),
              width=348, height=168, wide=True, show_desc=True),
        entry("SettingCardGroup", "设置卡组容器，将多张设置卡合并为带组标题的圆角组",
              _setting_group, width=348, height=236, wide=True, show_desc=True),
        entry("FluentWindow", "完整 Fluent 主窗口，包含左侧导航、标题栏与云母背景",
              lambda par: _btn("打开示例窗口", _open_fluent_window, FluentIcon.HOME), width=240, show_desc=True),
        entry("SplitFluentWindow", "分栏 Fluent 窗口，左右两栏各自拥有独立导航区域",
              lambda par: _btn("打开分栏窗口", _open_split_window, FluentIcon.LINK), width=240, show_desc=True),
        entry("SplashScreen", "应用启动闪屏，在程序初始化阶段展示过渡画面",
              lambda par: _btn("模拟启动屏", _open_splash, FluentIcon.PALETTE), width=240),
    ]
    return {"key": "windows", "title": "窗口与设置", "desc": "SettingCard 设置卡与 Fluent 顶层窗口；演示卡片只改内存", "entries": entries}


def _popup_menu_btn(cls, title, actions, checkable=False):
    def _mk(par):
        b = PushButton(title, par)
        b.setFixedWidth(136)
        menu = cls(title, b)
        b._demo_menu_ref = menu

        def _popup():
            menu.exec(b.mapToGlobal(b.rect().bottomLeft()))

        for icon, text in actions:
            a = Action(icon, text)
            if checkable:
                a.setCheckable(True)
            menu.addAction(a)
        b.clicked.connect(_popup)
        return b
    return _mk


def _menus_group():
    def cmd_bar(par):
        cb = CommandBar(par)
        cb.addAction(Action(FluentIcon.COPY, "复制"))
        cb.addAction(Action(FluentIcon.CUT, "剪切"))
        cb.addAction(Action(FluentIcon.SAVE, "保存"))
        cb.setFixedWidth(180)
        return cb

    def cmd_view(par):
        cbv = CommandBarView(par)
        cbv.addAction(Action(FluentIcon.FOLDER, "文件夹"))
        cbv.addAction(Action(FluentIcon.DOCUMENT, "文档"))
        cbv.setFixedWidth(176)
        return cbv

    return {"key": "menus", "title": "菜单与命令", "desc": "命令栏与右键、下拉、托盘等弹出菜单", "entries": [
        entry("CommandBar", "横向命令栏，排列工具动作，溢出时自动收进更多菜单",
              cmd_bar, width=236, show_desc=True),
        entry("CommandBarView", "命令栏视图，可嵌入面板的独立操作按钮条",
              cmd_view, width=232, show_desc=True),
        entry("RoundMenu", "圆角弹出菜单，通用右键菜单与下拉菜单容器",
              _popup_menu_btn(RoundMenu, "圆角菜单", [(FluentIcon.COPY, "复制"), (FluentIcon.CUT, "剪切")])),
        entry("CheckableMenu", "可勾选菜单，菜单项支持勾选态，用于列显隐控制",
              _popup_menu_btn(CheckableMenu, "勾选菜单", [(FluentIcon.COPY, "显示列一"), (FluentIcon.CUT, "显示列二")], True),
              show_desc=True),
        entry("SystemTrayMenu", "系统托盘菜单样式，用于托盘图标右键弹出",
              _popup_menu_btn(SystemTrayMenu, "托盘菜单", [(FluentIcon.HOME, "显示主窗口"), (FluentIcon.SETTING, "设置")])),
    ]}


def _tips_group():
    return {"key": "tips", "title": "提示与弹层", "desc": "教学引导气泡、飞出面与提示过滤器", "entries": [
        entry("TeachingTip", "教学提示气泡，锚定在目标控件旁展示引导，支持定时消失",
              lambda par: _btn("教学提示", _show_teaching_tip), height=184, show_desc=True),
        entry("PopupTeachingTip", "带箭头指向的教学提示，适合新功能首次引导",
              lambda par: _btn("弹出教学", _show_popup_tip), height=184, show_desc=True),
        entry("Flyout", "锚定式非模态卡片浮层，可承载自定义内容，点外部关闭",
              lambda par: _btn("飞出面演示", _show_flyout), height=184, show_desc=True),
        entry("ToolTipFilter", "提示过滤器，将原生悬停提示替换为 Fluent 圆角气泡",
              _tip_filter_btn, height=184, show_desc=True),
    ]}


def _tip_filter_btn(par):
    b = PushButton("悬停查看提示", par)
    b.setToolTip("经 ToolTipFilter 美化后的悬停提示")
    ToolTipFilter(b, showDelay=100)
    return b


def _dialogs_group():
    return {"key": "dialogs", "title": "对话框", "desc": "通用对话框、取色器与自定义消息框基类", "entries": [
        entry("Dialog", "标准模态对话框，自带遮罩与确定取消按钮",
              lambda par: _btn("通用对话框", lambda a: _exec_dialog(lambda: _make_dialog(a))), height=184, show_desc=True),
        entry("ColorDialog", "完整取色器弹窗，选颜色调透明度",
              lambda par: _btn("打开取色器", lambda a: ColorDialog(QColor("#00BCD4"), "选择颜色", _win_of(a)).exec()), height=184),
        entry("MessageBoxBase", "弹窗的毛坯底座，遮罩和按钮给你，里面想塞什么自己加",
              lambda par: _btn("自定义弹窗", lambda a: _exec_dialog(lambda: _GalleryMessageBoxBase(_win_of(a)))), height=184,
              show_desc=True),
    ]}


def _make_dialog(anchor):
    dlg = Dialog("示例对话框", "这是 qfluentwidgets 的 Dialog 通用对话框。", _win_of(anchor))
    dlg.yesButton.setText("确定")
    dlg.cancelButton.setText("取消")
    return dlg


def _flip_layout_group():
    def flip_view(par):
        fv = FlipView(par)
        fv.addImages(_flip_images())
        fv.setFixedSize(164, 100)
        return fv

    return {"key": "flip_layout", "title": "翻页与布局", "desc": "翻页视图与流式、自适应布局等排版组件", "entries": [
        entry("FlipView", "翻页查看器，左右箭头一张张切图，看截图对比比较合适",
              flip_view, width=228, height=232),
        entry("FlipImageDelegate", "FlipView 内部画单张图的委托，一般不用直接管",
              lambda par: CaptionLabel("FlipView 内部图片绘制委托", par), width=256, height=176, show_desc=True),
        entry("FlowLayout", "横着排满自动换行的布局，作用在项目工具栏和这个画廊格子",
              _flow_demo, width=268, height=200, show_desc=True),
        entry("AdaptiveFlowLayout", "自适应流式布局，按可用宽度自动调整列数与伸缩",
              lambda par: _adaptive_flow_demo(par), width=268, height=200, show_desc=True),
        entry("NavigationInterface", "主窗口左边那整条导航栏就是它，负责所有子页注册和切换",
              _sidebar_demo, width=216, height=224, show_desc=True),
    ]}


def _adaptive_flow_demo(par):
    box = QWidget(par)
    box.setFixedSize(224, 64)
    lay = AdaptiveFlowLayout(box)
    lay.setContentsMargins(4, 4, 4, 4)
    for t in ("自适应 A", "自适应 B", "自适应 C", "自适应 D"):
        lb = CaptionLabel(t, box)
        lb.setFixedHeight(22)
        lay.addWidget(lb)
    return box


def _media_group():
    return {"key": "media", "title": "多媒体", "desc": "播放器演示", "entries": [
        entry("MediaPlayer", "项目用 OpenCV 解帧加 QLabel 拼的播放弹窗，点按钮就看演示",
              lambda par: _btn("打开播放器", _open_media_player, FluentIcon.PLAY), width=240, show_desc=True),
        entry("VideoWidget", "qfw 新版把这个控件删了，项目用 QLabel 加 cv2",
              lambda par: _hint_label(par, "qfw 1.11 无 VideoWidget\n项目用 QLabel + cv2 自绘画面"), width=256, height=196,
              show_desc=True),
    ]}


def _hint_label(parent, text):
    lb = QLabel(text, parent)
    lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lb.setWordWrap(True)
    return lb


def build_qfw_groups():
    """返回 qfw 组件库的 13 个分组目录。"""
    return [
        _buttons_group(),
        _inputs_group(),
        _display_group(),
        _feedback_group(),
        _containers_group(),
        _navigation_group(),
        _datetime_group(),
        _windows_group(),
        _menus_group(),
        _tips_group(),
        _dialogs_group(),
        _flip_layout_group(),
        _media_group(),
    ]


# 图标库页
class _IconCard(CopyTile):
    """整张卡片共用一个焦点和复制动作。"""

    def __init__(self, icon, name, parent=None):
        super().__init__(parent)
        self.icon_name = name
        self.copy_text = f"FluentIcon.{name}"
        self.setAccessibleName(f"复制 {self.copy_text}")
        self.setFixedHeight(SIZE["overview_card"])

        # 图形和名称都把鼠标交给按钮，按下、移出和键盘激活遵循同一套行为。
        layout = QVBoxLayout(self)
        gap = SPACE["xs"]
        layout.setContentsMargins(gap, gap, gap, gap)
        layout.setSpacing(gap)
        layout.setAlignment(Qt.AlignVCenter)
        glyph = IconWidget(icon, self)
        glyph.setFixedSize(SPACE["lg"], SPACE["lg"])
        glyph.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(glyph, 0, Qt.AlignHCenter)
        self.label = make_secondary_label(name, self)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self.label)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        text = self.label.fontMetrics().elidedText(
            self.icon_name, Qt.ElideMiddle, self.label.width())
        self.label.setText(text)
        self.setToolTip(self.icon_name if text != self.icon_name else "")


def build_icon_page(parent=None):
    """构建带名称过滤和枚举名复制的 FluentIcon 图标库。"""
    page = QWidget(parent)
    root = QVBoxLayout(page)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(0)
    header, search, count_lbl = search_bar(page, "搜索图标名称")
    root.addLayout(header)

    # 网格与组件目录对齐，过滤后从第一行排起。
    scroll = ScrollArea(page)
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.enableTransparentBackground()
    container = QWidget()
    set_transparent_bg(container)
    flow = gallery_grid(_ICON_CARD_W)
    flow.setContentsMargins(SPACE["lg"], SPACE["xs"], SPACE["lg"], SPACE["lg"])
    container.setLayout(flow)
    cards = []
    for name, member in FluentIcon.__members__.items():
        card = _IconCard(member, name, container)
        flow.addWidget(card)
        cards.append((card, name))
    scroll.setWidget(container)
    root.addWidget(scroll, 1)
    count_lbl.setText(f"共 {len(cards)} 个图标")

    def _filter(text):
        kw = text.strip().lower()
        matched = 0
        for card, name in cards:
            show = kw in name.lower()
            card.setVisible(show)
            matched += show
        flow.invalidate()
        flow.activate()
        scroll.verticalScrollBar().setValue(0)
        count_lbl.setText(f"匹配 {matched} / {len(cards)} 个图标" if kw else f"共 {len(cards)} 个图标")

    search.textChanged.connect(_filter)
    page.icon_cards = cards
    page.icon_search = search
    page.icon_count_label = count_lbl
    return page
