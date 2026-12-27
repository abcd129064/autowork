# -*- coding: utf-8 -*-
"""页签 2 时间轴：按天 / 按成员两轴的只读回看。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel

from qfluentwidgets import BodyLabel, CaptionLabel, ComboBox, StrongBodyLabel

from core.design_tokens import (GRAY_DARK, GRAY_LIGHT, SPACE, TYPE_SCALE_PX,
                                FONT_WEIGHTS)
from core.utils import show_info_bar
from database import worklog_db
from windows.worklog.common import (AvatarDot, CardBox, ColorLabel, DateBox,
                                    FlowToolbar, TagPill, WorklogPage,
                                    category_color, color_hex, day_label,
                                    fmt_hours, iso, parse_iso, px_font,
                                    status_tag, tag_colors, text_color_tier,
                                    week_scope_zh, weekday_zh)
from windows.worklog.controller import WorklogController

# 稿 415 的下拉只有一处，anno 说是「按天/按成员两轴切换」，文案照抄稿面
_MODES = ("按天　全部成员", "按成员　全部成员")


class _EntryCard(CardBox):
    """稿 184-190 的条目卡：标题行+ meta 行。"""

    clicked = Signal(dict)

    def __init__(self, rec, show_date=False, parent=None):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(padding=(10, 14), gap=4, parent=parent)
        self._rec = rec
        self.dot_color = (color_hex("success")
                          if rec.get("status") == worklog_db.DONE_STATUS
                          else color_hex("accent"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(SPACE[2])                     # 稿 189 gap:8px
        title = StrongBodyLabel(rec.get("title") or "", self)
        title.setFont(px_font(13.5, FONT_WEIGHTS["semibold"]))
        title.setWordWrap(False)
        head.addWidget(title)
        name = rec.get("member_alias") or rec.get("member_name") or ""
        if name:
            # 这一段连着处理布局和间距和中间变量计算，前后顺序接起来看更清楚
            dot = AvatarDot(self)
            dot.set_member(name[:1], rec.get("member_id"))
            head.addWidget(dot)
            who = BodyLabel(name, self)
            who.setFont(px_font(12.5))
            head.addWidget(who)
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        head.addStretch(1)
        self.lay.addLayout(head)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(SPACE[3])                     # 稿 190 gap:12px
        if show_date:
            # 先把中间变量计算准备好，再接着处理布局和间距，几步连着做完
            d = parse_iso(rec.get("work_date"))
            meta.addWidget(_meta_label(
                "%s %s" % (day_label(d), weekday_zh(d)) if d.isValid()
                else rec.get("work_date") or ""))
        cat = rec.get("category") or ""
        if cat:
            meta.addWidget(ColorLabel("● " + cat,
                                      lambda c=cat: category_color(c)))
        if rec.get("project"):
            meta.addWidget(_meta_label("📁 " + rec.get("project")))
        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        meta.addWidget(_meta_label("⏱ %sh" % fmt_hours(rec.get("hours"))))
        meta.addWidget(_meta_label("进度 %d%%" % (rec.get("progress") or 0)))
        pill = TagPill(rec.get("status") or "", self)
        pill.set_tag(rec.get("status") or "", *status_tag(rec.get("status")))
        meta.addWidget(pill)
        meta.addStretch(1)
        self.lay.addLayout(meta)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._rec)
        super().mousePressEvent(ev)


class _TimelineBody(QWidget):
    """稿 181-188：左缩进 22 的条目容器，竖线与圆点在本层自绘。"""

    def __init__(self, parent=None):
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        super().__init__(parent)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(22, 0, 0, 0)      # 稿 181 padding-left:22
        self.lay.setSpacing(SPACE[2])                 # 稿 185 margin-bottom:8
        from qfluentwidgets import qconfig
        # 把这几个信号和对应的处理函数接上，触发时各自走自己的回调
        qconfig.themeChanged.connect(self.update)
        qconfig.themeColorChanged.connect(self.update)

    def paintEvent(self, _event):
        from qfluentwidgets import isDarkTheme
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        tokens = GRAY_DARK if isDarkTheme() else GRAY_LIGHT
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens["border"]))
        # 稿 182-183：left:6 width:2 上下各留 6
        painter.drawRoundedRect(QRectF(6, 6, 2, max(0, self.height() - 12)),
                                1.0, 1.0)
        for i in range(self.lay.count()):
            # 这几行连续准备后续要用的数据，中间变量都在这里算好
            item = self.lay.itemAt(i)
            card = item.widget() if item else None
            color = getattr(card, "dot_color", None)
            if not color:
                continue
            # 稿 186-187：top:16 的 8px 圆点 + 3px 描边，描边色即状态色
            cy = card.y() + 16
            painter.setBrush(QColor(tokens["surface"]))
            painter.setPen(QPen(QColor(color), 3.0))
            painter.drawEllipse(QRectF(1.5, cy - 5.5, 11, 11))
            painter.setPen(Qt.PenStyle.NoPen)


def _meta_label(text) -> BodyLabel:
    """meta 行的 12px 灰字。"""
    # 连续完成界面控件以及样式外观，每一步都在为下一句做铺垫
    lbl = BodyLabel(text)
    lbl.setFont(px_font(TYPE_SCALE_PX["sm"]))
    lbl.setTextColor(*text_color_tier(2))
    return lbl


class TimelinePage(WorklogPage):
    """时间轴页：只读回看，点条目经 Hub 转发到页签 1 定位。"""

    locate_requested = Signal(dict)

    def __init__(self, parent=None):
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__(parent)
        self._ctl = WorklogController(self)
        self._seq = 0
        self._rows = None
        self._loaded_once = False

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        self._build_toolbar()
        self._host = QWidget(self)
        self._host_lay = QVBoxLayout(self._host)
        self._host_lay.setContentsMargins(0, 0, 0, 0)
        self._host_lay.setSpacing(SPACE[2])           # 稿 176 .tl-day mb:6
        self.lay.addWidget(self._host, 1)

        # 先把业务方法调用准备好，再接着处理界面控件，几步连着做完
        self._lbl_state = BodyLabel("", self)
        self._lbl_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_state.setFont(px_font(TYPE_SCALE_PX["base"]))
        self._lbl_state.setTextColor(*text_color_tier(3))
        self._lbl_state.hide()
        self.lay.addWidget(self._lbl_state)

        # 把这几个信号和对应的处理函数接上，触发时各自走自己的回调
        self._ctl.rows_ready.connect(self._on_rows)
        self._ctl.load_failed.connect(self._on_load_failed)

    # 布局

    def _build_toolbar(self):
        """稿 414-419：轴向下拉 + 日期组，右端只读说明。"""
        # 先把布局和间距准备好，再接着处理中间变量计算，几步连着做完
        bar = FlowToolbar(self)
        self.cbo_mode = ComboBox(bar)
        self.cbo_mode.setMinimumWidth(150)
        self.cbo_mode.addItems(list(_MODES))
        self.cbo_mode.currentIndexChanged.connect(lambda _i: self._populate())
        bar.addWidget(self.cbo_mode)

        # 构造时把运行字段存到 self 上，整个对象生命周期都能用
        self.date_box = DateBox(bar, caption=week_scope_zh)
        self.date_box.dateChanged.connect(lambda _d: self.refresh())
        bar.addWidget(self.date_box)

        # 这一段连着处理业务方法调用和布局和间距，前后顺序接起来看更清楚
        bar.addRight()
        self._note = CaptionLabel(
            "时间轴为只读回看视图", bar)
        self._note.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self._note.setTextColor(*text_color_tier(3))
        bar.addWidget(self._note)
        self.lay.addWidget(bar)

    # 取数

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._loaded_once = True
            self.refresh()

    def detach_workers(self):
        self._ctl.stop_all()

    def refresh(self):
        # 这一段连着处理中间变量计算和数值累计，前后顺序接起来看更清楚
        self._seq += 1
        seq = self._seq
        self._rows = None
        self._set_state("加载中…")
        start, end = worklog_db.week_range(iso(self.date_box.date()))
        # 天序倒排，天内按成员排序号
        self._ctl.query_records(seq, date_from=start, date_to=end)

    def _on_rows(self, rows, seq):
        if seq != self._seq:
            return
        # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
        self._rows = rows or []
        self._populate()

    def _on_load_failed(self, msg, seq):
        if seq != self._seq:
            return
        # 把业务方法调用和日志和用户提示放在一起做，处理完的结果直接给后面用
        self._set_state("加载失败，请稍后重试")
        show_info_bar(msg, "error", title="时间轴加载失败", parent=self,
                      duration=4000)

    def _set_state(self, text):
        # 把显示文案和控件状态放在一起做，处理完的结果直接给后面用
        self._lbl_state.setText(text)
        self._lbl_state.setVisible(bool(text))

    # 组装

    def _populate(self):
        """按当前轴重建小节；旧卡片带信号，必须 deleteLater 解绑。"""
        while self._host_lay.count():
            item = self._host_lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        rows = self._rows
        if rows is None:
            return
        if not rows:
            self._set_state("本周还没有留痕记录")
            return
        self._set_state("")
        for key, recs in self._sections(rows):
            self._host_lay.addWidget(self._build_section(key, recs))
        self._host_lay.addStretch(1)

    def _sections(self, rows):
        """[(小节键, 记录列表)]：按天保倒序首现顺序，按成员按排序号。"""
        if self.cbo_mode.currentIndex() == 0:
            out = []
            index = {}
            for rec in rows:
                key = rec.get("work_date") or ""
                if key not in index:
                    # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
                    index[key] = len(out)
                    out.append((key, []))
                out[index[key]][1].append(rec)
            return out
        order, out = {}, []
        for rec in rows:
            key = int(rec.get("member_id") or 0)
            if key not in order:
                # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
                order[key] = (len(out), rec.get("member_sort") or 0, key)
                out.append((key, []))
            out[order[key][0]][1].append(rec)
        out.sort(key=lambda pair: order[pair[0]])
        return out

    def _build_section(self, key, recs):
        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        section = QWidget(self)
        lay = QVBoxLayout(section)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(SPACE[3])                      # 稿 177 head mb:10

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(SPACE[2])                     # 稿 177 gap:10
        by_member = self.cbo_mode.currentIndex() == 1
        if by_member:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            name = recs[0].get("member_alias") or recs[0].get("member_name")
            dot = AvatarDot(section)
            dot.set_member((name or "？")[:1], key)
            head.addWidget(dot)
            title_text, sub_text = name or "未命名成员", ""
        else:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            d = parse_iso(key)
            title_text = ("%s %s" % (day_label(d), weekday_zh(d))
                          if d.isValid() else str(key))
            sub_text = str(key)
        # 连续完成界面控件以及样式外观，每一步都在为下一句做铺垫
        title = QLabel(title_text, section)
        title.setFont(px_font(TYPE_SCALE_PX["md"],
                                     FONT_WEIGHTS["bold"]))
        head.addWidget(title)
        if sub_text:
            # 这一段连着处理界面控件和样式外观，前后顺序接起来看更清楚
            sub = CaptionLabel(sub_text, section)
            sub.setFont(px_font(TYPE_SCALE_PX["sm"]))
            sub.setTextColor(*text_color_tier(3))
            head.addWidget(sub)
        head.addStretch(1)
        for pill in self._sum_pills(recs, section):
            head.addWidget(pill)
        lay.addLayout(head)

        body = _TimelineBody(section)
        for rec in recs:
            # 先把中间变量计算准备好，再接着处理信号回调，几步连着做完
            card = _EntryCard(rec, show_date=by_member, parent=body)
            card.clicked.connect(self.locate_requested)
            body.lay.addWidget(card)
        lay.addWidget(body)
        return section

    def _sum_pills(self, recs, parent):
        """稿 424 日头右侧三枚：⏱ 工时 / 📋 项数 / ✅ 完成率。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        hours = sum(float(r.get("hours") or 0) for r in recs)
        done = sum(1 for r in recs
                   if r.get("status") == worklog_db.DONE_STATUS)
        rate = int(round(done * 100.0 / len(recs))) if recs else 0
        specs = (("⏱ %sh" % fmt_hours(hours), tag_colors("accent")),
                 ("📋 %d 项" % len(recs), tag_colors("info")),
                 ("✅ %d%%" % rate, tag_colors("success")))
        out = []
        for text, (fg, bg) in specs:
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            pill = TagPill(text, parent)
            pill.set_tag(text, fg, bg)
            out.append(pill)
        return out


__all__ = ["TimelinePage"]
