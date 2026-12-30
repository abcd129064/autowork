"""工作台的工具栏、可拖动分栏与日志面板共用画廊的视觉令牌。"""

from PySide6.QtCore import QDateTime, QEvent, QIODevice, QSaveFile, QSize, Qt, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QLabel, QSplitter, QVBoxLayout, QWidget
from qfluentwidgets import Action, CommandBar, FluentIcon, TransparentToolButton, setCustomStyleSheet
from qfluentwidgets.common.style_sheet import CustomStyleSheet, setStyleSheet

from core.design_tokens import UI_V2, ui_color, ui_qss
from .log_calendar import LogDateStepper, bind_log_calendar

_SPACE = UI_V2["space"]
_SIZE = UI_V2["size"]
_RADIUS = UI_V2["radius"]
_LINE = UI_V2["line"]["width"]
_CONTROL = _SIZE["control"]


def _surface_style(dark):
    # 前三栏沿用工作台底色，运行日志略亮，方便沿分栏从左向右核对内容。
    log_bg = ui_color("card" if dark else "page", dark)
    line = ui_color("line", dark)
    muted = ui_color("secondary" if dark else "body", dark)
    return f"""
        QWidget#log_status_bar {{ background: transparent; border: none; }}
        QWidget#workbenchLog, QWidget#center_panel {{ background: {log_bg}; }}
        QSplitter#splitter {{
            border-top: {_LINE}px solid {line};
            border-bottom: {_LINE}px solid {line};
        }}
        QSplitter::handle {{ background: {line}; }}
        QSplitter::handle:horizontal {{ width: {_LINE}px; }}
        QSplitter::handle:vertical {{ height: {_LINE}px; }}
        QSplitter::handle:hover {{ background: --ThemeColorPrimary; }}
        QLabel#workbenchHeading {{
            {ui_qss('title')} color: {ui_color('number', dark)};
        }}
        QLabel#list_empty_hint {{ color: {ui_color('secondary', dark)}; }}
        QLabel#label_2, QLabel#log_status_device, QLabel#log_status_count,
        QWidget#statusbar_widget QLabel {{
            {ui_qss('caption')} color: {muted};
        }}
    """


def style_play_button(button):
    """播放和取消启动复用同一个强调色，亮色下用更深的填充衬托白字。"""
    base = f"QPushButton#start {{ border-radius: {_RADIUS['control']}px; }}"
    light = (
        "QPushButton#start:enabled { background: --ThemeColorDark2; border-color: --ThemeColorDark2; }"
        "QPushButton#start:hover { background: --ThemeColorDark3; border-color: --ThemeColorDark3; }"
        "QPushButton#start:pressed { background: --ThemeColorDark2; }")
    setCustomStyleSheet(button, base + light, base)


def _navigation_style(dark):
    # 运维入口沿用原有按钮和信号，只把外观降为与同组入口一致的次级操作。
    return f"""
        QPushButton {{ background: transparent; border: none;
            color: {ui_color('title', dark)}; border-radius: {_RADIUS['control']}px; }}
        QPushButton:hover {{ background: {ui_color('hover', dark)}; }}
        QPushButton:pressed, QPushButton#p2p_btn:checked {{
            color: {ui_color('strong', dark)}; background: {ui_color('hover', dark)};
            border: {_LINE}px solid {ui_color('line', dark)};
        }}
    """


class _LogTools(CommandBar):
    """运行日志工具按第二行剩余宽度切换文字、图标和更多菜单。"""

    def __init__(self, host):
        super().__init__(host.ui.row2_right)
        self.host = host
        ui = host.ui
        self.view = ui.show_log

        # 菜单和工具栏共用动作，缩小时保留选区和按钮状态。
        self.latest = Action(FluentIcon.DOWN, "回到最新", self)
        self.copy_log = Action(FluentIcon.COPY, "复制日志", self)
        self.save_log = Action(FluentIcon.SAVE_AS, "保存日志", self)
        self.addActions([self.latest, self.copy_log, self.save_log])
        self.latest.triggered.connect(host._scroll_log_to_bottom)
        self.copy_log.triggered.connect(self._copy)
        self.save_log.triggered.connect(self._save)
        self.moreButton.setAccessibleName("运行日志操作")
        self.moreButton.setToolTip("运行日志操作")
        self.moreButton.setFixedSize(_CONTROL, _CONTROL)
        self.setFixedHeight(_CONTROL)

        # 只在滚动范围或位置变化时检查末行，避免每次追加都读取全文。
        scroll = self.view.verticalScrollBar()
        scroll.valueChanged.connect(self._sync_latest)
        scroll.rangeChanged.connect(self._sync_latest)
        self.view.copyAvailable.connect(self._selection_changed)
        self.view.textChanged.connect(self._sync_content)
        self._sync_latest()
        self._sync_content()

        # 程序名、字体和侧栏伸缩都能改变行内余量，等布局完成后统一量一次。
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit)
        ui.row2_container.installEventFilter(self)
        ui.row2_left.installEventFilter(self)
        self._fit_timer.start()

    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest, QEvent.Show):
            self._fit_timer.start()
        return super().eventFilter(obj, event)

    def _fit(self):
        # FlowLayout 的 sizeHint 只反映最宽的控件，单行宽度需要按实际项目累加。
        ui = self.host.ui
        flow = ui.row2_left.layout()
        used = sum(flow.itemAt(i).sizeHint().width() for i in range(flow.count()))
        used += (flow.count() - 1) * flow.horizontalSpacing()
        free = ui.row2_container.width() - used - ui.row2_hbox.spacing() - _SPACE["sm"]

        # 先给播放组留足宽度。三个图标也放不下时，由 Fluent 菜单接管全部操作。
        buttons = self.commandButtons
        padding = self.iconSize().width() + 2 * _SPACE["sm"] + _SPACE["xs"]
        widths = [b.fontMetrics().horizontalAdvance(b.text()) + padding for b in buttons]
        labelled = sum(widths) + (len(buttons) - 1) * self.spacing() <= free
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon if labelled else Qt.ToolButtonIconOnly)
        for button, width in zip(buttons, widths):
            button.setFixedSize(width if labelled else _CONTROL, _CONTROL)
            button.setAccessibleName(button.text())
        width = self.suitableWidth()
        self.setFixedWidth(width if width <= free else _CONTROL)

        # 从三行缩回两行时，滚动区可能只更新外框高度，旧视口会把按钮挤出下沿。
        scroll = ui.toolbar_scroll
        scroll.refreshHeight()
        viewport = scroll.viewport()
        if viewport.height() != scroll.contentsRect().height():
            viewport.resize(viewport.width(), scroll.contentsRect().height())

    def _sync_latest(self):
        self.latest.setEnabled(not self.host._is_log_at_bottom())

    def _sync_content(self):
        enabled = not self.view.document().isEmpty()
        self.copy_log.setEnabled(enabled)
        self.save_log.setEnabled(enabled)

    def _selection_changed(self, selected):
        self.copy_log.setText("复制选中" if selected else "复制日志")
        self._fit_timer.start()

    def _copy(self):
        # 保留用户选择的换行，复制时去掉日志规则附带的富文本格式。
        cursor = self.view.textCursor()
        text = cursor.selection().toPlainText() if cursor.hasSelection() else self.view.toPlainText()
        if text:
            QApplication.clipboard().setText(text)
            self.host._show_status_message("已复制选中内容" if cursor.hasSelection() else "已复制运行日志", 2000)

    def _save(self):
        # 先截取当前内容，文件选择期间新到的日志不会改变本次保存范围。
        data = self.view.toPlainText().encode("utf-8")
        name = QDateTime.currentDateTime().toString("yyyyMMdd_HHmmss")
        path, _ = QFileDialog.getSaveFileName(self.host, "保存运行日志", f"运行日志_{name}.txt", "文本文件 (*.txt)")
        if not path:
            return

        # 写入失败时保留原文件。
        file = QSaveFile(path)
        if not file.open(QIODevice.WriteOnly) or file.write(data) != len(data) or not file.commit():
            self.host._show_info_bar("运行日志保存失败：" + file.errorString(), "error")
            return
        self.host._show_status_message("已保存运行日志", 2000)


def _toolbar(host):
    # 第一行保留四个页面入口，第二行把播放操作紧跟在帧数后。
    ui = host.ui
    bind_log_calendar(host)
    ui.log_date_stepper = LogDateStepper(host)
    gap = _SPACE["xs"]
    pad = _SPACE["md"]
    layout = ui.toolbar_widget.layout()
    layout.setContentsMargins(pad, gap, pad, gap)
    layout.setSpacing(gap)
    # 大字号下两行都有可能折行，给每行各预留一次换行空间。
    ui.toolbar_scroll.setMaximumHeight(4 * (_CONTROL + gap) + gap)
    for left in (ui.row1_left, ui.row2_left):
        left.layout().setHorizontalSpacing(gap)
        left.layout().setVerticalSpacing(gap)
    for right in (ui.row1_right, ui.row2_right):
        right.layout().setSpacing(gap)

    actions = (ui.btn_write_table, ui.btn_aftersale, ui.table_panel_btn, ui.p2p_btn)
    # 原主按钮和选中的切换按钮会自动反转图标，透明底改用跟随主题的普通图标。
    ui.table_panel_btn.setIcon(FluentIcon.TILES.qicon())
    ui.p2p_btn.setIcon(FluentIcon.IOT.qicon())
    for button in actions:
        ui.row1_right.layout().addWidget(button)
        setCustomStyleSheet(button, _navigation_style(False), _navigation_style(True))

    ui.write_table.setIcon(FluentIcon.FOLDER)
    ui.open_daily.setIcon(FluentIcon.DOCUMENT)
    ui.label_2.setText("程序")
    ui.start.setFixedWidth(max(ui.start.width(), _SIZE["button_min_w"]))
    ui.pause_btn.setMinimumWidth(_SIZE["button_min_w"])
    ui.start_three_btn.setMinimumWidth(_SIZE["button_min_w"])

    # 长程序名挤占宽度时，帧设置和播放三键一起换行，保留相邻的点击位置。
    playback = QWidget(ui.row2_left)
    controls = QHBoxLayout(playback)
    controls.setContentsMargins(0, 0, 0, 0)
    controls.setSpacing(gap)
    for widget in (ui.input_frame_before, ui.input_frame_set, ui.input_frame_custom,
                   ui.input_frame, ui.start, ui.pause_btn, ui.start_three_btn):
        ui.horizontalLayout2.removeWidget(widget)
        controls.addWidget(widget)
    ui.horizontalLayout2.addWidget(playback)
    ui.log_tools = _LogTools(host)
    ui.row2_right_layout.addWidget(ui.log_tools)

    for button in (ui.flush, ui.date_prev, ui.date_next):
        button.setFixedSize(_CONTROL, _CONTROL)
        button.setIconSize(QSize(_SPACE["md"], _SPACE["md"]))
    ui.toolbar_scroll.refreshHeight()


def _header(title, parent, on_search=None):
    bar = QWidget(parent)
    layout = QHBoxLayout(bar)
    layout.setContentsMargins(_SPACE["md"], 0, _SPACE["2xs"], 0)
    layout.setSpacing(_SPACE["xs"])
    bar.setFixedHeight(_SIZE["table_row"])
    label = QLabel(title, bar)
    label.setObjectName("workbenchHeading")
    label.setMinimumHeight(UI_V2["type"]["title"]["line"])
    layout.addWidget(label, 1)

    # 搜索按钮和 Ctrl+F 共用开关，Esc 仍由主窗口统一处理。
    if on_search:
        button = TransparentToolButton(FluentIcon.SEARCH, bar)
        button.setFixedSize(_CONTROL, _CONTROL)
        button.setIconSize(QSize(_SPACE["md"], _SPACE["md"]))
        button.setAccessibleName("搜索" + title)
        button.setToolTip("搜索" + title + " (Ctrl+F)")
        button.clicked.connect(on_search)
        layout.addWidget(button)
    return bar


def _list_pane(host, container, view, search, title, min_width):
    def toggle_search():
        host._toggle_list_search(search)

    # 切换布局时复用列表与过滤输入框，只有外层容器需要重新对齐。
    if not container.findChild(QLabel, "workbenchHeading"):
        container.layout().insertWidget(0, _header(title, container, toggle_search))
        container.layout().insertWidget(1, search)
    container.setMinimumWidth(min_width)
    container.layout().setContentsMargins(_SPACE["2xs"], _SPACE["2xs"], _SPACE["2xs"], _SPACE["xs"])
    search.setPlaceholderText("搜索" + title)
    search.setFixedHeight(_CONTROL)
    view.setAccessibleName(title)


def _log_pane(ui):
    # 经典布局的日志框直接挂在分隔器上，新容器在原槽位接管尺寸和拖拽比例。
    parent = ui.show_log.parentWidget()
    if parent is getattr(ui, "workbench_log_pane", None):
        return
    if isinstance(parent, QSplitter):
        # replaceWidget 不接管 Python 引用，保留容器到下一次布局重建。
        pane = QWidget()
        pane.setObjectName("workbenchLog")
        ui.workbench_log_pane = pane
        box = QVBoxLayout(pane)
        parent.replaceWidget(parent.indexOf(ui.show_log), pane)
        box.addWidget(_header("运行日志", pane))
        box.addWidget(ui.show_log, 1)
        ui.show_log.show()
    else:
        pane = ui.center_panel
        box = pane.layout()
        bar = ui.log_status_bar
        bar.setFixedHeight(_SIZE["table_row"])
        bar.layout().setContentsMargins(0, 0, _SPACE["sm"], 0)
        if not bar.findChild(QLabel, "workbenchHeading"):
            bar.layout().insertWidget(0, _header("运行日志", bar), 1)
    box.setContentsMargins(_SPACE["2xs"], _SPACE["2xs"], _SPACE["2xs"], _SPACE["xs"])
    box.setSpacing(0)


def arrange_columns(host):
    """重建分栏后把同一套标题与间距应用到经典布局和面板布局。"""
    ui = host.ui
    # 远程抽屉与分栏共享同一行，隐藏时不占间距。
    row = ui.centralwidget.layout().itemAt(1).layout()
    if row is not None:
        row.setSpacing(_SPACE["sm"])
    # Qt 会扩大细分隔线的鼠标命中范围，拖动时不用对准单个像素。
    for splitter in [ui.splitter] + ui.splitter.findChildren(QSplitter):
        splitter.setHandleWidth(_LINE)
    for label in ui.splitter.findChildren(QLabel, "left_panel_header"):
        label.hide()
    _list_pane(host, ui.id_list_container, ui.id_list, ui.id_search,
               "设备", _SIZE["overview_card"] + _SPACE["md"])
    _list_pane(host, ui.video_list_container, ui.local_video_list, ui.video_search,
               "日志文件", _SIZE["field_mid"] + _SPACE["lg"])
    _list_pane(host, ui.log_list_container, ui.log_list, ui.log_filter, "日志内容", _SIZE["field_mid"])
    _log_pane(ui)


def _remote_panel(ui):
    panel = ui.p2p_panel
    panel.setBorderRadius(_RADIUS["card"])
    title = panel.findChild(QLabel, "p2p_panel_header")
    title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    title.setFixedHeight(_SIZE["chip"])
    pad = _SPACE["xs"]
    panel.layout().setContentsMargins(pad, pad, pad, pad)
    style = f"QLabel#p2p_panel_header {{ {ui_qss('title')} background: transparent; border: none; }}"
    setCustomStyleSheet(title, style, style)

    # 入口并排后，常规窗口能在抽屉底部同时看到三项操作。
    tools = QHBoxLayout()
    tools.setSpacing(_SPACE["2xs"])
    for button in (ui.p2p_sftp_btn, ui.p2p_ssh_terminal_btn, ui.p2p_rdp_btn):
        panel.layout().removeWidget(button)
        tools.addWidget(button, 1)
    panel.layout().addLayout(tools)

    # 远程抽屉的操作保留原有可用状态，主色只留给工具栏播放按钮。
    def secondary(dark):
        return f"""
            QPushButton:enabled {{
                color: {ui_color("strong", dark)}; background: {ui_color("control", dark)};
                border: {_LINE}px solid {ui_color("line", dark)};
                border-radius: {_RADIUS["control"]}px;
            }}
            QPushButton:enabled:hover {{ background: {ui_color("hover", dark)}; }}
        """

    for button in (ui.p2p_add_btn, ui.p2p_connect_btn):
        setCustomStyleSheet(button, secondary(False), secondary(True))


def setup(host):
    """主窗口装配完成后只初始化一次，样式随 Fluent 主题切换。"""
    ui = host.ui
    source = CustomStyleSheet(host.homeInterface).setCustomStyleSheet(
        _surface_style(False), _surface_style(True))
    setStyleSheet(host.homeInterface, source)

    # 时间和数据库连接状态跟随底部状态栏，保留两个标签原有的点击行为。
    footer = host._statusbar_widget.layout()
    for label in (ui.db_status_label, ui.time_label):
        label.setFixedHeight(_SIZE["chip"])
        footer.addWidget(label)
    _toolbar(host)
    _remote_panel(ui)

    # 列表保留 Fluent 的悬停和选中标识，日志文本框收掉默认输入框底线。
    for view in (ui.id_list, ui.local_video_list, ui.log_list):
        base = "QListWidget { background: transparent; border: none; }"
        setCustomStyleSheet(view, base + "QListWidget::item:selected { color: --ThemeColorDark2; }", base)
    log = ("QTextEdit#show_log, QTextEdit#show_log:hover, QTextEdit#show_log:focus "
           "{ background: transparent; border: none; }")
    setCustomStyleSheet(ui.show_log, log, log)
    ui.show_log.document().setDocumentMargin(_SPACE["xs"])
    arrange_columns(host)
