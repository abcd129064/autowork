# -*- coding: utf-8 -*-
"""项目自研控件与共享组件目录：按职责分 7 组，全部用内存演示数据交互。"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QTableWidgetItem,
                              QAbstractItemView)

from qfluentwidgets import (FluentIcon, PushButton, LineEdit, BodyLabel,
                            StrongBodyLabel, CaptionLabel, TableWidget, CardWidget,
                            setCustomStyleSheet)

from core.design_tokens import SEMANTIC, UI_V2, ui_color
from core.theme_qss import current_accent_hex, set_transparent_bg
from core.utils import show_info_bar
from windows.component_gallery.cards import SIZE, SPACE, entry, make_secondary_label
from windows.record_widgets import RecordTable, metric_labels

_TABLE_CARD_W = 488
_TABLE_CARD_H = 292


def _win_of(w):
    return w.window() if w is not None else None


def _row(*widgets, spacing=8):
    box = QWidget()
    lay = QHBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    lay.addStretch(1)
    return box


def _vbox(*widgets, margins=(0, 0, 0, 0), spacing=8):
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return box


def _style_table(table, headers, rows, col_widths, visible_rows):
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(list(headers))
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            item = QTableWidgetItem(str(val))
            item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter
                                  | Qt.AlignmentFlag.AlignLeft)
            table.setItem(r, c, item)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(SIZE["table_row"])
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    # 表头和单元格沿同一条左基线排布，宽屏多出的空间留给最后一列。
    head = table.horizontalHeader()
    head.setDefaultAlignment(Qt.AlignVCenter | Qt.AlignLeft)
    head.setStretchLastSection(True)
    head.setFixedHeight(SIZE["table_head"])
    for i, width in enumerate(col_widths):
        table.setColumnWidth(i, width)

    def header_style(dark):
        return (
            "QHeaderView::section { background: transparent; border: none;"
            f" border-bottom: {UI_V2['line']['width']}px solid {ui_color('line', dark)};"
            f" padding: 0 {SPACE['md']}px; color: {ui_color('body', dark)}; }}")

    setCustomStyleSheet(table, header_style(False), header_style(True))
    table.setFixedHeight(head.height() + visible_rows * SIZE["table_row"] + 2 * table.frameWidth())
    return table


# 输入与设置卡
def _input_group():
    from core.spin_fit_patch import FittedSpinBox, FittedDoubleSpinBox
    from windows.aftersale.common import YesNoSegment
    from windows.worklog.common import DateBox

    def f_spin(par):
        s = FittedSpinBox(parent=par, sample="65535")
        s.setRange(1, 65535)
        s.setValue(19955)
        s.refit(min_width=136)
        return s

    def f_dspin(par):
        s = FittedDoubleSpinBox(parent=par, sample="24.0")
        s.setDecimals(1)
        s.setRange(0, 24)
        s.setSingleStep(0.5)
        s.setValue(8.5)
        s.refit(min_width=132)
        return s

    def yn(par):
        return YesNoSegment(default="否", parent=par)

    def yn_all(par):
        seg = YesNoSegment(default="", parent=par, include_all=True)
        seg.setFixedWidth(192)
        return seg

    def dbox(par):
        box = DateBox(parent=par, steps=True)
        box.weekday.setTextColor(ui_color("body"), ui_color("secondary", True))
        return box

    return {"key": "c_input", "title": "输入增强", "desc": "数值、日期与布尔判定的项目封装控件", "entries": [
        entry("FittedSpinBox", "按字体和样本值计算输入框宽度",
              f_spin, source="core.spin_fit_patch", width=SIZE["date"], show_desc=True),
        entry("FittedDoubleSpinBox", "按小数位数适配宽度，步长为 0.5",
              f_dspin, source="core.spin_fit_patch", width=SIZE["date"], show_desc=True),
        entry("YesNoSegment", "二选一判断，支持读写字符串",
              yn, source="windows.aftersale.common", width=SIZE["date"], show_desc=True),
        entry("YesNoSegment 筛选", "增加「全部」选项，适用于列表筛选",
              yn_all, source="windows.aftersale.common", width=SIZE["date"], show_desc=True),
        entry("DateBox", "显示日期与星期，支持按天切换",
              dbox, source="windows.worklog.common", width=SIZE["date"], show_desc=True),
    ]}


def _settings_group():
    from windows.setting_cards import (SettingRow, SettingGroup, SubRow,
                                           make_switch, make_combo, make_spinbox,
                                           make_line_edit)

    # SettingRow 依赖横向余量容纳标题与单行描述，给足宽卡并锁高 72px 防折行挤压
    def sw_row(par):
        st = {"on": True}
        r = SettingRow(FluentIcon.SPEED_HIGH, "自动刷新", "定时拉取最新数据",
                       make_switch(True, lambda v: st.update(on=bool(v))), parent=par)
        r.setFixedHeight(72)
        r._demo_state = st
        return r

    def combo_row(par):
        st = {}
        r = SettingRow(FluentIcon.LINK, "数据源", "切换查询接口来源",
                       make_combo([("自动选择", "auto"), ("kd 接口", "kd"), ("xqzg 接口", "xqzg")],
                                  0, lambda v: st.update(src=v), width=144), parent=par)
        r.setFixedHeight(72)
        r._demo_state = st
        return r

    def spin_row(par):
        st = {}
        r = SettingRow(FluentIcon.HISTORY, "刷新间隔", "自动查询等待秒数",
                       make_spinbox(30, 5, 300, " 秒", lambda v: st.update(sec=v), width=136),
                       parent=par)
        r.setFixedHeight(72)
        r._demo_state = st
        return r

    def edit_row(par):
        st = {}
        r = SettingRow(FluentIcon.PEOPLE, "默认署名", "新记录默认填入署名",
                       make_line_edit("运维一组", lambda t: st.update(name=t), "输入署名", 172),
                       parent=par)
        r.setFixedHeight(72)
        r._demo_state = st
        return r

    def group(par):
        g = SettingGroup("表格与交互", parent=par)
        r1 = SettingRow(FluentIcon.SPEED_HIGH, "表格平滑滚动", "滚轮平滑过渡",
                        make_switch(True, lambda _v: None), parent=g)
        r2 = SettingRow(FluentIcon.LIBRARY, "轻量委托", "加速表格文本绘制",
                        make_switch(True, lambda _v: None), parent=g)
        r1.setFixedHeight(72)
        r2.setFixedHeight(72)
        g.addRow(r1)
        g.addRow(r2)
        return g

    def sub_row(par):
        inner = SubRow("子项独立开关", make_switch(False, lambda _v: None), parent=None)
        wrap = CardWidget(par)
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.addWidget(inner)
        wrap.setFixedHeight(52)
        return wrap

    return {"key": "c_settings", "title": "设置卡片体系", "desc": "设置页卡片行和内联控件", "entries": [
        entry("SettingRow", "左边图标和文字、右边放开关的设置行",
              sw_row, source="windows.setting_cards", width=520, height=192, wide=True),
        entry("SettingRow 下拉", "下拉设置行，右侧内嵌下拉框，回调返回选项数据",
              combo_row, source="windows.setting_cards", width=520, height=192, wide=True, show_desc=True),
        entry("SettingRow 数字", "数字设置行，右侧内嵌自适应宽度的数值微调框",
              spin_row, source="windows.setting_cards", width=520, height=192, wide=True, show_desc=True),
        entry("SettingRow 输入", "右边带输入框的设置行，敲完字焦点移走后回调，不会敲一下写一次盘",
              edit_row, source="windows.setting_cards", width=520, height=192, wide=True, show_desc=True),
        entry("SettingGroup", "设置分组容器，由组标题与纵向排列的 SettingRow 组成",
              group, source="windows.setting_cards", width=520, height=308, wide=True, show_desc=True),
        entry("SubRow", "轻量子项行，无独立卡片背景，用于折叠卡片内部",
              sub_row, source="windows.setting_cards", width=520, height=176, wide=True, show_desc=True),
    ]}


def _tag_group():
    from windows.worklog.common import (TagPill, AvatarDot, ColorLabel,
                                        Hairline, tag_colors)

    def pills(par):
        out = []
        for text, key in (("已完成", "success"), ("进行中", "info"), ("异常", "danger")):
            p = TagPill(text)
            fg, bg = tag_colors(key)
            p.set_tag(text, fg, bg)
            out.append(p)
        return _row(*out, spacing=6)

    def avatars(par):
        dots = []
        for ch, mid in (("沈", 0), ("李", 2), ("王", 4), ("陈", 5)):
            d = AvatarDot()
            d.set_member(ch, mid)
            dots.append(d)
        return _row(*dots, spacing=10)

    def color_labels(par):
        l1 = ColorLabel("当前主题强调色文本", lambda: current_accent_hex(), px=13)
        l2 = ColorLabel("语义色成功态文本", lambda: SEMANTIC["success"], px=13)
        v = _vbox(l1, l2, spacing=6)
        set_transparent_bg(v)
        return v

    def hairline_demo(par):
        w = _vbox(StrongBodyLabel("区块标题", par),
                  Hairline(),
                  CaptionLabel("上方 1px 分隔线颜色跟随主题 border 令牌", par),
                  margins=(4, 8, 4, 8), spacing=10)
        w.setFixedWidth(240)
        return w

    return {"key": "c_tag", "title": "状态标签与分隔", "desc": "工作留痕和售后面板使用的胶囊标签、小头像和分隔线", "entries": [
        entry("TagPill", "软底色配小圆点的状态胶囊，成功、进行中、报错",
              pills, source="windows.worklog.common", width=300),
        entry("AvatarDot", "二十像素的小圆头像，写姓氏首字，颜色按成员编号固定分",
              avatars, source="windows.worklog.common", width=240, show_desc=True),
        entry("ColorLabel", "按取色回调着色的标签，主题或强调色变化时自动重刷",
              color_labels, source="windows.worklog.common", width=272, height=176, show_desc=True),
        entry("Hairline", "1px 分隔线，颜色取自当前主题的 border 令牌",
              hairline_demo, source="windows.worklog.common", width=276, height=172, show_desc=True),
    ]}


def _metric_group():
    from windows.worklog.common import (IconBlock, RateRing, SummaryCard, CardBox)

    def iblock(par):
        return IconBlock(FluentIcon.PALETTE, lambda: current_accent_hex(), parent=par)

    def ring(par):
        r = RateRing(size=56, color_key="success", parent=par)
        r.setValue(78)
        return r

    def summary(par):
        lead = IconBlock(FluentIcon.HISTORY, SEMANTIC["info"], size=38)
        c = SummaryCard("本周完成工时", lead=lead, parent=par)
        c.setValue("21.5", "h")
        c.setFixedWidth(236)
        return c

    def metric(par):
        card = CardWidget(par)
        _, number, detail = metric_labels(card, "全部桌台", detail=True)
        number.setText("186")
        detail.setText("62 家球房")
        card.setFixedWidth(SIZE["resolver"])
        return card

    def cardbox(par):
        c = CardBox(parent=par)
        c.lay.addWidget(StrongBodyLabel("CardBox 卡片外壳", c))
        c.lay.addWidget(make_secondary_label("GRAY 令牌底加 1px 边框，R8 圆角", c))
        c.setFixedWidth(236)
        return c

    return {"key": "c_metric", "title": "指标与展示", "desc": "汇总卡片、图标块、完成率环与自绘卡片外壳", "entries": [
        entry("IconBlock", "软底圆角图标块，图标与半透明底色随主题色联动",
              iblock, source="windows.worklog.common", width=200, height=176, show_desc=True),
        entry("RateRing", "一圈进度环中间写百分比，一般摆放在汇总卡片左边",
              ring, source="windows.worklog.common", width=200, height=196),
        entry("SummaryCard", "量化汇总卡片，由图标块、标题与数值单位组成",
              summary, source="windows.worklog.common", width=276, height=164),
        entry("metric_labels", "跑视频和收款共用的无图标概览卡布局，可附一行分项",
              metric, source="windows.record_widgets", width=SIZE["field_wide"],
              height=SIZE["overview_card"] + UI_V2["space"]["3xl"], show_desc=True),
        entry("CardBox", "不用 QSS 自己画出来的卡片底，主题重刷不会被盖掉",
              cardbox, source="windows.worklog.common", width=276, height=164, show_desc=True),
    ]}


# 表格、委托与骨架
def _record_table_card(par):
    table = RecordTable(par)
    table.set_columns([("club", "球房", SIZE["field_mid"]), ("no", "桌号", SIZE["button_min_w"]),
                       ("state", "支付状态", SIZE["field_narrow"])])
    rows = [("星辰台球", "01-02", "已付"), ("星辰台球", "01-03", "未付"), ("银河球社", "02-01", "待核对")]
    table.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for col, value in enumerate(values):
            table.setItem(row, col, QTableWidgetItem(value))
    return table


def _lean_table_card(par):
    from core.lean_table_delegate import LeanTableDelegate
    t = TableWidget(par)
    _style_table(t, ("桌号", "问题", "状态", "负责人"), [
        ("9-8", "母球走位偏移", "已解决", "沈工"),
        ("12-3", "摄像头掉线重连", "跟进中", "李工"),
        ("290-00", "计分牌偶发不同步", "已解决", "王工"),
        ("3-6", "开局识别延迟", "待确认", "陈工"),
        ("5-2", "灯光反光误判", "已解决", "沈工"),
    ], col_widths=(76, 156, 80, 80), visible_rows=5)
    t.setItemDelegate(LeanTableDelegate(t))
    t.selectRow(0)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    return t


def _ops_links_card(par):
    from core.ops_link_delegate import install_ops_links, LINKS_ROLE
    box = QWidget(par)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    t = TableWidget(box)
    _style_table(t, ("桌号", "球房", "状态", "操作"), [
        ("9-8", "星海台球", "在线", ""),
        ("12-3", "壹号桌球", "离线", ""),
        ("290-00", "星辰俱乐部", "在线", ""),
        ("3-6", "黑八台球馆", "在线", ""),
    ], col_widths=(76, 120, 70, 180), visible_rows=4)
    for r in range(t.rowCount()):
        it = t.item(r, 3)
        it.setData(LINKS_ROLE, [("详情", "primary", "view"),
                                ("编辑", "ghost", "edit"),
                                ("删除", "danger", "del")])
    status = make_secondary_label("", box)
    status.setContentsMargins(SPACE["md"], 0, 0, 0)

    def _on_link(row, col, key):
        names = {"view": "详情", "edit": "编辑", "del": "删除"}
        label = names.get(key, str(key))
        status.setText(f"已触发第 {row + 1} 行「{label}」（key={key}）")
        show_info_bar(f"第 {row + 1} 行：{label}", "info",
                      parent=_win_of(box), duration=1500)

    install_ops_links(t, handler=_on_link)
    t._on_link = _on_link
    box._demo_table = t
    box._demo_status = status
    lay.addWidget(t)
    lay.addWidget(status)
    return box


def _skeleton_card(par):
    from windows.table_skeleton import TableSkeleton
    box = QWidget(par)
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(6)
    t = TableWidget(box)
    _style_table(t, ("日期", "球房", "桌号", "状态"), [], col_widths=(108, 140, 76, 100), visible_rows=4)
    sk = TableSkeleton(t, delay_ms=120)

    bar = QHBoxLayout()
    bar.setContentsMargins(0, 0, 0, 0)
    bar.setSpacing(10)
    btn = PushButton("模拟查询", box)
    st_lbl = make_secondary_label("暂无数据", box)
    bar.addWidget(btn)
    bar.addWidget(st_lbl, 1)
    lay.addWidget(t, 1)
    lay.addLayout(bar)

    timer = QTimer(box)
    timer.setSingleShot(True)
    timer.setInterval(1400)

    def _finish_query():
        sk.end()
        rows = [("2026-12-28", "星海台球", "9-8", "在线"),
                ("2026-12-28", "壹号桌球", "12-3", "离线"),
                ("2026-12-28", "星辰俱乐部", "5-2", "在线")]
        t.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, v in enumerate(row):
                t.setItem(r, c, QTableWidgetItem(v))
        st_lbl.setText("查询完成")

    def _start_query():
        timer.stop()
        t.setRowCount(0)
        sk.begin()
        st_lbl.setText("正在查询…")
        timer.start()

    timer.timeout.connect(_finish_query)
    btn.clicked.connect(_start_query)
    box._demo_skeleton = sk
    box._demo_table = t
    box._demo_timer = timer
    box._start_query = _start_query
    return box


def _readonly_select_card(par):
    from windows.management.common import _ReadOnlySelectDelegate
    t = TableWidget(par)
    rows = [
        ("14:02:11", "ERROR", "Traceback (most recent call last): File app.py line 88"),
        ("14:02:12", "WARN", "frpc xtcp 隧道握手超时，30 秒后自动重试连接"),
        ("14:02:15", "INFO", "球桌 9-8 画面恢复，重新开始计分同步"),
    ]
    _style_table(t, ("时间", "级别", "日志内容"), rows, col_widths=(92, 84, 250), visible_rows=4)
    t.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked)
    for r in range(t.rowCount()):
        for c in range(t.columnCount()):
            t.item(r, c).setFlags(t.item(r, c).flags() | Qt.ItemFlag.ItemIsEditable)
    t.setItemDelegate(_ReadOnlySelectDelegate(t))
    wrap = _vbox(t, make_secondary_label("只读模式", par), spacing=4)
    wrap._demo_table = t
    return wrap


def _table_group():
    return {"key": "c_table", "title": "表格与委托", "desc": "轻量委托、操作列链接、骨架屏与只读选择方案", "entries": [
        entry("RecordTable", "只读记录表，支持整行复制和按字段保留手动列宽",
              _record_table_card, source="windows.record_widgets",
              width=_TABLE_CARD_W, height=_TABLE_CARD_H, wide=True, show_desc=True),
        entry("LeanTableDelegate", "轻量表格绘制委托，缓存文字渲染位图以提升绘制效率",
              _lean_table_card, source="core.lean_table_delegate",
              width=_TABLE_CARD_W, height=_TABLE_CARD_H, wide=True, show_desc=True),
        entry("install_ops_links", "操作列文字链接委托，单元格内自绘多段链接，替代行内按钮",
              _ops_links_card, source="core.ops_link_delegate",
              width=_TABLE_CARD_W, height=_TABLE_CARD_H, wide=True, show_desc=True),
        entry("TableSkeleton", "查询骨架屏覆盖层，延迟显示避免闪烁，纯自绘无控件开销",
              _skeleton_card, source="windows.table_skeleton",
              width=_TABLE_CARD_W, height=_TABLE_CARD_H, wide=True, show_desc=True),
        entry("_ReadOnlySelectDelegate", "只读选择委托，双击弹出只读编辑器，支持复制不修改数据",
              _readonly_select_card, source="windows.management.common",
              width=_TABLE_CARD_W, height=_TABLE_CARD_H, wide=True, show_desc=True),
    ]}


def _feedback_group():
    from windows.aftersale.records.task_feedback import TaskFeedback

    def task_demo(par):
        tf = TaskFeedback(par)
        tf.setFixedWidth(264)
        tf.finish("就绪：点击按钮模拟异步导出", "neutral")
        box = _vbox(tf, spacing=10)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        b_run = PushButton("模拟进度", box)
        b_cancel = PushButton("模拟取消", box)
        row.addWidget(b_run)
        row.addWidget(b_cancel)
        row.addStretch(1)
        box.layout().addLayout(row)

        timer = QTimer(box)
        timer.setInterval(140)
        state = {"pct": 0}

        def _tick():
            state["pct"] += 10
            tf.update_progress(state["pct"], 100)
            if state["pct"] >= 100:
                timer.stop()
                tf.finish("导出完成，共 128 条记录", "success")

        def _start():
            timer.stop()
            state["pct"] = 0
            tf.begin("正在导出记录")
            timer.start()

        def _cancel():
            timer.stop()
            tf.begin("正在统计报表")
            tf.update_progress(35, 100)
            tf.mark_cancelling()
            tf.finish("已取消本次任务", "warning")

        timer.timeout.connect(_tick)
        b_run.clicked.connect(_start)
        b_cancel.clicked.connect(_cancel)
        box._demo_feedback = tf
        return box

    def info_bar_demo(par):
        w1 = PushButton("成功", par)
        w2 = PushButton("警告", par)
        w3 = PushButton("带动作", par)
        for b in (w1, w2, w3):
            b.setFixedWidth(64)
        w1.clicked.connect(lambda: show_info_bar("记录已保存到本地缓存", "success", parent=_win_of(par)))
        w2.clicked.connect(lambda: show_info_bar("MySQL 暂不可达，已切换本地库", "warning", parent=_win_of(par)))
        w3.clicked.connect(lambda: show_info_bar(
            "已标记 3 条记录为已解决", "success", parent=_win_of(par), duration=5000,
            action=("撤销", lambda: show_info_bar("已撤销批量标记", "info", parent=_win_of(par)))))
        return _row(w1, w2, w3, spacing=6)

    return {"key": "c_feedback", "title": "异步反馈", "desc": "后台任务状态条与统一 InfoBar 通知封装", "entries": [
        entry("TaskFeedback", "异步任务状态条，展示任务名、确定进度、取消入口与结果",
              task_demo, source="windows.aftersale.records.task_feedback",
              width=340, height=196, wide=True),
        entry("show_info_bar", "统一 InfoBar 封装，固定右下角展示，支持同键更新与动作按钮",
              info_bar_demo, source="core.utils", width=272, height=168, show_desc=True),
    ]}


def _container_group():
    from core.flow_widgets import make_flow_toolbar
    from windows.pivot_page import PivotPage

    def flow_toolbar(par):
        scroll, _body, lay = make_flow_toolbar(par, max_height=132)
        for text in ("刷新", "导出", "同步", "新增", "筛选", "列设置", "复制"):
            b = PushButton(text, scroll)
            b.setFixedHeight(32)
            lay.addWidget(b)
        ed = LineEdit(scroll)
        ed.setPlaceholderText("快速搜索")
        ed.setFixedSize(132, 32)
        lay.addWidget(ed)
        scroll.setFixedHeight(88)
        return scroll

    def mini_pivot(par):
        pp = PivotPage(parent=par)
        p1 = QWidget()
        p1.setObjectName("galleryMiniPageOne")
        l1 = QVBoxLayout(p1)
        l1.addWidget(BodyLabel("球桌概览工作区", p1))
        p2 = QWidget()
        p2.setObjectName("galleryMiniPageTwo")
        l2 = QVBoxLayout(p2)
        l2.addWidget(BodyLabel("设备状态工作区", p2))
        pp.addPage(p1, "概览", FluentIcon.HOME)
        pp.addPage(p2, "明细", FluentIcon.LIBRARY)
        pp.lock_pivot_width()
        pp.btn_popout.setVisible(False)
        pp.lbl_popout_hint.setVisible(False)
        pp._on_popout = lambda: None
        pp.setFixedSize(248, 148)
        return pp

    return {"key": "c_container", "title": "工具栏与容器", "desc": "流式工具栏与 Hub 二级导航容器", "entries": [
        entry("FlowToolbarScrollArea", "流式工具栏滚动容器，自动折行并锁定高度，避免挤压表格",
              flow_toolbar, source="core.flow_widgets", width=336, height=206, wide=True, show_desc=True),
        entry("PivotPage", "Hub 二级导航容器基类，由顶部 Pivot 与工作区栈组成",
              mini_pivot, source="windows.pivot_page", width=296, height=246, show_desc=True),
    ]}


def build_custom_groups():
    """返回项目自定义控件与共享组件的 7 个分组目录。"""
    return [
        _input_group(),
        _settings_group(),
        _tag_group(),
        _metric_group(),
        _table_group(),
        _feedback_group(),
        _container_group(),
    ]
