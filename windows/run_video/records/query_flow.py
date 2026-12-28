# -*- coding: utf-8 -*-
"""RecordsPage 查询/分页/四态状态机与自动刷新 mixin。"""

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from database import ledger_db
from core.utils import show_info_bar
from windows.run_video.records.query_state import (
    page_text, clamp_page, pages_of, total_text)


class QueryFlowMixin:
    """负责加载触发、分页、指纹自动刷新与四态切换，controller 持有全部 worker。"""

    # ---- 加载触发与分页 ----

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_loaded_once", False):
            self._loaded_once = True
            self._load()
        if ledger_db.auto_refresh_enabled():
            self._sync_auto_timer()
            self._auto_refresh_tick()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._auto_timer.stop()

    def _on_refresh(self):
        self._manual_refresh = True
        self._load()

    def refresh_async(self):
        self._load()

    def _step_page(self, delta: int):
        new_page = self._page_no + delta
        if 1 <= new_page <= pages_of(self._total, self._page_size):
            self._page_no = new_page
            self._load()

    def _load(self):
        self._update_source_label()
        self._controller.load_signers()
        filters = self._current_filters()
        self._seq += 1
        self._controller.query(filters, self._page_no, self._page_size, self._seq)
        self._stats_seq += 1
        self._controller.count_by_category(filters["date_from"], filters["date_to"], self._stats_seq)
        self._load_in_flight = True
        self._load_error = ""
        # 与售后一致只切禁用不改文案：改「刷新中…」会在固定宽容器里挤宽按钮并推挤左侧按钮位移
        self._btn_refresh.setEnabled(False)
        if not self._rows:
            self._lbl_stats.setText("正在查询…")  # 空表加载中清掉上一轮旧状态文案
        self._skeleton.begin()
        self._sync_view_state()

    def _finish_load_buttons(self):
        self._load_in_flight = False
        self._btn_refresh.setEnabled(True)

    # ---- 四态状态机（有行永远保表不闪旧数据） ----

    def _sync_view_state(self):
        if self._rows:
            self._skeleton.end()
            self._table_stack.setCurrentWidget(self._table)
            return
        if self._load_in_flight or (not self._loaded_once_done and not self._load_error):
            # 首次加载在途保留空表，TableSkeleton 150ms 后画骨架灰行
            self._table_stack.setCurrentWidget(self._table)
            return
        self._skeleton.end()
        self._table_stack.setCurrentWidget(self._state_panel)
        if self._load_error:
            self._state_panel.show_state(
                "记录加载失败", "数据库暂不可用，已保留当前筛选条件",
                primary=("重试", self._on_refresh))
        elif self._has_non_default_filter():
            self._state_panel.show_state(
                "未找到匹配记录", "当前日期范围或筛选条件下没有跑视频记录",
                primary=("清除筛选", lambda: self._apply_filter_preset("今天")),
                secondary=("查看全部记录", lambda: self._apply_filter_preset("全部")))
        else:
            self._state_panel.show_state(
                "暂无跑视频记录", "当前还没有已保存的跑视频台账",
                primary=("填写录入", self._goto_entry_page))

    def _has_non_default_filter(self) -> bool:
        f = self._current_filters()
        return any(f[k] for k in ("category", "kind", "signer", "keyword", "repro")) or self._date_mode_combo.currentText() != "今天"

    def _goto_entry_page(self):
        host = getattr(self, "_hub_container", None)
        if host is not None and getattr(host, "entry_page", None) is not None:
            host.switchTo(host.entry_page)
            return
        win = self.window()
        entry = getattr(win, "entry_page", None) or getattr(getattr(win, "hub", None), "entry_page", None)
        if entry is not None and hasattr(win, "switchTo"):
            win.switchTo(entry)

    # ---- 查询 / 候选 / 指标卡回调 ----

    def _on_signers_ready(self, signers):
        cur = self._signer_combo.currentText().strip()
        w = self._signer_combo
        w.blockSignals(True)
        w.clear()
        w.addItem("全部署名")
        w.addItems([s for s in (signers or []) if s and s != "全部署名"])
        if cur:
            w.setCurrentIndex(max(0, w.findText(cur)))
        w.blockSignals(False)

    def _on_loaded(self, result, seq=None):
        if seq is not None and seq != self._seq:
            return
        self._update_source_label()
        self._finish_load_buttons()
        if not result:
            self._sync_view_state()
            return
        self._total, self._rows = result
        self._loaded_once_done = True
        self._load_error = ""
        self._populate()
        self._page_no = clamp_page(self._page_no, self._total, self._page_size)
        self._lbl_page.setText(page_text(self._page_no, self._total, self._page_size))
        ctl = getattr(self, "_batch_ctl", None)
        if ctl is not None:
            ctl.refresh_count_label(force=True)
        else:
            self._lbl_stats.setText(total_text(self._total))
        self._btn_prev.setEnabled(self._page_no > 1)
        self._btn_next.setEnabled(self._page_no < pages_of(self._total, self._page_size))
        self._sync_view_state()
        if self._manual_refresh:
            self._manual_refresh = False
            show_info_bar(f"已刷新，共 {self._total} 条记录", "success", title="刷新", parent=self, duration=2500)
        pv = self._preserve_view
        if pv is not None:
            self._preserve_view = None
            self._restore_view(pv)

    def _on_load_error(self, msg, seq=None):
        if seq is not None and seq != self._seq:
            return
        self._finish_load_buttons()
        self._load_error = str(msg or "查询失败")
        self._skeleton.end()
        was_manual = self._manual_refresh
        self._manual_refresh = False
        self._sync_view_state()
        if not self._rows:
            self._lbl_stats.setText("加载失败")
            self._btn_prev.setEnabled(False)
            self._btn_next.setEnabled(False)
        if was_manual:
            show_info_bar(msg, "error", title="刷新失败", parent=self, duration=4000)

    def _on_stats_loaded(self, counts, seq=None):
        if seq is None or seq == self._stats_seq:
            for key, lbl in self._cards.items():
                lbl.setText(str(counts.get(key, 0)))

    # ---- 自动刷新指纹 ----

    def _sync_auto_timer(self):
        try:
            enabled, interval = ledger_db.auto_refresh_enabled(), ledger_db.auto_refresh_interval()
        except Exception:
            enabled, interval = False, 30
        self._auto_timer.setInterval(int(interval) * 1000)
        should = enabled and self.isVisible()
        if should and not self._auto_timer.isActive():
            self._auto_timer.start()
        elif not should and self._auto_timer.isActive():
            self._auto_timer.stop()

    def _auto_refresh_tick(self):
        if QApplication.activeModalWidget() is not None:
            return
        if self._controller.is_running("query_worker", "mutate_worker", "del_worker", "auto_worker"):
            return
        self._controller.check_fingerprint()

    def _on_fingerprint(self, fp):
        if fp is None:
            return
        fp = tuple(fp)
        if self._last_fingerprint is None:
            self._last_fingerprint = fp
            return
        if fp == self._last_fingerprint:
            return
        self._last_fingerprint = fp
        self._preserve_view = self._capture_view()
        self._load()

    def _capture_view(self) -> int:
        sb = self._table.verticalScrollBar()
        return sb.value() if sb is not None else 0

    def _restore_view(self, offset: int):
        def _apply():
            try:
                sb = self._table.verticalScrollBar()
                if sb is not None:
                    sb.setValue(min(int(offset or 0), sb.maximum()))
            except Exception:
                pass
        QTimer.singleShot(0, _apply)


__all__ = ["QueryFlowMixin"]
