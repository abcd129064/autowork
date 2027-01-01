# -*- coding: utf-8 -*-
"""连接诊断共用主体，支持检查应用异常、连接记录和进程退出。"""

import os
from datetime import datetime, timedelta

from PySide6.QtCore import Qt, QSignalBlocker, QThreadPool, QTimer, Signal, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPalette
from PySide6.QtWidgets import (QApplication, QDialog, QHBoxLayout, QLabel, QSplitter,
                               QStackedWidget, QTableWidgetItem, QVBoxLayout, QWidget)
from qfluentwidgets import (Action, CheckBox, ComboBox, FluentIcon, MenuAnimationType,
                            Pivot, PlainTextEdit, PushButton, RoundMenu, SearchLineEdit,
                            StrongBodyLabel, ToolButton, isDarkTheme, qconfig)

from core.app_paths import get_app_dir
from core.design_tokens import (ACCENT_FALLBACK, DIALOG_SIZE, SEMANTIC, UI_V2, WINDOW_MIN_H,
                                WINDOW_MIN_W, darken, lighten, ui_color)
from core.diagnostic_logs import (LOG_NAME, DiagnosticReader, aggregate_stats, is_conn_fail_record,
                                  is_success_record, load_all_records, log_signature, parse_log_text)
from core.flow_widgets import make_flow_toolbar
from core.perf import is_animation_enabled, apply_table_smooth_mode
from core.record_metrics import format_rate_pct, pager_text, pages_of
from core.table_shortcuts import bind_refresh_shortcut
from core.theme_qss import apply_window_qss
from windows.record_widgets import RecordTable


_SIZE = UI_V2['size']
_SPACE = UI_V2['space']
_PAGE_SIZE = 100
_COLUMNS = (
    ('ts', '时间', _SIZE['resolver']),
    ('level', '级别', _SIZE['cand_list']),
    ('op', '来源', _SIZE['field_narrow']),
    ('msg', '消息', _SIZE['field_wide']),
    ('etype', '错误类型', _SIZE['field_mid']),
    ('host', '主机', _SIZE['field_mid']),
    ('user', '用户', _SIZE['button_min_w']),
    ('source', '来源文件', _SIZE['resolver']),
)
_TIME_RANGES = ['全部时间', '今天', '最近 1 小时', '最近 24 小时', '最近 7 天']
_LEVEL_TONES = {'ERROR': 'danger', 'FATAL': 'danger', 'CRITICAL': 'danger',
                'WARN': 'warning', 'WARNING': 'warning'}


def _level_color(level: str):
    """兼容 QT-ERROR 等带前缀的级别。"""
    return _LEVEL_TONES.get(level.upper().split('-')[-1])


class ConnDiagWidget(QWidget):
    """在独立窗口和嵌入页中共用同一份日志视图。"""

    _loaded = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._log_dir = os.path.join(get_app_dir(), 'logs')
        self._records = []
        self._filtered = []
        self._page = 1
        self._sort_column = -1
        self._descending = False
        self._signature = None
        self._reading = False
        self._pending_reload = False
        self._init_ui()
        qconfig.themeChanged.connect(self._refresh_colors)

        # 只在可见时检查文件状态。大日志解析交给线程池，控件始终在界面线程更新。
        self._loaded.connect(self._accept_records, Qt.ConnectionType.QueuedConnection)
        self._watch = QTimer(self)
        self._watch.setInterval(3000)
        self._watch.timeout.connect(self._reload_if_changed)
        self.reload()

    def showEvent(self, event):
        super().showEvent(event)
        self._reload_if_changed()
        self._watch.start()

    def hideEvent(self, event):
        self._watch.stop()
        super().hideEvent(event)

    def _apply_smooth_mode(self):
        for table in self.findChildren(RecordTable):
            apply_table_smooth_mode(table, panel='remote')

    def _init_ui(self):
        root = QVBoxLayout(self)
        pad = _SPACE['md']
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(_SPACE['xs'])
        top = QHBoxLayout()
        self._pivot = Pivot(self)
        self._pivot.addItem('detail', '明细')
        self._pivot.addItem('stats', '统计')
        self._pivot.setFixedWidth(_SIZE['resolver'])
        self._pivot.setCurrentItem('detail')
        self._pivot.currentItemChanged.connect(self._on_view_switch)
        top.addWidget(self._pivot)
        top.addStretch()

        self._open_dir_btn = PushButton(FluentIcon.FOLDER, '打开日志目录', self)
        self._open_dir_btn.clicked.connect(self._open_log_dir)
        top.addWidget(self._open_dir_btn)
        self._refresh_btn = PushButton(FluentIcon.SYNC, '刷新', self)
        self._refresh_btn.clicked.connect(self.reload)
        top.addWidget(self._refresh_btn)
        bind_refresh_shortcut(self, self.reload)
        root.addLayout(top)

        # 定时器合并连续输入。搜索范围包括模块名、文件名和调用栈。
        scroll, holder, bar = make_flow_toolbar(self)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setHorizontalSpacing(_SPACE['sm'])
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._apply_filter)
        self._search_edit = SearchLineEdit(holder)
        self._search_edit.setFixedWidth(_SIZE['field_wide'])
        self._search_edit.setPlaceholderText('主机、消息或堆栈')
        self._search_edit.textChanged.connect(lambda: self._search_timer.start(200))
        self._search_edit.searchSignal.connect(self._apply_filter)
        self._range_combo = ComboBox(holder)
        self._range_combo.addItems(_TIME_RANGES)
        self._range_combo.setFixedWidth(_SIZE['field_narrow'])
        self._range_combo.currentIndexChanged.connect(self._apply_filter)
        self._kind = ComboBox(holder)
        self._kind.addItems(['全部记录', '远程连接', '应用与系统', '异常退出', '警告'])
        self._kind.setFixedWidth(_SIZE['field_narrow'])
        self._kind.currentIndexChanged.connect(self._change_kind)
        self._sw_fail = CheckBox('只看失败', holder)
        self._sw_fail.toggled.connect(self._apply_filter)
        for control in (self._search_edit, self._range_combo, self._kind, self._sw_fail):
            control.setFixedHeight(_SIZE['control'])
            bar.addWidget(control)
        root.addWidget(scroll)
        self._toolbar = scroll

        self._stack = QStackedWidget(self)
        root.addWidget(self._stack, 1)
        self._init_detail()
        self._init_stats()
        self._apply_smooth_mode()

        foot = QHBoxLayout()
        self._lbl_info = QLabel('正在加载…', self)
        foot.addWidget(self._lbl_info, 1)
        self._copy_btn = PushButton(FluentIcon.COPY, '复制完整内容', self)
        self._copy_btn.clicked.connect(self._copy_selected_row)
        self._copy_btn.setEnabled(False)
        self._prev = ToolButton(FluentIcon.LEFT_ARROW, self)
        self._prev.setToolTip('上一页')
        self._prev.clicked.connect(lambda: self._show_page(self._page - 1))
        self._pager = QLabel(self)
        self._pager.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._next = ToolButton(FluentIcon.RIGHT_ARROW, self)
        self._next.setToolTip('下一页')
        self._next.clicked.connect(lambda: self._show_page(self._page + 1))
        self._detail_controls = (self._copy_btn, self._prev, self._pager, self._next)
        for widget in self._detail_controls:
            foot.addWidget(widget)
        root.addLayout(foot)

    def _init_detail(self):
        splitter = QSplitter(Qt.Orientation.Vertical, self)
        splitter.setChildrenCollapsible(False)
        self._table = RecordTable(splitter, _SIZE['table_row'], copy_slot=self._copy_selected_row)
        self._table.set_columns(_COLUMNS, expand=('msg',))
        header = self._table.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self._sort)
        self._table.currentCellChanged.connect(self._update_detail)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_row_menu)
        self._ctx_menu = RoundMenu(parent=self)
        copy_action = Action(FluentIcon.COPY, '复制完整内容', self)
        copy_action.triggered.connect(self._copy_selected_row)
        self._ctx_menu.addAction(copy_action)

        self._detail = PlainTextEdit(splitter)
        self._detail.setReadOnly(True)
        self._detail.setMinimumHeight(_SIZE['textarea'])
        self._detail.setPlaceholderText('没有匹配的日志')
        splitter.addWidget(self._table)
        splitter.addWidget(self._detail)
        splitter.setSizes([_SIZE['field_wide'], _SIZE['field_narrow']])
        self._stack.addWidget(splitter)

    def _init_stats(self):
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(_SPACE['sm'])

        def section(title, columns):
            box = QWidget(page)
            stack = QVBoxLayout(box)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(_SPACE['xs'])
            stack.addWidget(StrongBodyLabel(title, box))
            table = RecordTable(box, _SIZE['table_row'])
            table.set_columns(columns, expand=(columns[0][0],))
            stack.addWidget(table)
            return box, table

        # 错误汇总包含无主机的系统异常，设备表单独计算连接结果。
        top = QHBoxLayout()
        errors, self._errors = section('错误分布', (
            ('etype', '错误类型或来源', _SIZE['resolver']), ('count', '记录数', _SIZE['overview_card'])))
        self._retry_box, self._retries = section('重试分布', (
            ('host', '主机', _SIZE['resolver']), ('count', '重试次数', _SIZE['overview_card'])))
        top.addWidget(errors, 1)
        top.addWidget(self._retry_box, 1)
        layout.addLayout(top, 1)
        self._host_box, self._hosts = section('设备连接质量', (
            ('host', '主机', _SIZE['field_mid']), ('total', '连接数', _SIZE['button_min_w']),
            ('ok', '成功', _SIZE['progress']), ('fail', '失败', _SIZE['progress']),
            ('rate', '成功率', _SIZE['overview_card']), ('top', '主要错误', _SIZE['resolver']),
            ('time', '最近连接时间', _SIZE['resolver'])))
        self._hosts.cellDoubleClicked.connect(
            lambda row, col: self._jump_to_detail(self._hosts.item(row, 0).text()))
        layout.addWidget(self._host_box, 1)
        self._stack.addWidget(page)

    def _reload_if_changed(self):
        if not self._reading:
            sig = log_signature(self._log_dir)
            if sig != self._signature:
                self._read(sig)

    def reload(self):
        """手动刷新时忽略缓存，连续刷新只保留最后一次请求。"""
        if self._reading:
            self._pending_reload = True
            return
        self._reader = DiagnosticReader(self._log_dir)
        self._read(log_signature(self._log_dir))

    def _read(self, sig):
        reader = self._reader
        if sum(s[1] for s in sig if isinstance(s, tuple)) < 128 * 1024:
            self._accept_records(sig, reader.read(sig))
            return

        self._reading = True
        signal = self._loaded

        def read():
            try:
                data = reader.read(sig)
            except Exception as exc:
                data = str(exc)
            try:
                signal.emit(sig, data)
            except RuntimeError:
                pass

        QThreadPool.globalInstance().start(read)

    def _accept_records(self, signature, records):
        self._reading = False
        if self._pending_reload:
            self._pending_reload = False
            self.reload()
            return
        if isinstance(records, str):
            self._lbl_info.setText(f'读取日志失败，{records}')
            return
        self._signature = signature
        self._records = records
        self._apply_filter(keep_position=True)

    def _time_cutoff(self):
        idx = self._range_combo.currentIndex()
        now = datetime.now()
        if idx == 1:
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if idx >= 2:
            return now - timedelta(hours=(1, 24, 168)[idx - 2])
        return None

    def _change_kind(self):
        self._sw_fail.setVisible(self._stack.currentIndex() == 0 and self._kind.currentIndex() != 4)
        self._toolbar.refreshHeight()
        self._apply_filter()

    def _refresh_colors(self):
        self._apply_filter(keep_position=True)

    def _apply_filter(self, *args, keep_position=False):
        self._search_timer.stop()
        keyword = self._search_edit.text().strip().casefold()
        cutoff = self._time_cutoff()
        kind = self._kind.currentIndex()
        stats = self._stack.currentIndex() == 1
        only_fail = not stats and kind != 4 and self._sw_fail.isChecked()

        # 失败优先只用于默认排序。手动排序在分页前应用，复制和详情共用这个顺序。
        rows = []
        for r in self._records:
            if (only_fail and not r['fail']) or (cutoff and r['dt'] < cutoff):
                continue
            if kind in (1, 2):
                remote = r['op'].upper().startswith(('SSH', 'SFTP', 'RDP', 'FRP', 'PARAMIKO', 'CORE.FRP',
                                                      'UI.SSH', 'UI.SFTP', 'UI.RDP', 'UI.REMOTE'))
                if remote != (kind == 1):
                    continue
            if kind == 3 and not (r['level'] == 'QT-FATAL' or r['etype'] == 'AbnormalExit'
                                  or r['etype'] in ('ProcessExit', 'CrashExit', 'ExitCode')
                                  or '异常退出' in r['msg'] or '意外退出' in r['msg']):
                continue
            if kind == 4 and _level_color(r['level']) != 'warning':
                continue
            if keyword and keyword not in r['source'].casefold() and (
                    keyword not in self._record_full_text(r).casefold()):
                continue
            rows.append(r)

        failures = sum(r['fail'] for r in rows)
        self._lbl_info.setText(f'显示 {len(rows)} 条    失败 {failures} 条    共 {len(self._records)} 条')
        if stats:
            self._refresh_stats(rows)
            return
        if self._sort_column < 0:
            rows.sort(key=lambda r: (not r['fail'], -r['seq']))
        else:
            key = _COLUMNS[self._sort_column][0]
            if key == 'ts':
                key = 'dt'
            rows.sort(key=lambda r: r[key], reverse=self._descending)

        # 自动刷新时保留正在查看的记录，避免阅读长堆栈时跳回第一行。
        previous = self._current() if keep_position else None
        self._filtered = rows
        page = self._page if keep_position else 1
        selected = 0
        if previous is not None and (self._page > 1 or self._table.currentRow() > 0 or self._detail.hasFocus()):
            for index, record in enumerate(rows):
                if record['raw'] == previous['raw'] and record['detail'] == previous['detail']:
                    page, selected = divmod(index, _PAGE_SIZE)
                    page += 1
                    break
        self._show_page(page, selected)

    def _sort(self, column):
        if column != self._sort_column:
            self._sort_column, self._descending = column, False
        elif not self._descending:
            self._descending = True
        else:
            self._sort_column = -1
        order = Qt.SortOrder.DescendingOrder if self._descending else Qt.SortOrder.AscendingOrder
        self._table.sortByColumn(self._sort_column, order)
        self._apply_filter()

    def _show_page(self, page, selected=0):
        total = len(self._filtered)
        pages = pages_of(total, _PAGE_SIZE)
        self._page = max(1, min(pages, page))
        start = (self._page - 1) * _PAGE_SIZE
        rows = self._filtered[start:start + _PAGE_SIZE]
        self._prev.setEnabled(self._page > 1)
        self._next.setEnabled(self._page < pages)
        self._pager.setText(pager_text(self._page, total, _PAGE_SIZE))

        table = self._table
        with QSignalBlocker(table):
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                for col, (key, _, _) in enumerate(_COLUMNS):
                    text = r[key]
                    if key == 'host' and r['port']:
                        text += ':' + r['port']
                    tone = _level_color(r['level']) if key == 'level' else None
                    self._fill_cell(table, i, col, text, tone)
            if rows:
                table.setCurrentCell(selected, 0)
        self._update_detail()

    @staticmethod
    def _record_full_text(r):
        return '\n'.join([r['raw'], *r['detail']])

    def _current(self):
        row = self._table.currentRow()
        index = (self._page - 1) * _PAGE_SIZE + row
        if row >= 0 and index < len(self._filtered):
            return self._filtered[index]
        return None

    def _update_detail(self):
        r = self._current()
        self._copy_btn.setEnabled(r is not None)
        text = f"{r['source']}\n{self._record_full_text(r)}" if r else ''
        if self._detail.toPlainText() != text:
            self._detail.setPlainText(text)

    def _copy_selected_row(self):
        r = self._current()
        if r is not None:
            QApplication.clipboard().setText(self._record_full_text(r))
            self._lbl_info.setText('已复制完整内容')

    def _show_row_menu(self, pos):
        index = self._table.indexAt(pos)
        if index.isValid():
            self._table.setCurrentIndex(index)
            animation = MenuAnimationType.DROP_DOWN if is_animation_enabled() else MenuAnimationType.NONE
            self._ctx_menu.exec_(self._table.viewport().mapToGlobal(pos), aniType=animation)

    def _open_log_dir(self):
        if not os.path.isdir(self._log_dir):
            self._lbl_info.setText('日志目录不存在')
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(self._log_dir)):
            self._lbl_info.setText('打开日志目录失败')

    def _on_view_switch(self, route_key):
        # 只看失败会排除所有成功样本，因此统计页不使用这个开关。
        detail = route_key == 'detail'
        self._stack.setCurrentIndex(0 if detail else 1)
        for control in self._detail_controls:
            control.setVisible(detail)
        self._sw_fail.setVisible(detail and self._kind.currentIndex() != 4)
        self._toolbar.refreshHeight()
        self._apply_filter()

    @staticmethod
    def _fill_cell(table, row, col, text, tone=None, number=False):
        item = QTableWidgetItem(str(text))
        if tone:
            color = SEMANTIC[tone]
            item.setForeground(QColor(lighten(color, 0.42) if isDarkTheme() else darken(color, 0.22)))
        if number:
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        table.setItem(row, col, item)

    def _refresh_stats(self, rows):
        stats = aggregate_stats(rows)
        for table, data, tone in ((self._errors, stats['etypes'], 'danger'),
                                  (self._retries, stats['retries'], 'warning')):
            table.setRowCount(len(data))
            for row, (label, count) in enumerate(data):
                self._fill_cell(table, row, 0, label)
                self._fill_cell(table, row, 1, count, tone, number=True)
        self._retry_box.setVisible(bool(stats['retries']))

        self._host_box.setVisible(bool(stats['hosts']))
        self._hosts.setRowCount(len(stats['hosts']))
        for row, host in enumerate(stats['hosts']):
            rate = host['rate']
            tone = 'danger' if rate < 0.6 else 'warning' if rate < 0.9 else 'success'
            self._fill_cell(self._hosts, row, 0, host['host'])
            for col, name in enumerate(('total', 'ok', 'fail'), 1):
                color = 'danger' if name == 'fail' and host[name] else None
                self._fill_cell(self._hosts, row, col, host[name], color, number=True)
            pct = format_rate_pct(host['ok'], host['total'])
            self._fill_cell(self._hosts, row, 4, pct, tone, number=True)
            self._fill_cell(self._hosts, row, 5, host['top_etype'])
            self._fill_cell(self._hosts, row, 6, host['last_ts'])

    def _jump_to_detail(self, host):
        self._search_edit.setText(host)
        self._sw_fail.setChecked(False)
        self._pivot.setCurrentItem('detail')


class ConnDiagPanel(QDialog):
    """设置页打开的独立窗口，沿用原有表格和刷新入口。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        apply_window_qss(self)
        self._apply_palette()
        qconfig.themeChanged.connect(self._apply_palette)
        self.setWindowTitle("连接诊断")
        self.resize(*DIALOG_SIZE['L'])
        self.setMinimumSize(WINDOW_MIN_W, WINDOW_MIN_H)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._body = ConnDiagWidget(self)
        lay.addWidget(self._body)
        # 兼容旧引用
        self._table = self._body._table

    def _apply_palette(self):
        # 独立弹窗没有主窗口的云母底色。只改外壳，嵌入式视图继续沿用宿主背景。
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(ui_color('page', isDarkTheme())))
        palette.setColor(QPalette.ColorRole.WindowText, QColor(ui_color('body', isDarkTheme())))
        self.setPalette(palette)

    def _apply_smooth_mode(self):
        """转发到内嵌 widget；保留此方法是为了让旧调用方无需改导入。"""
        self._body._apply_smooth_mode()

    def reload(self):
        """转发到内嵌 widget 的 reload，供旧入口沿用同一套调用方式。"""
        self._body.reload()


if __name__ == '__main__':
    # 独立调试：python -m windows.remote_session.conn_diag_panel
    import sys
    from qfluentwidgets import setTheme, Theme, setThemeColor

    def _debug_theme_color():
        """调试入口读取配置门面主题强调色。"""
        try:
            from core import app_settings
            return app_settings.get("theme_color", ACCENT_FALLBACK)
        except Exception:
            return ACCENT_FALLBACK

    app = QApplication(sys.argv)
    setTheme(Theme.DARK, save=False)
    setThemeColor(_debug_theme_color(), lazy=True, save=False)
    win = ConnDiagPanel()
    win.show()
    sys.exit(app.exec())
