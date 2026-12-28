# -*- coding: utf-8 -*-
"""连接诊断面板：数据源：core.conn_logger 写出的 logs/autowork_conn.log 及归档文件，纯文本解析，无文件监听：打开面板加载一次 + 手动「刷新」重新读取即可。"""

import os
import re
import subprocess
from collections import Counter
from datetime import datetime, timedelta

from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QApplication, QAbstractItemView, QHeaderView, QTableWidgetItem,
    QStackedWidget, QScrollArea, QWidget, QFrame, QTableWidget)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QShortcut, QKeySequence
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    ComboBox, SwitchButton, FluentIcon, RoundMenu, Action,
    MenuAnimationType, isDarkTheme, Pivot)

from core.app_paths import get_app_dir
from core.perf import is_animation_enabled, apply_table_smooth_mode
from core.theme_qss import apply_window_qss


def _popup_ani_type():
    """按主界面「性能选项-动画效果」开关决定菜单弹出动画类型。取不到配置时按"开"处理：动画是锦上添花，不该因为读配置失败就禁用。"""
    return (MenuAnimationType.DROP_DOWN if is_animation_enabled()
            else MenuAnimationType.NONE)


# 日志解析

# 日志文件名固定：归档直接拼 .1/.2/.3，改名会同时丢掉历史归档
LOG_NAME = 'autowork_conn.log'

# 主记录行：ts | LEVEL | [OP] 剩余部分整行匹配主记录；展开多行的调用栈不满足此正则，会走下面的续行分支
_LINE_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}) \| (\S+) \| \[([^\]]*)\]\s?(.*)$')
# 目标段：host:port [user=xxx]目标段只认 host:port 形式，user= 可选；主机名里出现 '|' 即视为无目标
_TARGET_RE = re.compile(r'^(\S+):(\d+)(?:\s+user=(\S+))?$')
# 错误类型：纯标识符，用于区分 "[OP] target | ErrType | msg" 与 "[OP] target | msg"
_ETYPE_RE = re.compile(r'^[A-Za-z_][\w.]*$')

# 视为失败的级别用后缀匹配而不是全等，是为了兼容 QT-ERROR / SSH-FATAL 这类带前缀的级别
_FAIL_SUFFIXES = ('ERROR', 'FATAL', 'CRITICAL')


def _is_fail_level(level: str) -> bool:
    """级别是否算失败：只认 ERROR/FATAL/CRITICAL 及其带前缀变体。WARN 不算失败：重试前常先打警告，把它计入失败会虚高失败率。"""
    lv = level.upper()
    return any(lv == s or lv.endswith('-' + s) for s in _FAIL_SUFFIXES)


def parse_log_text(text: str, source: str):
    """解析单个日志文件文本 → 记录列表。"""
    records = []
    cur = None
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if m:
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            ts_s, level, op, rest = m.groups()
            host = port = user = etype = ''
            # rest 形如 "host:port user=x | ErrType | msg"，无目标时以 '|' 开头
            rest = rest.strip()
            if rest.startswith('|'):
                body = [p.strip() for p in rest[1:].split(' | ')]
            else:
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                segs = rest.split(' | ')
                tm = _TARGET_RE.match(segs[0].strip())
                if tm:
                    host, port, user = tm.group(1), tm.group(2), tm.group(3) or ''
                body = [p.strip() for p in segs[1:]]
            msg = ' | '.join(body)
            # 错误类型仅当有 2 段以上且首段为异常标识符时提取
            if len(body) >= 2 and _ETYPE_RE.match(body[0]):
                etype, msg = body[0], ' | '.join(body[1:])
            # 时间戳坏掉也不能丢记录：用 datetime.min 让它排到最旧，内容仍可见
            try:
                dt = datetime.strptime(ts_s, '%Y-%m-%d %H:%M:%S.%f')
            except ValueError:
                dt = datetime.min
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            cur = {
                'ts': ts_s, 'dt': dt, 'level': level, 'op': op,
                'host': host, 'port': port, 'user': user,
                'etype': etype, 'msg': msg, 'detail': [],
                'source': source, 'raw': line,
                'fail': _is_fail_level(level),
            }
            records.append(cur)
        elif cur is not None:
            # 缩进续行归属上一条记录
            cur['detail'].append(line)
    return records


def load_all_records(log_dir: str):
    """按从旧到新顺序读取归档+ 当前日志，合并为全局时序列表。单文件读取失败直接跳过：归档可能正被写或被杀软占用，不能因此让整个面板打不开；seq 在合并后统一编号，供表格的稳定倒序使用。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    base = os.path.join(log_dir, LOG_NAME)
    files = [f'{base}.{i}' for i in (3, 2, 1)] + [base]
    records = []
    for path in files:
        if not os.path.isfile(path):
            continue
        # 读失败只跳过该文件，保留其余归档的可诊断性
        try:
            # 用 with 打开文件读写，离开块自动关句柄不怕忘记释放
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                text = f.read()
        except Exception:
            continue
        records.extend(parse_log_text(text, os.path.basename(path)))
    # 全局序号：排序时用 -seq 即可得到"最新在前"，不必比较残缺时间
    for i, r in enumerate(records):
        r['seq'] = i
    return records


# 统计聚合
# 成功/失败/重试判定依据：
# 成功: INFO 且 msg 含「连接成功」
# 失败: fail 级别且 msg 含「连接失败」
# 重试: msg 含「将重试」

_SUCCESS_MARK = '连接成功'
_FAIL_MARK = '连接失败'
_RETRY_MARK = '将重试'


def is_success_record(r) -> bool:
    """成功 = 非失败级别 + 消息含「连接成功」；两个条件缺一不可。"""
    return (not r['fail']) and _SUCCESS_MARK in r['msg']


def is_conn_fail_record(r) -> bool:
    """连接失败 = 失败级别 + 消息含「连接失败」，用于把重试和其他错误区分开。"""
    return r['fail'] and _FAIL_MARK in r['msg']


def aggregate_stats(records):
    """对记录列表聚合连接质量统计：total 统计的是"有目标主机"的记录，因此 ok/fail 不一定等于 total：超时、认证失败等也算 total，但没有落在成功或连接失败的标记里。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    by_host = {}
    etypes = Counter()
    retries = Counter()
    for r in records:
        host = r['host']
        # 重试先于主机判空：某些重试日志没带目标串，但重试次数仍要算
        if _RETRY_MARK in r['msg']:
            if host:
                retries[host] += 1
        # 无主机的 QT-FATAL 等记录只参与重试统计，进设备表会把主机名画成空行
        if not host:
            continue
        # 连续完成中间变量计算以及数值累计，每一步都在为下一句做铺垫
        h = by_host.setdefault(host, {
            'host': host, 'total': 0, 'ok': 0, 'fail': 0,
            'etypes': Counter(), 'last_dt': None, 'last_ts': '',
        })
        h['total'] += 1
        if is_success_record(r):
            h['ok'] += 1
        if is_conn_fail_record(r):
            # 把这几项的统计值一起累加起来，后面统一取总数
            h['fail'] += 1
            et = r['etype'] or '(未标注)'
            h['etypes'][et] += 1
            etypes[et] += 1
        if r['dt'] > (h['last_dt'] or datetime.min):
            h['last_dt'], h['last_ts'] = r['dt'], r['ts']
    hosts = []
    for h in by_host.values():
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        rate = h['ok'] / h['total'] if h['total'] else 0.0
        top = h['etypes'].most_common(1)
        hosts.append({
            'host': h['host'], 'total': h['total'], 'ok': h['ok'],
            'fail': h['fail'], 'rate': rate,
            'top_etype': (f"{top[0][0]} ×{top[0][1]}" if top else '—'),
            'last_ts': h['last_ts'],
        })
    # 成功率升序；同率按失败数降序，最后用主机名保证排序稳定
    hosts.sort(key=lambda h: (h['rate'], -h['fail'], h['host']))
    return {
        'hosts': hosts,
        'etypes': etypes.most_common(),
        'retries': retries.most_common(),
    }


# 面板窗口

# 表格列：(表头, 宽度)；宽度只是初始值，用户可拖动，最后一列自动铺满
_COLUMNS = [
    ("时间", 150),
    ("级别", 70),
    ("操作", 60),
    ("主机", 150),
    ("用户", 80),
    ("错误类型", 150),
    ("消息", 420),
    ("来源文件", 130),
]

# 索引与 _time_cutoff 的分支一一对应，增删项必须同步改那个方法
_TIME_RANGES = ["全部时间", "今天", "最近 1 小时", "最近 24 小时", "最近 7 天"]

# 只为失败和警告着色；INFO/DEBUG 沿用默认前景，避免整表花掉
_LEVEL_COLORS = {
    'ERROR': QColor(229, 57, 53),
    'FATAL': QColor(229, 57, 53),
    'CRITICAL': QColor(229, 57, 53),
    'WARN': QColor(245, 124, 0),
}


def _level_color(level: str):
    """级别着色，深色主题略微提亮。深色下提亮是因为原色在暗底上对比不足；先 split('-') 再查表，让 QT-ERROR 这类带前缀的级别也能命中同一套颜色。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    key = level.upper().split('-')[-1]
    color = _LEVEL_COLORS.get(key)
    if color is None:
        return None
    if isDarkTheme() and key in ('ERROR', 'FATAL', 'CRITICAL'):
        return QColor(255, 112, 108)
    if isDarkTheme():
        return QColor(255, 183, 77)
    return color


class ConnDiagWidget(QWidget):
    """连接诊断主体，可直接嵌入 RemoteHub 等容器。从独立窗口抽成 widget，是为了让"设置页弹窗"与"远程会话内页"复用同一套逻辑；两者只在承载容器上不同。"""

    def __init__(self, parent=None):
        """建立三个缓存字段并加载一次日志，构造期不做任何网络操作。"""
        super().__init__(parent)

        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        self._records = []      # 全量记录
        self._filtered = []     # 当前过滤后的记录
        self._stats_dirty = True  # 统计数据待重建
        self._log_dir = os.path.join(get_app_dir(), 'logs')

        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self._init_ui()
        self.reload()

    def _apply_smooth_mode(self):
        """按当前生效的平滑滚动设置刷新表格。设置页改完开关会回调到这里，不必重开面板才生效。"""
        apply_table_smooth_mode(self._table, panel="remote")

    # UI 构建

    def _init_ui(self):
        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 8)
        root.setSpacing(8)

        # 工具栏
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)

        # 明细 / 统计视图切换：用 Pivot 与远程会话其他页保持同一种导航语汇
        self._pivot = Pivot(self)
        self._pivot.addItem('detail', '明细')
        self._pivot.addItem('stats', '统计')
        self._pivot.setCurrentItem('detail')
        self._pivot.currentItemChanged.connect(self._on_view_switch)
        toolbar.addWidget(self._pivot)

        # 搜索只做客户端过滤；日志已全量在内存，再查一次文件反而更慢
        self._search_edit = SearchLineEdit(self)
        self._search_edit.setPlaceholderText("设备过滤：host / snk / 关键词")
        self._search_edit.setFixedWidth(240)
        self._search_edit.searchSignal.connect(lambda _t: self._apply_filter())
        self._search_edit.returnPressed.connect(self._apply_filter)
        toolbar.addWidget(self._search_edit)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        toolbar.addWidget(QLabel("时间:", self))
        self._range_combo = ComboBox(self)
        self._range_combo.addItems(_TIME_RANGES)
        self._range_combo.setFixedWidth(120)
        self._range_combo.currentIndexChanged.connect(lambda _i: self._apply_filter())
        toolbar.addWidget(self._range_combo)

        toolbar.addWidget(QLabel("只看失败:", self))
        # 开关文案必须显式设置：默认 ON/OFF 会在中文界面里露英文
        self._sw_fail = SwitchButton(self)
        self._sw_fail.setOnText("开")
        self._sw_fail.setOffText("关")
        self._sw_fail.checkedChanged.connect(lambda _c: self._apply_filter())
        toolbar.addWidget(self._sw_fail)

        toolbar.addStretch(1)

        # 先把界面控件准备好，再接着处理显示文案，几步连着做完
        self._refresh_btn = PushButton(FluentIcon.SYNC, "刷新", self)
        self._refresh_btn.setToolTip("重新读取日志文件及归档")
        self._refresh_btn.clicked.connect(self.reload)
        toolbar.addWidget(self._refresh_btn)

        # 连续完成界面控件以及信号回调，每一步都在为下一句做铺垫
        self._open_dir_btn = PushButton(FluentIcon.FOLDER, "打开日志目录", self)
        self._open_dir_btn.clicked.connect(self._open_log_dir)
        toolbar.addWidget(self._open_dir_btn)

        root.addLayout(toolbar)

        # 明细 / 统计堆叠视图
        self._stack = QStackedWidget(self)
        root.addWidget(self._stack, 1)

        # 页 0：明细表格
        self._table = TableWidget(self)
        # 滚动模式跟随全局性能开关，远程会话各表共用同一套平滑策略
        apply_table_smooth_mode(self._table, panel="remote")
        self._table.setColumnCount(len(_COLUMNS))
        self._table.setHorizontalHeaderLabels([c[0] for c in _COLUMNS])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_row_menu)

        # 只传父对象默认仍是 WindowShortcut，必须显式设上下文才能让 Ctrl+C 只在表格内焦点时触发
        sc_copy = QShortcut(QKeySequence.StandardKey.Copy, self._table)
        sc_copy.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        sc_copy.activated.connect(self._copy_selected_row)

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for i, (_, w) in enumerate(_COLUMNS):
            self._table.setColumnWidth(i, w)

        self._stack.addWidget(self._table)

        # 页 1：统计视图。容器只建一次，内容由 _refresh_stats 按需重建用滚动区而不是整页替换：设备多时统计表会超出窗口高度
        self._stats_body = QVBoxLayout()
        self._stats_body.setContentsMargins(0, 0, 6, 0)
        self._stats_body.setSpacing(8)
        self._stats_body.addStretch(1)
        holder = QWidget(self._stack)
        holder.setLayout(self._stats_body)
        scroll = QScrollArea(self._stack)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(holder)
        self._stack.addWidget(scroll)

        # 底部状态栏：左侧计数与右侧操作提示各更新各的，互不覆盖
        status = QHBoxLayout()
        self._lbl_info = QLabel("正在加载...", self)
        status.addWidget(self._lbl_info)
        status.addStretch(1)
        self._lbl_hint = QLabel("失败记录置顶　右键行可复制完整内容", self)
        self._lbl_hint.setStyleSheet("color: gray;")
        status.addWidget(self._lbl_hint)
        root.addLayout(status)

        # 右键菜单预构建：右键只 exec，避免每次现建造成首帧闪烁
        menu = RoundMenu(parent=self)
        act_copy = Action(FluentIcon.COPY, "复制完整内容", self)
        act_copy.triggered.connect(self._copy_selected_row)
        menu.addAction(act_copy)
        self._ctx_menu = menu

    # 数据加载 / 过滤

    def reload(self):
        """重新读取日志文件。全量重读而不是增量追尾：日志可能被轮转或清空，增量游标会错位；文件总量在 MB 级，重读一次的代价可以接受。"""
        # 先把中间变量计算准备好，再接着处理实例字段赋值，几步连着做完
        start = datetime.now()
        self._records = load_all_records(self._log_dir)
        self._apply_filter()
        cost_ms = (datetime.now() - start).total_seconds() * 1000
        fail_cnt = sum(1 for r in self._records if r['fail'])
        self._lbl_info.setText(
            f"共 {len(self._records)} 条记录（失败 {fail_cnt} 条），加载耗时 {cost_ms:.0f} ms")

    def _time_cutoff(self):
        """按时间范围下拉框计算截止时刻。返回 None 表示不限时间；"今天"取本地零点而不是 24 小时前，这样凌晨查看时不会把昨天下午的记录算进今天。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        idx = self._range_combo.currentIndex()
        now = datetime.now()
        if idx == 1:      # 今天
            return now.replace(hour=0, minute=0, second=0, microsecond=0)
        if idx == 2:      # 最近 1 小时
            return now - timedelta(hours=1)
        if idx == 3:      # 最近 24 小时
            return now - timedelta(hours=24)
        if idx == 4:      # 最近 7 天
            return now - timedelta(days=7)
        return None       # 全部

    def _apply_filter(self):
        """按设备关键词 + 时间范围 + 只看失败过滤，失败记录置顶后刷新表格。关键词同时匹配 host/user/msg/etype：诊断时用户往往只记得其中一段。seq 是全局旧→新序号，取负后即为"最新在前"，比解析时间戳稳。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        kw = self._search_edit.text().strip().lower()
        cutoff = self._time_cutoff()
        only_fail = self._sw_fail.isChecked()

        rows = []
        for r in self._records:
            if only_fail and not r['fail']:
                continue
            if cutoff is not None and r['dt'] < cutoff:
                continue
            if kw and not (kw in r['host'].lower() or kw in r['user'].lower()
                           or kw in r['msg'].lower() or kw in r['etype'].lower()):
                continue
            rows.append(r)
        # 失败记录置顶
        rows.sort(key=lambda r: (not r['fail'], -r['seq']))
        self._filtered = rows
        self._populate(rows)
        self._stats_dirty = True
        if self._stack.currentIndex() == 1:
            self._refresh_stats()

    def _populate(self, rows):
        """记录列表 → 表格。updates 关闭期间仍会 setItem，只是不触发重绘；finally 必须恢复，否则后续过滤会看到一张"永远不刷新"的表。"""
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        table = self._table
        table.setUpdatesEnabled(False)
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                host = f"{r['host']}:{r['port']}" if r['host'] else ''
                values = (r['ts'], r['level'], r['op'], host, r['user'],
                          r['etype'], r['msg'], r['source'])
                color = _level_color(r['level'])
                for col, text in enumerate(values):
                    # 把中间变量计算和显示文案放在一起做，处理完的结果直接给后面用
                    item = QTableWidgetItem(text)
                    item.setToolTip(text)
                    if color is not None:
                        item.setForeground(color)
                    table.setItem(i, col, item)
        finally:
            table.setUpdatesEnabled(True)
        # 先把中间变量计算准备好，再接着处理显示文案，几步连着做完
        shown_fail = sum(1 for r in rows if r['fail'])
        self._lbl_info.setText(
            f"显示 {len(rows)} 条（失败 {shown_fail} 条）/ 共 {len(self._records)} 条")

    # 操作

    @staticmethod
    def _record_full_text(r) -> str:
        """记录完整内容：原始行 + 多行详情。不做字段重排：原始行本就是日志里的样子，改顺序会让用户对不上文件。"""
        text = r['raw']
        if r['detail']:
            text += '\n' + '\n'.join(r['detail'])
        return text

    def _copy_selected_row(self):
        """复制选中行的完整内容到剪贴板。表格行与 _filtered 一一对应，但仍做越界判断：排序/过滤切换的瞬间可能取到已失效的行号。"""
        row = self._table.currentRow()
        if row < 0 or row >= len(self._filtered):
            return
        # 先把中间变量计算准备好，再接着处理显示文案，几步连着做完
        text = self._record_full_text(self._filtered[row])
        QApplication.clipboard().setText(text)
        first_line = text.splitlines()[0][:60] if text else ''
        self._lbl_info.setText(f"已复制到剪贴板: {first_line}...")

    def _show_row_menu(self, pos):
        """表格右键菜单。没有选中行时不弹：菜单只有"复制"，对空行执行没有意义。"""
        if self._table.currentRow() < 0:
            return
        self._ctx_menu.exec_(self._table.viewport().mapToGlobal(pos),
                             aniType=_popup_ani_type())

    def _open_log_dir(self):
        """在资源管理器中打开日志目录。优先 os.startfile；失败再退回 explorer 命令，兼容被安全软件拦截 startfile 的机器。"""
        try:
            if os.path.isdir(self._log_dir):
                os.startfile(self._log_dir)
            else:
                self._lbl_info.setText(f"日志目录不存在: {self._log_dir}")
        except Exception:
            subprocess.run(['explorer', self._log_dir])

    # 统计视图

    def _on_view_switch(self, route_key):
        """明细/统计切换：进入统计页时按需重建。切走再切回不重建：统计只依赖过滤结果，过滤没变就没有重算的必要。"""
        if route_key == 'stats':
            if self._stats_dirty:
                self._refresh_stats()
            # 连续完成控件状态以及显示文案，每一步都在为下一句做铺垫
            self._stack.setCurrentIndex(1)
            self._lbl_hint.setText(
                "双击设备行可跳转明细视图")
        else:
            # 连续完成控件状态以及显示文案，每一步都在为下一句做铺垫
            self._stack.setCurrentIndex(0)
            self._lbl_hint.setText(
                "失败记录置顶　右键行可复制完整内容")

    def _refresh_stats(self):
        """按当前过滤后的记录重建统计视图。先摘除旧控件再插入新控件，且保留尾部 stretch：直接清空布局会让统计块全部顶到上边，滚动区也会算错内容高度。"""
        # 循环条件 >1 是刻意保留尾部 stretch，否则统计块会顶到顶部
        while self._stats_body.count() > 1:
            w = self._stats_body.takeAt(0).widget()
            if w is not None:
                w.deleteLater()

        if not self._filtered:
            self._stats_body.insertWidget(0, QLabel("当前过滤条件下无记录", self))
        else:
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            stats = aggregate_stats(self._filtered)
            self._stats_body.insertWidget(0, self._build_host_table(stats['hosts']))
            self._stats_body.insertWidget(1, self._build_etype_table(stats['etypes']))
            if stats['retries']:
                self._stats_body.insertWidget(2, self._build_retry_table(stats['retries']))
        self._stats_dirty = False

    @staticmethod
    def _make_table(headers, widths, row_count):
        """创建只读、整行选中、隔行变色的统计子表。统计表不允许编辑也不允许多选：数据是聚合结果，改它没有意义。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        t = QTableWidget(row_count, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        t.verticalHeader().setVisible(False)
        t.setAlternatingRowColors(True)
        header = t.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for i, w in enumerate(widths):
            t.setColumnWidth(i, w)
        return t

    @staticmethod
    def _fill_cell(t, row, col, text, color=None, bold=False):
        """向统计子表写一格，并统一处理 tooltip/前景色/加粗。"""
        # 把中间变量计算和显示文案放在一起做，处理完的结果直接给后面用
        item = QTableWidgetItem(text)
        item.setToolTip(text)
        if color is not None:
            item.setForeground(color)
        if bold:
            # 先把中间变量计算准备好，再接着处理业务方法调用，几步连着做完
            f = item.font()
            f.setBold(True)
            item.setFont(f)
        t.setItem(row, col, item)

    def _build_host_table(self, hosts):
        """设备连接质量汇总；双击行跳明细并过滤。三档阈值只是视觉分诊，真正的判断仍看百分比数字；双击联动让"哪台最差"能立刻落到明细。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        headers = ["设备", "连接总次数", "成功", "失败", "成功率",
                   "失败原因 TOP1", "最近连接时间"]
        widths = [180, 90, 70, 70, 90, 240, 160]
        t = self._make_table(headers, widths, len(hosts))
        for i, h in enumerate(hosts):
            rate = h['rate']
            if rate < 0.6:
                rc = QColor(229, 57, 53)
            elif rate < 0.9:
                rc = QColor(245, 124, 0)
            else:
                rc = QColor(67, 160, 71)
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._fill_cell(t, i, 0, h['host'], bold=True)
            self._fill_cell(t, i, 1, str(h['total']))
            self._fill_cell(t, i, 2, str(h['ok']))
            self._fill_cell(t, i, 3, str(h['fail']),
                            QColor(229, 57, 53) if h['fail'] else None)
            self._fill_cell(t, i, 4, f"{rate * 100:.1f}%", rc, bold=True)
            self._fill_cell(t, i, 5, h['top_etype'])
            self._fill_cell(t, i, 6, h['last_ts'])
        # 先把布局和间距准备好，再接着处理界面控件，几步连着做完
        t.cellDoubleClicked.connect(
            lambda row, _col: self._jump_to_detail(hosts[row]['host']))
        wrap = QWidget(self)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        title = QLabel(f"设备连接质量汇总（成功率升序，最差在前　共 {len(hosts)} 台）", wrap)
        f = title.font(); f.setBold(True); title.setFont(f)
        lay.addWidget(title)
        lay.addWidget(t)
        hint = QLabel("双击设备行 → 跳转明细视图并按该设备过滤", wrap)
        hint.setStyleSheet("color: gray;")
        lay.addWidget(hint)
        return wrap

    def _build_etype_table(self, etypes, top_n=10):
        """失败原因 TOP N。默认只取前 10：长尾错误类型往往各出现一次，列全了反而看不清主因。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        rows = etypes[:top_n]
        t = self._make_table(["错误类型", "失败次数"], [360, 100], len(rows))
        for i, (et, cnt) in enumerate(rows):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            self._fill_cell(t, i, 0, et)
            self._fill_cell(t, i, 1, str(cnt), QColor(229, 57, 53), bold=True)
        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        wrap = QWidget(self)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        title = QLabel(f"失败原因 TOP {len(rows)}（按错误类型）", wrap)
        f = title.font(); f.setBold(True); title.setFont(f)
        lay.addWidget(title)
        lay.addWidget(t)
        return wrap

    def _build_retry_table(self, retries):
        """重试分布。只有存在重试记录时才渲染这张表；无重试是正常状态，不该占版面。"""
        t = self._make_table(["设备", "重试次数"], [360, 100], len(retries))
        for i, (host, cnt) in enumerate(retries):
            # 这组调用配合完成一段连贯处理，结果留给后面接着用
            self._fill_cell(t, i, 0, host)
            self._fill_cell(t, i, 1, str(cnt), QColor(245, 124, 0), bold=True)
        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        wrap = QWidget(self)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        title = QLabel("重试分布（连接失败将重试）", wrap)
        f = title.font(); f.setBold(True); title.setFont(f)
        lay.addWidget(title)
        lay.addWidget(t)
        return wrap

    def _jump_to_detail(self, host):
        """从统计视图跳转明细：设置设备过滤关键词并切回明细页。复用搜索框而不是另设隐藏过滤：跳转后用户能直接看到并改这个条件。"""
        # 把显示文案和业务方法调用放在一起做，处理完的结果直接给后面用
        self._search_edit.setText(host)
        self._apply_filter()
        self._pivot.setCurrentItem('detail')
        self._lbl_info.setText(f"已过滤设备: {host}")


class ConnDiagPanel(QDialog):
    """连接诊断独立窗口：菜单与设置页入口使用，弹窗形态包一层 ConnDiagWidget。远程会话的「连接诊断」视图直接嵌入 widget 而不走本窗口；这里只保留窗口外壳与旧引用的兼容属性。"""

    def __init__(self, parent=None):
        """窗口只负责外壳：QSS、尺寸约束与内嵌 widget，逻辑全部下沉。"""
        # 这一段按顺序调用相关方法，把数据一步步处理到位
        super().__init__(parent)
        apply_window_qss(self)
        self.setWindowTitle("连接诊断")
        self.resize(1150, 600)
        self.setMinimumSize(760, 420)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint)

        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._body = ConnDiagWidget(self)
        lay.addWidget(self._body)
        # 兼容旧引用
        self._table = self._body._table

    def _apply_smooth_mode(self):
        """转发到内嵌 widget；保留此方法是为了让旧调用方无需改导入。"""
        self._body._apply_smooth_mode()

    def reload(self):
        """转发到内嵌 widget 的 reload，供旧入口沿用同一套调用方式。"""
        self._body.reload()


if __name__ == '__main__':
    # 独立调试：python -m windows.remote_session.conn_diag_panel
    import sys
    import json
    import os
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import setTheme, Theme, setThemeColor

    def _debug_theme_color():
        """调试入口读取配置门面主题强调色。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            from core import app_settings
            return app_settings.get("theme_color", "#00BCD4")
        except Exception:
            return "#00BCD4"

    # 这一段连着处理业务方法调用和中间变量计算，前后顺序接起来看更清楚
    app = QApplication(sys.argv)
    setTheme(Theme.DARK)
    setThemeColor(_debug_theme_color(), lazy=True)
    win = ConnDiagPanel()
    win.show()
    sys.exit(app.exec())
