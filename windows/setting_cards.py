# -*- coding: utf-8 -*-
"""统一设置页的卡片式设置组件：SettingGroup：组标题+ 纵向容器，组内每项设置一张独立圆角卡片，卡片间距 10px。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFrame,
                               QLabel, QSizePolicy)
from qfluentwidgets import (CardWidget, CaptionLabel, BodyLabel,
                            SwitchButton, ComboBox, PushButton, ToolButton,
                            FluentIconBase, Theme, isDarkTheme,
                            qconfig, FluentIcon, LineEdit, PasswordLineEdit)

from core.spin_fit_patch import FittedSpinBox


class SubRow(QWidget):
    """折叠卡内部的轻量行：标题 + 右侧控件，无卡片背景。"""

    def __init__(self, title, control, parent=None):
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(20, 6, 20, 6)
        lay.setSpacing(12)
        lay.addWidget(BodyLabel(title, self))
        lay.addStretch(1)
        if control is not None:
            lay.addWidget(control, 0, Qt.AlignRight | Qt.AlignVCenter)


# 按 (icon 对象, 是否深色) 缓存 18x18 pixmap：FluentIcon 是枚举单例，全部设置行共享同一批图标，切主题时不必每个行各重建一次 QIcon 再 render
_ICON_PIXMAP_CACHE = {}


class _IconLabel(QWidget):
    """设置行左侧线性图标。"""

    def __init__(self, icon: FluentIconBase, parent=None):
        # 这一段连着处理布局和间距和业务方法调用，前后顺序接起来看更清楚
        super().__init__(parent)
        self._icon = icon
        self.setFixedSize(30, 30)
        self._label = QLabel(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignCenter)
        lay.addWidget(self._label)
        self._repaint_icon()
        # 原先只在 showEvent 换图标：已显示页面切主题时图标保持旧明暗色
        qconfig.themeChanged.connect(self._on_theme_changed)

    def _repaint_icon(self):
        dark = bool(isDarkTheme())
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            key = (self._icon, dark)
            pm = _ICON_PIXMAP_CACHE.get(key)
            if pm is None:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                theme = Theme.DARK if dark else Theme.LIGHT
                pm = self._icon.icon(theme).pixmap(18, 18)
                _ICON_PIXMAP_CACHE[key] = pm
        except TypeError:
            # 自定义 FluentIconBase 若不可哈希则退回现取，不影响显示
            theme = Theme.DARK if dark else Theme.LIGHT
            pm = self._icon.icon(theme).pixmap(18, 18)
        self._label.setPixmap(pm)

    def _on_theme_changed(self, *_args):
        self._repaint_icon()

    def showEvent(self, e):  # 主题切换后再次显示时刷新明暗
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().showEvent(e)
        self._repaint_icon()


class SettingRow(CardWidget):
    """单张设置卡片：图标 + 标题/描述 + 右侧内联控件区。control 可以是单个 widget 或 widget 列表。每项一张独立卡片。"""

    def __init__(self, icon, title, desc="", control=None, parent=None):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().__init__(parent)
        self.setObjectName("settingRow")
        self.setMinimumHeight(56)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 10, 16, 10)
        lay.setSpacing(12)

        if icon is not None:
            # 先把界面控件准备好，再接着处理布局和间距，几步连着做完
            self._icon_w = _IconLabel(icon, self)
            lay.addWidget(self._icon_w)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        text_col = QVBoxLayout()
        text_col.setSpacing(4)
        t = BodyLabel(title, self)
        # 单独设置字重，保留 BodyLabel 随亮暗主题切换的文字颜色。
        font = t.font()
        font.setWeight(QFont.DemiBold)
        t.setFont(font)
        text_col.addWidget(t)
        if desc:
            # 先把界面控件准备好，再接着处理业务方法调用，几步连着做完
            d = CaptionLabel(desc, self)
            d.setWordWrap(True)
            # 副标题显式次级灰，themeChanged 自动切换。用户反馈：依赖默认色在真机深色模式下显示为黑看不清
            d.setTextColor(QColor(0, 0, 0, 170), QColor(255, 255, 255, 170))
            text_col.addWidget(d)
            # 暴露描述标签引用
            self.desc_label = d
        lay.addLayout(text_col, 0)

        lay.addStretch(1)

        if control is not None:
            ctrls = control if isinstance(control, (list, tuple)) else [control]
            for c in ctrls:
                lay.addWidget(c, 0, Qt.AlignRight | Qt.AlignVCenter)

        # 主题切换立即落位卡片背景。qfw 默认走 120ms QPropertyAnimation，widget 不可见时动画可能被跳过导致终点色丢失；此处在 qfw 之后连接，动画启动后立即停止并直接写入终点色
        qconfig.themeChanged.connect(self._on_theme_changed_direct)

    def _on_theme_changed_direct(self, _theme=None):
        """themeChanged 直落回调：按当前 hover/pressed 状态选色后直接落位，不经过动画。"""
        if not self.isEnabled():
            color = self._disabledBackgroundColor()
        elif self.isPressed:
            color = self._pressedBackgroundColor()
        elif self.isHover:
            color = self._hoverBackgroundColor()
        else:
            color = self._normalBackgroundColor()
        # 把生命周期状态和业务方法调用放在一起做，处理完的结果直接给后面用
        self.backgroundColorAni.stop()
        self.setBackgroundColor(color)

    def add_stretch_hint(self):
        """文本列允许换行拉宽。"""
        pass


def make_switch(checked, on_change, text=True):
    """Watt 式开关：左侧带「开/关」文字的 SwitchButton。中文状态文本由 core/switch_cn_patch 全局 patch 维护，此处不再手动 setText 同步。"""
    # 先把界面控件准备好，再接着处理控件状态，几步连着做完
    sw = SwitchButton()
    sw.setChecked(checked)
    sw.checkedChanged.connect(on_change)
    return sw


def make_combo(items, index, on_change, width=170):
    """下拉选择：items=[(文本, data)]，on_change(data)。先 setCurrentIndex 再 connect：初始化回显不误触发 on_change。"""
    cb = ComboBox()
    for label, data in items:
        cb.addItem(label, userData=data)
    if index >= 0:
        cb.setCurrentIndex(index)
    # 把信号回调和布局和间距放在一起做，处理完的结果直接给后面用
    cb.currentIndexChanged.connect(
        lambda _i, c=cb: on_change(c.currentData()))
    cb.setFixedWidth(width)
    return cb


def make_spinbox(value, lo, hi, suffix="", on_change=None, width=110):
    """内联数字调节：先 setValue 再 connect，回显不误触发。"""
    # 连续完成中间变量计算以及控件状态，每一步都在为下一句做铺垫
    sb = FittedSpinBox(sample=f"{hi}{suffix}")
    sb.setRange(lo, hi)
    if suffix:
        sb.setSuffix(suffix)
    sb.setValue(value)
    # width 为设计稿定宽下限；实际取「字体算出的够宽值」与它的较大者，否则大字号下数字会被右侧自绘按钮压住
    sb.refit(min_width=width)
    if on_change is not None:
        sb.valueChanged.connect(on_change)
    return sb


def make_button(text, on_click, icon=None, width=None, primary=False):
    """普通/主按钮。"""
    btn = ToolButton(icon) if (icon is not None and not text) else (
        PushButton(icon, text) if icon is not None else PushButton(text))
    if primary:
        from qfluentwidgets import PrimaryPushButton
        new_btn = PrimaryPushButton(icon, text) if icon else PrimaryPushButton(text)
        # 复用外部传入的连接逻辑
        btn = new_btn
    if width:
        btn.setFixedWidth(width)
    btn.clicked.connect(lambda _=False: on_click())
    return btn


class SettingGroup(QWidget):
    """一组设置：组标题 + 逐项独立卡片。"""

    def __init__(self, title, parent=None):
        # 先把业务方法调用准备好，再接着处理布局和间距，几步连着做完
        super().__init__(parent)
        self.setObjectName("settingGroup")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(2, 0, 0, 0)
        outer.setSpacing(8)
        if title:
            # 把界面控件和样式外观放在一起做，处理完的结果直接给后面用
            t = CaptionLabel(title, self)
            t.setStyleSheet("font-weight: 600; padding: 2px 4px;")
            # 组标题与卡片副标题同款次级灰双槽；color 必须留在 setTextColor 双槽，styleSheet 内联 color 会覆盖 custom 槽
            t.setTextColor(QColor(0, 0, 0, 200), QColor(255, 255, 255, 200))
            outer.addWidget(t, 0, Qt.AlignLeft)
            outer.addSpacing(2)

        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._body = outer
        self._rows = []

    def addRow(self, row: SettingRow):
        """追加一张设置卡片。"""
        # 连续完成布局和间距以及业务方法调用，每一步都在为下一句做铺垫
        self._body.addWidget(row)
        self._rows.append(row)
        return row

    def addWidget(self, w):
        """嵌入整卡组件。"""
        self._body.addWidget(w)
        return w


def make_line_edit(value="", on_change=None, placeholder="", width=220,
                   password=False):
    """内联文本/密码输入。editingFinished 才触发 on_change(完整文本)，输入过程不写盘；密码用 PasswordLineEdit + 圆点遮蔽，回显明文，落盘由调用方走门面自动 DPAPI。"""
    # 先把中间变量计算准备好，再接着处理显示文案，几步连着做完
    edit = PasswordLineEdit() if password else LineEdit()
    edit.setText(value)
    if placeholder:
        edit.setPlaceholderText(placeholder)
    if password:
        edit.setEchoMode(LineEdit.EchoMode.Password)
    if width:
        edit.setFixedWidth(width)
    if on_change is not None:
        edit.editingFinished.connect(lambda: on_change(edit.text()))
    return edit


def make_path_row(key, title, value, mode, win, desc=""):
    """路径配置卡片行：LineEdit + 浏览按钮，编辑即存。编辑结束或浏览选定后经 win._save_settings 落盘并刷新主窗口路径缓存；mode="dir" 选目录，"file" 选文件，浏览起始目录取当前值。"""
    from PySide6.QtWidgets import QFileDialog

    # 先把显示文案准备好，再接着处理界面控件，几步连着做完
    edit = LineEdit()
    edit.setText(value)
    edit.setPlaceholderText(f"请选择{title}…")
    edit.setFixedWidth(260)

    def _persist():
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        win._save_settings({key: edit.text().strip()})
        win._load_paths()

    edit.editingFinished.connect(_persist)

    def _browse():
        start = edit.text().strip()
        if mode == "dir":
            path = QFileDialog.getExistingDirectory(edit, "选择目录", start)
        else:
            path, _f = QFileDialog.getOpenFileName(edit, "选择文件", start)
        if path:
            # 这一段连着处理显示文案和业务方法调用，前后顺序接起来看更清楚
            edit.setText(path)
            _persist()

    # 这一段连着处理界面控件和布局和间距，前后顺序接起来看更清楚
    btn = ToolButton(FluentIcon.FOLDER)
    btn.setFixedSize(32, 32)
    btn.setToolTip("浏览…")
    btn.clicked.connect(lambda: _browse())
    return SettingRow(FluentIcon.FOLDER, title, desc, [edit, btn])
