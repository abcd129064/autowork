# -*- coding: utf-8 -*-
"""售后管理页共用底座：存放列定义、状态色、迁移按钮样式、后台查询 Worker 与表格交互 Mixin。"""

import csv
import difflib
import json
import logging
import math
import os
import re
import shutil
import subprocess
from datetime import datetime

from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QLabel, QApplication,
    QTextEdit, QDialog, QPushButton, QCheckBox, QTextBrowser, QTreeWidgetItem,
    QFileDialog, QToolTip, QFrame, QListWidget, QListWidgetItem, QAbstractScrollArea,
    QTabWidget)
from PySide6.QtCore import (Qt, QItemSelectionModel, QDate, QPoint, QPropertyAnimation,
    QEasingCurve, QTimer, QEvent, QThread, Signal, QRectF, QSize, QDateTime)
from PySide6.QtGui import (QColor, QShortcut, QKeySequence, QPalette, QCursor,
    QPainter, QPen, QFont, QFontMetrics, QBrush)
from qfluentwidgets import (TableWidget, SearchLineEdit, PushButton,
    PrimaryPushButton, ToolButton, FluentIcon, ComboBox, RoundMenu, CheckBox,
    Action, TransparentDropDownPushButton, LineEdit, PlainTextEdit,
    FluentWindow, NavigationItemPosition, ProgressBar, TitleLabel,
    BodyLabel, CaptionLabel, CalendarPicker, PasswordLineEdit, ScrollArea,
    CardWidget, setCustomStyleSheet, qconfig, isDarkTheme, MessageBox, TreeWidget,
    MessageBoxBase, MenuAnimationType, SwitchButton)
from core.app_paths import get_app_dir
from core.design_tokens import SEMANTIC
from core.frp_remote import get_session_manager
from core.lean_table_delegate import LeanTableDelegate
from core.perf import is_acrylic_enabled, is_animation_enabled
from core.secrets import decrypt_settings, encrypt_settings
from core.utils import launch_sibling_app, show_info_bar
from workers.table_worker import (TableFetchWorker, DevicesFetchWorker,
                                  SnookerOmFetchWorker, MigrateImageWorker,
                                  LoginTestWorker, get_active_api_source,
                                  CATEGORY_DIRS)
from workers.collect_worker import (CollectFilesWorker, ZipUploadWorker,
                                    clip_base_name, date_from_base,
                                    resolve_device_dir,
                                    fuzzy_match_device_dir, norm_device_suffix)
from database import table_db
from windows.mysql_sync_card import MysqlSyncCard
from windows.management.image_viewer import is_image_file

logger = logging.getLogger(__name__)

# 包内共享符号：页面/对话框模块经 ``from windows.management.common import *``引入含下划线辅助名，故显式列出 __all__
__all__ = [
    "_dir_similarity", "_popup_ani_type", "_patch_menu_animation",
    "TABLE_COLUMNS", "_STATUS_COLORS", "DEVICE_COLUMNS",
    "FILE_FIELD_CATEGORIES", "CATEGORY_FILE_FIELDS", "MIGRATE_CATEGORIES",
    "FIELD_CATEGORY", "MIGRATE_DEST_OPTIONS", "_MIGRATE_BTN_QSS_TMPL",
    "_migrate_btn_qss", "_MIGRATE_BTN_QSS", "_MIGRATABLE_FIELDS",
    "_LINK_COLOR", "_DEVICE_STATUS_MAP", "_load_settings", "_save_settings",
    "_fmt_size", "_EXPORT_MAX_ROWS", "_HF_DAYS", "_HF_THRESHOLD", "_HF_COLOR",
    "_query_kd_page_with_stats", "_query_xqzg_page_with_stats",
    "_query_tables_page_with_stats",
    "_confirm_offline_connect", "_open_in_explorer", "_show_export_bar",
    "_DBQueryWorker", "_SortableTableWidget", "_ReadOnlySelectDelegate",
    "_sort_rows_by_frps",
    "TextDragSelectTableMixin",
    "_copy_table_selection", "_FIXED_ROW_HEIGHT", "_fit_table_rows",
    "write_rows_xlsx",
]


def _dir_similarity(name: str, candidates: list) -> int:
    """计算候选目录名与目标设备码的相似度分数。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    n = str(name or "").strip()
    best = 0
    # 遍历全部候选码取最高分：任一码对上目录就算命中
    for cand in candidates:
        c = str(cand or "").strip()
        # 两边都得有内容才谈得上结构化比较，空串直接跳过防误加分
        if not c or not n:
            continue
        # 一字不差直接满分返回，后面不用再比，省得被字符级相似度拉低
        if n == c:
            return 100
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        score = 0
        np, _, ns = n.rpartition("-")
        cp, _, cs = c.rpartition("-")
        # 没有"-"时 rpartition 给空串，不进前缀档，防止无分隔符目录硬套结构化规则
        if np and cp:
            nps, cps = norm_device_suffix(np), norm_device_suffix(cp)
            # 前缀完全相同时基础 55 分；后缀归一化相等再 +40
            if np == cp:
                score += 55
                if ns and norm_device_suffix(ns) and norm_device_suffix(ns) == norm_device_suffix(cs):
                    score += 40
                # 封顶 95 不给满：前缀同只说明同一家店，店里可能有多台相似命名的机器
            # 仅前缀归一化相同：+30，后缀相同再 +60
            elif nps and nps == cps:
                score += 30
                if ns and ns == cs:
                    score += 60
        # 字符级相似度兑底：最高 60 分，与结构化得分取较大值取 max 而不是累加：两套规则在衡量同一个名字，叠加会虚高误判；注意字符级上限 60 高于「仅前缀相同」档与归一化前缀档，只有 90/95 两档能稳赢字符级兜底
        ratio = difflib.SequenceMatcher(None, n.lower(), c.lower()).ratio()
        score = max(score, int(round(ratio * 60)))
        best = max(best, score)
    return best

# 动画开关辅助

def _popup_ani_type():
    """按主界面「性能选项-动画效果」开关决定菜单弹出动画类型。运行时即时读取 core.perf 全局状态：开关切换后，已打开面板中的菜单下一次弹出即同步生效，新打开的面板同样读取当前值。"""
    return (MenuAnimationType.DROP_DOWN if is_animation_enabled()
            else MenuAnimationType.NONE)


def _patch_menu_animation(menu):
    """实例级 exec 补丁：用于由控件代为弹出的菜单。库内 ToolButton._showMenu 固定以 DROP_DOWN 调用 menu.exec，无法在调用点传参；此处绑定实例级 exec，弹出时按动画开关动态决定类型。"""
    def _exec(pos, ani=True, aniType=None):
        if not is_animation_enabled():
            aniType = MenuAnimationType.NONE
        RoundMenu.exec(menu, pos, ani=ani, aniType=aniType)
    menu.exec = _exec


# 常量定义

# 球桌管理列：(字段 key, 表头, 宽度)key 必须与接口字段逐字一致；宽只是初始值，用户拖动后以表头状态为准
TABLE_COLUMNS = [
    ("name", "球桌号", 90),
    ("roomName", "球房名称", 200),
    ("onlineStatusName", "在线状态", 80),
    ("remark", "备注", 360),
    ("cameraPassExt", "相机密码", 220),
    # ToDesk 号：query_page 按 code↔xqzg_status.device_code 关联富集
    ("todesk_id", "ToDesk号", 130),
    # 向日葵号：query_page 从 remark 文本解析
    ("sunflower_id", "向日葵", 110),
    ("snk_code", "SNK标识", 110),
    ("code", "设备编码", 200),
    # 设备版本
    ("deviceVersion", "版本号", 170),
    # frps 在线感知：core/frps_admin xtcp proxy 名单实时查询渲染，不落库；放末位避免既有列索引/隐藏集合漂移
    ("frps_online", "frps在线", 100),
]

# 球桌在线状态 → 前景色；键用接口中文文案而非状态码，改接口时只改这里
_STATUS_COLORS = {
    "运行中": QColor(SEMANTIC["success"]),
    "空闲": QColor(SEMANTIC["info"]),
    "下线": QColor(SEMANTIC["neutral"]),
}

# 设备状态列：(字段 key, 表头, 宽度)设备状态列偏统计口径，与球桌列分开维护，互不影响列索引
DEVICE_COLUMNS = [
    ("table_id", "球桌号码", 90),
    ("club_name", "球房名称", 150),
    ("status", "状态", 70),
    ("pic_total", "总数", 70),
    ("normal_count", "正常", 55),
    ("except_count", "操作", 55),
    ("operation_count", "使用", 55),
    ("accuracy_count", "精度", 55),
    ("already_count", "问题", 55),
    ("rubbish_count", "废弃", 55),
    ("operation_rate", "操作率", 90),
    ("error_rate", "错误率", 70),
]

# 文件字段 → 中文分类名
# 数据驱动的单一事实源：收集/展示/迁移全靠这张映射表，新增分类只加一行，下面的反查字典与详情面板自动跟上，不用改任何业务代码；顺序即展示顺序
FILE_FIELD_CATEGORIES = [
    ("normal_files", "正常"),
    ("except_files", "操作"),
    ("untreated_files", "待处理"),
    ("operation_files", "使用"),
    ("accuracy_files", "精度"),
    ("already_files", "问题"),
    ("rubbish_files", "废弃"),
    ("version_files", "版本"),
]

# 中文分类 → 文件字段
CATEGORY_FILE_FIELDS = {cn: field for field, cn in FILE_FIELD_CATEGORIES if cn != "版本"}
# 版本没有对应的服务器迁移目录，不是迁移目标，这里剔除防止误发起迁移

# 迁移可选分类目录清单取自采集 Worker，避免这里再抄一份导致两边漂移
MIGRATE_CATEGORIES = list(CATEGORY_DIRS.keys())

# 文件字段 → 中文分类名
FIELD_CATEGORY = dict(FILE_FIELD_CATEGORIES)

# 迁移目标选项只列四个有采集目录的去向：正常/版本选中后没有落点，故不出现
MIGRATE_DEST_OPTIONS = ["使用", "精度", "问题", "废弃"]

# 迁移按钮固定背景色低饱和高级配色：使用=翡翠绿、精度=琥珀金、问题=玫瑰红、废弃=石板灰
_MIGRATE_BTN_QSS_TMPL = (
    "QPushButton {{ background-color: {base}; color: #ffffff; border: none;"
    " border-radius: 5px; font-weight: 600; padding: 5px 0; }}"
    "QPushButton:hover {{ background-color: {hover}; }}"
    "QPushButton:pressed {{ background-color: {pressed}; }}"
    "QPushButton:disabled {{ background-color: #8a8f98; color: #d5d7da; }}"
)


def _migrate_btn_qss(base_hex):
    """迁移按钮 QSS：hover/pressed 由令牌基色派生，不再手写六组明度值。"""
    from core.design_tokens import lighten, darken
    return _MIGRATE_BTN_QSS_TMPL.format(
        base=base_hex, hover=lighten(base_hex, 0.12),
        pressed=darken(base_hex, 0.18))


_MIGRATE_BTN_QSS = {
    # 翡翠绿：正常/在用类语义
    "使用": _migrate_btn_qss(SEMANTIC["success"]),
    # 琥珀金：精度/校准类语义
    "精度": _migrate_btn_qss(SEMANTIC["warning"]),
    # 玫瑰红：问题/告警类语义
    "问题": _migrate_btn_qss(SEMANTIC["danger"]),
    # 石板灰：废弃/归档类语义
    "废弃": _migrate_btn_qss(SEMANTIC["neutral"]),
}

# 可迁移的文件分类字段版本/正常文件不允许迁移，详情页据此决定是否渲染迁移条
_MIGRATABLE_FIELDS = {
    "except_files", "operation_files", "accuracy_files", "already_files", "rubbish_files",
}

# 可点击查看文件列表的单元格链接色跟随主题信息色，深浅主题下都能与普通正文拉开对比
_LINK_COLOR = QColor(SEMANTIC["info"])

# 设备状态码 → (中文描述, 颜色)
# kd 接口 status 字段：0=下线 1=空闲 2=使用空闲用警告色是有意的：空闲本身不是故障，但提示运维该去派单
_DEVICE_STATUS_MAP = {
    "0": ("下线", QColor(SEMANTIC["neutral"])),
    "1": ("空闲", QColor(SEMANTIC["warning"])),
    "2": ("使用", QColor(SEMANTIC["success"])),
}


# 配置门面读写


def _load_settings() -> dict:
    """读取配置门面合并视图。"""
    # 延迟导入：本模块在启动早期被多个页面导入，顶层拉门面会拖慢冷启动
    from core import app_settings
    return app_settings.get_merged()


def _save_settings(data: dict) -> bool:
    """按键合并写入配置门面；返回是否全部写入磁盘成功。"""
    from core import app_settings
    # 逐键写入而非整字典覆盖：各页面各写各的键，整覆盖会抹掉别人的改动
    all_ok = True
    for k, v in data.items():
        if app_settings.set(k, v) is False:
            all_ok = False
    return all_ok


# MySQL 自动推送已下线
# 镜像推送机制 B 已随架构评审整体移除：当前为 MySQL 主库 + SQLite 兜底双后端模式，读写直连 MySQL，无镜像推送路径。原 _trigger_auto_mysql_sync / _mysql_auto_worker 已删除


def _fmt_size(n: float) -> str:
    """字节数格式化为人类可读大小。止步于 GB：本仓库只格式化抓取物与日志体积，TB 级小数没有意义。"""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


# 远程前置检查 / CSV 导出辅助

# 历史导出上限：导出已改走查询层 unpaged=True 全量通道，不再借「百万页大小」绕分页——分页口径夹 1..500 后旧写法会被截成 500 行。保留常量仅为兼容存量引用，新代码不要再拿它当页大小传
_EXPORT_MAX_ROWS = 1_000_000

# 高频问题设备：近 N 天提交 ≥ 阈值次标红
_HF_DAYS = 30
_HF_THRESHOLD = 3
_HF_COLOR = QColor(SEMANTIC["danger"])


def _query_kd_page_with_stats(page_no, page_size, keyword, date,
                              sort_key, sort_desc, hf_days):
    """kd 分页查询 + 高频问题统计。统计失败不能拖垮分页：远程库闪断时返回空统计，列表仍照常显示。"""
    total, rows = table_db.query_kd_page(
        page_no, page_size, keyword, date, sort_key, sort_desc)
    try:
        hf = table_db.get_submission_stats(days=hf_days)
    except Exception:
        hf = {"by_device": {}, "by_table": {}}
    return total, rows, hf


def _query_xqzg_page_with_stats(page_no, page_size, keyword, date,
                                sort_key, sort_desc, hf_days):
    """xqzg 分页查询 + 高频问题统计。列表页只取轻量行，文件 JSON 等用户点开某行时再按 id 懒加载。"""
    total, rows = table_db.query_xqzg_page(
        page_no, page_size, keyword, date, sort_key, sort_desc,
        include_files=False)  # 列表页轻量行，文件 JSON 点开行时按 id 懒加载
    try:
        hf = table_db.get_submission_stats(days=hf_days)
    except Exception:
        hf = {"by_device": {}, "by_table": {}}
    return total, rows, hf


def _sort_rows_by_frps(rows, desc=False):
    """按 frps 实时感知状态排序。该列是 get_frps_client 实时缓存值不落库，无法下推 SQL ORDER BY；表格与导出共用这一份口径，稳定排序在初序 id DESC 上保持并列 id DESC。"""
    from core.frps_admin import get_frps_client
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    client = get_frps_client()
    ranks = {"online": 0, "offline": 1, "unregistered": 2}

    def _rank(rec):
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        snk = str(rec.get("snk_code") or "").strip()
        state = client.online(snk) if snk else None
        return ranks.get(state, 3)

    return sorted(rows, key=_rank, reverse=bool(desc))


def _query_tables_page_with_stats(page_no, page_size, keyword, hf_days,
                                  include_test, include_manual,
                                  include_tuidan, online_status="",
                                  version_kw="", version_mode="contains",
                                  version_invert=False,
                                  order_by="", desc=False):
    """球桌分页查询 + 高频问题统计。"""
    if order_by == "frps_online":
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        total, all_rows = table_db.query_page(
            page_no, page_size, keyword, include_test=include_test,
            include_manual=include_manual, include_tuidan=include_tuidan,
            online_status=online_status, version_kw=version_kw,
            version_mode=version_mode, version_invert=version_invert,
            unpaged=True)
        ordered = _sort_rows_by_frps(all_rows, desc=desc)
        pno, psize = table_db.clamp_page(page_no, page_size)
        offset = (pno - 1) * psize
        rows = ordered[offset:offset + psize]
    else:
        total, rows = table_db.query_page(
            page_no, page_size, keyword, include_test=include_test,
            include_manual=include_manual, include_tuidan=include_tuidan,
            online_status=online_status, version_kw=version_kw,
            version_mode=version_mode, version_invert=version_invert,
            order_by=order_by, desc=desc)
    try:
        hf = table_db.get_submission_stats(days=hf_days)
    except Exception:
        hf = {"by_device": {}, "by_table": {}}
    return total, rows, hf


def _confirm_offline_connect(parent, last_report: str) -> bool:
    """A2 离线确认：设备下线时弹醒目确认框，返回是否仍要继续连接。按钮文案必须显式改写：默认 Yes/Cancel 会以英文出现在中文界面。"""
    # 统一更新这组控件的显示文案，用户看到的内容都在这里改
    box = MessageBox(
        "设备离线", f"设备离线（最后上报时间 {last_report}），仍要尝试连接吗？", parent)
    box.yesButton.setText("仍要连接")
    box.cancelButton.setText("取消")
    return box.exec()


def _open_in_explorer(path: str):
    """在资源管理器中定位文件；目录则直接打开。异常全部吞掉：这是导出后的辅助动作，失败不该反过来打断主流程。"""
    try:
        if os.path.isfile(path):
            subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])
        elif os.path.isdir(path):
            os.startfile(path)
    except Exception:
        pass


def _show_export_bar(parent, path: str, count: int):
    """导出成功提示条，附「打开文件夹」动作。用 InfoBar 而不是模态弹窗：导出是后台动作，不该逼用户点掉对话框。"""
    # 这一段连着处理中间变量计算和界面控件，前后顺序接起来看更清楚
    bar = show_info_bar(f"共 {count} 条 → {os.path.basename(path)}", "success",
                        title="导出成功", parent=parent, duration=6000)
    btn = PushButton(FluentIcon.FOLDER, "打开文件夹")
    btn.clicked.connect(lambda _=False, p=path: _open_in_explorer(p))
    bar.addWidget(btn)


def write_rows_xlsx(path, header, keys, rows, *, sheet_title="数据",
                    columns=None):
    """把行字典列表写成 xlsx，返回写入行数。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
    wb = Workbook()
    ws = wb.active
    ws.title = str(sheet_title or "数据")[:31]
    header_font = Font(bold=True)
    header_fill = PatternFill("solid", fgColor="D9F2F4")
    for c, text in enumerate(header, 1):
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        cell = ws.cell(row=1, column=c, value=str(text))
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for r, item in enumerate(rows, 2):
        for c, k in enumerate(keys, 1):
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            val = str(item.get(k) if item.get(k) is not None else "")
            cell = ws.cell(row=r, column=c, value=val)
            # value 传 str 已是字符串单元格；再标 '@' 让 Excel 内二次编辑也按文本存；'=' 开头会被 openpyxl 当公式，强制改回文本不当公式执行
            if cell.data_type == "f":
                cell.data_type = "s"
            cell.number_format = "@"
    if columns:
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        col = 1
        key_set = set(keys)
        for col_def in columns:
            k, _text, px = col_def[0], col_def[1], col_def[2]
            if k not in key_set:
                continue  # 派生列不导出时自然跳过
            # 把中间变量计算和数值累计放在一起做，处理完的结果直接给后面用
            ws.column_dimensions[get_column_letter(col)].width = max(
                10, min(48, int(px / 8) + 4))
            col += 1
    # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
    ws.freeze_panes = "A2"
    wb.save(path)
    return len(rows)


# 后台数据库查询/保存 Worker

# 运行中的查询 worker 保活集合：QThread 对象在 run() 结束前保持强引用，防止频繁刷新/切换时旧 worker 被 GC 销毁导致`QThread: Destroyed while thread is still running` 崩溃
_running = set()


class _DBQueryWorker(QThread):
    """后台数据库查询/保存 Worker，将 table_db 的同步操作移到工作线程，避免阻塞 GUI。取消是协作式的：requestInterruption 只置标志，真正生效依赖 run()在开跑前后各查一次，因此回调端必须容忍「没有结果」。"""
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    result_ready = Signal(object)  # 查询/保存结果
    error = Signal(str)

    def __init__(self, func, *args, **kwargs):
        """保存待执行函数并入保活集合，参数原样透传给 func。"""
        # 先把运行字段和运行字段收进实例字段，后面的方法直接读这些成员
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs
        _running.add(self)  # 保活：线程退出前不被 GC
        # 用 Qt 原生 finished 做清理：它由 Qt 在 run() 返回后发射，Queued 到主线程执行 _release 时销毁是安全的
        # 注意：PySide6 中 super().finished 会被子类同名信号遮蔽，不能用于此目的
        self.finished.connect(self._release)

    def _release(self):
        """线程已退出，可安全释放保活引用。"""
        _running.discard(self)

    def run(self):
        """执行查询；被取代的任务在开跑前与回抛前各拦一次。"""
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 中断检查点：页面快速切换会 requestInterruption 旧的排队 Worker
            # 它们虽然已断开信号，但若不在此拦截，仍会照常打一次库——MySQL 闪断窗口里每个陈旧 Worker 都要挂到 TCP 读超时才退出，堆积起来就是连接风暴
            # 开跑前已被取代的直接放弃
            if self.isInterruptionRequested():
                return
            result = self.func(*self.args, **self.kwargs)
            if self.isInterruptionRequested():
                # 查询期间被取代：结果已过时，不再回抛
                return
            self.result_ready.emit(result)
        except Exception as e:
            if not self.isInterruptionRequested():
                self.error.emit(str(e))


# 通用组件

class _SortableTableWidget(TableWidget):
    """服务端分页排序表格：拦截客户端排序，改由页面携带排序参数重查数据库。注意：排序入口必须走 _on_header_clicked 直连路径，不能用 sortByColumn 触发。"""

    def sortByColumn(self, column, order):
        """拦截一切客户端排序，只同步表头箭头。"""
        # 永远不做客户端排序，仅同步表头箭头
        hh = self.horizontalHeader()
        hh.setSortIndicatorShown(column >= 0)
        if column >= 0:
            hh.setSortIndicator(column, order)

    def setSortIndicator(self, column, order):
        """仅更新表头箭头。"""
        self.sortByColumn(column, order)


class _ReadOnlySelectDelegate(LeanTableDelegate):
    """双击单元格进入只读编辑态：支持光标拖选文本并复制，禁止修改。"""

    def createEditor(self, parent, option, index):
        """用 QTextEdit 而非 QLineEdit：多行堆栈要能换行显示完整内容。"""
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        editor = QTextEdit(parent)
        editor.setReadOnly(True)
        editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        pal = editor.palette()
        pal.setColor(QPalette.ColorRole.Text,
                     self.parent().palette().color(QPalette.ColorRole.Text))
        editor.setPalette(pal)
        editor.setStyleSheet(
            "QTextEdit { background: palette(base); border: 1px solid palette(highlight);"
            " border-radius: 4px; padding: 2px;"
            " selection-background-color: palette(highlight);"
            " selection-color: palette(highlighted-text); }")
        return editor

    def setEditorData(self, editor, index):
        """只灌纯文本：DisplayRole 里若含富文本标记，setPlainText 会原样显示。"""
        editor.setPlainText(index.data(Qt.ItemDataRole.DisplayRole) or "")

    def setModelData(self, editor, model, index):
        """空实现：控件始终只读，任何编辑结果都不该回写数据层。"""
        pass

    def updateEditorGeometry(self, editor, option, index):
        """编辑器铺满单元格，避免内容被裁成一个小内嵌框。"""
        editor.setGeometry(option.rect)


# 表格文本拖选复制 Mixin

class TextDragSelectTableMixin:
    """单元格文本字符级拖选复制 Mixin：class MyTable(TextDragSelectTableMixin, TableWidget):_TEXT_COLS = (1, 2, 3) # 参与拖选/复制的文本列。"""

    # 文本列子类必须覆盖；首列若是勾选框/控件列勿含
    _TEXT_COLS: tuple = ()

    # 单元格文本矩形相对单元格矩形的左右内缩。实测 Windows 风格 + qfluentwidgets TableItemDelegate，左对齐：visualRect x+16 起绘、右侧对称内缩 16
    _TEXT_INSET = (16, 16)

    def __init__(self, *args, **kwargs):
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(*args, **kwargs)
        self._sel_anchor = None   # (row, col, char_idx) 拖选起点
        self._sel_cur = None      # (row, col, char_idx) 拖选当前点
        self._dragging = False
        self.setMouseTracking(True)

    # 选区工具

    def _has_selection(self):
        """是否已有拖选区间。"""
        return self._sel_anchor is not None and self._sel_cur is not None

    def _ordered_sel(self):
        """返回排序后的选区端点 (a, b)，a <= b。"""
        if not self._has_selection():
            return None
        a, b = self._sel_anchor, self._sel_cur
        return (a, b) if a <= b else (b, a)

    def _cell_text(self, row, col):
        """取单元格文本；空单元格按空串处理，后续切片不必再判 None。"""
        it = self.item(row, col)
        return it.text() if it is not None else ""

    def _text_rect(self, row, col):
        """单元格文本绘制矩形。"""
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        vr = self.visualRect(self.model().index(row, col))
        left, right = self._TEXT_INSET
        return QRectF(vr.x() + left, vr.y(),
                      max(1.0, vr.width() - left - right), vr.height())

    def _char_index_at(self, row, col, pos):
        """视口坐标 → 该单元格文本内的字符下标。"""
        text = self._cell_text(row, col)
        if not text:
            return 0
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        r = self._text_rect(row, col)
        fm = QFontMetrics(self.font())
        x = pos.x() - r.x()
        # 逐字符前缀宽度定位
        for i in range(len(text)):
            w = fm.horizontalAdvance(text[:i + 1])
            if x < w - fm.horizontalAdvance(text[i]) / 2.0:
                return i
        return len(text)

    def _index_at_text_col(self, pos):
        """视口坐标 → (row, col, char_idx)；不在文本列返回 None。"""
        idx = self.indexAt(pos)
        if not idx.isValid():
            return None
        row, col = idx.row(), idx.column()
        if col not in self._TEXT_COLS:
            return None
        return (row, col, self._char_index_at(row, col, pos))

    def selection_text(self):
        """当前拖选区间的文本。"""
        pair = self._ordered_sel()
        if not pair:
            return ""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        (r1, c1, i1), (r2, c2, i2) = pair
        parts = []
        for row in range(r1, r2 + 1):
            line_parts = []
            for col in self._TEXT_COLS:
                if row == r1 and col < c1:
                    continue
                if row == r2 and col > c2:
                    continue
                text = self._cell_text(row, col)
                if row == r1 and row == r2 and col == c1 == c2:
                    seg = text[i1:i2]          # 单格内选区
                elif row == r1 and col == c1:
                    seg = text[i1:]            # 起始至格尾
                elif row == r2 and col == c2:
                    seg = text[:i2]            # 格头至终点
                else:
                    seg = text                 # 选区覆盖的中间格
                if seg:
                    line_parts.append(seg)
            if line_parts:
                parts.append(" ".join(line_parts))
        return "\n".join(parts)

    def row_text(self, row):
        """整行回退文本；子类可覆盖。"""
        return "\t".join(self._cell_text(row, c) for c in self._TEXT_COLS)

    def _copy_text(self, text):
        """写剪贴板并给轻提示；空文本直接返回，不覆盖用户已有剪贴板。"""
        if not text:
            return
        # 把显示文案和日志和用户提示放在一起做，处理完的结果直接给后面用
        QApplication.clipboard().setText(text)
        show_info_bar("已复制到剪贴板", "success", title="复制",
                      parent=self, duration=1500)

    def _on_text_double_clicked(self, row, col) -> bool:
        """双击钩子：默认不处理。"""
        return False

    # 鼠标交互

    def mousePressEvent(self, event):
        """按下时先记锚点，再把事件交给基类保留标准选中行为。文字列内与列外走两套逻辑：列外清空自绘选区，避免旧高亮残留。"""
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._index_at_text_col(event.position().toPoint())
            if hit is not None:
                # 记录拖选起点；仍交给 super 处理
                self._sel_anchor = hit
                self._sel_cur = hit
                self._dragging = True
            else:
                self._sel_anchor = self._sel_cur = None
                self._dragging = False
            self.viewport().update()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        """拖动中只更新选区且不调基类，否则会退化成整行框选。未按键时只切换 I 型光标，给用户一个「这里可选文本」的提示。"""
        if self._dragging and self._sel_anchor is not None:
            hit = self._index_at_text_col(event.position().toPoint())
            if hit is not None:
                # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
                self._sel_cur = hit
                self.viewport().update()
            event.accept()
            return
        # 悬停文本列时给 I 型光标提示可选中
        if event.buttons() == Qt.MouseButton.NoButton:
            # 先把中间变量计算准备好，再接着处理样式外观，几步连着做完
            hit = self._index_at_text_col(event.position().toPoint())
            self.viewport().setCursor(
                Qt.CursorShape.IBeamCursor if hit is not None
                else Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        """结束拖动；起终点重合视为单击并清空，免得多出一个字符选区。"""
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._dragging = False
            hit = self._index_at_text_col(event.position().toPoint())
            if hit is not None:
                self._sel_cur = hit
            # 起点终点重合视为单击：清空选区
            if self._sel_anchor == self._sel_cur:
                self._sel_anchor = self._sel_cur = None
            self.viewport().update()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        """双击：子类钩子优先，否则选中该格全部文本。"""
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._index_at_text_col(event.position().toPoint())
            if hit is not None:
                row, col, _ = hit
                if self._on_text_double_clicked(row, col):
                    event.accept()
                    return
                # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
                self._sel_anchor = (row, col, 0)
                self._sel_cur = (row, col, len(self._cell_text(row, col)))
                self.viewport().update()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _fallback_rows(self, at_row=-1):
        """整行复制的回退行集合：优先行选择，其次指定行/当前行。"""
        rows = sorted({i.row() for i in self.selectedIndexes()})
        if not rows:
            r = at_row if at_row >= 0 else self.currentRow()
            if 0 <= r < self.rowCount():
                rows = [r]
        return rows

    def keyPressEvent(self, event):
        """Ctrl+C 优先复制自绘选区，无选区时回退整行；Esc 清除高亮。"""
        if event.matches(QKeySequence.StandardKey.Copy):
            text = self.selection_text() if self._has_selection() else ""
            if not text:
                # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
                rows = self._fallback_rows()
                text = "\n".join(self.row_text(r) for r in rows)
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._copy_text(text)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self._has_selection():
            # 下面几步连续调用方法把这段流程走完，顺序有先后
            self._sel_anchor = self._sel_cur = None
            self.viewport().update()
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        """右键菜单按有无选区决定「复制选中」可用，另给整行复制兜底。"""
        # 连续完成中间变量计算以及业务方法调用，每一步都在为下一句做铺垫
        menu = RoundMenu(parent=self)
        has_sel = bool(self.selection_text())
        act_sel = Action(FluentIcon.COPY, "复制选中", self)
        act_sel.setEnabled(has_sel)
        act_sel.triggered.connect(
            lambda: self._copy_text(self.selection_text()))
        menu.addAction(act_sel)
        idx = self.indexAt(event.pos())
        rows = self._fallback_rows(idx.row() if idx.isValid() else -1)
        act_row = Action(FluentIcon.COPY, "复制整行", self)
        act_row.setEnabled(bool(rows))
        act_row.triggered.connect(
            lambda: self._copy_text("\n".join(self.row_text(r) for r in rows)))
        menu.addAction(act_row)
        menu.exec(event.globalPos())

    # 选区高亮绘制

    def paintEvent(self, event):
        """先让基类画表格，再叠加自绘选区。只画真实字符覆盖到的区间：空串或 hi<=lo 的格子跳过，避免出现宽度为 0 的杂线。"""
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        super().paintEvent(event)
        pair = self._ordered_sel()
        if not pair:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        (r1, c1, i1), (r2, c2, i2) = pair
        p = QPainter(self.viewport())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 120, 212, 70) if not isDarkTheme()
                   else QColor(0, 120, 212, 90))
        fm = QFontMetrics(self.font())
        for row in range(r1, r2 + 1):
            for col in self._TEXT_COLS:
                if row == r1 and col < c1:
                    continue
                if row == r2 and col > c2:
                    continue
                # 这几行连续准备后续要用的数据，中间变量都在这里算好
                text = self._cell_text(row, col)
                r = self._text_rect(row, col)
                if row == r1 and row == r2 and col == c1 == c2:
                    lo, hi = i1, i2
                elif row == r1 and col == c1:
                    lo, hi = i1, len(text)
                elif row == r2 and col == c2:
                    lo, hi = 0, i2
                else:
                    lo, hi = 0, len(text)
                if hi <= lo:
                    continue
                # 这段连续算出几个关键变量备用，后面几步直接引用结果
                x0 = r.x() + fm.horizontalAdvance(text[:lo])
                x1 = r.x() + fm.horizontalAdvance(text[:hi])
                p.drawRect(QRectF(x0, r.y(), max(2.0, x1 - x0), r.height()))
        p.end()


def _copy_table_selection(table):
    """复制表格选中内容。编辑态优先：只读委托里用户拖选的可能只是长文本的一小段，整格复制会把真正要的那几个字淹没。"""
    focus = QApplication.focusWidget()
    if focus is not None and table.isAncestorOf(focus):
        tc_getter = getattr(focus, "textCursor", None)
        if tc_getter is not None:
            tc = focus.textCursor()
            if tc.hasSelection():
                # 把中间变量计算和显示文案放在一起做，处理完的结果直接给后面用
                text = tc.selectedText().replace("\u2029", "\n")
                QApplication.clipboard().setText(text)
                return
    items = table.selectedItems()
    if not items:
        return
    # 这段连续算出几个关键变量备用，后面几步直接引用结果
    cells = sorted((it.row(), it.column(), it.text()) for it in items)
    lines, cur_row, parts = [], None, []
    for row, col, text in cells:
        if row != cur_row:
            if parts:
                lines.append("\t".join(parts))
            cur_row, parts = row, []
        parts.append(text)
    if parts:
        lines.append("\t".join(parts))
    QApplication.clipboard().setText("\n".join(lines))


# 统一固定行高：原 resizeRowsToContents 对每行做内容同步测量，千行大表加载/滚动/窗口缩放都明显卡顿；改为固定行高，长文本省略号 + tooltip
_FIXED_ROW_HEIGHT = 38


def _fit_table_rows(table):
    """统一行高。固定行高后长文本只能靠省略号 + tooltip 呈现，这是换取千行表滚动流畅的代价，因此列宽要留够可见字符。"""
    # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
    vh = table.verticalHeader()
    vh.setDefaultSectionSize(_FIXED_ROW_HEIGHT)
    for r in range(table.rowCount()):
        if table.rowHeight(r) != _FIXED_ROW_HEIGHT:
            table.setRowHeight(r, _FIXED_ROW_HEIGHT)
