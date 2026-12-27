# -*- coding: utf-8 -*-
"""kd 图片查看对话框：卡片式对话框：标题显示文件名与序号，中间图片，左右箭头/键盘 ←→ 切换列表内图片，底部复用四个迁移按钮，点击迁移后窗口保持开启，迁移结果由设备页 InfoBar 提示并自动刷新文件列表。"""

import re

import requests
from PySide6.QtCore import Qt, QThread, Signal, QSize
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QSizePolicy, QApplication)
from qfluentwidgets import (
    PushButton, ToolButton, FluentIcon, BodyLabel, CaptionLabel,
    setCustomStyleSheet, RoundMenu, Action)

from core.theme_qss import apply_window_qss
from workers.table_worker import API2_BASE, CATEGORY_DIRS

# 图片扩展名白名单用 tuple 而非 set：endswith 只接受元组，且只有 6 项时线性查找比建集合更省
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif")

# Django 存储同名文件时自动追加的随机去重后缀。带后缀的是重复上传副本/缩略图，去后缀才是原图，构造 URL 时需两个变体都尝试
_DJANGO_DEDUP_RE = re.compile(r"_[0-9A-Za-z]{7}(?=\.[A-Za-z0-9]+$)")


def _name_variants(fname: str) -> list:
    """返回文件名候选：去 Django 去重后缀的原图优先，带后缀副本兜底。"""
    stripped = _DJANGO_DEDUP_RE.sub("", fname)
    if stripped != fname:
        return [stripped, fname]
    return [fname]


def is_image_file(fname: str) -> bool:
    """按扩展名判断条目能否预览，非图片条目不启用预览。只看扩展名、不探测文件内容：文件列表动辄上千条，逐条发包探测代价太高，而设备产出的扩展名本身是可信的。"""
    return str(fname).lower().endswith(_IMAGE_EXTS)


def _clip_kd(fname):
    """复制时截取文件名 'kd' 之前的字符。设备照片文件名形如 20260802_125112kd-200055-20046-100835.jpg，复制时通常只需要时间戳部分。不含 'kd' 的文件名原样返回。"""
    # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
    fname = str(fname)
    idx = fname.find("kd")
    # idx == 0 说明名字以 kd 开头，截出来是空串；复制空文本没意义，原样返回
    return fname[:idx] if idx > 0 else fname


class _SelectableLabel(BodyLabel):
    """可选中复制的文件名标签。"""
    def enterEvent(self, e):
        # 把样式外观和业务方法调用放在一起做，处理完的结果直接给后面用
        self.setCursor(Qt.CursorShape.IBeamCursor)
        super().enterEvent(e)

    def leaveEvent(self, e):
        # 这组调用配合完成一段连贯处理，结果留给后面接着用
        self.unsetCursor()
        super().leaveEvent(e)


class _ImageFetchWorker(QThread):
    """后台下载图片字节流，静态资源不需要认证头：requests 放进 QThread 而不是主线程：单张图几百 KB，弱网下同步下载会把整个对话框卡死。"""
    # 这几行连续准备后续要用的数据，中间变量都在这里算好
    done = Signal(str, bytes)   # (url, 内容)
    error = Signal(str, str)    # (url, 错误信息)

    def __init__(self, url, parent=None):
        # 构造时把连接地址和运行字段存到 self 上，整个对象生命周期都能用
        super().__init__(parent)
        self.url = url
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        # 这段外部调用包在 try 里，出错时有专门的异常处理分支接住
        try:
            # 20s 上限：图床偶发抽风，不设超时会让 worker 线程一直挂着
            resp = requests.get(self.url, timeout=20)
            if self._cancelled:
                return
            if resp.status_code != 200:
                self.error.emit(self.url, f"HTTP {resp.status_code}")
                return
            self.done.emit(self.url, resp.content)
        except requests.exceptions.Timeout:
            if not self._cancelled:
                self.error.emit(self.url, "下载超时")
        except requests.exceptions.RequestException as e:
            if not self._cancelled:
                self.error.emit(self.url, f"网络错误: {e}")


class ImageViewerDialog(QDialog):
    """图片查看卡片对话框。"""

    def __init__(self, entries, index, file_path, device_code,
                 device_page, can_migrate=True, dest_options=(),
                 btn_qss=None, parent=None):
        # 下面几步连续调用方法把这段流程走完，顺序有先后
        super().__init__(parent)
        apply_window_qss(self)
        self._entries = list(entries)
        # 夹紧下标：列表可能在打开对话框前刚刷新过，越界的 index 不该让 __init__ 崩
        self._idx = max(0, min(index, len(self._entries) - 1))
        self._file_path = file_path
        self._device_code = device_code
        self._device_page = device_page
        self._dest_options = list(dest_options)
        self._btn_qss = dict(btn_qss or {})
        # 同一时刻只保留一个下载 worker：换图先 cancel 旧的，避免并发抢带宽
        self._fetch_worker = None
        self._fetch_gen = 0   # 下载代际号：翻页后旧响应回来时丢弃（PySide6 的
                              # QObject.disconnect() 不支持无参调用，用代际号替代）
        self._cache = {}  # url -> QPixmap

        self.setWindowTitle("图片查看")
        # 初始尺寸要容得下 560×460 图片区加标题/状态/按钮行，否则一打开就触发缩放
        self.resize(1000, 740)
        self._init_ui(can_migrate)
        self._show_index(self._idx)

    # UI

    def _init_ui(self, can_migrate):
        # 连续把容器边距、控件间隔和摆放顺序整理好，版面保持一致
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        # 标题行：文件名
        self._lbl_name = _SelectableLabel("", self)
        self._lbl_name.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        # 文件名可选中复制：悬停自动切换为 I 型文本光标，鼠标拖选 + Ctrl+C 复制，右键菜单复制完整文件名
        self._lbl_name.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        # qfluentwidgets Label 构造时会覆盖焦点策略，此处显式恢复 StrongFocus：
        # 点击/拖选后持有键盘焦点，Ctrl+C 与 Shift+方向键选择才稳定生效
        self._lbl_name.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._lbl_name.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._lbl_name.customContextMenuRequested.connect(self._on_name_context_menu)
        layout.addWidget(self._lbl_name)

        # 图片区：左右箭头 + 居中图片标签
        mid = QHBoxLayout()
        mid.setSpacing(4)
        self._btn_prev = ToolButton(FluentIcon.CARE_LEFT_SOLID, self)
        # 实心箭头 glyph 充满图标区域，按钮太小会被裁剪：加大固定尺寸
        self._btn_prev.setFixedSize(40, 40)
        self._btn_prev.setIconSize(QSize(24, 24))
        self._btn_prev.setToolTip("上一张（←）")
        self._btn_prev.clicked.connect(self._prev)
        mid.addWidget(self._btn_prev)

        # 先把界面控件准备好，再接着处理业务方法调用，几步连着做完
        self._lbl_img = QLabel(self)
        self._lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # 给图片区一个下限：窗口再缩小也不至于把图挤成一条缝，看不清内容
        self._lbl_img.setMinimumSize(560, 460)
        self._lbl_img.setSizePolicy(QSizePolicy.Policy.Expanding,
                                    QSizePolicy.Policy.Expanding)
        # 半透明灰底 + 圆角：白底截图在浅色主题下也能看出图片边界
        self._lbl_img.setStyleSheet("background: rgba(127,127,127,8%);"
                                    " border-radius: 8px;")
        mid.addWidget(self._lbl_img, 1)

        # 这一段连着处理布局和间距和界面控件，前后顺序接起来看更清楚
        self._btn_next = ToolButton(FluentIcon.CARE_RIGHT_SOLID, self)
        self._btn_next.setFixedSize(40, 40)
        self._btn_next.setIconSize(QSize(24, 24))
        self._btn_next.setToolTip("下一张（→）")
        self._btn_next.clicked.connect(self._next)
        mid.addWidget(self._btn_next)
        layout.addLayout(mid, 1)

        # 状态行：序号 + 下载状态
        self._lbl_status = CaptionLabel("", self)
        self._lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._lbl_status)

        # 底部四个迁移按钮：紧凑定宽 + 右对齐
        if can_migrate:
            # 把这块界面的布局和尺寸约束设好，窗口缩放时跟着规则走
            self._migrate_btns = {}
            btn_row = QHBoxLayout()
            btn_row.setContentsMargins(0, 0, 0, 0)
            btn_row.setSpacing(4)
            # 先加弹簧把按钮推到右侧，与文件列表滑出面板的按钮位置保持一致
            btn_row.addStretch(1)
            for dest in self._dest_options:
                btn = PushButton(dest, self)
                # 四个按钮等宽：分类名长短不一，不固定宽度右对齐会参差不齐
                btn.setFixedWidth(72)
                qss = self._btn_qss.get(dest, "")
                if qss:
                    setCustomStyleSheet(btn, qss, qss)
                # 这一段连着处理显示文案和信号回调，前后顺序接起来看更清楚
                btn.setToolTip(f"将当前图片迁移到「{dest}」")
                btn.clicked.connect(lambda _=False, d=dest: self._on_migrate(d))
                self._migrate_btns[dest] = btn
                btn_row.addWidget(btn)
            layout.addLayout(btn_row)

    # 展示与翻页

    def set_entries(self, entries, index):
        """非模态复用：更新文件列表快照并跳转到指定条目。面板在查看器打开期间可能已切换设备/日期/分类，复用窗口时需同步最新条目，避免展示已失效的旧快照；换成 exec() 模态就没有这个窗口期，但设备页也会被一起阻塞。"""
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._entries = list(entries)
        self._show_index(index)

    def _show_index(self, idx):
        # 越界直接忽略：首尾按钮在边界已禁用，这里再兜一层防键盘连按
        if not (0 <= idx < len(self._entries)):
            return
        # 先把运行字段收进实例字段，后面的方法直接读这些成员
        self._idx = idx
        self._fetch_gen += 1  # 递增代际号，使未完成的旧下载响应失效
        fname, _src = self._entries[idx]
        self._lbl_name.setText(fname)
        # 长文件名悬停显示全名
        self._lbl_name.setToolTip(fname)
        self._lbl_status.setText(f"{idx + 1} / {len(self._entries)}　加载中...")
        # 先清空旧图再异步下载：不清会让翻页瞬间仍显示上一张，用户以为是新图
        self._lbl_img.setText("")
        # 首尾禁用而不做循环翻页，避免用户以为列表是环形的、翻不到尽头
        self._btn_prev.setEnabled(idx > 0)
        self._btn_next.setEnabled(idx < len(self._entries) - 1)
        self._load_image(fname, self._entries[idx][1])

    def _prev(self):
        self._show_index(self._idx - 1)

    def _next(self):
        self._show_index(self._idx + 1)

    def _on_name_context_menu(self, pos):
        """文件名右键菜单：复制文件名。"""
        fname = self._lbl_name.text()
        # 空文件名说明条目已被刷新掉，不弹只有一个空复制的菜单
        if not fname:
            return
        # 把中间变量计算和业务方法调用放在一起做，处理完的结果直接给后面用
        menu = RoundMenu(parent=self)
        act = Action(FluentIcon.COPY, "复制文件名", self)
        act.triggered.connect(
            lambda: QApplication.clipboard().setText(_clip_kd(fname)))
        menu.addAction(act)
        menu.exec(self._lbl_name.mapToGlobal(pos))

    def keyPressEvent(self, e):
        # 方向键在对话框层处理：焦点落在按钮/标签上也能翻页；不注册 QShortcut 是为了不抢文件名标签的 Shift+方向键文本选择
        if e.key() == Qt.Key.Key_Left:
            self._prev()
        elif e.key() == Qt.Key.Key_Right:
            self._next()
        else:
            super().keyPressEvent(e)

    # 下载

    def _image_urls(self, fname, src_cat):
        """候选 URL 列表：分类目录优先，pic/ 目录兜底；每个目录再按文件名变体展开。"""
        # 先把后面要用的几个中间值算好存成局部变量，下面读起来清爽
        base = f"{API2_BASE}/media/{self._file_path}/{self._device_code}"
        dirs = []
        if src_cat == "正常":
            dirs.append("pic")
        else:
            d = CATEGORY_DIRS.get(src_cat)
            if d:
                dirs.append(d)
            dirs.append("pic")
        # 目录外层、文件名变体内层：先试完分类目录的所有名字变体，再退 pic/
        urls = []
        for d in dirs:
            for v in _name_variants(fname):
                urls.append(f"{base}/{d}/{v}")
        return list(dict.fromkeys(urls))  # 同名无后缀时去重

    def _load_image(self, fname, src_cat):
        # 旧 worker 只 cancel；代际号已随 _show_index 递增，旧响应回来会被回调丢弃
        if self._fetch_worker is not None:
            # 把业务方法调用和实例字段赋值放在一起做，处理完的结果直接给后面用
            self._fetch_worker.cancel()
            self._fetch_worker = None
        # 这一段连着处理中间变量计算和业务方法调用，前后顺序接起来看更清楚
        urls = self._image_urls(fname, src_cat)
        self._try_urls(urls)

    def _try_urls(self, urls):
        # 候选链用尽才判定「不存在」；中途失败由 _on_fetch_fail 换下一个候选
        if not urls:
            # 把这几处界面文字刷新一遍，内容跟当前状态对上
            self._lbl_img.setText("图片不存在（可能已迁移或已删除）")
            self._lbl_status.setText(
                f"{self._idx + 1} / {len(self._entries)}　加载失败")
            return
        url = urls[0]
        # 命中缓存直接显示：翻页回看不重复下载，也避免同一张图反复占带宽
        pix = self._cache.get(url)
        if pix is not None:
            self._apply_pixmap(pix)
            return
        # 记下整条候选链，失败时才知道还剩哪些 URL 可以退
        self._pending_urls = urls
        gen = self._fetch_gen
        self._fetch_worker = _ImageFetchWorker(url, self)
        # 用默认参数把代际号绑进回调：回调真正执行时 self._fetch_gen 可能已经递增
        self._fetch_worker.done.connect(
            lambda u, c, g=gen: self._on_fetch_ok(u, c, g))
        self._fetch_worker.error.connect(
            lambda u, m, g=gen: self._on_fetch_fail(u, m, g))
        self._fetch_worker.start()

    def _on_fetch_ok(self, url, content, gen):
        if gen != self._fetch_gen:
            return  # 已翻页，旧响应丢弃
        pix = QPixmap()
        # 字节流不是图片时按失败处理，继续换候选
        if not pix.loadFromData(content):
            self._on_fetch_fail(url, "无法解析图片数据", gen)
            return
        # 把传入的连接地址保存到成员属性里，后续方法不用再问外面要
        self._cache[url] = pix
        self._apply_pixmap(pix)

    def _on_fetch_fail(self, url, msg, gen):
        if gen != self._fetch_gen:
            return  # 已翻页，旧响应丢弃
        # 主候选失败 → 尝试下一个候选 URL getattr 兜底：首次加载前 _pending_urls 还没赋值，不能直接取属性
        remaining = [u for u in getattr(self, "_pending_urls", []) if u != url]
        if remaining:
            self._try_urls(remaining)
            return
        # 所有候选都失败才落到这里：不再重试，直接把原因显示在图片区
        self._lbl_img.setText(f"加载失败: {msg}")
        self._lbl_status.setText(
            f"{self._idx + 1} / {len(self._entries)}　加载失败")

    def _apply_pixmap(self, pix):
        # 只把缩放后的位图交给控件，原图留在 _cache：窗口拉伸时按新尺寸重算
        area = self._lbl_img.size()
        scaled = pix.scaled(area, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        self._lbl_img.setPixmap(scaled)
        # 状态行顺带显示原始分辨率：一眼能看出拿到的是原图还是 320×200 缩略图
        self._lbl_status.setText(
            f"{self._idx + 1} / {len(self._entries)}　"
            f"{pix.width()}×{pix.height()}")

    def resizeEvent(self, e):
        super().resizeEvent(e)
        # 缩放结果不缓存，从 _cache 里的原图按新尺寸重算
        fname, _src = self._entries[self._idx]
        # 用文件名后缀匹配缓存项：同一张图可能有多个候选 URL，命中哪个都算当前图
        for url, pix in self._cache.items():
            if url.endswith("/" + fname):
                self._apply_pixmap(pix)
                break

    # 迁移

    def _on_migrate(self, dest_cat):
        fname, src_cat = self._entries[self._idx]
        # 复用设备页迁移链路
        self._device_page.migrate_file(fname, src_cat, dest_cat)
        # 不关窗口：连续迁移多张时反复开窗会打断操作；迁移结果由设备页 InfoBar 提示保持窗口开启：本地条目同步为目标分类，状态行给出已提交标记
        self._entries[self._idx] = (fname, dest_cat)
        self._lbl_status.setText(
            f"{self._idx + 1} / {len(self._entries)}　"
            f"已提交迁移「{src_cat} → {dest_cat}」")
