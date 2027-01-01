# -*- coding: utf-8 -*-
"""工作留痕 Hub：主窗口左侧导航「工作留痕」下的六个页签容器。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from qfluentwidgets import TitleLabel, CaptionLabel

from core.design_tokens import TYPE_SCALE_PX
from windows.pivot_page import PivotPage
from windows.worklog.common import Hairline, text_color_tier


class WorkLogHub(PivotPage):
    """工作留痕容器：子页之间只经本类转发。时间轴点条目通知记录页定位，成员或分类改动后广播重拉候选与数据，任一页签写入记录后其余页签刷新。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("worklogHub")
        self._build_head()

        from windows.worklog.records.page import RecordsPage
        from windows.worklog.timeline.page import TimelinePage
        from windows.worklog.mindmap.page import MindmapPage
        from windows.worklog.stats.page import StatsPage
        from windows.worklog.members.page import MembersPage
        from windows.worklog.pomodoro.page import PomodoroPage

        self.records_page = RecordsPage(self)
        self.records_page.setObjectName("worklogRecordsPage")
        self.timeline_page = TimelinePage(self)
        self.timeline_page.setObjectName("worklogTimelinePage")
        self.mindmap_page = MindmapPage(self)
        self.mindmap_page.setObjectName("worklogMindmapPage")
        self.stats_page = StatsPage(self)
        self.stats_page.setObjectName("worklogStatsPage")
        self.members_page = MembersPage(self)
        self.members_page.setObjectName("worklogMembersPage")
        self.pomodoro_page = PomodoroPage(self)
        self.pomodoro_page.setObjectName("worklogPomodoroPage")

        self.timeline_page.locate_requested.connect(self._on_locate)
        self.members_page.changed.connect(self._on_options_changed)
        for page in (self.records_page, self.mindmap_page,
                     self.pomodoro_page):
            page.data_changed.connect(
                lambda _p=page: self._on_data_changed(_p))

        # 注册顺序即页签顺序；lock_pivot_width 锁切换条宽度，避免各页签字数不同导致切换时抖动
        self.addPage(self.records_page, "记录量化")
        self.addPage(self.timeline_page, "时间轴")
        self.addPage(self.mindmap_page, "思维导图")
        self.addPage(self.stats_page, "统计汇总")
        self.addPage(self.members_page, "成员与分类")
        self.addPage(self.pomodoro_page, "番茄钟")
        self.lock_pivot_width()

    def _build_head(self):
        """页头：标题 24px、副标题 13px、右端弹出按钮，下面接 Pivot 下划线。"""
        lay = self.layout()
        head = QWidget(self)
        row = QHBoxLayout(head)
        row.setContentsMargins(28, 22, 28, 6)
        row.setSpacing(12)

        col = QVBoxLayout()
        col.setSpacing(4)
        title = TitleLabel("工作留痕", head)
        tf = QFont(title.font())
        tf.setPixelSize(TYPE_SCALE_PX["3xl"])
        tf.setWeight(QFont.Bold)
        title.setFont(tf)
        col.addWidget(title)

        sub = CaptionLabel("每日工作留痕与量化管理", head)
        sf = QFont(sub.font())
        sf.setPixelSize(TYPE_SCALE_PX["base"])
        sub.setFont(sf)
        sub.setTextColor(*text_color_tier(3))
        col.addWidget(sub)

        row.addLayout(col)
        row.addStretch(1)
        self.lbl_popout_hint.setText("弹出此窗口")
        row.addWidget(self.lbl_popout_hint, 0, Qt.AlignBottom)
        row.addWidget(self.btn_popout, 0, Qt.AlignBottom)

        lay.insertWidget(0, head)
        # 页头插入后布局是 [head, pivot_row, stack]，下划线落在 Pivot 与页签体之间
        lay.insertWidget(2, Hairline(self))

    def _sync_popout_hint(self):
        self.lbl_popout_hint.setVisible(self.btn_popout.isVisible())

    def _reposition_popout_btn(self):
        """覆盖基类的 move() 定位：本 Hub 的弹出按钮在页头布局里，不再手动挪位。"""

    # 子页互联

    def _on_locate(self, rec):
        """时间轴点条目：先切到记录页再定位，顺序不能反。"""
        self.switchTo(self.records_page)
        self.records_page.locate_record(rec)

    def _on_options_changed(self):
        """成员、分类或周目标被页签 5 改动：通知各页签重拉候选和统计。"""
        for page in self.pages():
            hook = getattr(page, "on_options_changed", None)
            if callable(hook):
                hook()

    def _on_data_changed(self, source):
        """某个页签写入记录后，刷新其余已加载的页签，避免切过去看到旧数据。"""
        for page in self.pages():
            if page is source or not getattr(page, "_loaded_once", False):
                continue
            hook = (getattr(page, "on_data_changed", None)
                    or getattr(page, "refresh", None))
            if callable(hook):
                hook()
