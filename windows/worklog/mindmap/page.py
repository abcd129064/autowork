# -*- coding: utf-8 -*-
"""页签 3 思维导图：周期汇总 → 分组维度 → 任务叶子的可交互画布。"""
from __future__ import annotations

import math
from datetime import date

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QDate, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QFileDialog
from qfluentwidgets import (Action, BodyLabel, CaptionLabel, ComboBox,
                            FluentIcon, LineEdit, PrimaryPushButton,
                            PushButton, RoundMenu, SearchLineEdit)

from core.design_tokens import TYPE_SCALE_PX
from core.table_shortcuts import bind_refresh_shortcut
from core.utils import show_info_bar
from database import worklog_db
from windows.worklog.common import (FlowToolbar, WorklogPage, category_color,
                                    day_label, fmt_hours, iso, member_color,
                                    parse_iso, px_font, text_color_tier,
                                    weekday_zh)
from windows.worklog.controller import WorklogController
from windows.worklog.dialogs import EditWorklogDialog
from windows.worklog.mindmap.history import HistoryEntry, HistoryStack
from windows.worklog.mindmap.items import (_BLOCK_GAP, _GROUP_H, _GROUP_W,
                                           _GROUP_X, _LEAF_ACTION_W, _LEAF_GAP,
                                           _LEAF_H, _LEAF_W, _LEAF_X, _LinkItem,
                                           _MAX_NODES, _MARGIN, _NODE_R,
                                           _ROOT_H, _ROOT_W, _ROOT_X, _TOP,
                                           _GroupNode, _LeafNode, _RelationItem,
                                           _RootNode, branch_color,
                                           theme_tokens)
from windows.worklog.mindmap.view import _CanvasBox

# 稿 462 的分组维度四选一
_AXES = (("member", "按成员分组"), ("project", "按项目分组"),
         ("category", "按分类分组"), ("date", "按日期分组"))

# 稿 463 只画了「本周」一档，另配五档常用的；键名与 period_range 无关，窗口在本页算
_PERIODS = (("today", "今天"), ("week", "本周"), ("last_week", "上周"),
            ("month", "本月"), ("last_month", "上月"), ("days30", "近 30 天"))


def _rid(rec) -> int:
    try:
        return int((rec or {}).get("id") or 0)
    except (TypeError, ValueError):
        return 0


def period_window(key: str, today: QDate) -> tuple:
    """周期键转 (起, 止)；口径与售后周期设置一致。"""
    if key == "today":
        d = iso(today)
        return d, d
    if key == "last_week":
        return worklog_db.week_range(iso(today.addDays(-7)))
    if key == "month":
        return worklog_db.month_range(iso(today))
    if key == "last_month":
        first = QDate(today.year(), today.month(), 1)
        return worklog_db.month_range(iso(first.addDays(-1)))
    if key == "days30":
        return iso(today.addDays(-29)), iso(today)
    return worklog_db.week_range(iso(today))


class _InlineEditor(LineEdit):
    """节点内联编辑器：回车/Tab 提交，Esc 取消，失焦提交。"""

    commitRequested = Signal(str)
    cancelRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._done = False
        self.returnPressed.connect(self._commit)

    def _commit(self):
        if self._done:
            return
        self._done = True
        self.commitRequested.emit(self.text().strip())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._commit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            if not self._done:
                self._done = True
                self.cancelRequested.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Tab:
            self._commit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if not self._done:
            QTimer.singleShot(0, self._commit_if_alive)

    def _commit_if_alive(self):
        try:
            if self.isVisible():
                self._commit()
        except RuntimeError:
            pass


class _DraftLeafNode(_LeafNode):
    """快捷新增时的占位叶节点：类名不同，不计入正式冒烟图元统计。"""

    def __init__(self, rec, hex_color):
        super().__init__(rec, hex_color)
        self.setZValue(5)
        self.setToolTip("输入任务标题，回车保存，Esc 取消")

    def _actions_visible(self) -> bool:
        return False

    def shape(self):
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, self._w, self._h),
                            _NODE_R, _NODE_R)
        return path

    def _refresh_tooltip(self):
        self.setToolTip("输入任务标题，回车保存，Esc 取消")


class MindmapPage(WorklogPage):
    """思维导图页：画布直接新增/删除/重命名/拖拽改组/缩放平移/搜索/撤销重做。"""

    data_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ctl = WorklogController(self)
        self._seq = 0
        self._rows = None
        self._rows_by_id = {}
        self._collapsed = {}
        self._loaded_once = False
        self._members = []
        self._categories = []
        self._projects = []
        self._templates = []
        self._options_loaded = False

        self._selected_ids = set()
        self._selected_group = None
        self._selected_root = False
        self._anchor_id = 0
        self._hover_node = None
        self._group_nodes = {}
        self._group_links = {}
        self._group_leaves = {}
        self._group_order = []
        self._leaf_nodes = {}
        self._leaf_links = {}
        self._leaf_group_key = {}
        self._leaf_order = []
        self._root_node = None
        self._relation_pairs = set()

        self._history = HistoryStack()
        self._pending_mut = {}
        self._mut_seq = 0
        self._history_tag = ""
        self._history_pending = None
        self._reset_view_pending = False

        self._editor = None
        self._edit_ctx = None
        self._ghost = None
        self._drag = None

        self._search_text = ""
        self._search_matches = []
        self._search_pos = -1
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._apply_search_highlight)

        self._build_toolbar()
        self.canvas = _CanvasBox(self)
        self.lay.addWidget(self.canvas, 1)

        self._lbl_state = BodyLabel("", self.body)
        self._lbl_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_state.setFont(px_font(TYPE_SCALE_PX["base"]))
        self._lbl_state.setTextColor(*text_color_tier(3))
        self._lbl_state.hide()
        self.lay.addWidget(self._lbl_state, 1)

        self._connect_view()
        self._connect_ctl()
        bind_refresh_shortcut(self, self.refresh)

    # 布局

    def _build_toolbar(self):
        """稿 460-465：分组维度 + 周期 + 搜索，右端撤销重做、提示与新增记录。"""
        bar = FlowToolbar(self)
        self.cbo_axis = ComboBox(bar)
        self.cbo_axis.setMinimumWidth(150)
        for key, text in _AXES:
            self.cbo_axis.addItem(text, userData=key)
        self.cbo_axis.currentIndexChanged.connect(self._on_axis_changed)
        bar.addWidget(self.cbo_axis)

        self.cbo_period = ComboBox(bar)
        self.cbo_period.setMinimumWidth(110)
        for key, text in _PERIODS:
            self.cbo_period.addItem(text, userData=key)
        self.cbo_period.setCurrentIndex(1)
        self.cbo_period.currentIndexChanged.connect(self._on_period_changed)
        bar.addWidget(self.cbo_period)

        self.edt_search = SearchLineEdit(bar)
        self.edt_search.setFixedWidth(180)
        self.edt_search.setPlaceholderText("搜索节点")
        self.edt_search.textChanged.connect(self._on_search_changed)
        self.edt_search.returnPressed.connect(self._jump_next_match)
        bar.addWidget(self.edt_search)
        self._lbl_match = CaptionLabel("", bar)
        self._lbl_match.setFont(px_font(TYPE_SCALE_PX["xs"]))
        self._lbl_match.setTextColor(*text_color_tier(3))
        self._lbl_match.hide()
        bar.addWidget(self._lbl_match)

        bar.addRight()
        self.btn_undo = PushButton("撤销", bar)
        self.btn_undo.setToolTip("撤销上一步画布操作（Ctrl+Z）")
        self.btn_undo.setEnabled(False)
        self.btn_undo.clicked.connect(lambda _=False: self._run_history("undo"))
        bar.addWidget(self.btn_undo)
        self.btn_redo = PushButton("重做", bar)
        self.btn_redo.setToolTip("重做上一步撤销（Ctrl+Y）")
        self.btn_redo.setEnabled(False)
        self.btn_redo.clicked.connect(lambda _=False: self._run_history("redo"))
        bar.addWidget(self.btn_redo)
        self._note = BodyLabel("双击重命名　右键更多操作", bar)
        self._note.setFont(px_font(TYPE_SCALE_PX["sm"]))
        self._note.setTextColor(*text_color_tier(3))
        bar.addWidget(self._note)
        self.btn_add = PrimaryPushButton(FluentIcon.ADD, "新增记录", bar)
        self.btn_add.clicked.connect(lambda _=False: self._on_add())
        bar.addWidget(self.btn_add)
        self.lay.addWidget(bar)

    def _connect_view(self):
        view = self.canvas.view
        view.blankClicked.connect(self._on_blank_clicked)
        view.blankDoubleClicked.connect(lambda _pos: self._on_add())
        view.rubberBandSelected.connect(self._on_rubber_band)
        view.contextMenuRequested.connect(self._show_context_menu)
        view.keyCommand.connect(self._on_key_command)
        view.zoomChanged.connect(lambda _z: self._place_editor_current())
        view.horizontalScrollBar().valueChanged.connect(
            lambda _v: self._place_editor_current())
        view.verticalScrollBar().valueChanged.connect(
            lambda _v: self._place_editor_current())
        view.viewport().installEventFilter(self)

    def _connect_ctl(self):
        self._ctl.rows_ready.connect(self._on_rows)
        self._ctl.load_failed.connect(self._on_load_failed)
        self._ctl.options_ready.connect(self._on_options)
        self._ctl.options_failed.connect(
            lambda msg: show_info_bar(msg, "error", title="候选加载失败",
                                      parent=self, duration=4000))
        self._ctl.mutation_done.connect(self._on_mutation_done)
        self._ctl.mutation_failed.connect(self._on_mutation_failed)

    # 取数

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded_once:
            self._loaded_once = True
            self.initial_load()

    def initial_load(self):
        self._reset_view_pending = True
        self._ctl.fetch_options()
        self.refresh()

    def detach_workers(self):
        self._cancel_inline_edit()
        self._cancel_drag()
        self._ctl.stop_all()

    def on_options_changed(self):
        """成员或分类被页签 5 改动后由 Hub 广播：候选与导图都要重拉。"""
        self._ctl.fetch_options()
        self.refresh()

    def on_data_changed(self):
        """其它页签写入或修改记录后由 Hub 广播。"""
        self._ctl.fetch_options()
        self.refresh()

    def _axis(self) -> str:
        return self.cbo_axis.currentData() or "member"

    def _period(self) -> tuple:
        key = self.cbo_period.currentData() or "week"
        text = dict(_PERIODS)[key]
        start, end = period_window(key, QDate.currentDate())
        return text, start, end

    def _period_bounds(self) -> tuple:
        _text, start, end = self._period()
        return start, end

    def _on_axis_changed(self, _index):
        self._cancel_inline_edit()
        self._cancel_drag()
        self._collapsed.clear()
        self._clear_selection()
        self._clear_history()
        self._populate()
        self.canvas.view.reset_zoom()
        self._scroll_to_origin()

    def _on_period_changed(self, _index):
        self._cancel_inline_edit()
        self._cancel_drag()
        self._clear_selection()
        self._clear_history()
        self._search_pos = -1
        self._reset_view_pending = True
        self.refresh()

    def refresh(self):
        self._seq += 1
        seq = self._seq
        if self._rows is None or self._reset_view_pending:
            self._rows = None
            self._set_state("加载中…")
        _text, start, end = self._period()
        self._ctl.query_records(seq, date_from=start, date_to=end,
                                ascending=True)

    def _on_rows(self, rows, seq):
        if seq != self._seq:
            return
        self._rows = rows or []
        self._rows_by_id = {}
        for rec in self._rows:
            rid = _rid(rec)
            if rid:
                self._rows_by_id[rid] = rec
        self._populate()
        if self._reset_view_pending:
            self._reset_view_pending = False
            self.canvas.view.reset_zoom()
            self._scroll_to_origin()

    def _on_load_failed(self, msg, seq):
        if seq != self._seq:
            return
        self._cancel_inline_edit()
        self._cancel_drag()
        self._set_state("加载失败，请稍后重试")
        self._reset_scene_maps()
        self.canvas.view.reset([], QRectF())
        show_info_bar(msg, "error", title="思维导图加载失败", parent=self,
                      duration=4000)

    def _on_options(self, data):
        data = data or {}
        self._members = data.get("members") or []
        self._categories = data.get("categories") or []
        self._projects = data.get("projects") or []
        self._templates = data.get("templates") or []
        self._options_loaded = True

    def _set_state(self, text):
        self._lbl_state.setText(text)
        self._lbl_state.setVisible(bool(text))
        self.canvas.setVisible(not text)

    def _scroll_to_origin(self):
        view = self.canvas.view
        view.horizontalScrollBar().setValue(
            view.horizontalScrollBar().minimum())
        view.verticalScrollBar().setValue(view.verticalScrollBar().minimum())

    def _reset_scene_maps(self):
        self._group_nodes.clear()
        self._group_links.clear()
        self._group_leaves.clear()
        self._group_order.clear()
        self._leaf_nodes.clear()
        self._leaf_links.clear()
        self._leaf_group_key.clear()
        self._leaf_order.clear()
        self._root_node = None
        self._hover_node = None
        self._relation_pairs = set()

    # 组装

    def _populate(self):
        self._cancel_inline_edit()
        self._cancel_drag()
        rows = self._rows
        if rows is None:
            return
        period_text, _start, _end = self._period()
        if not rows:
            self._reset_scene_maps()
            self.canvas.view.reset([], QRectF())
            self._set_state("%s还没有留痕记录" % period_text)
            self._selected_ids.clear()
            self._selected_group = None
            self._selected_root = False
            self._apply_search_highlight()
            self._sync_history_buttons()
            return
        groups = self._group(rows)
        leaves = sum(len(g[3]) for g in groups)
        total = 1 + len(groups) + leaves
        if total > _MAX_NODES:
            self._reset_scene_maps()
            self.canvas.view.reset([], QRectF())
            self._set_state("节点过多（%d 个），请缩小周期范围后再看" % total)
            show_info_bar("本期节点 %d 个，超过 %d 的渲染上限，"
                          "请缩小周期范围" % (total, _MAX_NODES),
                          "warning", title="思维导图", parent=self,
                          duration=4000)
            self._selected_ids.clear()
            self._selected_group = None
            self._selected_root = False
            self._apply_search_highlight()
            self._sync_history_buttons()
            return
        self._set_state("")
        items, bounds = self._build_scene(groups, rows, period_text)
        self.canvas.view.reset(items, bounds)
        self._prune_selection()
        self._apply_search_highlight()
        self._sync_node_states()

    def _group(self, rows):
        """[(键, 一级标签, 分支色, 记录列表)]，顺序按维度各自的口径。"""
        axis = self._axis()
        buckets, order = {}, []
        for rec in rows:
            key = self._key_of(axis, rec)
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(rec)
        out = []
        for key in self._sort_keys(axis, order, buckets):
            recs = buckets[key]
            out.append((key, self._label_of(axis, key, recs),
                        self._color_of(axis, key, recs), recs))
        return out

    @staticmethod
    def _key_of(axis, rec):
        if axis == "member":
            return int(rec.get("member_id") or 0)
        if axis == "project":
            return (rec.get("project") or "").strip() or "无项目"
        if axis == "category":
            return (rec.get("category") or "").strip() or "未分类"
        return rec.get("work_date") or ""

    @staticmethod
    def _label_of(axis, key, recs):
        if axis == "member":
            first = recs[0]
            return (first.get("member_alias") or first.get("member_name")
                    or "未指派")
        if axis == "date":
            d = parse_iso(key)
            return ("%s %s" % (day_label(d), weekday_zh(d))
                    if d.isValid() else str(key))
        return str(key)

    @staticmethod
    def _color_of(axis, key, recs):
        if axis == "member":
            return member_color(key)
        if axis == "category":
            return category_color(key)
        return branch_color(key)

    def _sort_keys(self, axis, order, buckets):
        """分支顺序：日期按时间升序、成员按排序号、分类按内置序、项目按工时降序。"""
        if axis == "date":
            return sorted(order)
        if axis == "member":
            sort_of = {}
            for recs in buckets.values():
                for rec in recs:
                    mid = int(rec.get("member_id") or 0)
                    sort_of.setdefault(mid, int(rec.get("member_sort") or 0))
            return sorted(order, key=lambda k: (sort_of.get(k, 0), k))
        if axis == "category":
            builtin = {name: i for i, name in enumerate(worklog_db.CATEGORIES)}
            return sorted(order,
                          key=lambda k: (builtin.get(k, 99), str(k)))
        hours = {k: sum(float(r.get("hours") or 0) for r in v)
                 for k, v in buckets.items()}
        return sorted(order, key=lambda k: (-hours[k], str(k)))

    def _build_scene(self, groups, rows, period_text):
        """按三列坐标摆节点并登记图元索引，返回 (图元列表, 场景矩形)。"""
        self._reset_scene_maps()
        items = []
        blocks = []
        cursor = float(_TOP)
        axis = self._axis()
        for key, label, color, recs in groups:
            collapsed = bool(self._collapsed.get(key))
            hours = sum(float(r.get("hours") or 0) for r in recs)
            node = _GroupNode(
                key, "%s（%d 项　%sh）" % (label, len(recs), fmt_hours(hours)),
                self._group_sub(recs), color, collapsed,
                selected=(self._selected_group == (axis, key)))
            node.clicked.connect(self._on_node_clicked)
            node.actionRequested.connect(self._on_node_action)
            node.hoverChanged.connect(self._on_node_hover)
            self._group_nodes[key] = node
            self._group_order.append(key)
            leaves = []
            if collapsed:
                node.setPos(_GROUP_X, cursor)
                height = float(_GROUP_H)
            else:
                y = cursor
                for rec in recs:
                    rid = _rid(rec)
                    leaf = _LeafNode(rec, color,
                                     selected=(rid in self._selected_ids))
                    leaf.setPos(_LEAF_X, y)
                    leaf.clicked.connect(self._on_node_clicked)
                    leaf.doubleClicked.connect(self._on_leaf_double)
                    leaf.actionRequested.connect(self._on_node_action)
                    leaf.hoverChanged.connect(self._on_node_hover)
                    leaf.dragStarted.connect(self._on_drag_started)
                    leaf.dragMoved.connect(self._on_drag_moved)
                    leaf.dragEnded.connect(self._on_drag_ended)
                    leaves.append(leaf)
                    self._leaf_nodes[rid] = leaf
                    self._leaf_group_key[rid] = key
                    self._leaf_order.append(leaf)
                    y += _LEAF_H + _LEAF_GAP
                span = y - _LEAF_GAP - cursor
                height = max(span, float(_GROUP_H))
                node.setPos(_GROUP_X, cursor + (span - _GROUP_H) / 2.0)
            self._group_leaves[key] = leaves
            blocks.append((node, leaves))
            items.append(node)
            items.extend(leaves)
            cursor += height + _BLOCK_GAP

        bottom = cursor - _BLOCK_GAP
        root_top = self._center_of(blocks) - _ROOT_H / 2.0
        root = _RootNode(
            "%s工作总览" % period_text,
            "%d 项　%sh" % (len(rows),
                            fmt_hours(sum(float(r.get("hours") or 0)
                                          for r in rows))),
            selected=self._selected_root)
        root.setPos(_ROOT_X, root_top)
        root.clicked.connect(self._on_node_clicked)
        root.actionRequested.connect(self._on_node_action)
        root.hoverChanged.connect(self._on_node_hover)
        self._root_node = root
        items.insert(0, root)

        _gray, mm = theme_tokens()
        root_anchor = QPointF(_ROOT_X + _ROOT_W, root_top + _ROOT_H / 2.0)
        for node, leaves in blocks:
            gy = node.pos().y() + _GROUP_H / 2.0
            glink = _LinkItem(root_anchor, QPointF(_GROUP_X, gy),
                              mm["link"], 1.4)
            items.append(glink)
            self._group_links[node.key] = glink
            if not leaves:
                continue
            g_anchor = QPointF(_GROUP_X + _GROUP_W, gy)
            for leaf in leaves:
                rid = _rid(leaf.rec)
                llink = _LinkItem(
                    g_anchor,
                    QPointF(_LEAF_X, leaf.pos().y() + _LEAF_H / 2.0),
                    node.color, 1.8, 0.55)
                items.append(llink)
                self._leaf_links[rid] = llink

        links = worklog_db.list_mindmap_links()
        self._relation_pairs = set(links)
        for a, b in links:
            la, lb = self._leaf_nodes.get(a), self._leaf_nodes.get(b)
            if la is None or lb is None:
                continue
            p1 = la.pos() + QPointF(_LEAF_W, _LEAF_H / 2.0)
            p2 = lb.pos() + QPointF(_LEAF_W, _LEAF_H / 2.0)
            items.append(_RelationItem(p1, p2))

        bounds = QRectF(
            0, 0,
            _LEAF_X + _LEAF_W + _LEAF_ACTION_W + _MARGIN,
            max(bottom, root_top + _ROOT_H) + _MARGIN)
        return items, bounds

    @staticmethod
    def _center_of(blocks):
        """根节点垂直居中在首末分支中心之间，分支长短不均时不会被长分支拽偏。"""
        centers = [node.pos().y() + _GROUP_H / 2.0 for node, _leaves in blocks]
        if not centers:
            return float(_TOP)
        return (centers[0] + centers[-1]) / 2.0

    @staticmethod
    def _group_sub(recs):
        done = sum(1 for r in recs
                   if r.get("status") == worklog_db.DONE_STATUS)
        rate = int(round(done * 100.0 / len(recs))) if recs else 0
        return "已完成 %d 项　完成率 %d%%" % (done, rate)

    def _prune_selection(self):
        visible = set(self._leaf_nodes.keys())
        self._selected_ids &= visible
        if self._selected_group:
            axis, key = self._selected_group
            if axis != self._axis() or key not in self._group_nodes:
                self._selected_group = None
        if self._selected_root and not self._rows:
            self._selected_root = False

    # 选中与悬停

    def _clear_selection(self):
        self._selected_ids.clear()
        self._selected_group = None
        self._selected_root = False
        self._anchor_id = 0
        self._sync_node_states()

    def _select_leaf_single(self, rid):
        self._selected_ids = {int(rid)}
        self._selected_group = None
        self._selected_root = False
        self._anchor_id = int(rid)
        self._sync_node_states()

    def _select_group(self, key):
        self._selected_ids.clear()
        self._selected_group = (self._axis(), key)
        self._selected_root = False
        self._sync_node_states()

    def _select_root(self):
        self._selected_ids.clear()
        self._selected_group = None
        self._selected_root = True
        self._sync_node_states()

    def _toggle_leaf_selection(self, rid):
        self._selected_group = None
        self._selected_root = False
        if rid in self._selected_ids:
            self._selected_ids.discard(rid)
        else:
            self._selected_ids.add(rid)
        self._anchor_id = rid
        self._sync_node_states()

    def _select_leaf_range(self, rid):
        ids = [_rid(n.rec) for n in self._leaf_order]
        if rid not in ids:
            self._select_leaf_single(rid)
            return
        anchor = self._anchor_id if self._anchor_id in ids else rid
        i, j = sorted((ids.index(anchor), ids.index(rid)))
        self._selected_ids = set(ids[i:j + 1])
        self._selected_group = None
        self._selected_root = False
        self._sync_node_states()

    def _sync_node_states(self):
        axis = self._axis()
        for leaf in self._leaf_nodes.values():
            leaf.set_selected(_rid(leaf.rec) in self._selected_ids)
        for key, node in self._group_nodes.items():
            node.set_selected(self._selected_group == (axis, key))
        if self._root_node is not None:
            self._root_node.set_selected(self._selected_root)
        self._highlight_links()

    def _highlight_links(self):
        axis = self._axis()
        hover_group = (self._hover_node.key
                       if isinstance(self._hover_node, _GroupNode) else None)
        hover_leaf = (_rid(self._hover_node.rec)
                      if isinstance(self._hover_node, _LeafNode) else None)
        sel_group = self._selected_group[1] if self._selected_group else None
        for key, link in self._group_links.items():
            link.set_highlight(key == sel_group or key == hover_group)
        for rid, link in self._leaf_links.items():
            parent = self._leaf_group_key.get(rid)
            link.set_highlight(
                rid in self._selected_ids or rid == hover_leaf
                or parent == sel_group or parent == hover_group)

    def _on_node_hover(self, node, hovered):
        if hovered:
            self._hover_node = node
        elif self._hover_node is node:
            self._hover_node = None
        self._highlight_links()

    def _on_blank_clicked(self):
        self._clear_selection()

    def _on_rubber_band(self, rect, additive=True):
        hit = set()
        for rid, leaf in self._leaf_nodes.items():
            if leaf.sceneBoundingRect().intersects(rect):
                hit.add(rid)
        if not hit:
            return
        if additive:
            self._selected_ids |= hit
        else:
            self._selected_ids = hit
        self._selected_group = None
        self._selected_root = False
        self._anchor_id = next(iter(hit), 0)
        self._sync_node_states()

    def _on_node_clicked(self, node):
        if isinstance(node, _LeafNode):
            rid = _rid(node.rec)
            if rid <= 0:
                return
            mods = QApplication.keyboardModifiers()
            if mods & Qt.KeyboardModifier.ControlModifier:
                self._toggle_leaf_selection(rid)
            elif mods & Qt.KeyboardModifier.ShiftModifier:
                self._select_leaf_range(rid)
            else:
                self._select_leaf_single(rid)
        elif isinstance(node, _GroupNode):
            self._selected_ids.clear()
            self._selected_root = False
            self._selected_group = (self._axis(), node.key)
            self._sync_node_states()
            QTimer.singleShot(0, lambda k=node.key: self._toggle_group_ui(k))
        elif isinstance(node, _RootNode):
            self._select_root()

    def _on_group_clicked(self, node):
        """同步折叠/展开（冒烟与程序内调用用的 API 级入口）。"""
        self._collapsed[node.key] = not node.collapsed
        self._selected_ids.clear()
        self._selected_root = False
        self._selected_group = (self._axis(), node.key)
        self._populate()

    def _toggle_group_ui(self, key):
        if key not in self._group_nodes:
            return
        self._collapsed[key] = not bool(self._collapsed.get(key))
        self._populate()

    def _on_node_action(self, node, action):
        if isinstance(node, _LeafNode):
            rid = _rid(node.rec)
            if action == "rename":
                if rid not in self._selected_ids:
                    self._select_leaf_single(rid)
                QTimer.singleShot(0, lambda nd=node: self._start_leaf_rename(nd))
            elif action == "delete":
                if rid not in self._selected_ids:
                    self._select_leaf_single(rid)
                QTimer.singleShot(0, self._delete_selected)
        elif isinstance(node, _GroupNode):
            if action == "toggle":
                QTimer.singleShot(0, lambda k=node.key: self._toggle_group_ui(k))
            elif action == "add":
                QTimer.singleShot(0, lambda k=node.key: self._begin_group_add(k))
        elif isinstance(node, _RootNode):
            if action == "add":
                QTimer.singleShot(0, self._on_add)

    # 搜索

    def _on_search_changed(self, text):
        self._search_text = str(text or "").strip().lower()
        self._search_pos = -1
        self._search_timer.start()

    def _search_match_ids(self):
        if not self._search_text:
            return []
        out = []
        for rec in (self._rows or []):
            hay = " ".join(str(rec.get(k) or "") for k in (
                "title", "project", "note", "category", "status",
                "member_alias", "member_name"))
            if self._search_text in hay.lower():
                out.append(_rid(rec))
        return [rid for rid in out if rid]

    def _apply_search_highlight(self, center=False):
        self._search_matches = self._search_match_ids()
        match_set = set(self._search_matches)
        searching = bool(self._search_text)
        for leaf in self._leaf_nodes.values():
            rid = _rid(leaf.rec)
            leaf.set_match(searching and rid in match_set)
            leaf.set_dimmed(searching and rid not in match_set)
        if not searching:
            self._lbl_match.hide()
            self._search_pos = -1
            return
        self._lbl_match.show()
        if not self._search_matches:
            self._lbl_match.setText("未找到")
            return
        if self._search_pos < 0 or self._search_pos >= len(self._search_matches):
            self._search_pos = 0
        self._lbl_match.setText(
            "%d/%d" % (self._search_pos + 1, len(self._search_matches)))
        if center:
            self._center_search_match()

    def _center_search_match(self):
        if not self._search_matches:
            return
        rid = self._search_matches[self._search_pos]
        rec = self._rows_by_id.get(rid)
        if rec is None:
            return
        key = self._key_of(self._axis(), rec)
        if self._collapsed.get(key):
            self._collapsed[key] = False
            self._populate()
            self._apply_search_highlight()
            self._sync_node_states()
        leaf = self._leaf_nodes.get(rid)
        if leaf is not None:
            self._select_leaf_single(rid)
            self.canvas.view.centerOn(leaf)

    def _jump_next_match(self):
        if not self._search_matches:
            return
        self._search_pos = (self._search_pos + 1) % len(self._search_matches)
        self._apply_search_highlight(center=True)

    # 对话框

    def _ready_for_dialog(self) -> bool:
        if self._options_loaded:
            return True
        self._ctl.fetch_options()
        show_info_bar("正在加载成员与分类，请稍候", "info",
                      parent=self.window(), duration=2000)
        return False

    def _dialog_ctx(self) -> dict:
        return {
            "members": self._members,
            "categories": self._categories,
            "projects": self._projects,
            "templates": self._templates,
        }

    def _active_members(self):
        return [m for m in self._members if m.get("active", 1)]

    def _active_categories(self):
        return [c.get("name") if isinstance(c, dict) else str(c)
                for c in self._categories
                if (c.get("active", True) if isinstance(c, dict) else True)]

    def _default_member_id(self):
        active = self._active_members()
        return int(active[0].get("id") or 0) if active else 0

    def _default_category(self):
        names = self._active_categories()
        if "开发" in names:
            return "开发"
        return names[0] if names else ""

    def _prefill_generic(self) -> dict:
        start, end = self._period_bounds()
        today = date.today().isoformat()
        work_date = today if start <= today <= end else end
        return {
            "work_date": work_date,
            "member_id": self._default_member_id(),
            "title": "",
            "project": "",
            "category": self._default_category(),
            "hours": 0.0,
            "progress": 0,
            "status": "进行中",
            "note": "",
        }

    def _prefill_for_group(self, group_key):
        axis = self._axis()
        rec = self._prefill_generic()
        start, end = self._period_bounds()
        today = date.today().isoformat()
        if axis == "member":
            rec["member_id"] = int(group_key or 0)
        elif axis == "project":
            rec["project"] = ("" if str(group_key) == "无项目"
                              else str(group_key))
        elif axis == "category":
            rec["category"] = ("" if str(group_key) == "未分类"
                               else str(group_key))
        elif axis == "date":
            rec["work_date"] = str(group_key)
        if rec["member_id"] == 0 and not self._active_members() \
                and axis != "member":
            return None
        return rec

    def _on_add(self):
        if not self._ready_for_dialog():
            return
        if not self._active_members():
            show_info_bar("请先在「成员与分类」中添加或启用成员", "warning",
                          parent=self.window(), duration=3000)
            return
        dlg = EditWorklogDialog(record=self._prefill_generic(),
                                parent=self.window(), continuous=True,
                                on_saved=self._on_dialog_saved,
                                **self._dialog_ctx())
        dlg.exec()
        self._ctl.fetch_options()
        self._focus_view()

    def _on_add_for_group(self, group_key):
        if not self._ready_for_dialog():
            return
        prefill = self._prefill_for_group(group_key)
        if prefill is None:
            show_info_bar("请先在「成员与分类」中添加或启用成员", "warning",
                          parent=self.window(), duration=3000)
            return
        dlg = EditWorklogDialog(record=prefill, parent=self.window(),
                                on_saved=self._on_dialog_saved,
                                **self._dialog_ctx())
        dlg.exec()
        self._ctl.fetch_options()
        self._focus_view()

    def _on_leaf_edit_detail(self, rec):
        if not rec or not self._ready_for_dialog():
            return
        dlg = EditWorklogDialog(record=rec, parent=self.window(),
                                on_saved=self._on_dialog_saved,
                                **self._dialog_ctx())
        dlg.exec()
        self._ctl.fetch_options()
        self._focus_view()

    def _on_copy_leaf(self, rec):
        if not self._ready_for_dialog():
            return
        copy = {k: rec.get(k) for k in worklog_db.RECORD_FIELDS if k in rec}
        dlg = EditWorklogDialog(record=copy, parent=self.window(),
                                continuous=True,
                                on_saved=self._on_dialog_saved,
                                **self._dialog_ctx())
        dlg.exec()
        self._ctl.fetch_options()
        self._focus_view()

    def _on_leaf_double(self, leaf):
        # 双击叶子进入内联重命名；完整字段编辑走右键菜单或 F2 旁边的「编辑详情」
        self._start_leaf_rename(leaf)

    def _on_dialog_saved(self):
        self.refresh()
        self.data_changed.emit()

    def _focus_view(self):
        if self.canvas.isVisible():
            self.canvas.view.setFocus()

    # 内联编辑

    def _place_editor(self, node):
        editor = self._editor
        if editor is None or node is None:
            return
        view = self.canvas.view
        zoom = view.zoom_level
        vp = view.mapFromScene(node.pos() + QPointF(8, 2))
        width = max(120, int((node._w - 16) * zoom))
        height = max(28, min(42, int(26 * zoom)))
        editor.setGeometry(int(vp.x()), int(vp.y()), width, height)

    def _place_editor_current(self):
        ctx = self._edit_ctx
        if self._editor is None or not ctx:
            return
        node = ctx.get("ghost") if ctx.get("kind") == "quick" else ctx.get("leaf")
        self._place_editor(node)

    def _open_editor(self, node, text, placeholder):
        if self._editor is not None:
            return
        editor = _InlineEditor(self.canvas.view.viewport())
        editor.setPlaceholderText(placeholder)
        editor.setText(text)
        editor.setFont(px_font(TYPE_SCALE_PX["base"]))
        editor.commitRequested.connect(self._on_editor_commit)
        editor.cancelRequested.connect(self._cancel_inline_edit)
        self._editor = editor
        editor.show()
        editor.raise_()
        self._place_editor(node)
        editor.setFocus()
        editor.selectAll()

    def _close_editor(self):
        editor = self._editor
        ctx = self._edit_ctx
        self._editor = None
        self._edit_ctx = None
        if editor is not None:
            editor._done = True
            editor.hide()
            editor.deleteLater()
        if ctx and ctx.get("kind") == "quick":
            self._remove_ghost(ctx)
        self._ghost = None

    def _remove_ghost(self, ctx):
        scene = self.canvas.view._scene
        for key in ("link", "ghost"):
            item = ctx.get(key)
            if item is not None:
                try:
                    scene.removeItem(item)
                except RuntimeError:
                    pass
            ctx[key] = None

    def _start_leaf_rename(self, leaf):
        if leaf is None or self._editor is not None:
            return
        try:
            rid = _rid(leaf.rec)
        except RuntimeError:
            return
        if rid <= 0:
            return
        old = str(leaf.rec.get("title") or "")
        self._edit_ctx = {"kind": "leaf", "leaf": leaf, "rid": rid,
                          "old": old}
        self._open_editor(leaf, old, "输入任务标题，回车保存")

    def _on_editor_commit(self, text):
        ctx = self._edit_ctx
        if ctx is None:
            return
        text = str(text or "").strip()
        self._close_editor()
        if ctx["kind"] == "leaf":
            old = ctx["old"]
            if not text:
                show_info_bar("标题不能为空，已保留原标题", "warning",
                              parent=self.window(), duration=2000)
                self._focus_view()
                return
            if text == old:
                self._focus_view()
                return
            self._commit_rename(ctx["rid"], old, text)
        elif ctx["kind"] == "quick":
            if not text:
                self._focus_view()
                return
            rec = dict(ctx["rec"])
            rec["title"] = text
            self._commit_quick_add(rec)
        self._focus_view()

    def _cancel_inline_edit(self):
        if self._editor is None and self._edit_ctx is None:
            return
        self._close_editor()
        self._focus_view()

    def _on_quick_text_changed(self, text, ghost):
        try:
            ghost.set_title(str(text or "").strip() or "新记录")
        except RuntimeError:
            pass

    def _begin_group_add(self, group_key):
        if self._editor is not None:
            return
        if self._collapsed.get(group_key):
            self._collapsed[group_key] = False
            self._populate()
        self._start_quick_add(group_key)

    def _start_quick_add(self, group_key):
        if self._editor is not None:
            return
        node = self._group_nodes.get(group_key)
        if node is None:
            return
        rec = self._prefill_for_group(group_key)
        if rec is None:
            show_info_bar("请先在「成员与分类」中添加或启用成员", "warning",
                          parent=self.window(), duration=3000)
            return
        leaves = self._group_leaves.get(group_key) or []
        if leaves:
            y = max(leaf.pos().y() + _LEAF_H for leaf in leaves) + _LEAF_GAP
        else:
            y = node.pos().y() + _GROUP_H / 2.0 - _LEAF_H / 2.0
        ghost_rec = dict(rec)
        ghost_rec["title"] = "新记录"
        ghost = _DraftLeafNode(ghost_rec, node.color)
        ghost.setPos(_LEAF_X, y)
        scene = self.canvas.view._scene
        anchor = QPointF(node.pos().x() + _GROUP_W,
                         node.pos().y() + _GROUP_H / 2.0)
        link = _LinkItem(anchor, QPointF(_LEAF_X, y + _LEAF_H / 2.0),
                         node.color, 1.8, 0.55)
        scene.addItem(link)
        scene.addItem(ghost)
        self._ghost = ghost
        ctx = {"kind": "quick", "group_key": group_key, "rec": rec,
               "ghost": ghost, "link": link}
        self._edit_ctx = ctx
        self.canvas.view.ensure_scene_contains(
            QRectF(_LEAF_X - 4, y - 4, _LEAF_W + _LEAF_ACTION_W + 8,
                   _LEAF_H + 8))
        self._open_editor(ghost, "", "输入任务标题，回车保存")
        self._editor.textChanged.connect(
            lambda text, g=ghost: self._on_quick_text_changed(text, g))
        self.canvas.view.ensureVisible(ghost, 60, 60)

    # 选择与窗口事件

    def eventFilter(self, obj, event):
        if obj is self.canvas.view.viewport() \
                and event.type() == QEvent.Type.Resize:
            self._place_editor_current()
        return super().eventFilter(obj, event)

    # 写操作与撤销栈

    def _mutate(self, action, func, *args, on_success=None,
                error_title="操作失败"):
        self._mut_seq += 1
        tag = "mm_%s_%d" % (action, self._mut_seq)
        self._pending_mut[tag] = (on_success, error_title)
        self._ctl.mutate(tag, func, *args)
        return tag

    def _on_mutation_done(self, tag, payload):
        if tag == self._history_tag:
            self._finish_history(payload)
            return
        item = self._pending_mut.pop(tag, None)
        if item is None:
            return
        callback, _title = item
        if callback is not None:
            try:
                callback(payload)
            except Exception:
                import logging
                logging.getLogger(__name__).exception(
                    "导图写操作回调失败 tag=%s", tag)

    def _on_mutation_failed(self, tag, msg):
        if tag == self._history_tag:
            self._history_pending = None
            self._history_tag = ""
            self._pending_mut.pop(tag, None)
            self._sync_history_buttons()
            show_info_bar(msg, "error", title="操作失败", parent=self.window(),
                          duration=4000)
            return
        item = self._pending_mut.pop(tag, None)
        title = item[1] if item else "操作失败"
        show_info_bar(msg, "error", title=title, parent=self.window(),
                      duration=4000)

    def _push_history(self, entry):
        self._history.push(entry)
        self._sync_history_buttons()

    def _clear_history(self):
        self._history.clear()
        self._history_pending = None
        self._sync_history_buttons()

    def _sync_history_buttons(self):
        busy = self._history_pending is not None
        self.btn_undo.setEnabled(self._history.can_undo() and not busy)
        self.btn_redo.setEnabled(self._history.can_redo() and not busy)
        undo_entry = self._history.peek_undo()
        redo_entry = self._history.peek_redo()
        self.btn_undo.setToolTip(
            ("撤销：%s（Ctrl+Z）" % undo_entry.label) if undo_entry
            else "撤销上一步画布操作（Ctrl+Z）")
        self.btn_redo.setToolTip(
            ("重做：%s（Ctrl+Y）" % redo_entry.label) if redo_entry
            else "重做上一步撤销（Ctrl+Y）")

    def _run_history(self, direction):
        if self._history_pending is not None:
            return
        entry = (self._history.peek_undo() if direction == "undo"
                 else self._history.peek_redo())
        if entry is None:
            return
        self._cancel_inline_edit()
        self._cancel_drag()
        func = entry.undo if direction == "undo" else entry.redo
        self._mut_seq += 1
        tag = "mm_history_%s_%d" % (direction, self._mut_seq)
        self._history_tag = tag
        self._history_pending = (direction, entry)
        self._sync_history_buttons()
        self._pending_mut[tag] = (None, "撤销失败")
        self._ctl.mutate(tag, func)

    def _finish_history(self, payload):
        pending = self._history_pending
        history_tag = self._history_tag
        self._history_pending = None
        self._history_tag = ""
        self._pending_mut.pop(history_tag, None)
        if pending is None:
            self._sync_history_buttons()
            return
        direction, entry = pending
        if not payload:
            self._sync_history_buttons()
            show_info_bar("操作未生效：目标记录可能已被删除或改动", "warning",
                          parent=self.window(), duration=2500)
            self.refresh()
            return
        if direction == "undo":
            self._history.commit_undo()
        else:
            self._history.commit_redo()
        meta = entry.meta or {}
        kind = meta.get("kind")
        self._selected_group = None
        self._selected_root = False
        self._selected_ids = set()
        if kind == "delete":
            if direction == "undo":
                self._selected_ids = set(meta.get("ids") or [])
        elif kind == "add":
            if direction == "redo":
                holder = meta.get("holder") or {}
                if holder.get("id"):
                    self._selected_ids = {int(holder["id"])}
        elif kind == "relation":
            self._selected_ids = {int(i) for i in (meta.get("ids") or [])}
        elif meta.get("id"):
            self._selected_ids = {int(meta["id"])}
        self._sync_history_buttons()
        show_info_bar("%s：%s" % ("已撤销" if direction == "undo" else "已重做",
                                  entry.label),
                      "success", parent=self.window(), duration=1800)
        self.refresh()
        self.data_changed.emit()

    # 重命名 / 删除 / 移动 / 新增

    def _refresh_after_change(self, select_ids=None):
        if select_ids is not None:
            self._selected_ids = {int(i) for i in select_ids if i}
            self._selected_group = None
            self._selected_root = False
        self.refresh()
        self.data_changed.emit()

    def _commit_rename(self, rid, old, new):
        self._mutate(
            "rename", worklog_db.update_record, rid, {"title": new},
            on_success=lambda ok: self._after_rename(rid, old, new, ok),
            error_title="重命名失败")

    def _after_rename(self, rid, old, new, ok):
        if not ok:
            show_info_bar("重命名失败，记录可能已被删除", "warning",
                          parent=self.window(), duration=3000)
            self.refresh()
            return
        rec = self._rows_by_id.get(rid)
        if rec is not None:
            rec["title"] = new
        leaf = self._leaf_nodes.get(rid)
        if leaf is not None:
            try:
                leaf.set_title(new)
            except RuntimeError:
                pass
        self._apply_search_highlight()
        self._push_history(HistoryEntry(
            "重命名任务",
            undo=lambda: worklog_db.update_record(rid, {"title": old}),
            redo=lambda: worklog_db.update_record(rid, {"title": new}),
            meta={"kind": "rename", "id": rid}))
        show_info_bar("已重命名为「%s」" % new, "success",
                      parent=self.window(), duration=1500)
        self.data_changed.emit()
        self._focus_view()

    def _delete_selected(self):
        if not self._selected_ids:
            return
        self._delete_ids(sorted(self._selected_ids))

    def _delete_ids(self, ids):
        ids = sorted({int(i) for i in ids if i and int(i) > 0})
        if not ids:
            return
        self._mutate(
            "delete", worklog_db.delete_records, ids,
            on_success=lambda count: self._after_delete(ids, count),
            error_title="删除失败")

    def _after_delete(self, ids, count):
        if not count:
            show_info_bar("删除未生效：记录可能已不存在", "warning",
                          parent=self.window(), duration=3000)
            self.refresh()
            return
        self._push_history(HistoryEntry(
            "删除 %d 条记录" % count,
            undo=lambda: worklog_db.restore_records(ids),
            redo=lambda: worklog_db.delete_records(ids),
            meta={"kind": "delete", "ids": ids}))
        self._selected_ids -= set(ids)
        self._selected_group = None
        self._selected_root = False
        show_info_bar("已删除 %d 条记录，Ctrl+Z 可撤销" % count, "success",
                      parent=self.window(), duration=2400)
        self.refresh()
        self.data_changed.emit()

    def _commit_quick_add(self, rec):
        self._mutate(
            "add", worklog_db.insert_record, rec,
            on_success=lambda new_id: self._after_quick_add(rec, new_id),
            error_title="新增失败")

    def _after_quick_add(self, rec, new_id):
        if not new_id:
            show_info_bar("新增失败，请检查标题与成员", "warning",
                          parent=self.window(), duration=3000)
            self.refresh()
            return
        new_id = int(new_id)
        holder = {"id": new_id}

        def _undo_add():
            return worklog_db.delete_record(holder["id"])

        def _redo_add():
            new_ref = worklog_db.insert_record(dict(rec))
            if new_ref:
                holder["id"] = int(new_ref)
            return bool(new_ref)

        self._push_history(HistoryEntry(
            "新增任务「%s」" % rec.get("title", ""),
            undo=_undo_add, redo=_redo_add,
            meta={"kind": "add", "id": new_id, "holder": holder}))
        show_info_bar("已新增任务「%s」" % rec.get("title", ""), "success",
                      parent=self.window(), duration=1800)
        self._refresh_after_change({new_id})
        self._focus_view()

    def _commit_move(self, rec, field, old_value, new_value, label):
        rid = _rid(rec)
        if rid <= 0:
            return
        self._mutate(
            "move", worklog_db.update_record, rid, {field: new_value},
            on_success=lambda ok: self._after_move(
                rid, field, old_value, new_value, label, ok),
            error_title="移动失败")

    def _after_move(self, rid, field, old_value, new_value, label, ok):
        if not ok:
            show_info_bar("移动失败，记录可能已被删除", "warning",
                          parent=self.window(), duration=3000)
            self.refresh()
            return
        self._push_history(HistoryEntry(
            "移动任务到「%s」" % label,
            undo=lambda: worklog_db.update_record(rid, {field: old_value}),
            redo=lambda: worklog_db.update_record(rid, {field: new_value}),
            meta={"kind": "move", "id": rid}))
        show_info_bar("已移动到「%s」" % label, "success",
                      parent=self.window(), duration=1800)
        self._refresh_after_change({rid})
        self._focus_view()

    def _toggle_relation(self, pair):
        a, b = sorted(int(i) for i in pair)
        if a <= 0 or b <= 0 or a == b:
            return
        linked = (a, b) in self._relation_pairs
        if linked:
            self._mutate(
                "unlink", worklog_db.remove_mindmap_link, a, b,
                on_success=lambda ok: self._after_link(a, b, False, ok),
                error_title="取消关联失败")
        else:
            self._mutate(
                "link", worklog_db.add_mindmap_link, a, b,
                on_success=lambda ok: self._after_link(a, b, True, ok),
                error_title="建立关联失败")

    def _after_link(self, a, b, added, ok):
        if not ok:
            show_info_bar("关联未生效：节点可能已被删除", "warning",
                          parent=self.window(), duration=2500)
            self.refresh()
            return
        if added:
            undo = lambda: worklog_db.remove_mindmap_link(a, b)
            redo = lambda: worklog_db.add_mindmap_link(a, b)
            label = "建立记录关联"
        else:
            undo = lambda: worklog_db.add_mindmap_link(a, b)
            redo = lambda: worklog_db.remove_mindmap_link(a, b)
            label = "取消记录关联"
        self._push_history(HistoryEntry(
            label, undo=undo, redo=redo,
            meta={"kind": "relation", "ids": [a, b]}))
        self._selected_ids = {a, b}
        self._selected_group = None
        self._selected_root = False
        show_info_bar("已建立记录关联" if added else "已取消记录关联",
                      "success", parent=self.window(), duration=1800)
        self.refresh()

    # 拖拽改组

    def _drag_patch_for_group(self, rec, target_key):
        axis = self._axis()
        if axis == "member":
            new = int(target_key or 0)
            if new <= 0:
                return None
            old = int(rec.get("member_id") or 0)
            return ("member_id", old, new) if old != new else None
        if axis == "project":
            new = "" if str(target_key) == "无项目" else str(target_key)
            old = str(rec.get("project") or "").strip()
            return ("project", old, new) if old != new else None
        if axis == "category":
            new = "" if str(target_key) == "未分类" else str(target_key)
            old = str(rec.get("category") or "").strip()
            return ("category", old, new) if old != new else None
        new = str(target_key or "")
        old = str(rec.get("work_date") or "")
        return ("work_date", old, new) if old != new else None

    def _on_drag_started(self, leaf, press_scene):
        self._cancel_inline_edit()
        rid = _rid(leaf.rec)
        if rid <= 0:
            return
        if rid not in self._selected_ids:
            self._select_leaf_single(rid)
        self._drag = {
            "leaf": leaf, "offset": leaf.pos() - press_scene,
            "origin": QPointF(leaf.pos()),
            "link": self._leaf_links.get(rid),
            "link_origin": None,
            "target": None,
            "rid": rid,
            "source_key": self._leaf_group_key.get(rid),
        }
        link = self._drag["link"]
        if link is not None:
            self._drag["link_origin"] = QPointF(link._p2)
        leaf.setZValue(20)
        leaf.setOpacity(0.88)
        self.canvas.view.viewport().setCursor(
            Qt.CursorShape.ClosedHandCursor)

    def _on_drag_moved(self, leaf, scene_pos):
        drag = self._drag
        if not drag or drag.get("leaf") is not leaf:
            return
        pos = scene_pos + drag["offset"]
        leaf.setPos(pos)
        link = drag.get("link")
        if link is not None:
            link.set_end(pos + QPointF(0, _LEAF_H / 2.0))
        target = self.canvas.view.group_at_scene(scene_pos)
        if target is not None and target.key == drag.get("source_key"):
            target = None
        old = drag.get("target")
        if old is not None and old is not target:
            try:
                old.set_drop_target(False)
            except RuntimeError:
                pass
        if target is not None:
            target.set_drop_target(True)
        drag["target"] = target

    def _on_drag_ended(self, leaf, scene_pos):
        drag = self._drag
        self._drag = None
        if not drag or drag.get("leaf") is not leaf:
            return
        self.canvas.view.viewport().unsetCursor()
        target = drag.get("target")
        if target is not None:
            try:
                target.set_drop_target(False)
            except RuntimeError:
                pass
        try:
            leaf.setZValue(0)
            leaf.setPos(drag["origin"])
            leaf.setOpacity(0.32 if (
                self._search_text
                and _rid(leaf.rec) not in set(self._search_matches)) else 1.0)
        except RuntimeError:
            return
        link = drag.get("link")
        if link is not None and drag.get("link_origin") is not None:
            try:
                link.set_end(drag["link_origin"])
            except RuntimeError:
                pass
        if target is None:
            return
        patch = self._drag_patch_for_group(leaf.rec, target.key)
        if patch is None:
            return
        field, old_value, new_value = patch
        label = target._label or str(target.key)
        self._collapsed.pop(target.key, None)
        self._commit_move(leaf.rec, field, old_value, new_value, label)

    def _cancel_drag(self):
        drag = self._drag
        self._drag = None
        if not drag:
            return
        leaf = drag.get("leaf")
        if leaf is not None:
            try:
                leaf.setZValue(0)
                leaf.setPos(drag["origin"])
                leaf.setOpacity(1.0)
            except RuntimeError:
                pass
        link = drag.get("link")
        if link is not None and drag.get("link_origin") is not None:
            try:
                link.set_end(drag["link_origin"])
            except RuntimeError:
                pass
        target = drag.get("target")
        if target is not None:
            try:
                target.set_drop_target(False)
            except RuntimeError:
                pass
        self.canvas.view.viewport().unsetCursor()
        if self._search_text:
            self._apply_search_highlight()

    # 右键菜单

    def _menu_action(self, menu, text, callback, enabled=True):
        act = Action(text, menu)
        act.setEnabled(bool(enabled))
        act.triggered.connect(lambda _=False, cb=callback: cb())
        menu.addAction(act)
        return act

    def _build_context_menu(self, node):
        menu = RoundMenu(parent=self)
        axis = self._axis()
        if isinstance(node, _LeafNode):
            rid = _rid(node.rec)
            multi = len(self._selected_ids) > 1 and rid in self._selected_ids
            if not multi:
                self._menu_action(
                    menu, "重命名（F2）",
                    lambda: self._start_leaf_rename(node))
                self._menu_action(
                    menu, "编辑详情…",
                    lambda: self._on_leaf_edit_detail(node.rec))
                self._menu_action(
                    menu, "复制为新记录…",
                    lambda rec=node.rec: self._on_copy_leaf(rec))
            menu.addSeparator()
            if multi:
                n = len(self._selected_ids)
                self._menu_action(
                    menu, "删除所选 %d 条记录（Del）" % n,
                    self._delete_selected)
                if n == 2:
                    a, b = sorted(self._selected_ids)
                    linked = (a, b) in self._relation_pairs
                    self._menu_action(
                        menu, "取消关联所选两项" if linked else "关联所选两项",
                        lambda a=a, b=b: self._toggle_relation((a, b)))
            else:
                self._menu_action(
                    menu, "删除记录（Del）",
                    lambda: self._delete_ids([rid]))
                related = sorted(
                    (b if a == rid else a) for a, b in self._relation_pairs
                    if rid in (a, b))
                for other in related[:5]:
                    other_node = self._leaf_nodes.get(other)
                    other_title = (other_node.rec.get("title")
                                   if other_node is not None
                                   else "记录%d" % other) or "记录%d" % other
                    self._menu_action(
                        menu, "取消关联「%s」" % other_title[:14],
                        lambda o=other: self._toggle_relation((rid, o)))
            menu.addSeparator()
            self._menu_action(menu, "展开全部", self._expand_all)
            self._menu_action(menu, "折叠全部", self._collapse_all)
            return menu
        if isinstance(node, _GroupNode):
            key = node.key
            self._menu_action(
                menu, "在此分组快捷新增",
                lambda: self._begin_group_add(key))
            self._menu_action(
                menu, "在此分组新增（完整填写）…",
                lambda: self._on_add_for_group(key))
            menu.addSeparator()
            self._menu_action(
                menu, "展开此分支" if node.collapsed else "折叠此分支",
                lambda: self._toggle_group_ui(key))
            self._menu_action(menu, "展开全部", self._expand_all)
            self._menu_action(menu, "折叠全部", self._collapse_all)
            menu.addSeparator()
            self._menu_action(menu, "适应画布",
                              self.canvas.view.fit_to_view)
            self._menu_action(menu, "重置视图（100%）",
                              self.canvas.view.reset_zoom)
            return menu
        if isinstance(node, _RootNode):
            self._menu_action(menu, "新增记录（完整填写）…", self._on_add)
            menu.addSeparator()
            self._menu_action(menu, "展开全部", self._expand_all)
            self._menu_action(menu, "折叠全部", self._collapse_all)
            menu.addSeparator()
            self._menu_action(menu, "适应画布",
                              self.canvas.view.fit_to_view)
            self._menu_action(menu, "重置视图（100%）",
                              self.canvas.view.reset_zoom)
            self._menu_action(menu, "导出 PNG…", self._on_export_png)
            self._menu_action(menu, "复制大纲", self._copy_outline)
            return menu
        self._menu_action(menu, "新增记录（完整填写）…", self._on_add)
        menu.addSeparator()
        self._menu_action(menu, "展开全部", self._expand_all)
        self._menu_action(menu, "折叠全部", self._collapse_all)
        self._menu_action(menu, "全选记录（Ctrl+A）", self._select_all_leaves)
        menu.addSeparator()
        self._menu_action(menu, "适应画布", self.canvas.view.fit_to_view)
        self._menu_action(menu, "重置视图（100%）",
                          self.canvas.view.reset_zoom)
        self._menu_action(menu, "导出 PNG…", self._on_export_png)
        self._menu_action(menu, "复制大纲", self._copy_outline)
        return menu

    def _show_context_menu(self, scene_pos, global_pos):
        node = self.canvas.view.node_at_scene(scene_pos)
        if isinstance(node, _LeafNode):
            rid = _rid(node.rec)
            if rid and rid not in self._selected_ids:
                self._select_leaf_single(rid)
        menu = self._build_context_menu(node)
        menu.exec(global_pos)

    def _expand_all(self):
        self._cancel_inline_edit()
        self._collapsed.clear()
        self._populate()

    def _collapse_all(self):
        self._cancel_inline_edit()
        for key, node in self._group_nodes.items():
            self._collapsed[key] = True
        self._populate()

    # 键盘

    def _on_key_command(self, cmd):
        if cmd == "delete":
            self._delete_selected()
        elif cmd == "rename":
            if len(self._selected_ids) == 1:
                rid = next(iter(self._selected_ids))
                leaf = self._leaf_nodes.get(rid)
                if leaf is not None:
                    self._start_leaf_rename(leaf)
        elif cmd == "add_quick":
            self._quick_add_from_selection()
        elif cmd == "add_full":
            QTimer.singleShot(0, self._on_add)
        elif cmd == "escape":
            self._clear_selection()
        elif cmd in ("nav_left", "nav_right", "nav_up", "nav_down"):
            self._navigate(cmd[4:])
        elif cmd in ("undo", "redo"):
            self._run_history(cmd)
        elif cmd == "select_all":
            self._select_all_leaves()
        elif cmd == "zoom_fit":
            self.canvas.view.fit_to_view()
        elif cmd == "zoom_reset":
            self.canvas.view.reset_zoom()
        elif cmd == "zoom_in":
            self.canvas.view.zoom_in()
        elif cmd == "zoom_out":
            self.canvas.view.zoom_out()

    def _quick_add_from_selection(self):
        key = None
        if self._selected_group and self._selected_group[1] in self._group_nodes:
            key = self._selected_group[1]
        elif self._selected_ids:
            rid = (self._anchor_id if self._anchor_id in self._selected_ids
                   else sorted(self._selected_ids)[0])
            key = self._leaf_group_key.get(rid)
        if key is not None and key in self._group_nodes:
            self._begin_group_add(key)
        else:
            QTimer.singleShot(0, self._on_add)

    def _select_all_leaves(self):
        self._selected_ids = set(self._leaf_nodes.keys())
        self._selected_group = None
        self._selected_root = False
        first = next(iter(self._selected_ids), 0)
        self._anchor_id = first
        self._sync_node_states()

    def _navigate(self, direction):
        ids = [_rid(n.rec) for n in self._leaf_order]
        if self._selected_ids:
            if direction == "left":
                rid = (self._anchor_id if self._anchor_id in self._selected_ids
                       else sorted(self._selected_ids)[0])
                key = self._leaf_group_key.get(rid)
                node = self._group_nodes.get(key)
                if node is not None:
                    self._select_group(key)
                    self._ensure_visible(node)
                return
            if len(self._selected_ids) == 1:
                rid = next(iter(self._selected_ids))
                if rid in ids:
                    i = ids.index(rid)
                    j = i - 1 if direction == "up" else (
                        i + 1 if direction == "down" else -1)
                    if 0 <= j < len(ids):
                        self._select_leaf_single(ids[j])
                        self._ensure_visible(self._leaf_nodes.get(ids[j]))
                        return
                    key = self._leaf_group_key.get(rid)
                    if key in self._group_order and direction in ("up", "down"):
                        gi = self._group_order.index(key) + (
                            -1 if direction == "up" else 1)
                        if 0 <= gi < len(self._group_order):
                            nk = self._group_order[gi]
                            self._select_group(nk)
                            self._ensure_visible(self._group_nodes.get(nk))
                            return
            return
        if self._selected_group:
            key = self._selected_group[1]
            if direction == "left":
                self._select_root()
                if self._root_node is not None:
                    self._ensure_visible(self._root_node)
                return
            if direction == "right":
                if self._collapsed.get(key):
                    self._collapsed[key] = False
                    self._populate()
                leaves = self._group_leaves.get(key) or []
                if leaves:
                    rid = _rid(leaves[0].rec)
                    self._select_leaf_single(rid)
                    self._ensure_visible(leaves[0])
                return
            keys = self._group_order
            if key in keys:
                i = keys.index(key) + (-1 if direction == "up" else 1)
                if 0 <= i < len(keys):
                    nk = keys[i]
                    self._select_group(nk)
                    self._ensure_visible(self._group_nodes.get(nk))
            return
        if self._selected_root:
            if direction in ("down", "right") and self._group_order:
                nk = self._group_order[0]
                self._select_group(nk)
                self._ensure_visible(self._group_nodes.get(nk))
            elif direction == "up" and self._group_order:
                nk = self._group_order[-1]
                self._select_group(nk)
                self._ensure_visible(self._group_nodes.get(nk))
            return
        if self._group_order:
            if direction == "up":
                nk = self._group_order[-1]
                self._select_group(nk)
                self._ensure_visible(self._group_nodes.get(nk))
            else:
                self._select_root()
                if self._root_node is not None:
                    self._ensure_visible(self._root_node)

    def _ensure_visible(self, node):
        if node is not None:
            self.canvas.view.ensureVisible(node, 60, 60)

    # 导出 / 大纲

    def _outline_text(self) -> str:
        rows = self._rows or []
        period_text, _s, _e = self._period()
        total_h = sum(float(r.get("hours") or 0) for r in rows)
        lines = ["%s工作总览（%d 项 %sh）"
                 % (period_text, len(rows), fmt_hours(total_h))]
        for key, label, _color, recs in self._group(rows) if rows else []:
            hours = sum(float(r.get("hours") or 0) for r in recs)
            lines.append("  %s（%d 项 %sh）"
                         % (label, len(recs), fmt_hours(hours)))
            for rec in recs:
                lines.append("    - %s（%sh，%d%%，%s）" % (
                    rec.get("title") or "（无标题）",
                    fmt_hours(rec.get("hours")),
                    int(rec.get("progress") or 0),
                    rec.get("status") or ""))
        return "\n".join(lines)

    def _copy_outline(self):
        text = self._outline_text()
        QApplication.clipboard().setText(text)
        show_info_bar("导图大纲已复制到剪贴板", "success",
                      parent=self.window(), duration=2000)

    def _export_png(self, path) -> bool:
        if not path:
            return False
        rect = self.canvas.view.content_bounds
        if rect.width() <= 0 or rect.height() <= 0 or not self._rows:
            return False
        max_dim = 8000.0
        scale = min(2.0, max_dim / max(rect.width(), rect.height()))
        scale = max(0.15, scale)
        w = max(1, int(math.ceil(rect.width() * scale)))
        h = max(1, int(math.ceil(rect.height() * scale)))
        try:
            img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
            gray, _mm = theme_tokens()
            img.fill(QColor(gray["surface"]))
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            self.canvas.view._scene.render(
                p, QRectF(0, 0, w, h), rect,
                Qt.AspectRatioMode.KeepAspectRatio)
            p.end()
            return bool(img.save(path))
        except Exception:
            return False

    def _on_export_png(self):
        name = "工作留痕思维导图_%s.png" % iso(QDate.currentDate())
        path, _ok = QFileDialog.getSaveFileName(
            self.window(), "导出思维导图 PNG", name, "PNG 图片 (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        if self._export_png(path):
            show_info_bar("已导出 PNG：%s" % path, "success",
                          parent=self.window(), duration=2500)
        else:
            show_info_bar("导出失败，当前没有可导出的内容", "warning",
                          parent=self.window(), duration=3000)


__all__ = ["MindmapPage"]
