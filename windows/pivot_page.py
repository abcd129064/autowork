# -*- coding: utf-8 -*-
"""Pivot 二级导航容器：不用嵌套 FluentWindow 的原因很简单：嵌套会多渲染出一个标题栏，白白吃掉可用宽度。"""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QStackedWidget,
                               QHBoxLayout, QScrollArea, QFrame,
                               QSizePolicy)
from qfluentwidgets import (Pivot, TitleLabel, CaptionLabel, BodyLabel,
                            CardWidget, PushButton, setCustomStyleSheet,
                            ToolButton, FluentIcon)

from core.theme_qss import set_transparent_bg
from core.nav_transition import PageStackTransition


class _PivotScrollArea(QScrollArea):
    """切换条的横向滚动承载层：Pivot 保持内容原宽，窄窗口可左右滑动而不裁标签。"""

    def __init__(self, pivot, parent=None):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().__init__(parent)
        self._pivot = pivot
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:horizontal { height: 4px; background: transparent;"
            " margin: 0px; }"
            "QScrollBar::handle:horizontal { background: rgba(128,128,128,120);"
            " border-radius: 2px; min-width: 24px; }"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {"
            " width: 0px; }")
        set_transparent_bg(self.viewport())
        self.setWidget(pivot)
        self.setFixedHeight(30)

    def wheelEvent(self, event):
        """鼠标悬停切换条滚轮即左右滑动；未溢出时放行默认事件不拦截页面滚动。"""
        hbar = self.horizontalScrollBar()
        if hbar.maximum() > 0:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            dy = event.angleDelta().y()
            dx = event.angleDelta().x()
            step = -dy if abs(dy) >= abs(dx) else dx
            if step:
                # 触控板 dx 小步连续、鼠标 dy 大步离散，分开换算手感才均匀
                move = int(step * 0.5) if abs(step) >= 12 else int(step)
                hbar.setValue(hbar.value() + move)
                event.accept()
                return
        super().wheelEvent(event)


class PivotPage(QWidget):
    """Pivot + QStackedWidget 二级导航容器。"""

    def __init__(self, parent=None):
        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        super().__init__(parent)
        self.setObjectName("pivotPage")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # 二级切换条由 _PivotScrollArea 承载：Pivot 自身仍按内容锁宽靠左不摊开，外层滚动容器吃满左侧剩余宽度，窗口窄时标签横向滚动而不是溢出被裁
        self.pivot = Pivot(self)
        self.stack = QStackedWidget(self)
        # 二级子页栈与一级导航共用 PageStackTransition 参数与快切合并策略，避免外层滑入而内层硬切两套节奏互相抢观感
        self._stack_transition = PageStackTransition(
            self.stack, panel_getter=self._transition_panel_key)
        self.pivot_row = QHBoxLayout()
        self.pivot_row.setContentsMargins(24, 10, 16, 0)
        # 只保留垂直顶对齐，让整行横向铺满；子类 VideoEnhanceHub 直接读 self.layout().itemAt(0).layout() 复用本行，布局槽位顺序不可变
        self.pivot_row.setAlignment(Qt.AlignTop)
        self._pivot_scroll = _PivotScrollArea(self.pivot, self)
        self.pivot_row.addWidget(self._pivot_scroll, 1, Qt.AlignTop)
        lay.addLayout(self.pivot_row)
        # 垂直 Ignored 让 stack 的子页最小高度不向 Hub 顶层 layout 上传；子页内容高度需求交给各页自己的滚动容器消化，主窗口高度约束因此恒定
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Ignored)
        lay.addWidget(self.stack, 1)
        self._pages = []
        self._page_meta = []  # (page, text, icon)，弹出面板窗口按它重建左侧导航

        # 弹出为独立窗口按钮
        self.btn_popout = ToolButton(FluentIcon.FIT_PAGE, self)
        self.btn_popout.setToolTip("弹出面板：在本窗口外独立打开此面板")
        self.btn_popout.setAccessibleName("弹出面板")
        self.btn_popout.clicked.connect(self._on_popout)
        self.btn_popout.setFixedSize(38, 32)

        # 基类不常驻提示文字：按钮 tooltip 已说明语义，文字会挤占切换条右端
        # 属性必须保留：worklog / 工具类子类会 setText 复用这颗 label，hub_popout.py 也会对它 setVisible，删掉会直接 AttributeError
        self.lbl_popout_hint = BodyLabel("", self)
        self.lbl_popout_hint.setObjectName("popoutHintLabel")
        self.lbl_popout_hint.setVisible(False)
        # 先放提示再放按钮；子类 WorkLogHub 把它们移进自建页头布局时 Qt 会自动从本行摘除并 reparent，切换行里不会残留空占位控件
        self.pivot_row.addWidget(self.lbl_popout_hint, 0, Qt.AlignVCenter)
        self.pivot_row.addWidget(self.btn_popout, 0, Qt.AlignVCenter)

    def _on_popout(self):
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        win = self.window()
        fn = getattr(win, "open_hub_popout", None)
        if fn is not None:
            fn(self)

    def showEvent(self, event):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().showEvent(event)
        self._sync_popout_hint()

    def hideEvent(self, event):
        # 切走整个模块时，后台子页无需继续移动。再次显示时 Pivot 会校准指示条。
        self._stack_transition.stop_and_reset()
        self.pivot.slideAni.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().resizeEvent(event)
        self._sync_popout_hint()

    def _sync_popout_hint(self):
        """有提示文字时才跟着按钮一起显示；按钮位置交给布局。"""
        self.lbl_popout_hint.setVisible(
            bool(self.lbl_popout_hint.text()) and self.btn_popout.isVisible())

    def _reposition_popout_btn(self):
        """兼容保留的钩子：按钮已纳入 pivot_row 布局，禁止再 move 覆盖标签。"""

    # 注册

    def addPage(self, page, text, icon=None):
        """注册子页面并生成 Pivot 项。"""
        if not page.objectName():
            raise ValueError(
                f"PivotPage.addPage: {type(page).__name__} 需要非空 objectName")
        # 先把布局和间距准备好，再接着处理中间变量计算，几步连着做完
        self.stack.addWidget(page)
        page._hub_container = self

        def _go(*_args, w=page):
            # itemClicked 会回传参数，得用 *_args 接住，不然会顶掉 w 导致切页报错
            self.switchTo(w)

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self.pivot.addItem(routeKey=page.objectName(), text=text,
                           onClick=_go, icon=icon)
        self._pages.append(page)
        self._page_meta.append((page, text, icon))
        if self.pivot.currentRouteKey() is None:
            # 首个子页由 Qt 自动选中，指示条直接落在对应标签下。
            self.pivot.setCurrentItem(page.objectName())
            self._snap_indicator()
        return page

    def _snap_indicator(self):
        # Fluent 的指示条有独立动画，页面直切时不让它继续追赶选中项。
        self.pivot.slideAni.stop()
        self.pivot.slideAni.setValue(self.pivot.currentIndicatorGeometry())
        self.pivot.update()

    def _transition_panel_key(self):
        """映射到 perf_animation_<panel> 覆盖键；无独立覆盖的 Hub 回退全局开关。"""
        name = self.objectName()
        if name in ("aftersaleHub", "aftersale"):
            return "aftersale"
        if name in ("ledgerHub", "video"):
            return "video"
        return None

    def switchTo(self, page):
        """容器内切换子页。"""
        if page is None:
            return
        idx = self.stack.indexOf(page)
        if idx < 0:
            # 未注册在本容器的页面不强行切栈
            return
        # 跨模块直达子页时会先选好隐藏的子页，滑入只交给外层栈。
        self.pivot.setCurrentItem(page.objectName())
        if self.stack.currentWidget() is page:
            return
        self._stack_transition.switch(
            idx, duration=None if self.stack.isVisible() else 0, invalid_raise=False)
        if not self._stack_transition.is_running():
            self._snap_indicator()

    def pages(self):
        return list(self._pages)

    def lock_pivot_width(self):
        """按内容锁定切换条宽度。"""
        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        self._shrink_items()
        self.pivot.setFixedWidth(max(self.pivot.sizeHint().width(),
                                     self.pivot.minimumSizeHint().width()))
        self.pivot.setFixedHeight(24)

    def _shrink_items(self):
        """把二级切换条缩成 13px 字、24px 高，看着紧凑。"""
        # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
        self.pivot.setItemFontSize(13)
        qss = "PivotItem { padding: 1px 12px; }"
        for item in self.pivot.items.values():
            # 先把业务方法调用准备好，再接着处理布局和间距，几步连着做完
            setCustomStyleSheet(item, qss, qss)
            item.setFixedHeight(24)

    # 关闭清理

    # 与 ManagementPanelWindow.closeEvent / AftersalePanelWindow.closeEvent 的清理口径一致：所有以 _worker 结尾的属性 + 收集 worker 列表
    _WORKER_ATTR_EXTRA = (
        "_migrate_worker", "_backfill_worker", "_backfill_save_worker",
        "_collect_workers",
    )

    def detach_workers(self):
        """请求停止所有子页后台线程。优先走页面自带的 detach_workers() 钩子；没有钩子的页面仍按 _worker 后缀属性 + _WORKER_ATTR_EXTRA 兜底扫描。"""
        for page in self._pages:
            hook = getattr(page, "detach_workers", None)
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass
            for attr in dir(page):
                if attr.endswith("_worker"):
                    self._stop(getattr(page, attr, None))
            for attr in self._WORKER_ATTR_EXTRA:
                w = getattr(page, attr, None)
                if isinstance(w, list):
                    for item in list(w):
                        self._stop(item)
                else:
                    self._stop(w)

    @staticmethod
    def _stop(worker):
        # 扫描 *_worker 时可能命中同名函数/回调列表项；非 QThread 对象直接跳过，否则首个 AttributeError 会中断整个 Hub 剩余页的 worker 清理
        req = getattr(worker, "requestInterruption", None)
        if not callable(req):
            return
        try:
            req()
        except (RuntimeError, TypeError):
            pass


class CardPage(QWidget):
    """卡片动作页：标题 + 说明 + 竖排动作按钮卡。callbacks: {key: callable} —— 按钮触发主窗口回调，业务逻辑全部留在主窗口，本类只负责排版。"""

    def __init__(self, title, desc, actions, parent=None, footer=None):
        """actions: [(key, icon, label, sub_text)]；footer: 额外挂到页尾的 widget。"""
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        super().__init__(parent)
        self.setObjectName("cardPage")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # 设置页卡片较多，整体套滚动
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # viewport 默认白底会盖住窗口底色，置透明以融入 Fluent 窗口背景
        scroll.viewport().setAutoFillBackground(False)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        outer.addWidget(scroll)
        body = QWidget(scroll)
        scroll.setWidget(body)
        # setWidget() 会重建视口，透明设置必须在其后补
        set_transparent_bg(scroll.viewport())

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        lay = QVBoxLayout(body)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(8)

        # 连续完成布局和间距以及业务方法调用，每一步都在为下一句做铺垫
        lay.addWidget(TitleLabel(title, self))
        d = CaptionLabel(desc, self)
        d.setWordWrap(True)
        lay.addWidget(d)
        lay.addSpacing(6)

        self._buttons = {}
        for key, icon, label, sub in actions:
            # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
            card = CardWidget(self)
            v = QVBoxLayout(card)
            v.setContentsMargins(16, 12, 16, 12)
            v.setSpacing(4)
            row = QHBoxLayout()
            row.setSpacing(8)
            btn = PushButton(icon, label, card)
            btn.setFixedWidth(150)
            btn.clicked.connect(lambda _=False, k=key: self._fire(k))
            cap = CaptionLabel(sub or "", card)
            cap.setWordWrap(True)
            row.addWidget(btn)
            row.addWidget(cap, 1)
            v.addLayout(row)
            lay.addWidget(card)
            self._buttons[key] = btn

        lay.addStretch(1)
        if footer is not None:
            lay.addWidget(footer)

        self._callbacks = {}

    def set_callbacks(self, callbacks):
        self._callbacks = dict(callbacks or {})

    def _fire(self, key):
        cb = self._callbacks.get(key)
        if cb is not None:
            try:
                cb()
            except Exception:
                pass
