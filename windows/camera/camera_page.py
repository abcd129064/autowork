# -*- coding: utf-8 -*-
"""工具页 ·「相机工具」子页：大华相机登录 / 预览 / 云台 / OSD 叠加设计稿。"""
from __future__ import annotations

import logging
import os
import re
import time
import weakref
from datetime import datetime

from PySide6.QtCore import QRect, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLayout, QListWidget, QListWidgetItem,
                               QScrollArea, QSizePolicy, QStyledItemDelegate, QStyle, QStyleOptionViewItem,
                               QVBoxLayout, QWidget)
from qfluentwidgets import (BodyLabel, CaptionLabel, CardWidget, CheckBox,
                            FluentIcon, LineEdit, PasswordLineEdit,
                            PrimaryPushButton, PushButton, SearchLineEdit,
                            SpinBox, ToolButton, isDarkTheme, qconfig)

from core import dahua_sdk
from core.design_tokens import UI_V2, text_color, ui_color, ui_qss
from core.theme_qss import set_label_tone, set_transparent_bg
from core.dahua_sdk import DahuaClient
from core.frps_admin import get_frps_client
from core.utils import show_info_bar

logger = logging.getLogger(__name__)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _toast(widget: QWidget, msg: str, error: bool = False, duration: int = 2500):
    show_info_bar(msg, message_type="error" if error else "success",
                  duration=duration, parent=widget)


# 线程助手
class _SerialCaller(QThread):
    """设备 SDK 调用专用单线程串行执行器。⚠ 同一登录会话上的配置请求并发会串协议。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    _done = Signal(object)
    PACING_S = 0.25  # 相邻设备调用最小间距

    def __init__(self, parent=None):
        super().__init__(parent)
        import queue
        # 构造时把运行字段和运行字段存到 self 上，整个对象生命周期都能用
        self._q: "queue.Queue" = queue.Queue()
        self._stopping = False
        self._done.connect(self._dispatch)  # 队列连接：回调回主线程
        self.start()

    def submit(self, fn, on_ok, on_err):
        if self._stopping:
            return
        self._q.put((fn, on_ok, on_err))

    def run(self):  # noqa: D102
        while True:
            item = self._q.get()
            if item is None:  # stop 哨兵
                return
            fn, on_ok, on_err = item
            try:
                rec = (on_ok, on_err, True, fn())
            except Exception as e:  # noqa: BLE001 统一转 UI 错误提示
                # 先把日志和用户提示准备好，再接着处理中间变量计算，几步连着做完
                logger.warning("相机调用失败: %s", e, exc_info=True)
                rec = (on_ok, on_err, False, str(e))
            # 这一段连着处理结果通知和业务方法调用，前后顺序接起来看更清楚
            self._done.emit(rec)
            time.sleep(self.PACING_S)  # 隧道下配置请求须留间距，背靠背会协议超时

    def _dispatch(self, rec):
        on_ok, on_err, ok, payload = rec
        if ok:
            on_ok(payload)
        else:
            on_err(payload)

    def stop(self, ms: int = 5000) -> None:
        """幂等停止常驻线程：只投一次哨兵并有界等待，禁止在本线程内 wait 自己。"""
        if QThread.currentThread() is self:
            return
        if self.isRunning() and not self._stopping:
            # 构造时把运行字段存到 self 上，整个对象生命周期都能用
            self._stopping = True
            self._q.put(None)
        if self.isRunning():
            self.wait(ms)


# 页面
class _PreviewCanvas(QWidget):
    """预览画布：播放时用 QPainter 画解码后的 RGB 帧，不直渲 HWND，避免浅色偏白和鼠标闪屏。"""
    BG = "#10141c"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.playing = False
        self._image = None
        self._client = None
        from PySide6.QtCore import QTimer
        self._pull_timer = QTimer(self)
        self._pull_timer.setInterval(33)
        self._pull_timer.timeout.connect(self._pull_frame)

    def set_client(self, client):
        self._client = client

    def set_playing(self, on: bool):
        """开关画面绘制：播放时定时拉最新解码帧，停止时清帧填暗底。"""
        self.playing = bool(on)
        if self.playing:
            self._pull_timer.start()
        else:
            self._pull_timer.stop()
            self._image = None
            self.update()

    def _pull_frame(self):
        client = self._client
        if not client:
            return
        fn = getattr(client, "pop_preview_frame", None)
        if not fn:
            return
        try:
            item = fn()
        except Exception:  # noqa: BLE001
            return
        if item:
            from PySide6.QtGui import QImage
            rgb, w, h = item
            self._image = QImage(rgb, w, h, w * 3, QImage.Format_RGB888).copy()
            self.update()

    def paintEvent(self, event):  # noqa: N802
        from PySide6.QtGui import QPainter, QColor
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(self.BG))
        if self.playing and self._image is not None:
            scaled = self._image.scaled(self.rect().size(), Qt.KeepAspectRatio)
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            p.drawImage(x, y, scaled)
        p.end()


_DIR_KEYS = [  # 九宫格 → SDK_PTZ_ControlType 命令名
    ("LEFTTOP", "↖"), ("UP_CONTROL", "↑"), ("RIGHTTOP", "↗"),
    ("LEFT_CONTROL", "←"), ("", "·"), ("RIGHT_CONTROL", "→"),
    ("LEFTDOWN", "↙"), ("DOWN_CONTROL", "↓"), ("RIGHTDOWN", "↘"),
]

# frps 相机隧道：名称包含 _cam 即视为相机隧道（现场有 147_cam1、jp_cam2_rtsp 等命名）
_CAM_MARK = "_cam"
_CAM_STATUS = {"online": "在线", "offline": "离线"}


def _natural_name_key(name: str) -> list:
    """把名字里的数字段转成整数比较，避免 147_cam10 排在 147_cam2 前面。"""
    return [(0, int(s)) if s.isdigit() else (1, s)
            for s in re.split(r"(\d+)", name.lower())]


def collect_cam_proxies(all_proxies: dict) -> list:
    """从 frps 隧道列表里挑出名字含 _cam 的相机隧道，按自然顺序排序。"""
    out = []
    for proxies in (all_proxies or {}).values():
        for p in proxies or []:
            name = str(p.get("name") or "")
            if _CAM_MARK in name.lower():
                conf = p.get("conf") or {}
                out.append({"name": name, "user": str(p.get("user") or ""),
                            "status": str(p.get("status") or "").lower(),
                            "curConns": int(p.get("curConns") or 0),
                            "remotePort": conf.get("remotePort")})
    out.sort(key=lambda p: _natural_name_key(p["name"]))
    return out


class _FrpsTunnelDelegate(QStyledItemDelegate):
    """隧道行三列对齐绘制：左名称、中状态（按深浅主题给高对比色）、右端口右对齐。"""

    def paint(self, painter, option, index):
        p = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(p, dict):
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        # 背景交给 QSS / style 画（选中蓝底、hover 圆角、主题切换都走原机制），文字分段自绘
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        dark = isDarkTheme()
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        text_c = ("#ffffff" if selected else
                  ("#e5e7eb" if dark else "#1f2329") if enabled else ("#6b7280" if dark else "#9ca3af"))
        sub_c = "#cbd5e1" if selected else ("#9ca3af" if dark else "#6b7280")
        status = str(p.get("status") or "")
        status_text = _CAM_STATUS.get(status, "未知")
        if selected:
            st_c = "#ffffff"
        elif status == "online":
            st_c = "#4ade80" if dark else "#15803d"
        elif status == "offline":
            st_c = "#ff8a8a" if dark else "#dc2626"
        else:
            st_c = sub_c

        rect = opt.rect.adjusted(8, 0, -8, 0)
        port_w, status_w = 62, 46
        port_rect = QRect(rect.right() - port_w, rect.top(), port_w, rect.height())
        status_rect = QRect(port_rect.left() - status_w - 6, rect.top(), status_w, rect.height())
        name_w = max(0, status_rect.left() - rect.left() - 8)
        painter.save()
        painter.setFont(opt.font)
        painter.setPen(QColor(text_c))
        name = str(p.get("name") or "")
        elided = painter.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, name_w)
        painter.drawText(rect.left(), rect.top(), name_w, rect.height(),
                         int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), elided)
        painter.setPen(QColor(st_c))
        painter.drawText(status_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), status_text)
        port_txt = str(p["remotePort"]) if p.get("remotePort") else "-"
        painter.setPen(QColor(text_c if enabled else sub_c))
        painter.drawText(port_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight), port_txt)
        painter.restore()


class _PreviewFullScreen(QWidget):
    """预览全屏窗：把 _PreviewCanvas 借进独立无边框窗口，Esc / 双击退出。"""
    closed = Signal()

    def __init__(self, canvas: QWidget):
        # 连续完成布局和间距以及业务方法调用，每一步都在为下一句做铺垫
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setStyleSheet("background:#000;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(canvas)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        self.close()

    def closeEvent(self, event):  # noqa: N802
        # 先把结果通知准备好，再接着处理业务方法调用，几步连着做完
        self.closed.emit()
        super().closeEvent(event)


class DahuaCameraWork(QWidget):
    """相机工具：登录 → 预览 → 云台 → OSD 叠加。"""
    def __init__(self, win=None, parent=None):
        # 把传入的运行字段和运行字段保存到成员属性里，后续方法不用再问外面要
        super().__init__(parent)
        self._win = win
        self._client: DahuaClient | None = None
        self._serial = _SerialCaller(self)
        self.setObjectName("dahuaCameraWork")

        # 整页套滚动容器，不然三列内容的最小宽高会把窗口顶大
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._page_scroll = QScrollArea(self)
        self._page_scroll.setWidgetResizable(True)
        self._page_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._page_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._page_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._page_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }")
        body = QWidget(self._page_scroll)
        self._page_scroll.setWidget(body)
        set_transparent_bg(self._page_scroll.viewport())
        outer.addWidget(self._page_scroll)

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        root = QVBoxLayout(body)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(8)
        # SetMinimumSize 同步 body.minimumSize 为内容最小宽高，滚动区据此排布
        root.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)

        # 三列布局：登录卡 | 预览 | 云台
        cols = QHBoxLayout()
        cols.setSpacing(8)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        login_card = CardWidget(self)
        login_card.setFixedWidth(300)
        lv = QVBoxLayout(login_card)
        lv.setContentsMargins(14, 12, 14, 12)
        lv.setSpacing(4)
        lv.addWidget(BodyLabel("设备登录", login_card))

        def _field(label_text: str, widget: QWidget):
            # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
            box = QWidget(login_card)
            fv = QVBoxLayout(box)
            fv.setContentsMargins(0, 0, 0, 0)
            fv.setSpacing(4)
            cap = CaptionLabel(label_text, box)
            set_label_tone(cap, "secondary")
            fv.addWidget(cap)
            fv.addWidget(widget)
            lv.addWidget(box)

        # 这一段连着处理布局和间距和界面控件，前后顺序接起来看更清楚
        self._ed_addr = LineEdit(login_card)
        self._ed_addr.setPlaceholderText("设备地址，支持隧道 host:port")
        _field("服务器地址", self._ed_addr)
        self._ed_user = LineEdit(login_card)
        self._ed_user.setText("admin")
        _field("账号", self._ed_user)
        self._ed_pwd = PasswordLineEdit(login_card)
        _field("密码", self._ed_pwd)
        btns = QHBoxLayout()
        self._btn_conn = PrimaryPushButton(FluentIcon.LINK, "连接", login_card)
        self._btn_disc = PushButton(FluentIcon.CLOSE, "断开", login_card)
        self._btn_disc.setEnabled(False)
        btns.addWidget(self._btn_conn)
        btns.addWidget(self._btn_disc)
        btns.addStretch(1)
        lv.addLayout(btns)
        self._lb_state = BodyLabel("未连接", login_card)
        set_label_tone(self._lb_state, "secondary")
        lv.addWidget(self._lb_state)

        # frps 相机隧道
        lv.addSpacing(6)
        fh = QHBoxLayout()
        fh.setSpacing(4)
        self._lb_frps = BodyLabel("frps 相机隧道", login_card)
        self._lb_frps_cnt = CaptionLabel("", login_card)
        set_label_tone(self._lb_frps_cnt, "info")
        self._btn_frps_refresh = ToolButton(FluentIcon.SYNC, login_card)
        self._btn_frps_refresh.setToolTip("立即拉取 frps 代理名单")
        self._btn_frps_refresh.clicked.connect(self._frps_refresh)
        fh.addWidget(self._lb_frps)
        fh.addWidget(self._lb_frps_cnt)
        fh.addStretch(1)
        fh.addWidget(self._btn_frps_refresh)
        lv.addLayout(fh)
        self._ed_frps_search = SearchLineEdit(login_card)
        self._ed_frps_search.setPlaceholderText("搜索隧道名…")
        self._ed_frps_search.setClearButtonEnabled(True)
        self._ed_frps_search.textChanged.connect(self._frps_rebuild)
        lv.addWidget(self._ed_frps_search)
        # 候选列表样式走跨面板共享助手，不再引用售后私有模块
        from windows.hub_widgets import style_candidate_list
        self._frps_list = QListWidget(login_card)
        self._frps_list.setMinimumHeight(140)
        self._frps_list.setFocusPolicy(Qt.NoFocus)
        style_candidate_list(self._frps_list)
        self._frps_delegate = _FrpsTunnelDelegate(self._frps_list)
        self._frps_list.setItemDelegate(self._frps_delegate)
        self._frps_list.itemClicked.connect(self._on_frps_item)
        lv.addWidget(self._frps_list, 1)
        cols.addWidget(login_card)
        # frps 感知自动刷新→ 隧道列表跟随重建
        get_frps_client().all_proxies_changed.connect(
            lambda _d: self._frps_rebuild())
        self._frps_rebuild()

        # 中区：预览 + 云台
        mid = cols

        # 连续完成布局和间距以及中间变量计算，每一步都在为下一句做铺垫
        preview_card = CardWidget(self)
        pv = QVBoxLayout(preview_card)
        pv.setContentsMargins(12, 10, 12, 12)
        self._preview = _PreviewCanvas(preview_card)
        # 最小宽从 560 降到 380：三列最小总宽压到约 980，配合整页横/纵滚动在最小窗口下保持各卡完整尺寸不重叠
        self._preview.setMinimumSize(380, 214)
        pv.addWidget(self._preview, 1)
        self._pv_layout = pv  # 全屏时借出画布，退出时按索引还原
        self._lb_pv_hint = CaptionLabel(
            "连接后点击「开始预览」", preview_card)
        pv.addWidget(self._lb_pv_hint)
        pbar = QHBoxLayout()
        self._btn_play = PrimaryPushButton(FluentIcon.VIDEO, "开始预览", preview_card)
        self._btn_play.setEnabled(False)
        self._btn_stop_play = PushButton(FluentIcon.PAUSE, "停止", preview_card)
        self._btn_stop_play.setEnabled(False)
        self._btn_snap = PushButton(FluentIcon.CAMERA, "抓图存档", preview_card)
        self._btn_snap.setEnabled(False)
        self._btn_full = PushButton(FluentIcon.FULL_SCREEN, "全屏", preview_card)
        self._btn_full.setEnabled(False)
        self._lb_snap = CaptionLabel("", preview_card)
        for w in (self._btn_play, self._btn_stop_play, self._btn_snap,
                  self._btn_full):
            pbar.addWidget(w)
        # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
        pbar.addStretch(1)
        pbar.addWidget(self._lb_snap)
        pv.addLayout(pbar)
        mid.addWidget(preview_card, 5)

        # 先把中间变量计算准备好，再接着处理布局和间距，几步连着做完
        ptz_card = CardWidget(self)
        ptz_card.setMaximumWidth(430)

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        ptz = QVBoxLayout(ptz_card)
        ptz.setContentsMargins(12, 10, 12, 12)
        ptz_h = QHBoxLayout()
        ptz_h.addWidget(BodyLabel("速度", ptz_card))
        self._sp_speed = SpinBox(ptz_card)
        self._sp_speed.setRange(1, 8)
        self._sp_speed.setValue(4)
        ptz_h.addWidget(self._sp_speed)
        ptz_h.addStretch(1)
        ptz.addLayout(ptz_h)

        # 这段把这块容器的布局规则配好，控件位置和间隔交给布局排
        grid_w = QWidget(ptz_card)
        grid = QGridLayout(grid_w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        self._ptz_btns: dict[str, PushButton] = {}
        for i, (cmd, label) in enumerate(_DIR_KEYS):
            # 连续完成界面控件以及布局和间距，每一步都在为下一句做铺垫
            btn = PushButton(label, grid_w)
            btn.setFixedSize(52, 34)
            if cmd:
                # 统一接好这组信号槽，后面用户点按钮或状态变化会自动触发处理
                btn.pressed.connect(lambda c=cmd: self._ptz_cmd(c, stop=False))
                btn.released.connect(lambda c=cmd: self._ptz_cmd(c, stop=True))
                self._ptz_btns[cmd] = btn
            else:
                btn.setEnabled(False)
            grid.addWidget(btn, i // 3, i % 3)
        ptz.addWidget(grid_w, 0, Qt.AlignCenter)

        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        zf = QGridLayout()
        zf.setSpacing(4)
        self._zf_btns: list[PushButton] = []
        for col, (title, add, dec) in enumerate((
                ("变倍", "ZOOM_ADD_CONTROL", "ZOOM_DEC_CONTROL"),
                ("聚焦", "FOCUS_ADD_CONTROL", "FOCUS_DEC_CONTROL"),
                ("光圈", "APERTURE_ADD_CONTROL", "APERTURE_DEC_CONTROL"))):
            # 建出一组基础控件备用，后面布局直接引用这些变量
            zf.addWidget(BodyLabel(title, grid_w), 0, col, Qt.AlignCenter)
            b_add = PushButton("＋", grid_w)
            b_dec = PushButton("－", grid_w)
            for b, c in ((b_add, add), (b_dec, dec)):
                # 把信号回调和布局和间距放在一起做，处理完的结果直接给后面用
                b.setFixedWidth(44)
                b.pressed.connect(lambda c=c: self._ptz_cmd(c, stop=False))
                b.released.connect(lambda c=c: self._ptz_cmd(c, stop=True))
                self._zf_btns.append(b)
            # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
            zf.addWidget(b_add, 1, col)
            zf.addWidget(b_dec, 2, col)
        ptz.addLayout(zf)

        # 把布局和间距和界面控件放在一起做，处理完的结果直接给后面用
        self._ptz_note = CaptionLabel(
            "方向/预置点仅 PT 机型有效；固定镜头机型此区域置灰。", ptz_card)
        self._ptz_note.setWordWrap(True)
        ptz.addWidget(self._ptz_note)
        ptz.addStretch(1)
        # 预置点列表
        self._preset_panel = QWidget(ptz_card)
        pp = QVBoxLayout(self._preset_panel)
        pp.setContentsMargins(0, 4, 0, 0)
        pp.setSpacing(4)
        phead = QHBoxLayout()
        phead.addWidget(BodyLabel("预置点", self._preset_panel))
        phead.addStretch(1)
        phead.addWidget(CaptionLabel("PTZ Preset(SET/GOTO/DEL)", self._preset_panel))
        pp.addLayout(phead)

        # 先把布局和间距准备好，再接着处理业务方法调用，几步连着做完
        self._preset_host = QWidget(self._preset_panel)
        self._preset_v = QVBoxLayout(self._preset_host)
        self._preset_v.setContentsMargins(0, 0, 0, 0)
        self._preset_v.setSpacing(4)
        self._preset_v.addStretch(1)
        scroll = QScrollArea(self._preset_panel)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._preset_host)
        scroll.setFixedHeight(118)
        scroll.setStyleSheet("QScrollArea{border:none;background:transparent;}"
                             "QWidget{background:transparent;}")
        pp.addWidget(scroll)

        # 把界面控件和信号回调放在一起做，处理完的结果直接给后面用
        self._btn_preset_add = PushButton(FluentIcon.ADD, "新增预置点…",
                                          self._preset_panel)
        self._btn_preset_add.clicked.connect(self._on_preset_add)
        pp.addWidget(self._btn_preset_add)

        # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
        self._preset_editor = QWidget(self._preset_panel)
        pe = QHBoxLayout(self._preset_editor)
        pe.setContentsMargins(0, 0, 0, 0)
        self._ed_preset_name = LineEdit(self._preset_editor)
        self._ed_preset_name.setPlaceholderText("预置点名称")
        self._btn_preset_ok = PrimaryPushButton("确定", self._preset_editor)
        self._btn_preset_cancel = PushButton("取消", self._preset_editor)
        pe.addWidget(self._ed_preset_name, 1)
        pe.addWidget(self._btn_preset_ok)
        pe.addWidget(self._btn_preset_cancel)
        self._btn_preset_ok.clicked.connect(self._on_preset_add_confirm)
        self._btn_preset_cancel.clicked.connect(self._on_preset_add_cancel)
        self._preset_editor.hide()
        pp.addWidget(self._preset_editor)

        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        self._preset_panel.setVisible(False)
        ptz.addWidget(self._preset_panel)
        qconfig.themeChanged.connect(self._refresh_preset_styles)
        qconfig.themeChanged.connect(self._frps_list.viewport().update)
        mid.addWidget(ptz_card, 3)
        root.addLayout(mid, 1)

        # OSD 卡
        osd_row = QHBoxLayout()
        osd_row.setSpacing(8)
        self._card_chn = self._build_osd_card(
            osd_row, "chn", "通道标题", text_hint="叠加文字", has_pos=True,
            has_blends=True)
        self._card_time = self._build_osd_card(
            osd_row, "time", "时间标题", text_hint=None, has_pos=True, has_week=True)
        self._card_custom = self._build_osd_card(
            osd_row, "custom", "自定义文字告示",
            text_hint="告示文字", has_pos=True)
        root.addLayout(osd_row)

        # 统一接好这组信号槽，后面用户点按钮或状态变化会自动触发处理
        self._btn_conn.clicked.connect(self._connect)
        self._btn_disc.clicked.connect(self._disconnect)
        self._btn_play.clicked.connect(self._start_preview)
        self._btn_stop_play.clicked.connect(self._stop_preview)
        self._btn_snap.clicked.connect(self._snap)
        self._btn_full.clicked.connect(self._on_fullscreen)
        for btn in self._iter_osd_buttons():
            btn.setEnabled(False)
        self._set_ptz_enabled(False)  # 初始置灰
        # 切走再切回：延迟 1s 再起流
        self._resume_pending = False
        self._resume_timer = QTimer(self)
        self._resume_timer.setSingleShot(True)
        self._resume_timer.setInterval(1000)
        self._resume_timer.timeout.connect(self._resume_preview)
        # 退出清理由 aboutToQuit 触发，并用 weakref 引用页面，免得闭包把页面一直留在内存里
        self._torn_down = False
        self._app_wref = None
        self._quit_slot = None
        app = QApplication.instance()
        if app is not None:
            # 先把运行字段收进实例字段，后面的方法直接读这些成员
            self._app_wref = weakref.ref(app)
            ref = weakref.ref(self)

            def _on_about_to_quit(*_args, _r=ref):
                obj = _r()
                if obj is not None:
                    obj._teardown()

            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._quit_slot = _on_about_to_quit
            app.aboutToQuit.connect(_on_about_to_quit)
        self.destroyed.connect(self._on_destroyed_teardown)

    # OSD 卡构建
    def _build_osd_card(self, row: QHBoxLayout, key: str, title: str,
                        text_hint: str | None, has_pos: bool,
                        has_week: bool = False,
                        has_blends: bool = False) -> dict:
        # 集中搭这块区域的布局和控件摆放，边距间距按统一规则调好
        card = CardWidget(self)
        v = QVBoxLayout(card)
        v.setContentsMargins(12, 10, 12, 10)
        v.addWidget(BodyLabel(title, card))
        edits: dict[str, LineEdit] = {}
        if text_hint:
            # 连续完成界面控件以及显示文案，每一步都在为下一句做铺垫
            ed = LineEdit(card)
            ed.setPlaceholderText(text_hint)
            v.addWidget(ed)
            edits["text"] = ed
        # 勾选框用两列网格排布：原先 3 个长文案勾选框挤在一行，卡片窄时文字互相重叠
        chk_row = QGridLayout()
        chk_row.setContentsMargins(0, 0, 0, 0)
        chk_row.setHorizontalSpacing(8)
        chk_row.setVerticalSpacing(4)
        show_chk = CheckBox("叠加显示", card)
        show_chk.setChecked(True)
        week_chk = CheckBox("显示周", card) if has_week else None
        # 叠加码流：与设计稿一致，主码流/预览码流分别勾选
        blend_main = CheckBox("叠加到主码流", card) if has_blends else None
        blend_pv = CheckBox("叠加到预览码流", card) if has_blends else None
        for cb in (blend_main, blend_pv):
            if cb is not None:
                cb.setChecked(True)
        if week_chk is None:
            chk_row.addWidget(show_chk, 0, 0, 1, 2)
            if blend_main is not None:
                chk_row.addWidget(blend_main, 1, 0)
            if blend_pv is not None:
                chk_row.addWidget(blend_pv, 1, 1)
        else:
            # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
            chk_row.addWidget(show_chk, 0, 0)
            chk_row.addWidget(week_chk, 0, 1)
            if blend_main is not None:
                chk_row.addWidget(blend_main, 1, 0)
            if blend_pv is not None:
                chk_row.addWidget(blend_pv, 1, 1)
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        chk_row.setColumnStretch(0, 1)
        chk_row.setColumnStretch(1, 1)
        v.addLayout(chk_row)
        if has_pos:
            # 连续完成布局和间距以及界面控件，每一步都在为下一句做铺垫
            pos_row = QHBoxLayout()
            ex = LineEdit(card)
            ex.setPlaceholderText("区域 X（0-8191）")
            ey = LineEdit(card)
            ey.setPlaceholderText("区域 Y")
            pos_row.addWidget(ex)
            pos_row.addWidget(ey)
            edits["x"], edits["y"] = ex, ey
            v.addLayout(pos_row)
        # 先搭好这块区域的布局骨架，后面控件按这里的规则往里摆
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_get = PushButton("获取", card)
        btn_set = PrimaryPushButton("设置", card)
        btn_row.addWidget(btn_get)
        btn_row.addWidget(btn_set)
        v.addLayout(btn_row)
        row.addWidget(card, 1)
        btn_get.clicked.connect(lambda _=False, k=key: self._osd_get(k))
        btn_set.clicked.connect(lambda _=False, k=key: self._osd_set(k))
        return {"key": key, "edits": edits, "show": show_chk, "week": week_chk,
                "blend_main": blend_main, "blend_pv": blend_pv,
                "get": btn_get, "set": btn_set}

    def _iter_osd_buttons(self):
        for meta in (self._card_chn, self._card_time, self._card_custom):
            # 这一段按顺序调用相关方法，把数据一步步处理到位
            yield meta["get"]
            yield meta["set"]

    # 连接 / 断开
    def _connect(self):
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        addr = self._ed_addr.text().strip()
        user = self._ed_user.text().strip() or "admin"
        pwd = self._ed_pwd.text()
        if not addr:
            _toast(self, "请填写设备地址")
            return
        # 这一段连着处理控件状态和显示文案，前后顺序接起来看更清楚
        self._btn_conn.setEnabled(False)
        self._lb_state.setText("连接中…")

        def work():
            client = dahua_sdk.connect(addr, user, pwd)
            return client, client.ptz_supported()

        self._serial.submit(work, self._on_connected, self._on_conn_failed)

    def _on_connected(self, result):
        # 按当前数据状态同步这批控件的显隐和可用情况，界面表现保持一致
        client, ptz_ok = result
        self._client = client
        self._btn_disc.setEnabled(True)
        self._btn_play.setEnabled(True)
        self._btn_snap.setEnabled(True)
        self._btn_full.setEnabled(True)
        for btn in self._iter_osd_buttons():
            btn.setEnabled(True)
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._set_ptz_enabled(ptz_ok)
        self._lb_state.setText(
            f"● {client.serial or client.host}（通道 {client.chan_num}）"
            f"{'　PT机型' if ptz_ok else '　固定镜头'}")
        _toast(self, f"连接成功：{client.serial}")
        self._osd_get("chn")
        self._osd_get("time")
        if ptz_ok:
            self._refresh_presets()

    def _on_conn_failed(self, msg):
        # 连续完成控件状态以及显示文案，每一步都在为下一句做铺垫
        self._btn_conn.setEnabled(True)
        self._lb_state.setText("✕ 连接失败")
        _toast(self, msg, error=True, duration=4000)

    def set_address(self, addr: str):
        """预填登录地址。"""
        # 先把显示文案准备好，再接着处理业务方法调用，几步连着做完
        self._ed_addr.setText(addr)
        self._ed_pwd.setFocus()

    # frps 相机隧道
    def _frps_rebuild(self):
        """按搜索词刷新隧道列表，离线或无端口行置灰不可选，空结果给一行提示。"""
        lst = self._frps_list
        lst.clear()
        proxies = collect_cam_proxies(get_frps_client().all_proxies())
        kw = self._ed_frps_search.text().strip().lower()
        shown = [p for p in proxies if not kw or kw in p["name"].lower()]

        if not proxies:
            self._lb_frps_cnt.setText("")
            item = QListWidgetItem("暂无 _cam 相机隧道（frps 未配置/不可达）")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            lst.addItem(item)
            return
        self._lb_frps_cnt.setText(f"{len(shown)}/{len(proxies)}" if kw else str(len(proxies)))
        if not shown:
            item = QListWidgetItem("无匹配隧道")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            lst.addItem(item)
            return

        for p in shown:
            status_text = _CAM_STATUS.get(p["status"], "未知")
            # item.text() 保留完整信息，供无障碍读取与既有测试断言使用
            item = QListWidgetItem(
                f"{p['name']} {status_text} {p['remotePort'] or '-'}")
            item.setData(Qt.ItemDataRole.UserRole, p)
            item.setToolTip(f"隧道: {p['name']}\n状态: {status_text}\n"
                            f"远程端口: {p['remotePort'] or '-'}\n"
                            f"当前连接数: {p['curConns']}" +
                            (f"\n用户: {p['user']}" if p["user"] else ""))
            if p["status"] != "online" or not p["remotePort"]:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
            lst.addItem(item)

    def _on_frps_item(self, item):
        p = item.data(Qt.ItemDataRole.UserRole)
        if p:
            self._frps_use(p)

    def _frps_use(self, p: dict):
        addr = f"{self._frps_host()}:{p['remotePort']}"
        self.set_address(addr)
        logger.info("frps 相机隧道 %s → 选用 %s", p["name"], addr)

    def _frps_refresh(self):
        cl = get_frps_client()
        cl.request_refresh()
        if cl.snapshot().get("state") != "ok":
            _toast(self, "frps 感知未就绪（远程 → frps 代理 页配置凭据）",
                   duration=3500)

    def _frps_host(self) -> str:
        try:
            from core.frp_remote import get_session_manager
            return get_session_manager().frps_server_addr()
        except Exception as e:  # noqa: BLE001
            logger.warning("取 frps 地址失败: %s", e)
            return ""

    def _disconnect(self):
        # 连续完成业务方法调用以及中间变量计算，每一步都在为下一句做铺垫
        self._stop_preview()
        client, self._client = self._client, None
        if client:
            self._serial.submit(client.close, lambda _r: None, lambda _m: None)
        # 集中同步这批控件的可用性和显示状态，省得界面各走各的
        self._btn_conn.setEnabled(True)
        self._btn_disc.setEnabled(False)
        self._btn_play.setEnabled(False)
        self._btn_snap.setEnabled(False)
        self._btn_full.setEnabled(False)
        self._resume_pending = False
        self._resume_timer.stop()
        for btn in self._iter_osd_buttons():
            btn.setEnabled(False)
        # 连续完成业务方法调用以及显示文案，每一步都在为下一句做铺垫
        self._set_ptz_enabled(False)
        self._lb_state.setText("未连接")

    def _set_ptz_enabled(self, on: bool):
        for btn in self._ptz_btns.values():
            btn.setEnabled(on)
        for btn in self._zf_btns:
            btn.setEnabled(on)
        # 集中同步这批控件的可用性和显示状态，省得界面各走各的
        self._ptz_note.setVisible(not on)
        self._preset_panel.setVisible(on)

    # 预置点列表
    def _refresh_presets(self):
        if not self._client:
            return
        client = self._client

        def work():
            return client.ptz_presets()

        self._serial.submit(work, self._presets_loaded,
                            lambda m: logger.info("预置点列表读取失败: %s", m))

    def _presets_loaded(self, presets: list):
        # 清空旧行
        while self._preset_v.count() > 1:
            # 这段连续算出几个关键变量备用，后面几步直接引用结果
            item = self._preset_v.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        for p in presets:
            self._preset_v.insertWidget(self._preset_v.count() - 1,
                                        self._preset_row(p["index"], p["name"]))

    def _preset_row(self, idx: int, name: str) -> QWidget:
        row = QWidget(self._preset_host)
        row.setObjectName("camPresetRow")
        h = QHBoxLayout(row)
        h.setContentsMargins(10, 5, 10, 5)
        h.setSpacing(8)
        badge = QLabel(str(idx), row)
        badge.setFixedSize(20, 20)
        badge.setAlignment(Qt.AlignCenter)
        h.addWidget(badge)
        name_lb = BodyLabel(name, row)
        name_lb.setTextInteractionFlags(Qt.NoTextInteraction)
        h.addWidget(name_lb, 1)
        links = []
        for text, route in (("调用", f"goto:{idx}"),
                            ("设为此处", f"set:{idx}"), ("删", f"del:{idx}")):
            link = QLabel(row)
            link.setProperty("route", route)
            link.setProperty("label", text)
            link.setTextFormat(Qt.RichText)
            link.setCursor(Qt.PointingHandCursor)
            link.linkActivated.connect(self._on_preset_link)
            links.append(link)
            h.addWidget(link)
        row._preset_parts = (badge, name_lb, links)
        self._style_preset_row(row)
        return row

    def _style_preset_row(self, row: QWidget) -> None:
        dark = isDarkTheme()
        bg = ui_color("card", dark)
        link_color = text_color("info", dark)
        del_color = text_color("danger", dark)
        row.setStyleSheet(
            f"QWidget#camPresetRow{{background:{bg};border-radius:{UI_V2['radius']['control']}px;}}")
        badge, name_lb, links = row._preset_parts
        badge.setStyleSheet(f"background:{link_color};color:{ui_color('page', dark)};"
                            f"border-radius:{badge.height() // 2}px;{ui_qss('caption')}")
        set_label_tone(name_lb, "title")
        for link in links:
            route = str(link.property("route"))
            c = del_color if route.startswith("del:") else link_color
            link.setText(f'<a style="color:{c};text-decoration:none;" '
                         f'href="{route}">{link.property("label")}</a>')

    def _refresh_preset_styles(self):
        for row in self._preset_host.findChildren(QWidget, "camPresetRow"):
            if hasattr(row, "_preset_parts"):
                self._style_preset_row(row)

    def _on_preset_link(self, route: str):
        # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
        kind, _, s_idx = route.partition(":")
        idx = int(s_idx)
        if not self._client:
            return
        client = self._client

        def work():
            client.ptz_preset(kind, idx)
            return kind

        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        done = (lambda _r: self._refresh_presets() if kind in ("set", "del")
                else None)
        self._serial.submit(work, done, lambda m: _toast(
            self, m, error=True, duration=3500))

    def _on_preset_add(self):
        # 统一刷新这组控件的状态，避免有的能用有的还停在旧状态
        self._btn_preset_add.hide()
        self._ed_preset_name.clear()
        self._preset_editor.show()
        self._ed_preset_name.setFocus()

    def _on_preset_add_cancel(self):
        # 集中同步这批控件的可用性和显示状态，省得界面各走各的
        self._preset_editor.hide()
        self._btn_preset_add.show()

    def _on_preset_add_confirm(self):
        if not self._client:
            return
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        name = self._ed_preset_name.text().strip()
        client = self._client

        def work():
            # 把后面判断要用的数值和参数先算出来，避免下面重复写表达式
            existing = {p["index"] for p in client.ptz_presets()}
            idx = next(i for i in range(1, 301) if i not in existing)
            client.ptz_preset("set", idx)  # 保存相机当前位置到新编号
            if name:
                client.set_preset_alias(idx, name)
            return client.ptz_presets()

        # 这一段按顺序调用相关方法，把数据一步步处理到位
        self._serial.submit(work, self._presets_loaded,
                            lambda m: _toast(self, m, error=True, duration=3500))
        self._on_preset_add_cancel()

    # 预览 / 抓图
    def _start_preview(self, silent: bool = False):
        if not self._client:
            return
        hwnd = int(self._preview.winId())
        self._preview.set_client(self._client)
        self._btn_play.setEnabled(False)
        client = self._client

        def work():
            client.realplay_start(hwnd, channel=0, sub_stream=True)

        self._serial.submit(work, lambda _r: self._preview_on(silent),
                       lambda m: (self._btn_play.setEnabled(True),
                                  _toast(self, m, error=True, duration=3500)))

    def _preview_on(self, silent: bool = False):
        # 把这几个控件的状态一起调整好，保证交互跟当前逻辑同步
        self._btn_play.setEnabled(False)
        self._btn_stop_play.setEnabled(True)
        self._preview.set_playing(True)  # 播放中：Qt 停止绘制，SDK 独占
        self._lb_pv_hint.hide()
        if not silent:
            _toast(self, "预览已开启（辅码流）", duration=1800)

    def _stop_preview(self):
        if not self._client:
            return
        self._serial.submit(self._client.realplay_stop,
                       lambda _r: self._preview_off(),
                       lambda _m: self._preview_off())

    def _preview_off(self):
        # 按当前数据状态同步这批控件的显隐和可用情况，界面表现保持一致
        self._btn_play.setEnabled(True)
        self._btn_stop_play.setEnabled(False)
        self._preview.set_playing(False)  # 停止：填暗底，擦掉冻结帧
        self._lb_pv_hint.show()

    # 页面显隐
    def hideEvent(self, event):  # noqa: N802
        """切走时停流并记下待恢复，留着最后一帧反而会在切回时闪一下。"""
        super().hideEvent(event)
        if getattr(self, "_fs_win", None) is not None:
            self._fs_win.close()  # 全屏中切页：先收回画布，避免孤儿窗口
        if self._preview.playing:
            self._resume_pending = True
            # 先铺暗底再异步停流，别等停流回调才清画面，不然切回时容易闪一帧
            self._preview.set_playing(False)
            self._stop_preview()

    def showEvent(self, event):  # noqa: N802
        """切回页面：先铺暗底，延迟 1s 再起流。"""
        super().showEvent(event)
        if self._resume_pending:
            # 把传入的运行字段保存到成员属性里，后续方法不用再问外面要
            self._resume_pending = False
            self._resume_timer.start(1000)

    def _resume_preview(self):
        """延迟恢复预览：期间用户可能已手动点过开始，重复起流要跳过。"""
        if self._client and self.isVisible() and not self._preview.playing:
            self._start_preview(silent=True)

    # 全屏
    def _on_fullscreen(self):
        """进入全屏：停流 → 画布借进全屏窗 → 对新 HWND 重起流。串行队列保证 stop 先于 start 执行。"""
        if not self._client:
            _toast(self, "请先连接设备", duration=3000)
            return
        if getattr(self, "_fs_win", None) is not None:
            return
        was_playing = self._preview.playing
        if was_playing:
            self._stop_preview()
        # 连续完成业务方法调用以及实例字段赋值，每一步都在为下一句做铺垫
        self._fs_was_playing = was_playing
        self._pv_layout.removeWidget(self._preview)
        win = _PreviewFullScreen(self._preview)
        win.closed.connect(self._exit_fullscreen)
        self._fs_win = win
        win.showFullScreen()
        win.setFocus()
        self._start_preview()  # stop 已排前面，新 HWND 起流

    def _exit_fullscreen(self):
        """退出全屏：停流 → 画布放回原布局 → 恢复进入前的播放状态。"""
        was = getattr(self, "_fs_was_playing", False)
        if self._preview.playing:
            self._stop_preview()
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        self._fs_win = None
        self._pv_layout.insertWidget(0, self._preview, 1)
        self._preview.set_playing(False)
        if was and self._client:
            if self.isVisible():
                self._start_preview()
            else:
                self._resume_pending = True  # 页面不可见：等切回再恢复

    def _snap(self):
        if not self._client:
            return
        # 这段连续算出几个关键变量备用，后面几步直接引用结果
        snap_dir = os.path.join(ROOT, "logs", "snap")
        os.makedirs(snap_dir, exist_ok=True)
        name = self._client.serial or "cam"
        path = os.path.join(snap_dir,
                            f"dahua_{name}_{datetime.now():%Y%m%d_%H%M%S}.jpg")
        self._btn_snap.setEnabled(False)
        client = self._client

        def work():
            return client.snap_to_file(path)

        self._serial.submit(work, self._snap_done,
                       lambda m: (self._btn_snap.setEnabled(True),
                                  _toast(self, m, error=True, duration=3500)))

    def _snap_done(self, path: str):
        # 先把控件状态准备好，再接着处理显示文案，几步连着做完
        self._btn_snap.setEnabled(True)
        self._lb_snap.setText(f"已存：{path}")
        _toast(self, "抓图成功")

    # 云台 / 预置点
    def _ptz_cmd(self, command: str, stop: bool):
        if not self._client or not command:
            return
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        speed = self._sp_speed.value()
        client = self._client

        def work():
            client.ptz(command, speed=speed, stop=stop)

        # 云台指令高频：失败静默落日志
        self._serial.submit(work, lambda _r: None,
                       lambda m: logger.info("PTZ %s: %s", command, m))

    # OSD 读写
    def _osd_get(self, key: str):
        if not self._client:
            return
        client = self._client

        def work():
            if key == "chn":
                return client.osd_channel_title_read(0)
            if key == "time":
                return client.osd_time_title(0)
            return {}

        def done(result):
            meta = self._card_chn if key == "chn" else self._card_time
            if result.get("name"):
                meta["edits"]["text"].setText(result["name"])
            meta["show"].setChecked(bool(result.get("show")))
            if "show_main" in result and meta.get("blend_main"):
                # 统一刷新这组控件的状态，避免有的能用有的还停在旧状态
                meta["blend_main"].setChecked(bool(result["show_main"]))
                meta["blend_pv"].setChecked(bool(result["show_preview"]))
            if "show_week" in result and meta.get("week"):
                meta["week"].setChecked(bool(result["show_week"]))
            # 这一段连着处理显示文案和中间变量计算，前后顺序接起来看更清楚
            x, y = result.get("pos", (0, 0))
            meta["edits"]["x"].setText(str(x))
            meta["edits"]["y"].setText(str(y))
            _toast(self, "OSD 配置已读取", duration=1500)

        self._serial.submit(work, done,
                       lambda m: _toast(self, m, error=True, duration=3500))

    def _osd_set(self, key: str):
        if not self._client:
            return
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        meta = self._card_chn if key == "chn" else self._card_time
        show = meta["show"].isChecked()
        week = meta["week"].isChecked() if meta.get("week") else None
        try:
            pos = (max(0, int(meta["edits"]["x"].text() or 0)),
                   max(0, int(meta["edits"]["y"].text() or 0)))
        except ValueError:
            pos = (0, 0)
        # 这几行连续准备后续要用的数据，中间变量都在这里算好
        text = meta["edits"].get("text")
        text = text.text().strip() if text else ""
        # 叠加码流白名单：未勾选的码流由 core 显式关闭
        blends = None
        if key == "chn" and meta.get("blend_main") is not None:
            blends = []
            if meta["blend_main"].isChecked():
                blends.append(DahuaClient._BLEND_MAIN)
            if meta["blend_pv"].isChecked():
                blends.append(DahuaClient._BLEND_EXTRA1)
        client = self._client

        def work():
            if key == "chn":
                return client.osd_channel_title(0, text=text or None,
                                                show=show, pos=pos,
                                                blends=blends)
            if key == "time":
                client.osd_time_title(0, show=show, show_week=week, pos=pos)
            else:
                client.osd_custom_text(0, text or "", show, pos)
            return None

        def done(result):
            if (isinstance(result, dict) and key == "chn"
                    and blends and DahuaClient._BLEND_EXTRA1 in blends
                    and not result.get("show_preview", True)):
                _toast(self, "该固件不支持叠加到预览码流（仅主码流生效）",
                       duration=4000)
                return
            if isinstance(result, dict) and result.get("name_applied") is False:
                _toast(self, "该固件不支持修改通道名称"
                             "开关/位置已应用", duration=4000)
            else:
                _toast(self, "OSD 设置成功", duration=1800)

        self._serial.submit(work, done,
                       lambda m: _toast(self, m, error=True, duration=3500))

    # 收尾
    def _on_destroyed_teardown(self, *_args):
        self._teardown()

    def _teardown(self):
        if self._torn_down:
            return
        self._torn_down = True
        # 清理完成后立即摘掉 aboutToQuit 连接，释放全局信号槽代理
        if self._quit_slot is not None and self._app_wref is not None:
            app = self._app_wref()
            if app is not None:
                try:
                    app.aboutToQuit.disconnect(self._quit_slot)
                except Exception:
                    pass
            self._quit_slot = None
        try:
            self._serial.stop()
        except RuntimeError:
            pass
        if self._client:
            try:
                self._client.close()
            except Exception:
                pass
