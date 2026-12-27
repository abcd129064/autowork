# -*- coding: utf-8 -*-
"""工作留痕 Hub —— 主窗口左侧导航「工作留痕」的五页签容器。"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout

from qfluentwidgets import TitleLabel, CaptionLabel

from core.design_tokens import TYPE_SCALE_PX
from windows.pivot_page import PivotPage
from windows.worklog.common import Hairline, text_color_tier


class WorkLogHub(PivotPage):
    """工作留痕面板：五页签 Pivot 容器。子页之间只经本类转发，不互相持引用：时间轴点条目 → 记录量化定位、成员/分类改动 → 全部页签重查。这样任一页签都能单独替换或弹出。"""

    def __init__(self, parent=None):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        super().__init__(parent)
        self.setObjectName("worklogHub")
        self._build_head()

        # 子页延迟导入：windows.* 会反向依赖主窗口服务，顶层导入直接成环
        from windows.worklog.records.page import RecordsPage
        from windows.worklog.timeline.page import TimelinePage
        from windows.worklog.mindmap.page import MindmapPage
        from windows.worklog.stats.page import StatsPage
        from windows.worklog.members.page import MembersPage

        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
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

        # 子页互联：时间轴点条目落页签 1 定位；成员与分类改动后广播给各页签重拉候选。都经本类转发，子页之间不互相持引用
        self.timeline_page.locate_requested.connect(self._on_locate)
        self.members_page.changed.connect(self._on_options_changed)

        # 注册顺序即页签顺序；lock_pivot_width 固定切换条宽度，否则各页签字数不同会让 Pivot 在切换时左右抖动
        self.addPage(self.records_page, "记录量化")
        self.addPage(self.timeline_page, "时间轴")
        self.addPage(self.mindmap_page, "思维导图")
        self.addPage(self.stats_page, "统计汇总")
        self.addPage(self.members_page, "成员与分类")
        self.lock_pivot_width()

    # 页头稿 292-297

    def _build_head(self):
        """标题 24px/700 + 副标题 13px(--text3) + 右端弹出按钮 + Pivot 下划线。"""
        lay = self.layout()

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        head = QWidget(self)
        row = QHBoxLayout(head)
        row.setContentsMargins(28, 22, 28, 6)   # 稿 73 padding: 22px 28px 6px
        row.setSpacing(12)

        # 把布局和间距和业务方法调用放在一起做，处理完的结果直接给后面用
        col = QVBoxLayout()
        col.setSpacing(4)                        # 列内间距按 4px 网格
        title = TitleLabel("工作留痕", head)
        tf = QFont(title.font())
        tf.setPixelSize(TYPE_SCALE_PX["3xl"])    # 稿 74：24px
        tf.setWeight(QFont.Bold)                 # 稿 74：700
        title.setFont(tf)
        col.addWidget(title)

        # 这一段连着处理业务方法调用和界面控件，前后顺序接起来看更清楚
        sub = CaptionLabel("每日工作留痕与量化管理", head)
        sf = QFont(sub.font())
        sf.setPixelSize(TYPE_SCALE_PX["base"])   # 稿 75：13px
        sub.setFont(sf)
        sub.setTextColor(*text_color_tier(3))    # 稿 75：--text3
        col.addWidget(sub)

        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        row.addLayout(col)
        row.addStretch(1)                        # 稿 76 .popout{margin-left:auto}
        self.lbl_popout_hint.setText("弹出此窗口")
        row.addWidget(self.lbl_popout_hint, 0, Qt.AlignBottom)
        row.addWidget(self.btn_popout, 0, Qt.AlignBottom)

        lay.insertWidget(0, head)
        # 插完页头后布局是 [head, pivot_row, stack]，下划线要落在 Pivot 与页签体之间
        lay.insertWidget(2, Hairline(self))

    def _sync_popout_hint(self):
        """覆盖基类：按钮由页头布局定位，这里只让提示文本跟随按钮显隐。"""
        self.lbl_popout_hint.setVisible(self.btn_popout.isVisible())

    def _reposition_popout_btn(self):
        """覆盖基类的 move() 定位：本 Hub 的弹出按钮在页头布局里，手动挪会打架。"""

    # 子页互联

    def _on_locate(self, rec):
        """时间轴点条目：先切页签 1 再定位，顺序不能反。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.switchTo(self.records_page)
        self.records_page.locate_record(rec)

    def _on_options_changed(self):
        """成员/分类被页签 5 改动：各页签的下拉候选与配色都来自这两张表。"""
        for page in self.pages():
            hook = getattr(page, "on_options_changed", None)
            if hook:
                hook()
